"""The portal's ops-center wall (/portal/wall, docs/SITE_PORTAL.md "The wall"): the one model every style of the page draws.

Its inputs: the live collector's view (wall_live.Collector.view(): each vCenter's last good read and the short history of
host and VM CPU and memory), the NetApp page's newest run in the report database (netapp_live.Database.read()), and the
settings (the thresholds). Its answer: the wall conditions open now and cleared in the last 4 hours, each area's feeds with
"as of", and the levels the gauges show. The rules, one place for all of them:
  - a condition is on the wall only when a wall rule says so (hosts not responding, a datastore 85 / 95 % used, CPU or memory
    90 % or more for 15 min or longer ...); routine alarms and short spikes never are;
  - freshness is per feed: LATE after 3 min, STALE after 10 min; a stale feed's values are the last known ones, never green;
  - a condition keeps its start while it stays open (Tracker); one that goes away is "cleared" for 4 hours (the Map's timeline).
Standard library only; no I/O (the caller reads, this works it out), so the tests drive it with made-up reads."""
import collections
import datetime
import fnmatch
import math
import re

from ontap_keys import lun_rel

LATE_S = 180                     # amber (LATE) after 3 min
STALE_S = 600                    # STALE (not current, never green) after 10 min
KEEP_CLEARED_S = 4 * 3600        # cleared conditions on the Map's timeline
AUTO_SITE = r"^([A-Za-z]{4}[0-9]{2})"
DOWN_STATES = ("notResponding", "disconnected")
# GREEN ONLY FROM AN ALLOW-LIST (Codex verify 4): each object is OK only when its fields say exactly so; a known bad value raises
# its condition; anything else (missing, None, "gray", an unexpected word) is UNKNOWN - the area not whole, grey, never OK, and
# never what clears a condition
POWER_KNOWN = ("poweredOn", "poweredOff", "suspended")
SM_GOOD = ("snapmirrored", "in_sync")
STATE_BAD = ("offline", "restricted", "error", "mixed", "nvfail", "space_error", "foreign_lun_error", "aggregate_offline", "volume_offline")
NODE_BAD = ("down", "taken_over", "waiting_for_giveback", "degraded")

AREAS = (
    {"id": "storage", "name": "Storage", "sub": "NetApp", "team": "Storage team"},
    {"id": "vmware", "name": "VMware", "sub": "vCenter", "team": "VMware team"},
    {"id": "vdi", "name": "VDI", "sub": "Horizon", "team": "VDI team"},
    {"id": "ad", "name": "Active Directory", "short": "AD", "sub": "", "team": "AD team"},
    {"id": "tickets", "name": "Outages & problems", "short": "Outages & PRB", "sub": "ServiceNow", "team": "Service desk"},
)
BUILT = ("storage", "vmware")    # stage 1: the others are grey tiles "not on the wall yet"
STORAGE_OFF = "not on the wall yet: no live ONTAP cluster (portal_wall_ontap_clusters) - the wall's Storage is read live only"
NOT_ON_WALL = {
    "storage": "EMS informational events, snapshot counts, autosupport.",
    "vmware": "vCenter informational alarms, short spikes (under the sustained window), snapshot age, tools out of date.",
    "vdi": "not on the wall yet.", "ad": "not on the wall yet.", "tickets": "not on the wall yet.",
}

# 1.131.1 (Codex #11): vCenter's default hardware alarm definitions, by whole name (any case) - portal_wall_hw_alarms
HW_ALARMS = ["Host hardware fan status", "Host hardware power status", "Host hardware temperature status",
             "Host hardware voltage", "Host hardware system board status", "Host memory status", "Host processor status",
             "Host storage status", "Host battery status", "Host IPMI System Event Log status",
             "Host Baseboard Management Controller status", "Status of other host hardware objects"]

DEFAULT_SERVICE_NAMES = {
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
DEFAULT_SITE_ORDER = []

DEFAULTS = {"ds_warn": 85.0, "ds_crit": 95.0, "aggr_warn": 85.0, "aggr_crit": 97.0, "high_pct": 90.0, "high_minutes": 15,
            "exclude": {}, "ds_ignore": ["iso", "isos", "iso-*", "iso_*", "*-iso", "*_iso", "*-isos", "*content-library*"], "snapmirror_lag_warn_hours": 24.0, "snapmirror_lag_crit_hours": 72.0,
            "seconds": 60, "maintenance_expected": [], "vm_heartbeat": True, "site_pattern": "", "site_places": {},
            "netmap_sites": {}, "hw_alarms": list(HW_ALARMS), "alarm_info": [], "late": LATE_S, "stale": STALE_S,
            # 1.138.0: AD & Network health wall thresholds (reusing old-wallad.diff + health-wall limits)
            "ad_repl_warn_hours": 6.0, "ad_repl_crit_hours": 24.0, "ad_old_minutes": 90,
            "volume_warn": 85.0, "volume_crit": 95.0,
            "if_err_warn": 1.0, "if_err_crit": 2.5,
            "wan_util_warn": 75.0, "wan_util_crit": 90.0,
            "wan_rtt_warn": 80.0, "wan_rtt_crit": 150.0,
            "wan_loss_warn": 1.0, "wan_loss_crit": 3.0,
            "sustained_minutes": 15, "down_polls": 2,
            # 1.141.0: ESXi unexpected outage & Capacity Teams share cards
            "planned_reboot": [], "planned_reboot_minutes": 30, "cap_trend_days": 7,
            # 1.144.0: ANCC Cockpit auto-rotation interval
            "cockpit_seconds": 20,
            # 1.147.0 / 1.148.0: ANCC Services & Lights Matrix source rules, service names, priorities, site order, and tile shape
            "service_from": "group:svc_*", "site_from": "group:loc_*",
            "service_priority": {}, "service_names": dict(DEFAULT_SERVICE_NAMES), "service_hosts": {},
            "site_order": list(DEFAULT_SITE_ORDER), "tile_shape": "square",
            # 1.149.0: ANCC Ops board settings & network equipment classifier overrides
            "ops_board_area": "country", "ops_board_owner_property": "Owner",
            "network_force": [], "network_never": [], "network_class": {}}

DEFAULT_VM_EXCLUDE = ["*ESX*", "*ESXi*", "*vCenter*", "*VCSA*", "*vSphere*", "*Photon*", "*vCenter Server*"]

NETWORK_CLASSES = (
    "Switch",
    "Router",
    "Firewall",
    "Load balancer",
    "Wireless",
    "Power (UPS/PDU)",
    "Out-of-band / console",
    "Network appliance",
    "Other network",
)
_NETWORK_CLASS_ALIASES = {
    "switch": "Switch", "switches": "Switch", "sw": "Switch",
    "router": "Router", "routers": "Router", "rtr": "Router",
    "firewall": "Firewall", "firewalls": "Firewall", "fw": "Firewall",
    "load balancer": "Load balancer", "loadbalancer": "Load balancer", "load-balancer": "Load balancer", "lb": "Load balancer", "adc": "Load balancer",
    "wireless": "Wireless", "wlan": "Wireless", "wifi": "Wireless", "wlc": "Wireless", "ap": "Wireless",
    "power (ups/pdu)": "Power (UPS/PDU)", "power": "Power (UPS/PDU)", "ups": "Power (UPS/PDU)", "pdu": "Power (UPS/PDU)", "ups/pdu": "Power (UPS/PDU)",
    "out-of-band / console": "Out-of-band / console", "out-of-band": "Out-of-band / console", "oob": "Out-of-band / console", "console": "Out-of-band / console", "kvm": "Out-of-band / console",
    "network appliance": "Network appliance", "appliance": "Network appliance", "ipam": "Network appliance", "ddi": "Network appliance", "dns/dhcp/ipam": "Network appliance", "packet broker": "Network appliance",
    "other network": "Other network", "other": "Other network",
}
NET_SCORE_THRESHOLD = 50
NET_MAYBE_MIN = 20

# IANA private enterprise numbers (1.3.6.1.4.1.<num>) -> (vendor_label, weight, default_class_hint)
NET_ENTERPRISE_OIDS = {
    9:     ("Cisco", 55, ""),
    2636:  ("Juniper", 55, ""),
    25461: ("Palo Alto", 55, "Firewall"),
    3375:  ("F5", 55, "Load balancer"),
    14823: ("Aruba", 55, "Wireless"),
    47196: ("Aruba/HPE", 55, "Switch"),
    25506: ("HPE/H3C", 55, "Switch"),
    43:    ("HPE/3Com", 55, "Switch"),
    11:    ("HPE", 25, ""),
    12356: ("Fortinet", 55, "Firewall"),
    30065: ("Arista", 55, "Switch"),
    17163: ("Riverbed", 55, "Network appliance"),
    318:   ("APC/Schneider", 55, "Power (UPS/PDU)"),
    534:   ("Eaton", 55, "Power (UPS/PDU)"),
    13742: ("Raritan", 55, "Power (UPS/PDU)"),
    7779:  ("Infoblox", 55, "Network appliance"),
    26866: ("Gigamon", 55, "Network appliance"),
    3054:  ("Ixia", 55, "Network appliance"),
    1588:  ("Brocade", 55, "Switch"),
    1991:  ("Brocade/Foundry", 55, "Switch"),
    25053: ("Ruckus", 55, "Wireless"),
    2620:  ("Check Point", 55, "Firewall"),
    5951:  ("Citrix NetScaler", 55, "Load balancer"),
    22610: ("A10", 55, "Load balancer"),
    25049: ("Opengear", 55, "Out-of-band / console"),
    10418: ("Avocent", 55, "Out-of-band / console"),
    332:   ("Digi", 55, "Out-of-band / console"),
    1966:  ("Perle", 55, "Out-of-band / console"),
    476:   ("Vertiv/Liebert", 55, "Power (UPS/PDU)"),
    850:   ("Tripp Lite", 55, "Power (UPS/PDU)"),
    1718:  ("Server Technology", 55, "Power (UPS/PDU)"),
    21239: ("Geist/Vertiv", 55, "Power (UPS/PDU)"),
    13315: ("BlueCat", 55, "Network appliance"),
    1916:  ("Extreme Networks", 55, "Switch"),
    6486:  ("Alcatel-Lucent", 55, "Switch"),
    41112: ("Ubiquiti", 55, "Wireless"),
    14988: ("MikroTik", 55, "Router"),
    2011:  ("Huawei", 50, ""),
    4526:  ("Netgear", 50, "Switch"),
}

_ANCC_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
OS_GROUP_RE = re.compile(r"^os_", re.IGNORECASE)
MAPS_GUID_RE = re.compile(r"^maps-(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{8,})\b", re.IGNORECASE)
NET_GROUP_RE = re.compile(r"^net[_-]", re.IGNORECASE)
NET_MODEL_RE = re.compile(r"\b(cisco|juniper|arista|palo\s*alto|fortinet|switch|router|firewall|nexus|catalyst|asa|wlc|wireless|access\s*point|aruba|f5|big-ip)\b", re.IGNORECASE)


def _coded_error(code, cause=""):
    try:
        import ops_match
        return ops_match.coded_error(code, cause)
    except ImportError:
        return {"code": code, "title": code, "cause": str(cause), "doc": "docs/SITE_PORTAL.md#%s" % code.lower(),
                "text": "%s. Cause: %s See docs/SITE_PORTAL.md#%s" % (code, cause, code.lower())}


def parse_source_rule(spec, default_spec="group:svc_*"):
    """Parse 'group:<glob>' or 'property:<name>' -> (kind, value, err_dict_or_None)."""
    d_kind, d_val = default_spec.split(":", 1)
    if spec is None or (isinstance(spec, str) and not spec.strip()):
        return d_kind, d_val, None
    if not isinstance(spec, str):
        return d_kind, d_val, _coded_error("SA-ANCC-03", "Source rule %r must be a string; using %s." % (spec, default_spec))
    s = spec.strip()
    low = s.lower()
    if low.startswith("group:"):
        pat = s.split(":", 1)[1].strip()
        if pat:
            return "group", pat, None
        return d_kind, d_val, _coded_error("SA-ANCC-03", "Empty group glob in %r; using %s." % (s, default_spec))
    if low.startswith("property:"):
        prop = s.split(":", 1)[1].strip()
        if _ANCC_IDENT.match(prop):
            return "property", prop, None
        return d_kind, d_val, _coded_error("SA-ANCC-03", "Invalid property name in %r; using %s." % (s, default_spec))
    return d_kind, d_val, _coded_error("SA-ANCC-03", "Invalid source rule %r (expected group:<glob> or property:<name>); using %s." % (s, default_spec))


def parse_service_priority(raw):
    """Validate portal_wall_service_priority mapping -> ({name_lower: 1|2|3}, [SA-ANCC-04 errors])."""
    if raw is None or raw == {}:
        return {}, []
    if not isinstance(raw, dict):
        return {}, [_coded_error("SA-ANCC-04", "portal_wall_service_priority must be a mapping; using default PRI 3.")]
    out, errs = {}, []
    for k, v in raw.items():
        ks = str(k or "").strip()
        if not ks:
            continue
        if isinstance(v, bool) or not (isinstance(v, int) or (isinstance(v, str) and v.strip() in ("1", "2", "3"))):
            errs.append(_coded_error("SA-ANCC-04", "Service %r has invalid priority %r (must be 1, 2, or 3); using PRI 3." % (ks[:40], v)))
            continue
        pv = int(v)
        if pv not in (1, 2, 3):
            errs.append(_coded_error("SA-ANCC-04", "Service %r priority %r out of range (must be 1, 2, or 3); using PRI 3." % (ks[:40], v)))
            continue
        out[ks.casefold()] = pv
    return out, errs


def parse_service_names(raw):
    """Validate portal_wall_service_names token -> {name, pri} mapping -> (dict, [SA-ANCC-04 errors])."""
    base = {k: dict(v) for k, v in DEFAULT_SERVICE_NAMES.items()}
    if raw is None or raw == {}:
        return base, []
    if not isinstance(raw, dict):
        return base, [_coded_error("SA-ANCC-04", "portal_wall_service_names must be a mapping; using defaults.")]
    out, errs = {}, []
    for k, v in raw.items():
        ks = str(k or "").strip().lower()
        if not ks:
            continue
        if isinstance(v, dict):
            nm = str(v.get("name") or "").strip()
            pv_raw = v.get("pri", 3)
        elif isinstance(v, str):
            nm = v.strip()
            pv_raw = 3
        else:
            errs.append(_coded_error("SA-ANCC-04", "Service token %r entry must be {name, pri}; skipped." % ks[:30]))
            continue
        if not nm:
            continue
        if isinstance(pv_raw, bool) or not (isinstance(pv_raw, int) or (isinstance(pv_raw, str) and pv_raw.strip() in ("1", "2", "3"))):
            errs.append(_coded_error("SA-ANCC-04", "Service token %r has invalid priority %r (must be 1, 2, or 3); using PRI 3." % (ks[:30], pv_raw)))
            pv = 3
        else:
            pv = int(pv_raw)
            if pv not in (1, 2, 3):
                errs.append(_coded_error("SA-ANCC-04", "Service token %r priority %r out of range (must be 1, 2, or 3); using PRI 3." % (ks[:30], pv_raw)))
                pv = 3
        out[ks] = {"name": nm, "pri": pv}
    return (out if out else base), errs


def parse_service_hosts(raw):
    """Validate portal_wall_service_hosts glob -> service name or {name, pri} mapping -> (dict, [SA-ANCC-04 errors])."""
    if raw is None or raw == {}:
        return {}, []
    if not isinstance(raw, dict):
        return {}, [_coded_error("SA-ANCC-04", "portal_wall_service_hosts must be a mapping; ignored.")]
    out, errs = {}, []
    for k, v in raw.items():
        pat = str(k or "").strip()
        if not pat:
            continue
        if isinstance(v, str):
            nm = v.strip()
            pv = None
        elif isinstance(v, dict):
            nm = str(v.get("name") or "").strip()
            pv_raw = v.get("pri")
            if pv_raw is None:
                pv = None
            elif isinstance(pv_raw, bool) or not (isinstance(pv_raw, int) or (isinstance(pv_raw, str) and pv_raw.strip() in ("1", "2", "3"))):
                errs.append(_coded_error("SA-ANCC-04", "Service host glob %r has invalid priority %r (must be 1, 2, or 3); using PRI 3." % (pat[:40], pv_raw)))
                pv = 3
            else:
                pv = int(pv_raw)
                if pv not in (1, 2, 3):
                    errs.append(_coded_error("SA-ANCC-04", "Service host glob %r priority %r out of range (must be 1, 2, or 3); using PRI 3." % (pat[:40], pv_raw)))
                    pv = 3
        else:
            errs.append(_coded_error("SA-ANCC-04", "Service host glob %r entry must be a service name or {name, pri}; skipped." % pat[:40]))
            continue
        if not nm:
            continue
        out[pat] = {"name": nm, "pri": pv}
    return out, errs


def _glob_specificity(pat):
    """Specificity rank for a glob pattern: exact match > more literal chars > more ?/[...] > fewer * > longer."""
    s = str(pat or "")
    literals = 0
    constrained = 0
    stars = 0
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "*":
            stars += 1
            i += 1
        elif ch == "?":
            constrained += 1
            i += 1
        elif ch == "[":
            j = i + 1
            if j < n and s[j] in ("!", "^"):
                j += 1
            if j < n and s[j] == "]":
                j += 1
            end = s.find("]", j)
            if end != -1:
                constrained += 1
                i = end + 1
            else:
                literals += 1
                i += 1
        else:
            literals += 1
            i += 1
    exact = 1 if (stars == 0 and constrained == 0) else 0
    return (exact, literals, constrained, -stars, len(s), s.casefold())


def match_service_host(name, service_hosts):
    """Case-insensitive glob match against full or short hostname; longest/most specific glob wins."""
    if not isinstance(service_hosts, dict) or not service_hosts:
        return None, None
    raw = str(name or "").strip().casefold()
    if not raw:
        return None, None
    short = raw.split(".", 1)[0]
    cands = (raw, short) if short != raw else (raw,)
    best = None
    best_key = None
    for pat, entry in service_hosts.items():
        if not pat or not isinstance(entry, dict) or not entry.get("name"):
            continue
        pat_cf = str(pat).casefold()
        if any(fnmatch.fnmatchcase(c, pat_cf) for c in cands):
            spec = _glob_specificity(pat)
            if best_key is None or spec > best_key:
                best_key = spec
                best = (pat, entry)
    return best if best is not None else (None, None)


def parse_site_order(raw):
    """Normalize portal_wall_site_order list of full codes or prefixes."""
    if raw is None:
        return list(DEFAULT_SITE_ORDER)
    if not isinstance(raw, (list, tuple)):
        return list(DEFAULT_SITE_ORDER)
    out = []
    seen = set()
    for item in raw:
        s = str(item or "").strip().lower()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def parse_network_globs(raw, opt_name="portal_wall_network_force"):
    """Validate a list of node-name glob patterns -> ([globs], [SA-ANCC-04 warnings])."""
    if raw is None or raw == []:
        return [], []
    if not isinstance(raw, (list, tuple)):
        return [], [_coded_error("SA-ANCC-04", "%s must be a list of globs; ignored." % opt_name)]
    out, seen, errs = [], set(), []
    for item in raw:
        if not isinstance(item, str):
            errs.append(_coded_error("SA-ANCC-04", "%s entry %r must be a string; skipped." % (opt_name, item)))
            continue
        s = item.strip()
        if s and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)
    return out, errs


def normalize_network_class(raw):
    """Map a device class string (or common alias) to a canonical NETWORK_CLASSES label, or None."""
    s = str(raw or "").strip()
    if not s:
        return None
    low = re.sub(r"\s+", " ", s.lower())
    if low in _NETWORK_CLASS_ALIASES:
        return _NETWORK_CLASS_ALIASES[low]
    for cls in NETWORK_CLASSES:
        if cls.lower() == low:
            return cls
    return None


def parse_network_class_map(raw):
    """Validate portal_wall_network_class {glob: class} mapping -> ({glob: canonical_class}, [SA-ANCC-04 warnings])."""
    if raw is None or raw == {}:
        return {}, []
    if not isinstance(raw, dict):
        return {}, [_coded_error("SA-ANCC-04", "portal_wall_network_class must be a mapping; ignored.")]
    out, errs = {}, []
    for k, v in raw.items():
        pat = str(k or "").strip()
        if not pat:
            continue
        cls = normalize_network_class(v)
        if not cls:
            errs.append(_coded_error("SA-ANCC-04", "portal_wall_network_class[%r] has unknown class %r; using Other network." % (pat[:40], v)))
            cls = "Other network"
        out[pat] = cls
    return out, errs


def order_sites(codes, site_order=None):
    """Sort site codes: portal_wall_site_order (exact code or prefix match), then A-Z, then ?? last."""
    order = list(DEFAULT_SITE_ORDER) if site_order is None else parse_site_order(site_order)

    def _key(code):
        sc = str(code or "").strip()
        low = sc.lower()
        if low == "??" or not low:
            return (2, 0, low)
        for idx, pref in enumerate(order):
            if low == pref or low.startswith(pref):
                return (0, idx, low)
        return (1, 0, low)

    seen = {}
    for c in codes or ():
        s = str(c or "").strip()
        if not s:
            continue
        cf = s.casefold()
        if cf not in seen:
            seen[cf] = s
    return sorted(seen.values(), key=_key)


def opts_of(o):
    """the settings with their defaults; a wrong value falls back to the default (the deploy checks them first)"""
    out = dict(DEFAULTS)
    out["service_names"] = {k: dict(v) for k, v in DEFAULT_SERVICE_NAMES.items()}
    out["service_hosts"] = {}
    out["site_order"] = list(DEFAULT_SITE_ORDER)
    for k, v in (o or {}).items():
        if k not in DEFAULTS or v is None:
            continue
        d = DEFAULTS[k]
        try:
            if isinstance(d, bool):
                out[k] = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
            elif isinstance(d, float):
                out[k] = float(v)
            elif isinstance(d, int):
                out[k] = int(v)
            elif isinstance(d, list):
                out[k] = [str(x) for x in v] if isinstance(v, (list, tuple)) else list(d)
            elif isinstance(d, dict):
                out[k] = dict(v) if isinstance(v, dict) else {}
            else:
                out[k] = str(v)
        except (TypeError, ValueError, OverflowError):
            pass
    if not 0 < out["ds_warn"] < out["ds_crit"] <= 100:
        out["ds_warn"], out["ds_crit"] = DEFAULTS["ds_warn"], DEFAULTS["ds_crit"]
    if not 0 < out["aggr_warn"] < out["aggr_crit"] <= 100:
        out["aggr_warn"], out["aggr_crit"] = DEFAULTS["aggr_warn"], DEFAULTS["aggr_crit"]
    if not 0 <= out["snapmirror_lag_warn_hours"] < out["snapmirror_lag_crit_hours"] < math.inf:
        for k in ("snapmirror_lag_warn_hours", "snapmirror_lag_crit_hours"):
            out[k] = DEFAULTS[k]
    out["high_pct"] = min(100.0, max(1.0, out["high_pct"]))
    out["high_minutes"] = max(1, min(240, out["high_minutes"]))
    out["seconds"] = max(30, min(3600, out["seconds"]))
    # 1.138.0: clamp AD and Network health wall thresholds
    if not 0 < out["ad_repl_warn_hours"] < out["ad_repl_crit_hours"] <= 720:
        out["ad_repl_warn_hours"], out["ad_repl_crit_hours"] = DEFAULTS["ad_repl_warn_hours"], DEFAULTS["ad_repl_crit_hours"]
    if not 0 < out["volume_warn"] < out["volume_crit"] <= 100:
        out["volume_warn"], out["volume_crit"] = DEFAULTS["volume_warn"], DEFAULTS["volume_crit"]
    if not 0 < out["if_err_warn"] < out["if_err_crit"] <= 100:
        out["if_err_warn"], out["if_err_crit"] = DEFAULTS["if_err_warn"], DEFAULTS["if_err_crit"]
    if not 0 < out["wan_util_warn"] < out["wan_util_crit"] <= 100:
        out["wan_util_warn"], out["wan_util_crit"] = DEFAULTS["wan_util_warn"], DEFAULTS["wan_util_crit"]
    if not 0 < out["wan_rtt_warn"] < out["wan_rtt_crit"] <= 10000:
        out["wan_rtt_warn"], out["wan_rtt_crit"] = DEFAULTS["wan_rtt_warn"], DEFAULTS["wan_rtt_crit"]
    if not 0 < out["wan_loss_warn"] < out["wan_loss_crit"] <= 100:
        out["wan_loss_warn"], out["wan_loss_crit"] = DEFAULTS["wan_loss_warn"], DEFAULTS["wan_loss_crit"]
    out["ad_old_minutes"] = max(10, min(10080, out["ad_old_minutes"]))
    out["sustained_minutes"] = max(1, min(240, out["sustained_minutes"]))
    out["down_polls"] = max(1, min(10, out["down_polls"]))
    # 1.141.0: clamp planned reboot window and capacity trend lookback
    out["planned_reboot_minutes"] = max(5, min(1440, out["planned_reboot_minutes"]))
    out["cap_trend_days"] = max(1, min(90, out["cap_trend_days"]))
    out["cockpit_seconds"] = max(5, min(300, out["cockpit_seconds"]))
    # 1.147.0: ANCC Services & Lights Matrix source rules, priorities, and tile shape
    ancc_warns = []
    sk, sv, serr = parse_source_rule((o or {}).get("service_from"), DEFAULTS["service_from"])
    out["service_from"] = "%s:%s" % (sk, sv)
    if serr:
        ancc_warns.append(serr)
    lk, lv, lerr = parse_source_rule((o or {}).get("site_from"), DEFAULTS["site_from"])
    out["site_from"] = "%s:%s" % (lk, lv)
    if lerr:
        ancc_warns.append(lerr)
    pmap, perrs = parse_service_priority((o or {}).get("service_priority"))
    out["service_priority"] = pmap
    ancc_warns.extend(perrs)
    snames, sn_errs = parse_service_names((o or {}).get("service_names"))
    out["service_names"] = snames
    ancc_warns.extend(sn_errs)
    shosts, sh_errs = parse_service_hosts((o or {}).get("service_hosts"))
    out["service_hosts"] = shosts
    ancc_warns.extend(sh_errs)
    out["site_order"] = parse_site_order((o or {}).get("site_order"))
    ts = str(out.get("tile_shape") or "square").strip().lower()
    out["tile_shape"] = ts if ts in ("square", "hex") else "square"
    oba = str(out.get("ops_board_area") or "country").strip().lower()
    out["ops_board_area"] = oba if oba in ("country", "site") else "country"
    if o is not None and "ops_board_owner_property" in o:
        raw_own = o.get("ops_board_owner_property")
        if raw_own is None:
            out["ops_board_owner_property"] = DEFAULTS["ops_board_owner_property"]
        else:
            op_s = str(raw_own).strip()
            if not op_s:
                out["ops_board_owner_property"] = ""
            elif _ANCC_IDENT.match(op_s):
                out["ops_board_owner_property"] = op_s
            else:
                out["ops_board_owner_property"] = DEFAULTS["ops_board_owner_property"]
                ancc_warns.append(_coded_error("SA-ANCC-03", "Invalid ops_board_owner_property %r; using Owner." % op_s[:40]))
    out["network_force"], nf_errs = parse_network_globs((o or {}).get("network_force"), "portal_wall_network_force")
    ancc_warns.extend(nf_errs)
    out["network_never"], nn_errs = parse_network_globs((o or {}).get("network_never"), "portal_wall_network_never")
    ancc_warns.extend(nn_errs)
    out["network_class"], nc_errs = parse_network_class_map((o or {}).get("network_class"))
    ancc_warns.extend(nc_errs)
    if ancc_warns:
        out["_ancc_warnings"] = ancc_warns
    return out


def kinds(o):
    """the wall conditions with the thresholds in force: what lights the wall, said on "What the wall watches"."""
    hp, hm = _n(o["high_pct"]), o["high_minutes"]
    lag_hours = (_n(o["snapmirror_lag_warn_hours"]), _n(o["snapmirror_lag_crit_hours"]))
    return {
        "vc": {"area": "vmware", "sev": "crit", "label": "vCenter not answering, or its login failed", "grp": "hostvc"},
        "host": {"area": "vmware", "sev": "crit", "label": "Host not responding or disconnected", "grp": "hostvc"},
        "hardware": {"area": "vmware", "sev": "crit", "levels": "warning / critical", "label": "Host hardware (a hardware alarm red or yellow)", "grp": "hostvc"},
        "maint": {"area": "vmware", "sev": "warn", "label": "Host in maintenance mode (not listed as expected)", "grp": "hostvc"},
        "dsi": {"area": "vmware", "sev": "crit", "label": "Datastore inaccessible", "grp": "dsvm"},
        "vmhung": {"area": "vmware", "sev": "crit", "label": "Watched VM lost its Tools heartbeat or Tools stopped", "grp": "dsvm"},
        "cpu": {"area": "vmware", "sev": "warn", "label": "Host or VM CPU %s %% or more for %d min or more" % (hp, hm), "grp": "load"},
        "mem": {"area": "vmware", "sev": "warn", "label": "Host or VM memory %s %% or more for %d min or more" % (hp, hm), "grp": "load"},
        "dsfull": {"area": "storage", "sev": "crit", "label": "Datastore %s %% used or more" % _n(o["ds_crit"]), "grp": "ds"},
        "dswarn": {"area": "storage", "sev": "warn", "label": "Datastore %s %% used or more" % _n(o["ds_warn"]), "grp": "ds"},
        "aggrfull": {"area": "storage", "sev": "crit", "label": "Aggregate %s %% used or more" % _n(o["aggr_crit"]), "grp": "aggr"},
        "aggrwarn": {"area": "storage", "sev": "warn", "label": "Aggregate %s %% used or more" % _n(o["aggr_warn"]), "grp": "aggr"},
        "voloff": {"area": "storage", "sev": "crit", "label": "Volume or LUN offline", "grp": "aggr"},
        "node": {"area": "storage", "sev": "crit", "label": "Storage node down or cluster not answering", "grp": "aggr"},
        "sm": {"area": "storage", "sev": "warn", "levels": "warning / critical", "grp": "sm",
               "label": "SnapMirror broken, unhealthy or lag over %s / %s hours" % lag_hours},
    }


def _n(x):
    return ("%d" % x) if float(x) == int(x) else ("%.1f" % x)


def fstate(age, o=None):
    """a feed's age (s, None = never read) -> ok | late | stale"""
    late, stale = (o or DEFAULTS)["late"], (o or DEFAULTS)["stale"]
    if age is None:
        return "stale"
    return "stale" if age > stale else "late" if age > late else "ok"


def level(v, warn, crit):
    return "crit" if v >= crit else "warn" if v >= warn else "ok"


def site_rule(pattern):
    try:
        rx = re.compile(str(pattern or "").strip() or AUTO_SITE)
    except re.error:
        return None
    return rx if rx.groups >= 1 else None


def _lonlat(v):
    """a netmap_sites value {lat, lon} -> [lon, lat] (the wall's order); anything else (not a number, NaN, inf, too big,
    out of range): None"""
    try:
        lat, lon = float(v.get("lat")), float(v.get("lon"))
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None
    return [lon, lat] if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def place_of(site, o):
    """Look up a wall site by name, ignoring case."""
    s = str(site or "")
    own = o.get("site_places") or {}
    if s in own:
        return own[s]
    for k, v in own.items():
        if str(k).casefold() == s.casefold():
            return v
    nm = o.get("netmap_sites")
    if not isinstance(nm, dict) or not nm:
        return None
    import site_swis
    conf = {}
    for key, value in nm.items():
        point = _lonlat(value)
        if point is not None:
            conf[re.sub(r"\s+", " ", str(key).strip())] = point
    return site_swis.place(conf, s)




def hardware_of(h, o):
    """a host's hardware light: red / yellow from its triggered hardware alarms (whole names), green when none of them is
    triggered and every triggered alarm's name was read, None (grey) when a triggered alarm's name is unknown and no hardware
    alarm is red. h["alarms"] is set to the hardware alarms' names. A host without "triggered" (an older read): its
    "hardware" value as given."""
    if "triggered" not in h:
        return h.get("hardware")
    want = set(str(x).strip().casefold() for x in (o.get("hw_alarms") or HW_ALARMS))
    expected = [str(x).strip().casefold() for x in (o.get("alarm_info") or []) if str(x).strip()]
    names, colors, unknown = [], set(), False
    for item in h.get("triggered") or []:
        nm, color = (list(item) + [None, None])[:2] if isinstance(item, (list, tuple)) else (None, None)
        if not isinstance(nm, str) or not nm.strip():
            unknown = True
        elif any(fnmatch.fnmatchcase(nm.strip().casefold(), pat) for pat in expected):
            continue        # 1.157.0: an alarm the site expects (vm_health_alarm_info / portal_ops_alarm_info) never lights the host
        elif nm.strip().casefold() in want:
            names.append(nm.strip())
            colors.add(color)
    h["alarms"] = sorted(set(names))
    if "red" in colors:
        return "red"
    if unknown:
        return None
    return "yellow" if "yellow" in colors else "green"


SITE_CODE_PATTERN = re.compile(r"[a-z]{2}[0-9]{2}", re.I | re.ASCII)


def site_code_of(name):
    """Return characters 3–6 of the short hostname when they form a site code."""
    code = str(name or "").split(".", 1)[0][2:6]
    return code.lower() if SITE_CODE_PATTERN.fullmatch(code) else None


def site_of(rx, *names):
    for n in names:
        m = rx.search(str(n or "")) if rx is not None else None
        if m and m.group(1):
            return m.group(1).upper()
    return ""


def center_code(name, pattern=""):
    """Use only the owning vCenter or ONTAP cluster for Operations center assignment."""
    code = site_of(site_rule(pattern), str(name or "").strip())
    return "" if code in ("VI", "UNKNOWN") else code


# ---- sustained high: from the collector's own samples ------------------------------------------------------------------
def run_of(samples, thr, seconds):
    """samples [(t, pct)], oldest first -> (now value, start of the run at or over thr that reaches the newest sample, or None).
    A gap longer than 2.5 polls breaks a run (nobody knows what it was then)."""
    if not samples:
        return None, None
    t_last, v_last = samples[-1]
    if v_last is None or v_last < thr:
        return v_last, None
    start, prev = t_last, t_last
    for t, v in reversed(samples[:-1]):
        if v is None or v < thr or prev - t > 2.5 * seconds:
            break
        start, prev = t, t
    return v_last, start


def held(start, t_last, seconds):
    """how long a run has held (s): from its first sample to its newest, plus the poll that newest sample stands for"""
    return (t_last - start) + seconds


def spark(samples, now, minutes=60):
    """the last hour, one value a minute (None where there was no sample), for the sparkline"""
    out = [None] * minutes
    for t, v in samples:
        i = minutes - 1 - int((now - t) // 60)
        if 0 <= i < minutes and v is not None:
            out[i] = round(float(v), 1)
    return out


# ---- the tracker: when a condition started, which ones cleared ---------------------------------------------------------------
class Tracker(object):
    """Conditions by their id: the start stays while one is open (the earliest seen). A condition clears ONLY when the same
    object is seen OK (its id in `ok`: the object in a fresh, whole read, passing the allow-list) - kept as cleared for
    KEEP_CLEARED_S. One that is no longer in the read but was not seen OK stays open, marked last_known (Codex verify 4: loss
    of data is never a recovery). Memory only: a restart of the portal starts again."""

    def __init__(self, keep=KEEP_CLEARED_S):
        self.keep, self.open, self.cleared = keep, {}, collections.OrderedDict()
        self.aliases = set()
        self.portal_sources = set()
        self.first = None                      # the first read it saw: "watching since" (memory only)
        self.host_vms = {}                     # 1.141.0: (vc, host) -> {vm_key: {id, name, power, service}} while host connected
        self.outage_vms = {}                   # 1.141.0: (vc, host) -> frozen pre-outage VMs while host is unexpectedly down

    def merge_vcenter(self, alias, name):
        """Rekey prior observations when two authenticated endpoints prove to be the same inventory."""
        if (alias, name) in self.aliases:
            return
        self.aliases.add((alias, name))
        for store in (self.host_vms, self.outage_vms):
            for (vc, hn), val in list(store.items()):
                if vc == alias:
                    store.setdefault((name, hn), {}).update(val)
                    del store[(vc, hn)]
        for conditions in (self.open, self.cleared):
            for old_id, c in list(conditions.items()):
                if c.get("vc") != alias:
                    continue
                prefix = c["kind"] + ":"
                if c["kind"] in ("cpu", "mem"):
                    prefix += c["obj_kind"] + ":"
                elif c["kind"] in ("dswarn", "dsfull"):
                    prefix = "ds:"
                cid = prefix + name + old_id[len(prefix + alias):]
                previous = conditions.get(cid)
                c = dict(c, vc=name, id=cid)
                if c.get("feed"):
                    c["feed"] = "vc:" + name
                if previous:
                    c["start"] = min(previous["start"], c["start"])
                del conditions[old_id]
                conditions[cid] = c

    def reconcile_sources(self, keys, now):
        """Only explicit removals close a last-known alert. An unavailable view never does."""
        current = set(keys)
        removed = self.portal_sources - current
        self.portal_sources = current
        if not removed:
            return
        for cid, c in list(self.open.items()):
            key = "vcenter:" + c["vc"] if c.get("vc") else c.get("feed") or ""
            if not key and cid.startswith("node:"):
                key = "ontap:" + cid[5:]
            if key in removed:
                self.cleared[cid] = dict(self.open.pop(cid), end=now, why="source removed")
        for store in (self.host_vms, self.outage_vms):
            for key in list(store):
                if "vcenter:" + key[0] in removed:
                    del store[key]
        self.aliases = {(a, b) for a, b in self.aliases if not {"vcenter:" + a, "vcenter:" + b} & removed}

    def update(self, conds, now, ok=()):
        ok = set(ok or ())
        if self.first is None:
            self.first = now
        seen = set()
        for c in conds:
            cid = c["id"]
            seen.add(cid)
            old = self.open.get(cid)
            start = c.get("start") or now
            if old is not None:
                start = min(old["start"], start)
            c["start"] = start
            self.open[cid] = dict(c)
            self.cleared.pop(cid, None)
        kept = []
        for cid in [k for k in self.open if k not in seen]:
            if cid not in ok:
                kept.append(dict(self.open[cid], last_known=True))     # not seen OK: open, as last known
                continue
            c = self.open.pop(cid)
            c["end"] = now
            self.cleared[cid] = c
        for cid in [k for k, c in self.cleared.items() if now - c["end"] > self.keep]:
            self.cleared.pop(cid)
        return conds + kept + [dict(c) for c in self.cleared.values()]


# ---- the model -----------------------------------------------------------------------------------------------------------------
def _vc_feed(src):
    return "vc:" + str(src.get("name") or "")


def matches(name, patterns):
    return isinstance(patterns, list) and any(isinstance(p, str) and fnmatch.fnmatchcase(str(name).casefold(), p.casefold()) for p in patterns)


def excluded(part, o, kind, name, source, reason=""):
    if matches(name, o["exclude"].get(kind)):
        reason = "excluded by portal_wall_exclude"
    if reason:
        part["excluded"].append({"kind": kind, "name": name, "source": source, "reason": reason})
    return bool(reason)


def vmware_part(view, o, now, quiet=()):
    """the vCenters' last good reads -> (part, conds, feeds, ok): ok = [(feed, condition id)] of the objects seen OK"""
    from ops_glance import chain_id  # snapmirror_page imports center_code from here
    conds, feeds, ok = [], {}, []
    part = {"configured": False, "vcenters": [], "clusters": [], "hosts": [], "datastores": [], "hot": [], "building": [], "vms": 0,
            "incomplete": [], "excluded": [], "heartbeat_unwatched": 0, "heartbeat_watched": 0}
    srcs = [dict(s, key=k) for k, s in ((view or {}).get("sources") or {}).items() if s.get("kind") == "vcenter"]
    hist = (view or {}).get("history") or {}
    if not srcs:
        return part, conds, feeds, ok
    part["configured"] = True
    rx = site_rule(o["site_pattern"])
    thr, win, sec = o["high_pct"], o["high_minutes"] * 60, o["seconds"]
    for src in sorted(srcs, key=lambda s: str(s.get("name"))):
        name, fk = str(src.get("name") or ""), _vc_feed(src)
        owner = center_code(name, o["site_pattern"])
        state = src.get("state") or "never"
        feeds[fk] = {"name": "vCenter " + name, "asof": src.get("at"), "state": state, "why": src.get("why") or "",
                     "src": "live, read every %d s" % sec, "fail_since": src.get("fail_since"), "next_try": src.get("next_try")}
        part["vcenters"].append({"name": name, "up": state == "ok", "state": state, "why": src.get("why") or "", "feed": fk})
        if state == "ok":
            ok.append((fk, "vc:" + name))
        if state in ("auth", "error"):
            why = (src.get("why") or "login failed - check the credential") if state == "auth" else (src.get("why") or "not answering")
            conds.append({"id": "vc:" + name, "kind": "vc", "t": "vCenter %s %s" % (name, "login failed" if state == "auth" else "not answering"),
                          "obj": why, "start": src.get("fail_since") or now, "feed": "", "vc": name, "site": site_of(rx, name)})
        snap = src.get("snap") or {}
        initial = len(part["incomplete"])
        if not src.get("snap"):
            part["incomplete"].append("vCenter %s: no inventory read yet" % name)
        hosts = [h for h in snap.get("hosts") or [] if not excluded(part, o, "hosts", h.get("name"), name)]
        by_cluster = collections.OrderedDict()
        for h in hosts:
            by_cluster.setdefault(h.get("cluster") or "(standalone)", []).append(h)
        for cn, hs in by_cluster.items():
            up = [h for h in hs if h.get("state") == "connected"]          # Codex 1.130.0: only a host vCenter says is connected is up
            cpus = [h["cpu_pct"] for h in up if h.get("cpu_pct") is not None]
            mems = [h["mem_pct"] for h in up if h.get("mem_pct") is not None]
            part["clusters"].append({"n": cn, "vc": name, "feed": fk, "up": len(up), "of": len(hs),
                                     "cpu": round(sum(cpus) / len(cpus), 1) if cpus else None,
                                     "mem": round(sum(mems) / len(mems), 1) if mems else None,
                                     "down": [h["name"] for h in hs if h.get("state") in DOWN_STATES],
                                     "unknown": [h["name"] for h in hs if h.get("state") not in DOWN_STATES + ("connected",)],
                                     "maint": [h["name"] for h in hs if h.get("maint") is True], "site": owner if owner or o["site_pattern"] else site_of(rx, cn, hs[0].get("name"))})
        for h in hosts:
            hn, st = h.get("name") or "", h.get("state") or ""
            down = st in DOWN_STATES
            maint = h.get("maint") if isinstance(h.get("maint"), bool) else None
            row = {"n": hn, "vc": name, "cluster": h.get("cluster") or "", "state": st, "maint": maint, "feed": fk,
                   "cpu": h.get("cpu_pct"), "mem": h.get("mem_pct"), "vms": sorted(h.get("vms") or [])[:200], "nvms": len(h.get("vms") or []),
                   "ds": sorted(h.get("datastores") or []), "power": h.get("power") or "", "site": owner if owner or o["site_pattern"] else site_of(rx, h.get("cluster"), hn), "st": "ok"}
            if down:
                row["st"] = "crit"
                c_host = {"id": "host:%s:%s" % (name, hn), "kind": "host", "t": "%s %s" % (hn, "not responding" if st == "notResponding" else "disconnected"),
                          "obj": "cluster %s · %d VMs on it" % (row["cluster"] or "-", row["nvms"]), "feed": fk, "vc": name, "host": hn,
                          "cluster": row["cluster"], "site": row["site"]}
                if isinstance(h.get("since"), (int, float)):
                    c_host["start"] = float(h["since"])
                conds.append(c_host)
            elif st != "connected" or maint is None:
                row["st"] = "stale"                    # its state or its maintenance mode not read: unknown - never up, never green
            else:
                ok.append((fk, "host:%s:%s" % (name, hn)))
                if maint and not any(fnmatch.fnmatch(hn.lower(), p.lower()) for p in o["maintenance_expected"]):
                    row["st"] = "warn"
                    conds.append({"id": "maint:%s:%s" % (name, hn), "kind": "maint", "t": "%s in maintenance mode" % hn,
                                  "obj": "cluster %s · not listed in portal_wall_maintenance_expected" % (row["cluster"] or "-"), "feed": fk, "vc": name,
                                  "host": hn, "cluster": row["cluster"], "site": row["site"]})
                else:
                    ok.append((fk, "maint:%s:%s" % (name, hn)))
                for metric in ("cpu", "mem"):
                    v_ = row[metric]
                    if v_ is not None and v_ < thr:
                        ok.append((fk, "%s:host:%s:%s" % (metric, name, hn)))
            if maint is None and st == "connected":
                part["incomplete"].append("host %s: maintenance mode not read" % hn)
            if st not in DOWN_STATES + ("connected",):
                part["incomplete"].append("host %s: state not read" % hn)
            elif st == "connected" and (row["cpu"] is None or row["mem"] is None):
                part["incomplete"].append("host %s: CPU or memory not read" % hn)
            hardware = hardware_of(h, o)
            hid = "hardware:%s:%s" % (name, hn)
            if hardware == "green":
                ok.append((fk, hid))
            elif hardware in ("red", "yellow"):
                severity = "crit" if hardware == "red" else "warn"
                conds.append({"id": hid, "kind": "hardware", "sev": severity, "t": "Host hardware: " + hn,
                              "obj": "overallStatus " + hardware + (" · " + ", ".join(h["alarms"]) if h.get("alarms") else ""),
                              "host": hn, "vc": name, "feed": fk, "cluster": row["cluster"], "site": row["site"]})
                if severity == "crit" or row["st"] == "ok":
                    row["st"] = severity
            else:
                part["incomplete"].append("host %s: overallStatus %s" % (hn, hardware or "not read"))
                if row["st"] == "ok":
                    row["st"] = "stale"
            part["hosts"].append(row)
        dsrows = []
        omitted = set()
        for d in snap.get("datastores") or []:
            dn = d.get("name") or ""
            if excluded(part, o, "datastores", dn, name):
                continue
            dc = d.get("datacenter") or d.get("dc") or ""
            oid = chain_id(name.casefold(), dc, dn) if dc else chain_id(name.casefold(), dn)
            muted = ("ds", oid) in quiet
            if muted:
                omitted.add(dn)
            suffix = chain_id(dc, dn) if dc else dn
            shared = d.get("shared")
            ignored = matches(dn, o["ds_ignore"])
            local = shared is False
            if local or ignored:
                excluded(part, o, "datastores", dn, name, "local - not watched" if local else "portal_wall_ds_ignore - not watched")
            elif shared is not True and not muted:
                # 1.131.1 (Codex #3): sharing not read - said, but its measured capacity still counts (never hidden for it)
                part["incomplete"].append("datastore %s: multipleHostAccess not read" % dn)
            capacity_watched = not local and not ignored
            cap, free = int(d.get("capacity") or 0), d.get("free")
            # not read, or impossible (free below 0 or over the capacity): unknown - never 100 %, never OK (Codex r5 #14)
            pct = round(100.0 * (cap - int(free)) / cap, 1) if cap and free is not None and 0 <= int(free) <= cap else None
            free = int(free or 0)
            if capacity_watched and pct is None and not muted:
                part["incomplete"].append("datastore %s: capacity or free space not read" % (d.get("name") or "?"))
            acc = d.get("accessible") if isinstance(d.get("accessible"), bool) else None
            r = {"n": d.get("name") or "", "vc": name, "feed": fk, "type": d.get("type") or "", "size": cap, "free": free, "v": pct,
                 "accessible": acc, "capacity_watched": capacity_watched, "sharing_unknown": capacity_watched and shared is not True, "hosts": sorted(d.get("hosts") or []), "nvms": int(d.get("vms") or 0)}
            r["site"] = owner if owner or o["site_pattern"] else site_of(rx, r["n"], (r["hosts"] or [""])[0])
            if not capacity_watched:
                r["watch_reason"] = "local - not watched" if local else "portal_wall_ds_ignore - not watched"
            r["ds_id"] = oid
            if not muted:
                dsrows.append(r)
            if acc is None and not muted:
                part["incomplete"].append("datastore %s: accessibility not read" % r["n"])
            elif acc:
                ok.append((fk, "dsi:%s:%s" % (name, suffix)))
                if capacity_watched and pct is not None and pct < o["ds_warn"]:
                    ok.append((fk, "ds:%s:%s" % (name, suffix)))
            if acc is False:
                conds.append({"id": "dsi:%s:%s" % (name, suffix), "kind": "dsi", "t": "Datastore %s inaccessible" % r["n"],
                              "obj": "mounted on %d hosts · %d VMs" % (len(r["hosts"]), r["nvms"]), "feed": fk, "vc": name, "ds": r["n"], "ds_id": oid, "site": r["site"]})
            elif capacity_watched and acc and pct is not None and pct >= o["ds_warn"]:
                k = "dsfull" if pct >= o["ds_crit"] else "dswarn"
                conds.append({"id": "ds:%s:%s" % (name, suffix), "kind": k, "t": "%s %s %% full" % (r["n"], _n(round(pct))),
                              "obj": "%s free · warning %s, critical %s" % (gb(free), _n(o["ds_warn"]), _n(o["ds_crit"])),
                              "feed": fk, "vc": name, "ds": r["n"], "ds_id": oid, "v": pct, "site": r["site"]})
        omitted.difference_update(d["n"] for d in dsrows)
        if omitted:
            for host in part["hosts"]:
                if host["vc"] == name:
                    host["ds"] = [dn for dn in host["ds"] if dn not in omitted]
        part["datastores"].extend(dsrows)
        vms = snap.get("vms") or []
        vm_host = {}
        for v in vms:
            vn, power = v.get("name"), v.get("power")
            if excluded(part, o, "vms", vn, name):
                continue
            part["vms"] += 1
            if v.get("vcls") is True or v.get("template") is True:     # 1.131.1 (Codex #7): vCLS by its managedBy, never its name
                continue
            if power not in POWER_KNOWN:
                part["incomplete"].append("VM %s: power state not read" % vn)
                continue
            heartbeat_id = "vmhung:%s:%s" % (name, v.get("id") or vn)
            if power != "poweredOn":                   # off or suspended, known: none of its conditions holds
                ok.append((fk, heartbeat_id))
                ok.extend((fk, x % (name, vn)) for x in ("cpu:vm:%s:%s", "mem:vm:%s:%s"))
                continue
            known = v.get("tools_seen") is True         # its Tools ran in an earlier read: a workload VM
            if v.get("template") is not False:
                part["incomplete"].append("VM %s: template flag not read" % vn)
                if not known:
                    continue
                # 1.131.1 (Codex #6): a VM known to run Tools stays watched for its heartbeat when a later read leaves the
                # template flag out (a template is never powered on); its load is not counted from this read
            vm_host[vn] = v.get("host") or ""
            if v.get("cpu_pct") is None or v.get("mem_pct") is None:
                part["incomplete"].append("VM %s: CPU or memory not read" % vn)
            for metric in ("cpu", "mem"):
                if v.get(metric + "_pct") is not None and v[metric + "_pct"] < thr:
                    ok.append((fk, "%s:vm:%s:%s" % (metric, name, vn)))
            if o["vm_heartbeat"]:
                hb, tools = v.get("heartbeat"), v.get("tools")
                if not known and (v.get("tools_version") == "guestToolsNotInstalled" or v.get("tools_seen") is False):
                    part["heartbeat_unwatched"] += 1
                    if not (hb or tools or v.get("tools_version")):
                        part["incomplete"].append("VM %s: Tools and heartbeat not read" % vn)
                    continue
                if v.get("tools_seen") is not True:
                    part["incomplete"].append("VM %s: Tools history not read" % vn)
                    continue
                part["heartbeat_watched"] += 1
                if hb == "red" or tools == "guestToolsNotRunning":
                    conds.append({"id": heartbeat_id, "kind": "vmhung", "t": "VM %s no heartbeat" % vn,
                                  "obj": ("VMware Tools heartbeat red" if hb == "red" else "VMware Tools stopped") + " · host " + (v.get("host") or "-"),
                                  "feed": fk, "vc": name, "vm": vn, "host": vm_host[vn], "site": owner if owner or o["site_pattern"] else site_of(rx, vm_host[vn])})
                elif hb == "green":
                    ok.append((fk, heartbeat_id))
                else:
                    part["incomplete"].append("VM %s: heartbeat %s" % (vn, hb or "not read"))
        # Only objects eligible in this read can contribute a load condition.
        host_cluster = dict((h.get("name"), h.get("cluster") or "") for h in hosts)
        for key, samples in hist.items():
            if not (isinstance(key, (tuple, list)) and len(key) == 4 and key[0] == src["key"]):
                continue
            _k, kind, oname, metric = key
            if oname not in (vm_host if kind == "vm" else host_cluster):
                continue
            samples = [(float(t), v) for t, v in samples]
            v_now, start = run_of(samples, thr, sec)
            if start is None or not samples or (src.get("at") and samples[-1][0] < float(src["at"]) - 1):
                continue                      # not high now, or not in the newest good read (a VM gone)
            long_s = held(start, samples[-1][0], sec)
            label = "VM" if kind == "vm" else "Host"
            m = "CPU" if metric == "cpu" else "Memory"
            host = vm_host.get(oname, "") if kind == "vm" else oname
            if long_s >= win:
                cid = "%s:%s:%s:%s" % (metric, kind, name, oname)
                conds.append({"id": cid, "kind": metric, "t": "%s %s %s %s %%" % (label, oname, m.lower() if kind == "host" else m, _n(round(v_now))),
                              "obj": ("host %s" % host if kind == "vm" else "cluster %s" % (host_cluster.get(oname) or "-")) + " · sustained, not a blip",
                              "start": start, "feed": fk, "vc": name, "v": round(v_now, 1), "site": owner if owner or o["site_pattern"] else site_of(rx, host_cluster.get(host), host, oname),
                              "obj_kind": kind, "obj_name": oname, "metric": metric, "host": host})
                part["hot"].append({"cond": cid, "n": oname, "k": label, "m": m, "v": round(v_now, 1), "spark": spark(samples, now),
                                    "host": host, "vc": name, "feed": fk})
            else:
                part["building"].append({"n": oname, "k": label, "m": m, "v": round(v_now, 1), "min": int(long_s // 60), "vc": name})
        feeds[fk]["unread"] = part["incomplete"][initial:initial + 3]
    part["hot"].sort(key=lambda x: -x["v"])
    part["building"].sort(key=lambda x: -x["v"])
    part["datastores"].sort(key=lambda d: (-(d["v"] or 0), d["n"]))
    return part, conds, feeds, ok


def gb(b):
    b = float(b or 0)
    return ("%.1f TB" % (b / 1024 ** 4)) if b >= 1024 ** 4 else ("%.0f GB" % (b / 1024 ** 3))


def storage_part(nm, nm_asof, vm, o, now, why="", view=None, quiet=()):
    """Storage - LIVE ONTAP ONLY (Codex verify 4, cut 1): the lamps, counters, SnapMirror and node checks, aggregates and Map
    dots come only from the portal's own reads of portal_wall_ontap_clusters; with none configured, Storage is not on the
    wall. The NetApp run in the report database (15-30 min old by design) is never a light: it gives only the datastore ->
    volume / LUN path card its rows, as information ("from the NetApp refresh, N min old"). -> (part, conds, feeds, ok)"""
    from ops_glance import chain_id  # snapmirror_page imports center_code from here
    conds, feeds, ok = [], {}, []
    rx = site_rule(o["site_pattern"])
    srcs = sorted([dict(x, key=k) for k, x in ((view or {}).get("sources") or {}).items() if x.get("kind") == "ontap"], key=lambda x: str(x.get("name")))
    part = {"configured": bool(srcs), "why": "" if srcs else STORAGE_OFF, "incomplete": [], "ran": {"sm": False, "nodes": False}, "clusters": [],
            "nodes": [0, 0], "volumes": 0, "volOffline": None, "smRel": 0, "aggr": [], "ds": [], "dsTotal": 0, "smBroken": [], "smUnknown": [], "paths": {},
            "source": "live", "paths_why": why or "", "excluded": []}
    ran = {"sm": [], "nodes": []}
    for src in srcs:
        fk, snap, state = src["key"], src.get("snap") or {}, src.get("state") or "never"
        addr = str(src.get("name") or "")
        cl = str(snap.get("cluster") or addr)
        site = site_of(rx, cl)
        feeds[fk] = {"name": "ONTAP " + addr, "asof": src.get("at"), "state": state, "why": src.get("why") or "",
                     "src": "live, read every %d s" % o["seconds"], "fail_since": src.get("fail_since"), "next_try": src.get("next_try")}
        if state in ("auth", "error", "paused"):
            conds.append({"id": "node:" + addr, "kind": "node",
                          "t": "Storage cluster %s %s" % (addr, "login failed" if state == "auth" else "login paused" if state == "paused" else "not answering"),
                          "obj": (src.get("why") or "login failed - check the credential") if state == "auth" else (src.get("why") or ""), "feed": "", "cluster": cl,
                          "start": src.get("fail_since"), "site": site})
        elif state == "ok":
            ok.append((fk, "node:" + addr))
        if not snap:
            part["incomplete"].append("ONTAP %s: not read yet" % addr)
            ran["sm"].append(False)
            ran["nodes"].append(False)
            continue
        if cl not in part["clusters"]:
            part["clusters"].append(cl)
        initial = len(part["incomplete"])
        for k, why_ in (snap.get("failed") or {}).items():
            part["incomplete"].append("ONTAP %s: %s not read whole (%s)" % (addr, k, why_))
        if snap.get("aggrs") is None:
            part["incomplete"].append("ONTAP %s: aggregates not read" % addr)
        root_aggregates = {a["name"] for a in snap.get("aggrs") or [] if a.get("name") and a.get("is_root") is True}
        for a in snap.get("aggrs") or []:
            if excluded(part, o, "aggregates", a.get("name"), addr, "root aggregate" if a.get("name") in root_aggregates else ""):
                continue
            size_b, used = a.get("size"), a.get("used")
            pct = round(100.0 * used / size_b, 1) if size_b and used is not None and 0 <= used <= size_b else None    # not read or impossible: unknown
            oid = chain_id(cl, a.get("name") or "")
            muted = ("aggr", oid) in quiet
            cid = "aggr:%s:%s" % (addr, a.get("name") or "")
            r = {"n": a.get("name") or "", "node": a.get("node") or "", "c": cl, "addr": addr, "ref": "%s|%s" % (fk, a.get("name") or ""), "v": pct,
                 "size": size_b or 0, "free": max(0, size_b - used) if pct is not None else None, "feed": fk, "site": site}
            if pct is None and muted:
                continue
            if pct is None:
                part["incomplete"].append("aggregate %s (%s): size or use not read" % (r["n"], addr))
            elif pct >= o["aggr_warn"]:
                r["cond"] = cid
                conds.append({"id": cid, "kind": "aggrfull" if pct >= o["aggr_crit"] else "aggrwarn", "t": "%s %s %% used" % (r["n"], _n(round(pct))),
                              "obj": "%s free · cluster %s · warning %s, critical %s" % (gb(r["free"]), cl, _n(o["aggr_warn"]), _n(o["aggr_crit"])),
                              "feed": fk, "aggr": r["n"], "aggr_id": oid, "ref": r["ref"], "cluster": cl, "v": pct, "site": site})
            else:
                ok.append((fk, cid))
            if not muted:
                part["aggr"].append(dict(r, aggr_id=oid))
        nodes = snap.get("nodes")
        known = True
        for n in nodes or []:
            ns, cid = n.get("state"), "node:%s:%s" % (addr, n.get("name"))
            if ns == "up":
                ok.append((fk, cid))
            elif ns in NODE_BAD:
                conds.append({"id": cid, "kind": "node", "t": "Storage node %s %s" % (n.get("name"), ns),
                              "obj": "cluster %s · takeover %s" % (cl, {True: "possible", False: "not possible"}.get(n.get("takeover"), "?")), "feed": fk,
                              "cluster": cl, "site": site, "obj_name": n.get("name")})
            else:
                known = False
                part["incomplete"].append("node %s: state %s" % (n.get("name"), "not read" if ns is None else "%r not known" % (ns,)))
        ran["nodes"].append(nodes is not None and known)
        part["nodes"] = [part["nodes"][0] + sum(1 for n in nodes or [] if n.get("state") == "up"), part["nodes"][1] + len(nodes or [])]
        off = 0
        ls_destinations = {r.get("dst") for r in snap.get("snapmirror") or [] if str(r.get("type")).lower() == "ls"}
        skipped_volumes = set()
        for coll, label in (("volumes", "Volume"), ("luns", "LUN")):
            if snap.get(coll) is None:
                part["incomplete"].append("ONTAP %s: %s not read" % (addr, coll))
            for v in snap.get(coll) or []:
                nm_ = v.get("name") if coll == "volumes" else v.get("path")
                if coll == "volumes":
                    identity = (v.get("svm"), nm_)
                    dest = "%s:%s" % identity
                    reason = ""
                    if v.get("is_svm_root") is True or v.get("is_node_root") is True or v.get("aggr") in root_aggregates:
                        reason = "root volume"
                    elif v.get("type") == "ls" or (v.get("type") == "dp" and (dest in ls_destinations or v.get("destination_type") == "ls")):
                        reason = "load-sharing mirror destination"
                    if excluded(part, o, "volumes", nm_, addr, reason):
                        if v.get("svm") and nm_:        # 1.131.1 (Codex #8): its LUNs inherit it only by a known SVM and name
                            skipped_volumes.add(identity)
                        continue
                    key = ("vol", chain_id(cl, v.get("svm") or "", nm_ or ""))
                    part["volumes"] += key not in quiet
                elif ((v.get("svm") and v.get("volume") and (v.get("svm"), v.get("volume")) in skipped_volumes)
                      or matches(v.get("volume"), o["exclude"].get("volumes"))):
                    continue
                else:
                    vol = v.get("volume") or ""
                    key = ("lun", chain_id(cl, v.get("svm") or "", vol, lun_rel(nm_, vol)))
                vs, cid = v.get("state"), "voloff:%s:%s:%s" % (addr, v.get("svm"), nm_)
                if vs == "online":
                    ok.append((fk, cid))
                elif vs in STATE_BAD:
                    off += key not in quiet
                    conds.append({"id": cid, "storage_kind": key[0], "storage_id": key[1], "kind": "voloff", "t": "%s %s %s" % (label, nm_, vs),
                                  "obj": "SVM %s · %s" % (v.get("svm"), "cluster " + cl if coll == "volumes" else "volume %s" % v.get("volume")), "feed": fk,
                                  "cluster": cl, "site": site, "obj_name": nm_})
                elif key not in quiet:
                    part["incomplete"].append("%s %s: state %s" % (label.lower(), nm_, "not read" if vs is None else "%r not known" % (vs,)))
        if snap.get("volumes") is not None or snap.get("luns") is not None:
            part["volOffline"] = (part["volOffline"] or 0) + off
        sm = snap.get("snapmirror")
        known = True
        part["smRel"] += len(sm or [])
        for r in sm or []:
            st_ = str(r.get("state") or "").replace("-", "_")
            cid = "sm:%s:%s" % (addr, r.get("dst"))
            severity = "warn"
            lag_h = None                          # 1.135.0: the lag in hours, for its limit chart (Share to Teams)
            if r.get("healthy") is False or st_ == "broken_off":
                word = "broken off" if st_ == "broken_off" else "unhealthy"
            elif r.get("healthy") is True and st_ in SM_GOOD:
                lag = r.get("lag_s")
                if type(lag) not in (float, int) or not (0 <= lag < math.inf):
                    known = False
                    part["smUnknown"].append("%s · %s: lag_time unknown" % (addr, r.get("dst")))
                    part["incomplete"].append("SnapMirror %s: lag_time unknown" % r.get("dst"))
                    continue
                if lag <= o["snapmirror_lag_warn_hours"] * 3600:
                    ok.append((fk, cid))
                    continue
                word = "lag %.2f h" % (lag / 3600)
                lag_h = round(lag / 3600.0, 2)
                if lag > o["snapmirror_lag_crit_hours"] * 3600:
                    severity = "crit"
            else:
                known = False
                part["incomplete"].append("SnapMirror %s: health or state not known (healthy %s, state %s)" % (r.get("dst"), r.get("healthy"), r.get("state")))
                continue
            part["smBroken"].append({"dst": r.get("dst") or "", "src": r.get("src") or "", "why": r.get("why") or "", "word": word.capitalize(),
                                     "cond": cid, "c": cl, "feed": fk, "sev": severity})
            conds.append({"id": cid, "kind": "sm", "sev": severity, "t": "SnapMirror %s %s" % (r.get("dst"), word),
                          "obj": "from %s · %s" % (r.get("src") or "-", r.get("why") or r.get("state") or ""), "feed": fk,
                          "cluster": cl, "obj_name": r.get("dst"), "site": site})
            if lag_h is not None:
                conds[-1]["lag_h"] = lag_h
        if sm is None and "snapmirror" not in (snap.get("failed") or {}):
            part["incomplete"].append("ONTAP %s: SnapMirror not read" % addr)
        if nodes is None and "nodes" not in (snap.get("failed") or {}):
            part["incomplete"].append("ONTAP %s: nodes not read" % addr)
        feeds[fk]["unread"] = part["incomplete"][initial:initial + 3]
        ran["sm"].append(sm is not None and known)
    if srcs:
        # the datastores (Storage's fill gauges): the vCenters' live reads
        for d in vm.get("datastores") or []:
            if not d["capacity_watched"]:
                if d.get("watch_reason") == "multipleHostAccess not read":
                    part["incomplete"].append("vCenter %s: datastore %s: multipleHostAccess not read" % (d["vc"], d["n"]))
                continue
            part["ds"].append(dict(d))
            if d.get("sharing_unknown"):              # 1.131.1 (Codex #3): watched, its sharing said as not read
                part["incomplete"].append("vCenter %s: datastore %s: multipleHostAccess not read" % (d["vc"], d["n"]))
            if d.get("v") is None:
                part["incomplete"].append("datastore %s: capacity or free space not read" % d["n"])
            if d.get("accessible") is None:
                part["incomplete"].append("datastore %s: accessibility not read" % d["n"])
    if nm:
        # the path card only: which volume / LUN is behind a datastore - information, never a status
        feeds["netapp-run"] = {"name": "NetApp refresh (report database)", "asof": nm_asof, "state": "ok" if nm_asof and not why else "error",
                               "why": why or "", "src": "the refresh job's newest run - information on the storage path card, never a light"}
        ds_names = {d["n"] for d in vm.get("datastores") or []}
        omitted = {d.get("name") for src in ((view or {}).get("sources") or {}).values() if src.get("kind") == "vcenter"
                   for d in (src.get("snap") or {}).get("datastores") or []} - ds_names if quiet else set()
        for v in nm.get("volumes") or []:
            cl, svm, vol = v.get("c") or "", v.get("svm") or "", v.get("v") or ""
            if (("vol", chain_id(cl, svm, vol)) in quiet or ("aggr", chain_id(cl, v.get("aggr") or "")) in quiet
                    or ("lun", chain_id(cl, svm, vol, lun_rel(v.get("lun"), vol))) in quiet
                    or ("ds", v.get("ds_id")) in quiet or v.get("ds") in omitted):
                continue
            if not v.get("ds"):
                continue
            part["paths"].setdefault(v["ds"], {"rows": []})["rows"].append(
                {"cluster": v.get("c") or "", "svm": v.get("svm") or "", "vol": v.get("v") or "", "lun": v.get("lun") or "", "kind": v.get("kind") or "",
                 "size": v.get("size"), "used": v.get("used"), "pct": v.get("pct"), "src": v.get("src") or "", "vol_size": v.get("vol_size"),
                 "aggr": v.get("aggr") or "", "aggr_free": v.get("aggr_free"), "thick": bool(v.get("thick")), "feed": "netapp-run", "info": True})
    part["aggr"].sort(key=lambda a: -(a["v"] if a["v"] is not None else 101))
    part["ran"] = dict((k, bool(v) and all(v)) for k, v in ran.items())
    part["clusters"].sort()
    part["dsTotal"] = len(part["ds"])
    return part, conds, feeds, ok


# ---- 1.141.0: ESXi unexpected outage & Capacity report cards (Teams share cards) --------------------------------------------
PLANNED_TASK_TOKENS = (
    "reboothost", "shutdownhost", "entermaintenancemode",
    "powerdownhosttostandby", "host.reboot", "host.shutdown", "host.entermaintenance",
    "remediate", "installupdate", "vum", "vlcm", "lifecycle", "firmware",
)
VM_CONN_BAD = ("disconnected", "inaccessible", "invalid", "orphaned")
MIN_TREND_SPAN_S = 86400


def _iso_epoch(text):
    """Parse a vCenter ISO 8601 timestamp -> UTC epoch seconds, or None."""
    s = str(text or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


def _cap_free(b):
    if b is None:
        return "not read"
    b = float(b)
    if b >= 1024 ** 4:
        return "%.1f TB" % (b / 1024 ** 4)
    if b >= 1024 ** 3:
        return "%.0f GB" % (b / 1024 ** 3)
    if b > 0:
        return "%.0f MB" % (b / 1024 ** 2)
    return "0 GB"


def _planned_reason(h, o, ref_time):
    """1.141.0: classify whether a down ESXi host is in maintenance mode or a planned/known reboot (from what vCenter reports)."""
    if h.get("maint") is True:
        return "maintenance mode"
    if h.get("quarantine") is True:
        return "quarantine mode"
    if str(h.get("standby") or "").strip().lower() in ("entering", "in", "exiting"):
        return "standby mode"
    if str(h.get("power") or "").strip().lower() == "standby":
        return "host in standby"
    if h.get("planned_reboot") is True:
        return "planned reboot"
    if matches(h.get("name"), o.get("planned_reboot")):
        return "planned reboot (portal_wall_planned_reboot)"
    win = int(o.get("planned_reboot_minutes", 30)) * 60
    boot_ts = _iso_epoch(h.get("boot_time"))
    for task in h.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        tname = str(task.get("name") or "")
        tdesc = str(task.get("desc") or "")
        joined = (tname + " " + tdesc).lower()
        matched = [tok for tok in PLANNED_TASK_TOKENS if tok in joined]
        if not matched:
            continue
        # 1.141.0: enter-maintenance tasks only suppress when the host is actually in maintenance mode
        if all("entermaintenance" in tok for tok in matched) and h.get("maint") is not True:
            continue
        tstate = str(task.get("state") or "").lower()
        label = tname or tdesc or "reboot"
        if tstate in ("running", "queued"):
            return "planned task (%s)" % label
        if tstate == "success":
            ts = _iso_epoch(task.get("end")) or _iso_epoch(task.get("start"))
            # 1.141.0: ignore completed tasks older than the host's boot_time (already booted, later outage is unexpected)
            if ts is not None and boot_ts is not None and ts < boot_ts:
                continue
            if ts is not None and ref_time is not None and -300 <= (float(ref_time) - ts) <= win:
                return "planned reboot task (%s)" % label
    return ""


def days_to_full(samples, size, free, max_days=7, anchor=None, days_warn=30, days_crit=7):
    """1.141.0: OLS growth trend from live capacity samples [(t, used[, size])] -> (days_or_None, text, sev)."""
    if size is None or not isinstance(size, (int, float)) or size <= 0 or free is None or not isinstance(free, (int, float)):
        return None, "not read", "stale"
    if free <= 0:
        return 0.0, "< 1 d", "crit"
    pts = []
    for p in samples or ():
        if not isinstance(p, (list, tuple)) or len(p) < 2:
            continue
        try:
            t = float(p[0])
            u = float(p[1])
            sz = float(p[2]) if len(p) >= 3 and p[2] is not None else None
        except (TypeError, ValueError):
            continue
        if math.isfinite(t) and math.isfinite(u) and u >= 0:
            pts.append((t, u, sz))
    if len(pts) < 2:
        return None, "no trend", "none"
    pts.sort(key=lambda x: x[0])
    ref = float(anchor) if anchor is not None else pts[-1][0]
    cut = ref - max(1, int(max_days or 7)) * 86400.0
    # Interpolate at the cutoff only when real samples straddle it at the same capacity.
    first = next((i for i, p in enumerate(pts) if p[0] >= cut), len(pts))
    if 0 < first < len(pts) and pts[first][0] > cut:
        t, u, sz = pts[first - 1]
        end, used, capacity = pts[first]
        if sz == capacity:
            first -= 1
            pts[first] = (cut, u + (used - u) * (cut - t) / (end - t), sz)
    pts = pts[first:]
    # Keep only the trailing contiguous run at the current capacity (a resize invalidates older samples)
    tol = max(1.0, float(size) * 0.01)
    same = []
    for p in reversed(pts):
        if p[2] is not None and abs(p[2] - float(size)) > tol:
            break
        same.append(p)
    same.reverse()
    if len(same) < 2 or (same[-1][0] - same[0][0]) < MIN_TREND_SPAN_S:
        return None, "no trend", "none"
    n = float(len(same))
    mt = sum(p[0] for p in same) / n
    mu = sum(p[1] for p in same) / n
    vt = sum((p[0] - mt) ** 2 for p in same)
    if vt <= 0:
        return None, "no trend", "none"
    cov = sum((p[0] - mt) * (p[1] - mu) for p in same)
    rate_bps = cov / vt
    if not math.isfinite(rate_bps) or rate_bps <= 0:
        return None, "no trend", "none"
    days = float(free) / (rate_bps * 86400.0)
    if not math.isfinite(days) or days > 3650:
        return None, "no trend", "none"
    sev = "crit" if days <= days_crit else ("warn" if days <= days_warn else "ok")
    if days < 1.0:
        return round(days, 2), "< 1 d", sev
    return round(days, 1), "%d d" % int(round(days)), sev


def esxi_card(view, vm, conds, feeds, o, tracker, now):
    """1.141.0: live ESXi host unexpected outage report card model (excludes maintenance & planned reboots; worst first)."""
    srcs = sorted([dict(s, key=k) for k, s in ((view or {}).get("sources") or {}).items() if s.get("kind") == "vcenter"],
                  key=lambda s: str(s.get("name")))
    if not srcs:
        return {"configured": False, "state": "off", "fresh": "stale", "asof": None,
                "why": "no vCenter configured", "counts": {"hosts": 0, "vms": 0, "not_restarted": 0, "restarted": 0,
                                                           "powering_on": 0, "not_read_vms": 0, "not_read_hosts": 0, "excluded": 0},
                "hosts": [], "excluded": [], "unread_hosts": [], "unread": []}
    cond_start = {}
    for c in conds or ():
        if c.get("kind") == "host" and c.get("end") is None:
            cond_start[(c.get("vc") or "", c.get("host") or "")] = c.get("start")
    down_hosts, excluded_hosts, unread_hosts, unread = [], [], [], []
    asofs, worst_fresh = [], "ok"
    fresh_rank = {"ok": 0, "late": 1, "stale": 2}
    any_snap = False
    for src in srcs:
        vc_name = str(src.get("name") or "")
        fk = _vc_feed(src)
        f = feeds.get(fk) or {}
        f_state = f.get("state") or src.get("state") or "never"
        f_asof = f.get("asof") if f.get("asof") is not None else src.get("at")
        f_fresh = f.get("fresh") or fstate(None if f_asof is None else max(0, int(now - float(f_asof))), o)
        if f_state != "ok":
            f_fresh = "stale"
        if fresh_rank.get(f_fresh, 2) > fresh_rank.get(worst_fresh, 0):
            worst_fresh = f_fresh
        if f_asof is not None:
            asofs.append(float(f_asof))
        snap = src.get("snap") or {}
        if f_state != "ok":
            unread.append("vCenter %s: %s" % (vc_name, src.get("why") or ("login failed" if f_state == "auth" else "not read")))
        elif f_fresh == "stale":
            unread.append("vCenter %s: data not current" % vc_name)
        if not snap:
            if f_state == "ok":
                unread.append("vCenter %s: no inventory read yet" % vc_name)
            continue
        any_snap = True
        read_fresh = (f_state == "ok" and f_fresh != "stale")
        ref_time = f_asof if f_asof is not None else now
        all_hosts = snap.get("hosts") or []
        if not all_hosts:
            # 1.141.0: empty host list is unread, never renders green
            unread.append("vCenter %s: no hosts read" % vc_name)
        all_vms = snap.get("vms") or []
        hosts_raw = [h for h in all_hosts if not matches(h.get("name"), o["exclude"].get("hosts"))]
        vms_raw = [v for v in all_vms
                   if not matches(v.get("name"), o["exclude"].get("vms")) and v.get("template") is not True and v.get("vcls") is not True]
        # 1.141.0: include excluded hosts in host_states so VMs HA-restarted onto them stay recognized as connected
        host_states = {str(h.get("name") or ""): str(h.get("state") or "") for h in all_hosts}
        # 1.141.0: track raw template/vCLS VMs so h["vms"] entries for them are skipped instead of listed as "Not read"
        skip_vm_by_host = {(str(v.get("host") or ""), str(v.get("name") or ""))
                           for v in all_vms if v.get("template") is True or v.get("vcls") is True}
        skip_vm_names = {str(v.get("name") or "")
                         for v in all_vms if v.get("template") is True or v.get("vcls") is True}
        cluster_ha = {str(c.get("name") or ""): c.get("ha") for c in (snap.get("clusters") or []) if isinstance(c, dict)}
        vms_by_id, vms_by_name, vms_by_host, vms_by_prev = {}, {}, collections.defaultdict(list), collections.defaultdict(list)
        for v in vms_raw:
            vid = str(v.get("id") or "")
            vname = str(v.get("name") or vid)
            if vid:
                vms_by_id[vid] = v
            if vname:
                vms_by_name[vname] = v
            vh = str(v.get("host") or "")
            if vh:
                vms_by_host[vh].append(v)
            prev_h = str(v.get("ha_from") or v.get("prev_host") or "")
            if prev_h:
                vms_by_prev[prev_h].append(v)
        # Update Tracker's pre-outage host->VMs map so HA-restarted VMs stay linked to the downed host
        if tracker is not None:
            for h in hosts_raw:
                hn = str(h.get("name") or "")
                st_ = str(h.get("state") or "")
                if st_ == "connected" and read_fresh:
                    tracker.outage_vms.pop((vc_name, hn), None)
                    cur_map = {}
                    for v in vms_by_host.get(hn, ()):
                        vk = str(v.get("id") or v.get("name") or "")
                        if vk:
                            cur_map[vk] = {"id": str(v.get("id") or ""), "name": str(v.get("name") or vk),
                                           "service": str(v.get("service") or "")}
                    for vn in h.get("vms") or ():
                        if vn in vms_by_name:
                            v = vms_by_name[vn]
                            if (hn, vn) in skip_vm_by_host and str(v.get("host") or "") != hn:
                                continue
                            vk = str(v.get("id") or v.get("name") or "")
                            if vk:
                                cur_map.setdefault(vk, {"id": str(v.get("id") or ""), "name": str(v.get("name") or vk),
                                                        "service": str(v.get("service") or "")})
                    tracker.host_vms[(vc_name, hn)] = cur_map
        for h in hosts_raw:
            hn = str(h.get("name") or "")
            st_ = str(h.get("state") or "")
            cl = str(h.get("cluster") or "")
            maint = h.get("maint") if isinstance(h.get("maint"), bool) else None
            if st_ not in DOWN_STATES + ("connected",):
                unread_hosts.append({"name": hn, "vc": vc_name, "cluster": cl, "why": "host state not read"})
                unread.append("host %s: state not read" % hn)
                continue
            if st_ == "connected":
                if maint is None:
                    unread.append("host %s: maintenance mode not read" % hn)
                continue
            # Host is down (notResponding / disconnected)
            why_excl = _planned_reason(h, o, ref_time)
            if why_excl:
                excluded_hosts.append({"name": hn, "vc": vc_name, "cluster": cl, "conn": st_, "reason": why_excl})
                if tracker is not None:
                    tracker.outage_vms.pop((vc_name, hn), None)
                continue
            if maint is None:
                unread.append("host %s: maintenance mode not read" % hn)
            # Gather all affected VMs: frozen pre-outage VMs + currently mapped VMs + host's vm list + ha_from hints
            affected = collections.OrderedDict()
            if tracker is not None:
                if (vc_name, hn) not in tracker.outage_vms:
                    tracker.outage_vms[(vc_name, hn)] = dict(tracker.host_vms.get((vc_name, hn)) or {})
                frozen = tracker.outage_vms[(vc_name, hn)]
            else:
                frozen = {}
            for vk, info in frozen.items():
                affected[vk] = dict(info)
            for v in list(vms_by_host.get(hn, ())) + list(vms_by_prev.get(hn, ())):
                vk = str(v.get("id") or v.get("name") or "")
                if vk:
                    entry = {"id": str(v.get("id") or ""), "name": str(v.get("name") or vk), "service": str(v.get("service") or "")}
                    affected.setdefault(vk, entry)
                    if tracker is not None:
                        frozen.setdefault(vk, entry)
            for vn in h.get("vms") or ():
                if matches(vn, o["exclude"].get("vms")):
                    continue
                v = vms_by_name.get(vn)
                if v is not None:
                    if (hn, vn) in skip_vm_by_host and str(v.get("host") or "") != hn and str(v.get("ha_from") or v.get("prev_host") or "") != hn:
                        continue
                    vk = str(v.get("id") or v.get("name") or "")
                    entry = {"id": str(v.get("id") or ""), "name": str(v.get("name") or vn), "service": str(v.get("service") or "")}
                elif vn in skip_vm_names:
                    # 1.141.0: exclude template/vCLS VMs from a down host's affected list
                    continue
                else:
                    vk = str(vn)
                    entry = {"id": "", "name": str(vn), "service": ""}
                if vk:
                    affected.setdefault(vk, entry)
                    if tracker is not None:
                        frozen.setdefault(vk, entry)
            vm_rows = []
            c_ha = cluster_ha.get(cl)
            for vk, info in affected.items():
                v = (vms_by_id.get(info["id"]) if info.get("id") else None) or vms_by_name.get(info["name"])
                vname = (v.get("name") if v else None) or info["name"]
                svc = (v.get("service") if v and v.get("service") else None) or info.get("service") or ""
                if v is None:
                    p_lbl, p_sev = "Not read", "stale"
                    ha_val, ha_lbl, ha_tgt, ha_why, ha_sev, sev = None, "Not read", "", "VM not in current inventory", "stale", "stale"
                else:
                    cur_h = str(v.get("host") or "")
                    cur_h_st = host_states.get(cur_h, "")
                    pwr = v.get("power")
                    conn = str(v.get("conn") or "")
                    failover = v.get("failover")
                    das_p = v.get("das_protected")
                    moved = bool(cur_h and cur_h != hn and cur_h_st == "connected")
                    if moved:
                        # 1.141.0: green only from allow-list (conn == "connected"); bad conn -> crit, missing/unknown -> stale
                        if conn in VM_CONN_BAD:
                            p_lbl = conn.capitalize()
                            ha_val, ha_tgt, ha_why = False, cur_h, "on %s, %s" % (cur_h, conn)
                            p_sev, ha_lbl, ha_sev, sev = "crit", "No \u00b7 " + ha_why, "crit", "crit"
                        elif pwr == "poweredOn" and conn == "connected":
                            ha_val, ha_tgt, ha_why = True, cur_h, ""
                            if failover is True:
                                p_lbl, p_sev, ha_lbl, ha_sev, sev = "Powering on (HA)", "warn", "Yes \u2192 " + cur_h, "warn", "warn"
                            else:
                                p_lbl, p_sev, ha_lbl, ha_sev, sev = "Powered on", "ok", "Yes \u2192 " + cur_h, "ok", "ok"
                        elif failover is True and conn == "connected":
                            ha_val, ha_tgt, ha_why = True, cur_h, ""
                            p_lbl, p_sev, ha_lbl, ha_sev, sev = "Powering on (HA)", "warn", "Yes \u2192 " + cur_h, "warn", "warn"
                        elif pwr in ("poweredOff", "suspended"):
                            p_lbl = "Powered off" if pwr == "poweredOff" else "Suspended"
                            ha_val, ha_tgt, ha_why = False, cur_h, "on %s, %s" % (cur_h, p_lbl.lower())
                            p_sev, ha_lbl, ha_sev, sev = "crit", "No \u00b7 " + ha_why, "crit", "crit"
                        else:
                            p_lbl, p_sev = "Not read", "stale"
                            ha_val, ha_tgt = None, cur_h
                            ha_why = "power state not read" if pwr not in POWER_KNOWN else "connection state not read"
                            ha_lbl, ha_sev, sev = "Not read", "stale", "stale"
                    else:
                        if pwr not in POWER_KNOWN:
                            p_lbl, p_sev = "Not read", "stale"
                            ha_val, ha_tgt, ha_why = None, "", "power state not read"
                            ha_lbl, ha_sev, sev = "Not read", "stale", "stale"
                        elif failover is True:
                            p_lbl, p_sev = "Powering on (HA)", "warn"
                            ha_val, ha_tgt, ha_why = False, "", "failover in progress"
                            ha_lbl, ha_sev, sev = "No \u00b7 failover in progress", "warn", "warn"
                        else:
                            if conn == "inaccessible":
                                p_lbl = "Inaccessible"
                            elif conn == "orphaned":
                                p_lbl = "Orphaned"
                            elif conn == "invalid":
                                p_lbl = "Invalid"
                            elif pwr == "poweredOff":
                                p_lbl = "Powered off"
                            elif pwr == "suspended":
                                p_lbl = "Suspended"
                            else:
                                p_lbl = "Disconnected"
                            p_sev = "crit"
                            ha_val, ha_tgt = False, ""
                            if c_ha is False:
                                ha_why = "cluster HA disabled"
                            elif das_p is False:
                                ha_why = "not HA protected"
                            elif conn in ("inaccessible", "invalid", "orphaned"):
                                ha_why = conn
                            else:
                                ha_why = "still on down host"
                            ha_lbl, ha_sev, sev = "No \u00b7 " + ha_why, "crit", "crit"
                # Stale/failed vCenter feed: never green
                if not read_fresh:
                    if p_sev == "ok":
                        p_sev = "stale"
                    if ha_sev == "ok":
                        ha_sev = "stale"
                    if sev == "ok":
                        sev = "stale"
                vm_rows.append({"name": vname, "id": str(info.get("id") or ""), "service": svc,
                                "power": p_lbl, "power_sev": p_sev, "ha": ha_val, "ha_label": ha_lbl,
                                "ha_target": ha_tgt, "ha_reason": ha_why, "ha_sev": ha_sev, "sev": sev})
            vm_rank = {"crit": 0, "stale": 1, "warn": 2, "ok": 3}
            vm_rows.sort(key=lambda r: (vm_rank.get(r["sev"], 1), r["name"].casefold()))
            hc = {
                "total": len(vm_rows),
                "not_restarted": sum(1 for r in vm_rows if r["ha"] is False),
                "restarted": sum(1 for r in vm_rows if r["ha"] is True),
                "powering_on": sum(1 for r in vm_rows if r["sev"] == "warn"),
                "not_read": sum(1 for r in vm_rows if r["ha"] is None),
            }
            conn_txt = "Not responding" if st_ == "notResponding" else "Disconnected"
            note = conn_txt + (" \u00b7 maintenance mode not read" if maint is None else " \u00b7 not in maintenance \u00b7 no reboot task")
            since = cond_start.get((vc_name, hn))
            if since is None:
                since = h.get("since") if isinstance(h.get("since"), (int, float)) else f_asof
            down_hosts.append({
                "name": hn, "vc": vc_name, "cluster": cl, "ip": str(h.get("ip") or ""),
                "conn": st_, "since": since, "feed": fk, "stale": not read_fresh,
                "maint_unknown": maint is None, "note": note,
                "sev": "stale" if not read_fresh else ("crit" if hc["not_restarted"] or hc["not_read"] or hc["total"] == 0 else "warn"),
                "counts": hc, "vms": vm_rows,
            })
    # Worst first: most unrecovered VMs, then most unread VMs, then most powering on, then most total affected VMs, then earliest outage
    down_hosts.sort(key=lambda x: (-x["counts"]["not_restarted"], -x["counts"]["not_read"], -x["counts"]["powering_on"],
                                   -x["counts"]["total"], x["since"] if x["since"] is not None else 1e18, x["name"].casefold()))
    counts = {
        "hosts": len(down_hosts),
        "vms": sum(h["counts"]["total"] for h in down_hosts),
        "not_restarted": sum(h["counts"]["not_restarted"] for h in down_hosts),
        "restarted": sum(h["counts"]["restarted"] for h in down_hosts),
        "powering_on": sum(h["counts"]["powering_on"] for h in down_hosts),
        "not_read_vms": sum(h["counts"]["not_read"] for h in down_hosts),
        "not_read_hosts": len(unread_hosts),
        "excluded": len(excluded_hosts),
    }
    if not any_snap or (not down_hosts and (worst_fresh != "ok" or unread or unread_hosts)):
        state = "stale"
    elif down_hosts:
        if worst_fresh == "stale" and all(h["stale"] for h in down_hosts):
            state = "stale"
        elif counts["not_restarted"] or counts["not_read_vms"] or counts["powering_on"] or counts["vms"] == 0:
            state = "crit"
        else:
            state = "warn"
    else:
        state = "ok"
    why = " \u00b7 ".join(unread[:3]) if unread else ""
    return {"configured": True, "state": state, "fresh": worst_fresh, "asof": min(asofs) if asofs else None,
            "why": why, "counts": counts, "hosts": down_hosts, "excluded": excluded_hosts,
            "unread_hosts": unread_hosts, "unread": unread[:10]}


def _cap_samples(cap_hist, *keys):
    for k in keys:
        if k in cap_hist:
            return cap_hist[k]
    return None


def capacity_card(view, vm, st, feeds, o, now, quiet=()):
    """1.141.0: live Capacity report card model (VMware datastores + NetApp ONTAP volumes; fullest first; configured limits)."""
    sources_map = (view or {}).get("sources") or {}
    vc_srcs = sorted([dict(s, key=k) for k, s in sources_map.items() if s.get("kind") == "vcenter"], key=lambda s: str(s.get("name")))
    on_srcs = sorted([dict(s, key=k) for k, s in sources_map.items() if s.get("kind") == "ontap"], key=lambda s: str(s.get("name")))
    from ops_glance import chain_id  # snapmirror_page imports center_code from here
    cap_hist = (view or {}).get("cap_history") or {}
    limits = {"ds": [o["ds_warn"], o["ds_crit"]], "vol": [o["volume_warn"], o["volume_crit"]], "trend_days": o["cap_trend_days"]}
    if not vc_srcs and not on_srcs:
        return {"configured": False, "state": "off", "fresh": "stale", "asof": None, "why": "no vCenter or ONTAP configured",
                "limits": limits,
                "sources": {"vcenter": {"configured": False, "fresh": "stale", "state": "off", "count": 0, "unread": 0},
                            "ontap": {"configured": False, "fresh": "stale", "state": "off", "count": 0, "unread": 0}},
                "counts": {"total": 0, "crit": 0, "warn": 0, "ds": 0, "vol": 0, "not_read": 0, "ds_total": 0, "vol_total": 0},
                "rows": [], "unread": []}
    fresh_rank = {"ok": 0, "late": 1, "stale": 2}
    rows, unread, asofs = [], [], []
    # Map vCenter name -> source info & host -> cluster
    vc_key_by_name = {str(s.get("name") or ""): s["key"] for s in vc_srcs}
    vc_at_by_name = {str(s.get("name") or ""): s.get("at") for s in vc_srcs}
    host_cluster = {}
    for h in vm.get("hosts") or ():
        if h.get("n") and h.get("cluster"):
            host_cluster[(h.get("vc") or "", h["n"])] = h["cluster"]
    # Evaluate vCenter source freshness & watched datastores
    vc_info = {"configured": bool(vc_srcs), "fresh": "ok" if vc_srcs else "stale", "state": "ok" if vc_srcs else "off", "count": 0, "unread": 0}
    if not vc_srcs:
        unread.append("vCenter not configured (VMware datastores not read)")
    else:
        for src in vc_srcs:
            vc_name = str(src.get("name") or "")
            fk = _vc_feed(src)
            f = feeds.get(fk) or {}
            f_state = f.get("state") or src.get("state") or "never"
            f_asof = f.get("asof") if f.get("asof") is not None else src.get("at")
            f_fresh = f.get("fresh") or fstate(None if f_asof is None else max(0, int(now - float(f_asof))), o)
            if f_state != "ok":
                f_fresh = "stale"
                vc_info["state"] = "stale"
                vc_info["unread"] += 1
                unread.append("vCenter %s: %s" % (vc_name, src.get("why") or "not read"))
            elif not src.get("snap"):
                f_fresh = "stale"
                vc_info["state"] = "stale"
                vc_info["unread"] += 1
                unread.append("vCenter %s: no inventory read yet" % vc_name)
            elif f_fresh == "stale":
                vc_info["state"] = "stale"
                unread.append("vCenter %s: data not current" % vc_name)
            if fresh_rank.get(f_fresh, 2) > fresh_rank.get(vc_info["fresh"], 0):
                vc_info["fresh"] = f_fresh
            if f_asof is not None:
                asofs.append(float(f_asof))
        paths = st.get("paths") or {}
        ds_warn, ds_crit = o["ds_warn"], o["ds_crit"]
        for d in vm.get("datastores") or ():
            if not d.get("capacity_watched"):
                continue
            vc_info["count"] += 1
            dn, vc_name, fk = d.get("n") or "", d.get("vc") or "", d.get("feed") or ""
            pct, size, free = d.get("v"), d.get("size"), d.get("free")
            if pct is None:
                vc_info["unread"] += 1
                unread.append("datastore %s: capacity or free space not read" % dn)
                continue
            if pct < ds_warn:
                continue
            f = feeds.get(fk) or {}
            is_stale = f.get("state") != "ok" or f.get("fresh") == "stale"
            cls = sorted({host_cluster.get((vc_name, hn), "") for hn in (d.get("hosts") or ()) if host_cluster.get((vc_name, hn))})
            p_rows = (paths.get(dn) or {}).get("rows") or []
            p_aggr = next((r.get("aggr") for r in p_rows if r.get("aggr")), "")
            where_parts = []
            if cls:
                where_parts.append(", ".join(cls[:2]))
            if p_aggr:
                where_parts.append(p_aggr)
            where = " \u00b7 ".join(where_parts) if where_parts else vc_name
            sk = vc_key_by_name.get(vc_name, "vcenter:" + vc_name)
            samples = _cap_samples(cap_hist, ("ds", sk, dn), ("ds", vc_name, dn))
            d_num, d_txt, d_sev = days_to_full(samples, size, free, o["cap_trend_days"], anchor=vc_at_by_name.get(vc_name))
            if is_stale and d_sev == "ok":
                d_sev = "stale"
            sev = "crit" if pct >= ds_crit else "warn"
            rows.append({
                "kind": "ds", "id": d.get("ds_id"), "name": dn, "where": where, "pct": round(float(pct), 1),
                "size": int(size or 0), "free": int(free or 0), "free_text": _cap_free(free),
                "warn": ds_warn, "crit": ds_crit, "sev": sev,
                "days": d_num, "days_text": d_txt, "days_sev": d_sev,
                "feed": fk, "stale": is_stale, "vc": vc_name, "inaccessible": d.get("accessible") is False,
            })
    # Evaluate ONTAP source freshness & watched volumes
    on_info = {"configured": bool(on_srcs), "fresh": "ok" if on_srcs else "stale", "state": "ok" if on_srcs else "off", "count": 0, "unread": 0}
    vol_warn, vol_crit = o["volume_warn"], o["volume_crit"]
    if not on_srcs:
        unread.append("ONTAP not configured (NetApp volumes not read)")
    else:
        for src in on_srcs:
            fk = src["key"]
            addr = str(src.get("name") or "")
            snap = src.get("snap") or {}
            cl = str(snap.get("cluster") or addr)
            f = feeds.get(fk) or {}
            f_state = f.get("state") or src.get("state") or "never"
            f_asof = f.get("asof") if f.get("asof") is not None else src.get("at")
            f_fresh = f.get("fresh") or fstate(None if f_asof is None else max(0, int(now - float(f_asof))), o)
            if f_state != "ok":
                f_fresh = "stale"
                on_info["state"] = "stale"
                on_info["unread"] += 1
                unread.append("ONTAP %s: %s" % (addr, src.get("why") or "not read"))
            elif not snap:
                f_fresh = "stale"
                on_info["state"] = "stale"
                on_info["unread"] += 1
                unread.append("ONTAP %s: not read yet" % addr)
            elif f_fresh == "stale":
                on_info["state"] = "stale"
                unread.append("ONTAP %s: data not current" % addr)
            if fresh_rank.get(f_fresh, 2) > fresh_rank.get(on_info["fresh"], 0):
                on_info["fresh"] = f_fresh
            if f_asof is not None:
                asofs.append(float(f_asof))
            if not snap:
                continue
            vols = snap.get("volumes")
            if vols is None:
                on_info["state"] = "stale"
                on_info["unread"] += 1
                unread.append("ONTAP %s: volumes not read" % addr)
                continue
            root_aggrs = {a["name"] for a in snap.get("aggrs") or [] if a.get("name") and a.get("is_root") is True}
            ls_dests = {r.get("dst") for r in snap.get("snapmirror") or [] if str(r.get("type")).lower() == "ls"}
            is_stale = f_state != "ok" or f_fresh == "stale"
            for v in vols:
                vn = str(v.get("name") or "")
                svm = str(v.get("svm") or "")
                aggr = str(v.get("aggr") or "")
                dest = "%s:%s" % (svm, vn)
                if v.get("is_svm_root") is True or v.get("is_node_root") is True or (aggr and aggr in root_aggrs):
                    continue
                if v.get("type") == "ls" or (v.get("type") == "dp" and (dest in ls_dests or v.get("destination_type") == "ls")):
                    continue
                if ("vol", chain_id(cl, svm, vn)) in quiet or matches(vn, o["exclude"].get("volumes")):
                    continue
                on_info["count"] += 1
                sz, used = v.get("size"), v.get("used")
                # 1.141.0: allow used > sz (ONTAP snapshot spill / logical space >100%) so full volumes show critical, not 'not read'
                if not (isinstance(sz, (int, float)) and not isinstance(sz, bool) and math.isfinite(sz) and sz > 0
                        and isinstance(used, (int, float)) and not isinstance(used, bool) and math.isfinite(used) and 0 <= used):
                    on_info["unread"] += 1
                    unread.append("volume %s (%s): size or used space not read" % (vn, cl))
                    continue
                pct = round(100.0 * float(used) / float(sz), 1)
                if pct < vol_warn:
                    continue
                free = max(0, int(sz) - int(used))
                if ("aggr", chain_id(cl, aggr)) in quiet:
                    aggr = ""
                where = ", ".join(x for x in (aggr, svm) if x) or cl
                samples = _cap_samples(cap_hist, ("vol", fk, svm, vn), ("vol", addr, svm, vn), ("vol", cl, svm, vn))
                d_num, d_txt, d_sev = days_to_full(samples, sz, free, o["cap_trend_days"], anchor=f_asof)
                if is_stale and d_sev == "ok":
                    d_sev = "stale"
                sev = "crit" if pct >= vol_crit else "warn"
                rows.append({
                    "kind": "vol", "id": chain_id(cl, svm, vn), "name": vn, "where": where, "pct": pct,
                    "size": int(sz), "free": free, "free_text": _cap_free(free),
                    "warn": vol_warn, "crit": vol_crit, "sev": sev,
                    "days": d_num, "days_text": d_txt, "days_sev": d_sev,
                    "feed": fk, "stale": is_stale, "cluster": cl, "svm": svm, "aggr": aggr,
                })
    # Fullest first (highest used % first, then crit before warn, then fewest days to full, then name)
    rows.sort(key=lambda r: (-r["pct"], 0 if r["sev"] == "crit" else 1, r["days"] if r["days"] is not None else 1e9, r["name"].casefold()))
    # Overall freshness across configured sources
    cfg_fresh = [info["fresh"] for info in (vc_info, on_info) if info["configured"]]
    worst_fresh = max(cfg_fresh, key=lambda x: fresh_rank.get(x, 2)) if cfg_fresh else "stale"
    counts = {
        "total": len(rows),
        "crit": sum(1 for r in rows if r["sev"] == "crit"),
        "warn": sum(1 for r in rows if r["sev"] == "warn"),
        "ds": sum(1 for r in rows if r["kind"] == "ds"),
        "vol": sum(1 for r in rows if r["kind"] == "vol"),
        "not_read": len(unread),
        "ds_total": vc_info["count"],
        "vol_total": on_info["count"],
    }
    if counts["crit"]:
        state = "crit"
    elif counts["warn"]:
        state = "warn"
    elif worst_fresh != "ok" or unread:
        state = "stale"
    else:
        state = "ok"
    why = " \u00b7 ".join(unread[:3]) if unread else ""
    return {"configured": True, "state": state, "fresh": worst_fresh, "asof": min(asofs) if asofs else None,
            "why": why, "limits": limits, "sources": {"vcenter": vc_info, "ontap": on_info},
            "counts": counts, "rows": rows, "unread": unread[:10]}


def build(view, nm, nm_asof, opts, tracker, now, enclave="", title="", nm_why="", off_why=None, fleet=None, fleet_why="", health=None, quiet=()):
    """-> the answer of /api/wall (times: epoch seconds)"""
    o = opts_of(opts)
    ks = kinds(o)
    vm, c1, f1, ok1 = vmware_part(view, o, now, quiet)
    st, c2, f2, ok2 = storage_part(nm, nm_asof, vm, o, now, nm_why, view, quiet)
    if not st["configured"]:                   # Storage is not on the wall: none of its conditions (a datastore's fill) either
        c1 = [c for c in c1 if ks[c["kind"]]["area"] != "storage"]
    fall = dict(f1)
    fall.update(f2)
    for c in c1 + c2:
        k = ks[c["kind"]]
        c.update(area=k["area"], sev=c.get("sev", k["sev"]), end=None)
        c["seen"] = (fall.get(c.get("feed")) or {}).get("asof") or c.get("start")     # when its data was read (a last-known one: last seen)
    # what clears a condition: its object seen OK in a fresh read (its feed's latest read worked, within the stale limit)
    cur = dict((k, f.get("state") == "ok" and f.get("asof") is not None and now - float(f["asof"]) <= o["stale"]) for k, f in fall.items())
    ok_ids = set(cid for fk, cid in ok1 + ok2 if cur.get(fk))
    if tracker is not None:
        if "portal_sources" in (view or {}):
            tracker.reconcile_sources(view["portal_sources"], now)
        for src in ((view or {}).get("sources") or {}).values():
            for alias in src.get("aliases", []):
                tracker.merge_vcenter(alias, src["name"])
    conds = tracker.update(c1 + c2, now, ok_ids) if tracker is not None else [dict(c, start=c.get("start") or now) for c in c1 + c2]
    # Tracker always observes the real fault. Suppression is never an OK observation.
    if quiet:
        conds = [c for c in conds if ("ds", c.get("ds_id")) not in quiet and ("aggr", c.get("aggr_id")) not in quiet
                 and (c.get("storage_kind"), c.get("storage_id")) not in quiet]
    # 1.131.1 (Codex #9): a SnapMirror condition still open as last known (no recovery observed) stays on the SnapMirror
    # panel - never "None over threshold" while the wall keeps it
    listed = set(b["cond"] for b in st["smBroken"])
    for c in conds:
        if c.get("kind") == "sm" and c.get("end") is None and c["id"] not in listed:
            st["smBroken"].append({"dst": c.get("obj_name") or "", "src": "", "why": "last known - not seen recovered", "word": "Last known",
                                   "cond": c["id"], "c": c.get("cluster") or "", "feed": c.get("feed"), "sev": c.get("sev") or "warn",
                                   "last_known": True})
    # a datastore / aggregate row points at its condition
    by = {}
    for c in conds:
        if c.get("end") is None and c.get("ds"):
            by[c["ds_id"]] = c["id"]
    for d in st["ds"]:
        cid = by.get(d["ds_id"])
        if cid:
            d["cond"] = cid
    feeds = dict(f1)
    feeds.update(f2)
    for f in feeds.values():
        # the state at this answer (the page works the age out itself every second - no age here: the ETag stays until a change)
        f["fresh"] = fstate(None if not f.get("asof") else max(0, int(now - float(f["asof"]))), o)
    area_feeds = {"vmware": sorted(f1), "storage": (sorted(k for k in f2 if k != "netapp-run") + sorted(f1)) if st["configured"] else []}
    areas = []
    for a in AREAS:
        x = dict(a)
        x["on"] = a["id"] in BUILT and (st["configured"] if a["id"] == "storage" else bool(area_feeds.get(a["id"])))
        x["built"] = a["id"] in BUILT
        x["feeds"] = area_feeds.get(a["id"], [])
        x["not_on_wall"] = NOT_ON_WALL[a["id"]]
        inc = (vm["incomplete"] if a["id"] == "vmware" else st["incomplete"] if a["id"] == "storage" else [])
        x["complete"], x["incomplete"] = not inc, inc[:5] + (["... %d more" % (len(inc) - 5)] if len(inc) > 5 else [])
        off_why = off_why if isinstance(off_why, dict) else {}
        if a["id"] == "storage" and not st["configured"]:
            x["why"] = off_why.get("storage") or STORAGE_OFF          # 1.131.0: a login there but no cluster: that, not "no login"
        elif a["id"] == "vmware" and not vm["configured"]:
            x["why"] = off_why.get("vmware") or "no vCenter login: the portal's deploy needs the \"VMware vCenter\" credential (portal_wall_vcenter)"
        areas.append(x)
    sites = sorted(set(c.get("site") for c in conds if c.get("site")) | set(h["site"] for h in vm["hosts"] if h.get("site")))
    cards = {
        "esxi": esxi_card(view, vm, conds, feeds, o, tracker, now),
        "capacity": capacity_card(view, vm, st, feeds, o, now, quiet),
    }
    result = {"now": now, "since": tracker.first if tracker is not None else None, "title": title or "Ops center", "enclave": enclave, "late": o["late"], "stale": o["stale"], "seconds": o["seconds"],
            "cockpit_seconds": o["cockpit_seconds"],
            "areas": areas, "feeds": feeds, "kinds": ks, "conds": conds, "vmware": vm, "storage": st, "cards": cards,
            "thresholds": {"snapmirror_lag_hours": [o["snapmirror_lag_warn_hours"], o["snapmirror_lag_crit_hours"]], "ds": [o["ds_warn"], o["ds_crit"]], "vol": [o["volume_warn"], o["volume_crit"]], "aggr": [o["aggr_warn"], o["aggr_crit"]], "high": [o["high_pct"], o["high_minutes"]],
                           "maintenance_expected": o["maintenance_expected"], "vm_heartbeat": o["vm_heartbeat"], "cap_trend_days": o["cap_trend_days"]},
            "sites": [{"id": s, "place": place_of(s, o)} for s in sites]}
    if fleet is not None or fleet_why:
        import wall_fleet
        wall_fleet.extend(result, fleet, fleet_why, tracker, now)
    if health is not None:
        # 1.138.0: project live Network & AD health area when enabled
        import wall_health
        wall_health.extend_wall(result, health)
    ad_dcs_from_h = []
    if isinstance(health, dict):
        for dc in ((health.get("ad") or {}).get("dcs") or ()):
            if isinstance(dc, dict):
                ad_dcs_from_h.append(dc.get("name") or dc.get("dc") or "")
        for c in (health.get("ad_computers") or ()):
            ad_dcs_from_h.append(c)
    down_ctx = extract_network_context(view=view, fleet=fleet, ad_computers=ad_dcs_from_h)
    result["lights_grid"] = build_lights_grid(result, fleet, health, o, now)
    result["down_summary"] = build_down_summary(result, fleet, health, now, o, context=down_ctx)
    return result


LIGHTS_SERVICES = (
    {"id": "storage", "name": "Storage & Capacity", "sub": "ONTAP & DS", "view": "capacity"},
    {"id": "vmware", "name": "VMware / ESXi", "sub": "vCenter & hosts", "view": "vmware"},
    {"id": "network", "name": "Network & WAN", "sub": "Switches & MPLS", "view": "network"},
    {"id": "ad", "name": "Active Directory", "sub": "DCs & repl", "view": "ad"},
    {"id": "monitor", "name": "Ops monitor", "sub": "All nodes", "view": "monitor"},
)


def _to_ts(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def normalize_member_status(status):
    """Canonical member status for the shared freshness model: down | warn | up | unmgd | stale."""
    s = str(status or "").strip().lower()
    if s in ("down", "crit", "critical"):
        return "down"
    if s in ("warn", "warning"):
        return "warn"
    if s in ("up", "ok"):
        return "up"
    if s in ("unmgd", "unmanaged", "off", "gray"):
        return "unmgd"
    return "stale"


def member_effective_status(member, now, board_stale=False, feed_valid_until=None, incomplete=False):
    """Evaluate a single member's live status at `now` from its own valid_until (and feed bounds)."""
    if not isinstance(member, dict):
        return "stale"
    st = normalize_member_status(member.get("status"))
    if st == "unmgd":
        return "unmgd"
    if board_stale or st == "stale":
        return "stale"
    now_f = float(now)
    fvu = _to_ts(feed_valid_until)
    if fvu is not None and now_f >= fvu:
        return "stale"
    has_vu_key = "valid_until" in member or "until" in member
    raw_vu = member.get("valid_until") if "valid_until" in member else member.get("until")
    if has_vu_key and raw_vu is None:
        return "stale"
    vu = _to_ts(raw_vu)
    if vu is not None and now_f >= vu:
        return "stale"
    if incomplete and st == "up":
        return "stale"
    return st


def evaluate_members(members, now, board_stale=False, incomplete=False, feed_valid_until=None):
    """ONE shared Python freshness rollup over per-member valid_until.
    Rules:
      - Per-member status and counts recompute at `now` from each member's valid_until.
      - A still-valid confirmed-down (then warn) member always wins, even when incomplete/truncated.
      - Nothing expired, truncated/incomplete, never-polled, or cached-only is ever 'up' (green).
      - valid_until tracks verdict longevity; next_change_at tracks the earliest member/feed expiry > now."""
    now_f = float(now)
    fvu = _to_ts(feed_valid_until)
    eff_board_stale = bool(board_stale) or (fvu is not None and now_f >= fvu)
    counts = {"down": 0, "warn": 0, "up": 0, "stale": 0, "unmgd": 0, "gray": 0, "total": 0}
    rank = {"down": 0, "warn": 1, "stale": 2, "unmgd": 3, "up": 4}
    worst = None
    worst_key = None
    dom_deadlines = {"down": [], "warn": [], "up": []}
    all_deadlines = []

    for m in members or ():
        counts["total"] += 1
        est = member_effective_status(m, now_f, board_stale=eff_board_stale, feed_valid_until=fvu, incomplete=incomplete)
        if est == "unmgd":
            counts["unmgd"] += 1
            counts["gray"] += 1
        else:
            counts[est] += 1
        raw_vu = m.get("valid_until") if isinstance(m, dict) and "valid_until" in m else (m.get("until") if isinstance(m, dict) else None)
        vu = _to_ts(raw_vu)
        eff_vu = min(vu, fvu) if (vu is not None and fvu is not None) else (vu if vu is not None else fvu)
        if est in dom_deadlines and eff_vu is not None:
            dom_deadlines[est].append(eff_vu)
        if est in ("down", "warn", "up") and eff_vu is not None and eff_vu > now_f:
            all_deadlines.append(eff_vu)
        mins = m.get("mins_ago") if isinstance(m, dict) else None
        nm = str(m.get("name") or "") if isinstance(m, dict) else ""
        mk = (rank.get(est, 9), -(mins or 0), nm.casefold())
        if worst is None or mk < worst_key:
            worst = m
            worst_key = mk

    if fvu is not None and fvu > now_f and not eff_board_stale:
        all_deadlines.append(fvu)

    if eff_board_stale:
        status = "stale"
    elif counts["down"] > 0:
        status = "down"
    elif counts["warn"] > 0:
        status = "warn"
    elif incomplete or counts["stale"] > 0:
        status = "stale"
    elif counts["up"] > 0:
        status = "up"
    elif counts["unmgd"] > 0:
        status = "gray"
    else:
        status = "stale"

    if status in ("down", "warn"):
        dls = dom_deadlines[status]
        cands = []
        if dls:
            cands.append(max(dls))
        if fvu is not None:
            cands.append(fvu)
        valid_until = min(cands) if cands else None
    elif status == "up":
        dls = list(dom_deadlines["up"])
        if fvu is not None:
            dls.append(fvu)
        valid_until = min(dls) if dls else None
    else:
        valid_until = None

    next_change_at = min(all_deadlines) if all_deadlines else None
    return {
        "status": status,
        "counts": counts,
        "valid_until": valid_until,
        "next_change_at": next_change_at,
        "worst": worst,
        "incomplete": bool(eff_board_stale or incomplete or counts["stale"] > 0 or counts["total"] == 0),
    }


def swis_truncations(swis_snap):
    """Detect any SolarWinds truncation across inventory (nodes), topology, interfaces, and volumes."""
    if not isinstance(swis_snap, dict):
        return {"any": False, "nodes": False, "topology": False, "interfaces": False, "volumes": False, "why": ""}
    nr = swis_snap.get("not_read") if isinstance(swis_snap.get("not_read"), dict) else {}
    nodes_cut = bool(swis_snap.get("cut") or nr.get("nodes_cut"))
    topo_nr = str(nr.get("topology") or "")
    topo_cut = bool(
        swis_snap.get("topology_cut")
        or nr.get("topology_cut")
        or ("cut" in topo_nr.lower())
        or (swis_snap.get("topology") and swis_snap.get("topology_ok") is False and ("not read" not in topo_nr.lower()))
    )
    if_nr = str(nr.get("interfaces") or "")
    if_cut = bool(swis_snap.get("interfaces_cut") or nr.get("interfaces_cut") or ("cut" in if_nr.lower()))
    vol_nr = str(nr.get("volumes") or "")
    vol_cut = bool(swis_snap.get("volumes_cut") or nr.get("volumes_cut") or ("cut" in vol_nr.lower()))
    reasons = []
    if nodes_cut:
        reasons.append(str(nr.get("nodes_cut") or "SolarWinds inventory truncated at read limit (incomplete)"))
    if topo_cut:
        reasons.append(str(nr.get("topology_cut") or (topo_nr if "cut" in topo_nr.lower() else "SolarWinds topology truncated at read limit (incomplete)")))
    if if_cut:
        reasons.append(str(nr.get("interfaces_cut") or (if_nr if "cut" in if_nr.lower() else "SolarWinds interfaces truncated at read limit (incomplete)")))
    if vol_cut:
        reasons.append(str(nr.get("volumes_cut") or (vol_nr if "cut" in vol_nr.lower() else "SolarWinds volumes truncated at read limit (incomplete)")))
    return {
        "any": nodes_cut or topo_cut or if_cut or vol_cut,
        "nodes": nodes_cut,
        "topology": topo_cut,
        "interfaces": if_cut,
        "volumes": vol_cut,
        "why": "; ".join(reasons),
    }


def _feed_verdict(feeds, keys, late_s, stale_s, now):
    """Return ('ok'|'late'|'stale', reason) across all feed keys for a Lights service."""
    if not keys:
        return "stale", "not read"
    worst, why = "ok", ""
    for k in keys:
        f = feeds.get(k)
        if not isinstance(f, dict) or f.get("state") != "ok" or f.get("asof") is None:
            w = (f.get("why") if isinstance(f, dict) else "") or "not read"
            return "stale", w
        age = max(0.0, now - float(f["asof"]))
        fl = f.get("late") if isinstance(f.get("late"), (int, float)) else late_s
        fs = f.get("stale") if isinstance(f.get("stale"), (int, float)) else stale_s
        st = fstate(age, {"late": fl, "stale": fs})
        if st == "stale":
            return "stale", "not read (%d min old)" % int(age // 60)
        if st == "late" and worst == "ok":
            worst, why = "late", "late (%d min old)" % int(age // 60)
    return worst, why


def _node_site(name, o):
    m = re.match(o.get("site_pattern") or AUTO_SITE, str(name or "").strip())
    return m.group(1).upper() if m else ""


def _svc_cond_match(c, sid_key):
    """Match an open wall condition to a Lights grid service row."""
    area = str(c.get("area") or "")
    cid = str(c.get("id") or "")
    kind = str(c.get("kind") or "")
    if sid_key == "network":
        return area == "network" or (area == "health" and (cid.startswith("net:") or kind.startswith("net_")))
    if sid_key == "ad":
        return area == "ad" or (area == "health" and (cid.startswith("ad:") or kind.startswith("ad_")))
    if sid_key == "monitor":
        return area == "monitor" or kind.startswith("fleet")
    return area == sid_key


def is_os_group(name):
    return bool(OS_GROUP_RE.match(str(name or "").strip()))


def is_map_guid_group(name):
    return bool(MAPS_GUID_RE.match(str(name or "").strip()))


def strip_glob_prefix(name, glob_pat):
    """Drop literal prefix before the first wildcard (*, ?, [) in glob_pat (e.g. loc_SITEA -> SITEA)."""
    s = str(name or "").strip()
    pat = str(glob_pat or "").strip()
    m = re.search(r"[*?\[\]]", pat)
    prefix = pat[:m.start()] if m else ""
    if prefix and s.casefold().startswith(prefix.casefold()):
        trimmed = s[len(prefix):].strip()
        if trimmed:
            return trimmed
    return s


def service_priority_of(name, raw_name, pri_map):
    """Lookup PRI 1/2/3 from portal_wall_service_priority (default 3; 0 for Service Unknown)."""
    if name == "Service Unknown":
        return 0
    if not isinstance(pri_map, dict) or not pri_map:
        return 3
    cands = []
    for base in (name, raw_name):
        b = str(base or "").strip()
        if b:
            cands.extend([b.casefold(), b.replace("_", " ").casefold(), b.replace(" ", "_").casefold()])
    for k in cands:
        if k in pri_map:
            return pri_map[k]
    return 3


def _slug(name, fallback="svc"):
    s = re.sub(r"[^a-z0-9]+", "-", str(name or "").strip().lower()).strip("-")
    return s or fallback


def _norm_service_tokens(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def _fold_service_group_label(raw_lbl, snames):
    """Map a stripped SolarWinds group name (e.g. SQL_Transactional, Enterprise_Database)
    through the same longest-prefix service-name lookup; fall back to space-cleaned label."""
    cleaned = re.sub(r"\s+", " ", re.sub(r"_+", " ", str(raw_lbl or ""))).strip()
    nt = _norm_service_tokens(raw_lbl)
    if not nt or not isinstance(snames, dict) or not snames:
        return cleaned, "", None
    lookup = {}
    disp_names = {}
    for k, v in snames.items():
        if not isinstance(v, dict) or not v.get("name"):
            continue
        nk = _norm_service_tokens(k)
        if nk and nk not in lookup:
            lookup[nk] = (k, v)
        dn = _norm_service_tokens(v["name"])
        if dn:
            if dn not in lookup:
                lookup[dn] = (k, v)
            if len(dn) >= 4 and dn not in disp_names:
                disp_names[dn] = (k, v)
    for k in sorted(lookup.keys(), key=lambda x: (-len(x), x)):
        if nt == k or nt.startswith(k + " "):
            orig_k, entry = lookup[k]
            return entry["name"], orig_k, entry
    for dn in sorted(disp_names.keys(), key=lambda x: (-len(x), x)):
        if nt.endswith(" " + dn):
            orig_k, entry = disp_names[dn]
            return entry["name"], orig_k, entry
    return cleaned, "", None


def _service_pri_override(lbl, token, pri_map, default_pri):
    if not isinstance(pri_map, dict) or not pri_map:
        return default_pri
    for base in (lbl, token):
        b = str(base or "").strip()
        if not b:
            continue
        for cand in (b.casefold(), b.replace("_", " ").casefold(), b.replace(" ", "_").casefold()):
            if cand in pri_map:
                return pri_map[cand]
    return default_pri


def _snames_pri_by_display(lbl, snames):
    """Look up default priority from portal_wall_service_names by matching service display name."""
    target = str(lbl or "").strip().casefold()
    if not target or not isinstance(snames, dict):
        return None
    best = None
    for entry in snames.values():
        if isinstance(entry, dict) and str(entry.get("name") or "").strip().casefold() == target:
            p = entry.get("pri")
            if p in (1, 2, 3) and (best is None or p < best):
                best = p
    return best


def resolve_node_service_site(
    name,
    groups=(),
    service_names=None,
    svc_rule=("group", "svc_*"),
    site_rule=("group", "loc_*"),
    node_props=None,
    pri_map=None,
    is_network=False,
    fleet_gb="groups",
    c_groups=(),
    service_hosts=None,
    is_infra=False,
):
    """1.148.0 / 1.148.4: Single authoritative resolver for node site code, service name, priority, and source tag.

    Rules:
      - Site code = chars 3-6 lowercased (domain stripped) via site_code_of(); falls back to
        site_rule (group:loc_* or property:*) only when the hostname has no 4-char site code
        (or site_rule is property:*), or '??' if unmatched.
      - portal_wall_service_hosts (node-name glob -> service name or {name, pri}) is checked FIRST
        (before name tokens and svc_ groups), case-insensitive, longest/most specific glob wins,
        tagged 'from portal_wall_service_hosts'.
      - New names (char 2 in p, t, d with site_code_of): letters after char 6 before digits =
        service + 3-letter type (when >3 letters). Service name = longest key in
        portal_wall_service_names that the service part starts with (plus exact match on full
        letters when 4-letter roles omit a type suffix).
      - ESXi hosts and vCenter nodes (is_infra=True) that are not overridden by service_hosts
        land in 'Virtual Infrastructure' (pri 1), never as VMs or Unassigned.
      - Old names (char 2 == a with site_code_of): service from SolarWinds svc_* group, tagged
        'from SolarWinds group'.
      - Legacy hostnames without site_code_of: resolved via svc_rule (backward compatible).
      - Unmatched site-coded nodes (non-network) -> 'Unassigned (<letters>)'.
    """
    raw_name = str(name or "").strip()
    short = raw_name.split(".", 1)[0].lower()
    sc = site_code_of(short)
    char2 = short[1] if len(short) >= 2 else ""
    svc_kind, svc_pat = svc_rule if isinstance(svc_rule, (list, tuple)) and len(svc_rule) == 2 else ("group", "svc_*")
    site_kind, site_pat = site_rule if isinstance(site_rule, (list, tuple)) and len(site_rule) == 2 else ("group", "loc_*")

    clean_groups = [str(g).strip() for g in (groups or ()) if str(g or "").strip() and not is_os_group(g) and not is_map_guid_group(g)]
    clean_c = [str(g).strip() for g in (c_groups or ()) if str(g or "").strip() and not is_os_group(g) and not is_map_guid_group(g)]

    # 1. Site resolution
    sites = []
    seen_site = set()
    if site_kind == "property":
        if isinstance(node_props, dict):
            sval = str(node_props.get("site") or "").strip()
        elif not node_props and str(fleet_gb or "").lower() == ("custom:" + site_pat).lower():
            sval = next((g for g in clean_c), "")
        else:
            sval = ""
        if sval and not is_os_group(sval) and not is_map_guid_group(sval):
            sites.append(sval)
            seen_site.add(sval.casefold())
    elif sc:
        sites.append(sc)
        seen_site.add(sc)
    else:
        pat_cf = str(site_pat or "loc_*").casefold()
        for g in clean_groups:
            if fnmatch.fnmatchcase(g.casefold(), pat_cf):
                lbl = strip_glob_prefix(g, site_pat)
                if lbl.casefold() not in seen_site:
                    seen_site.add(lbl.casefold())
                    sites.append(lbl)
    if not sites:
        sites = ["??"]

    # 2. Extract post-site letters for site-coded names
    letters = ""
    svc_part = ""
    type_part = ""
    if sc and len(short) > 6:
        m = re.match(r"([a-z]+)", short[6:])
        if m:
            letters = m.group(1)

    if service_names is None:
        snames = {k: dict(v) for k, v in DEFAULT_SERVICE_NAMES.items()}
    elif isinstance(service_names, dict) and not service_names:
        snames = {}
    else:
        snames, _ = parse_service_names(service_names)

    if isinstance(service_hosts, dict) and service_hosts:
        if all(isinstance(v, dict) and "name" in v for v in service_hosts.values()):
            shosts = service_hosts
        else:
            shosts, _ = parse_service_hosts(service_hosts)
    else:
        shosts = {}

    # 3. Service resolution
    services = []
    seen_svc = set()
    naming = "new" if (sc and char2 in ("p", "t", "d")) else ("old" if (sc and char2 == "a") else "legacy")
    if naming == "new":
        if len(letters) > 3:
            svc_part, type_part = letters[:-3], letters[-3:]
        else:
            svc_part, type_part = letters, ""

    # 3a. portal_wall_service_hosts is ALWAYS checked FIRST (before name tokens, svc_ groups, and infra fallback)
    matched_host_glob, matched_host_entry = match_service_host(raw_name, shosts)
    if matched_host_glob is not None and matched_host_entry is not None:
        lbl = matched_host_entry["name"]
        explicit_pri = matched_host_entry.get("pri")
        if explicit_pri in (1, 2, 3):
            pri = _service_pri_override(lbl, matched_host_glob, pri_map, explicit_pri)
        else:
            snames_pri = _snames_pri_by_display(lbl, snames)
            pri = _service_pri_override(lbl, matched_host_glob, pri_map, snames_pri if snames_pri in (1, 2, 3) else 3)
        services.append({
            "name": lbl,
            "pri": pri,
            "raw_name": matched_host_glob,
            "source": "from portal_wall_service_hosts: %s" % matched_host_glob,
            "source_kind": "service_hosts",
            "source_tag": "from portal_wall_service_hosts",
            "token": matched_host_glob,
            "node_type": type_part,
        })
    elif svc_kind == "property":
        naming = "property"
        if isinstance(node_props, dict):
            pval = str(node_props.get("service") or "").strip()
        elif not node_props and str(fleet_gb or "").lower() == ("custom:" + svc_pat).lower():
            pval = next((g for g in clean_c), "")
        else:
            pval = ""
        if pval and not is_os_group(pval) and not is_map_guid_group(pval):
            pri = service_priority_of(pval, pval, pri_map)
            services.append({
                "name": pval,
                "pri": pri,
                "raw_name": pval,
                "source": "prop:%s=%s" % (svc_pat, pval),
                "source_kind": "property",
                "source_tag": "property:%s" % svc_pat,
                "token": pval,
                "node_type": "",
            })
        elif is_infra:
            lbl = "Virtual Infrastructure"
            pri = _service_pri_override(lbl, "vmp", pri_map, 1)
            services.append({
                "name": lbl,
                "pri": pri,
                "raw_name": "infra",
                "source": "ESXi / vCenter infrastructure",
                "source_kind": "infra",
                "source_tag": "ESXi / vCenter",
                "token": "vmp",
                "node_type": type_part,
            })
    elif sc and char2 in ("p", "t", "d"):
        naming = "new"
        snames_sorted = sorted(snames.keys(), key=lambda k: (-len(k), k))
        matched_key = next((k for k in snames_sorted if svc_part.startswith(k)), None)
        if matched_key is None and type_part and letters in snames:
            matched_key = letters
            svc_part, type_part = letters, ""
        if matched_key is not None:
            entry = snames[matched_key]
            lbl = entry["name"]
            pri = _service_pri_override(lbl, matched_key, pri_map, entry.get("pri", 3))
            src_detail = "Name prefix: %s" % (("%s/%s" % (svc_part, type_part)) if type_part else svc_part)
            services.append({
                "name": lbl,
                "pri": pri,
                "raw_name": matched_key,
                "source": src_detail,
                "source_kind": "name",
                "source_tag": "name prefix: %s" % matched_key,
                "token": matched_key,
                "node_type": type_part,
            })
        elif is_infra:
            lbl = "Virtual Infrastructure"
            pri = _service_pri_override(lbl, "vmp", pri_map, 1)
            services.append({
                "name": lbl,
                "pri": pri,
                "raw_name": "infra",
                "source": "ESXi / vCenter infrastructure",
                "source_kind": "infra",
                "source_tag": "ESXi / vCenter",
                "token": "vmp",
                "node_type": type_part,
            })
        elif not is_network:
            tok = (svc_part if len(svc_part) >= 2 else letters) or ""
            lbl = ("Unassigned (%s)" % tok) if tok else "Unassigned (no service letters)"
            src = ("Unmatched name prefix: %s" % (("%s/%s" % (svc_part, type_part)) if type_part else tok)) if tok else "No service letters in hostname"
            services.append({
                "name": lbl,
                "pri": 0,
                "raw_name": tok,
                "source": src,
                "source_kind": "unassigned",
                "source_tag": "Unassigned",
                "token": tok,
                "node_type": type_part,
            })
    elif is_infra:
        lbl = "Virtual Infrastructure"
        pri = _service_pri_override(lbl, "vmp", pri_map, 1)
        services.append({
            "name": lbl,
            "pri": pri,
            "raw_name": "infra",
            "source": "ESXi / vCenter infrastructure",
            "source_kind": "infra",
            "source_tag": "ESXi / vCenter",
            "token": "vmp",
            "node_type": letters,
        })
    else:
        pat_cf = str(svc_pat or "svc_*").casefold()
        for g in clean_groups:
            if fnmatch.fnmatchcase(g.casefold(), pat_cf):
                raw_lbl = strip_glob_prefix(g, svc_pat)
                lbl, matched_tok, matched_entry = _fold_service_group_label(raw_lbl, snames)
                if lbl.casefold() not in seen_svc:
                    seen_svc.add(lbl.casefold())
                    if naming == "old" and matched_entry is not None:
                        pri = service_priority_of(lbl, g, pri_map)
                        if pri == 3 and matched_tok:
                            pri = _service_pri_override(lbl, matched_tok, pri_map, matched_entry.get("pri", 3))
                        elif pri == 3:
                            pri = matched_entry.get("pri", 3)
                    else:
                        pri = service_priority_of(lbl, g, pri_map)
                    services.append({
                        "name": lbl,
                        "pri": pri,
                        "raw_name": g,
                        "source": "from SolarWinds group: %s" % g,
                        "source_kind": "sw_group",
                        "source_tag": "from SolarWinds group",
                        "token": g,
                        "node_type": letters,
                    })
        if not services and naming == "old" and not is_network:
            tok = letters or ""
            lbl = "Unassigned (no SolarWinds svc_ group)"
            src = ("No SolarWinds svc_ group (%s)" % tok) if tok else "No SolarWinds svc_ group"
            services.append({
                "name": lbl,
                "pri": 0,
                "raw_name": tok,
                "source": src,
                "source_kind": "unassigned",
                "source_tag": "Unassigned",
                "token": tok,
                "node_type": "",
            })

    return {
        "site": ", ".join(sites),
        "sites": sites,
        "services": services,
        "naming": naming,
        "letters": letters,
        "service_part": svc_part,
        "type_part": type_part,
    }


_SERVER_HW_RE = re.compile(
    r"\b(ucs|proliant|poweredge|bladesystem|synergy|hyperflex|primergy|thinksystem|supermicro|"
    r"esxi?|vsphere|vcenter|vcsa|photon|virtual\s+machine|virtual\s+platform|vmware7|"
    r"netapp|ontap)\b",
    re.IGNORECASE,
)
_NET_VENDOR_RE = re.compile(
    r"\b(cisco|juniper|palo\s*alto|f5(?:\s+networks)?|aruba|fortinet|arista|riverbed|"
    r"apc|schneider\s+electric|eaton|raritan|infoblox|gigamon|ixia|keysight|"
    r"brocade|ruckus|check\s*point|netscaler|a10(?:\s+networks)?|"
    r"opengear|avocent|digi(?:\s+international)?|perle|vertiv|liebert|tripp\s*lite|"
    r"server\s+technology|geist|bluecat|extreme\s+networks|foundry|force10|"
    r"mellanox|cumulus|sonicwall|watchguard|ubiquiti|mikrotik|cradlepoint|"
    r"peplink|silver\s*peak|meraki|alcatel-lucent|netgear|huawei)\b",
    re.IGNORECASE,
)
_NET_HPE_VENDOR_RE = re.compile(r"\b(hpe|hewlett[\s-]*packard|hp)\b", re.IGNORECASE)
_NET_HPE_MODEL_RE = re.compile(r"\b(procurve|aruba|comware|flexfabric|officeconnect|switch|router|wireless|ap|wlc|cx\s*\d|2930|3810|5406|5412|6300|8320|8360)\b", re.IGNORECASE)
_NET_MODEL_KW_RE = re.compile(
    r"\b(catalyst|nexus|asr\s*\d|isr\s*\d|asa\b|firepower|ftd\b|wlc\b|aironet|"
    r"ex\d{3,4}|qfx\d*|mx\d{2,4}|srx\d*|pa-\d+|panorama|big-?ip|fortigate|fortiswitch|fortiap|"
    r"procurve|arubaos|comware|dcs-?7\d+|steelhead|smart-?ups|symmetra|rack\s+pdu|"
    r"dominion|px[23]\b|nios\b|trinzic|gigavue|netoptics|switch|router|firewall|"
    r"load\s*balancer|access\s*point|wireless\s*(?:lan\s*)?controller|console\s*server|"
    r"terminal\s*server|packet\s*broker|network\s*tap|\bups\b|\bpdu\b)\b",
    re.IGNORECASE,
)
_WIN_OS_RE = re.compile(r"\b(windows|microsoft|win20\d\d|win(?:server|srv))\b", re.IGNORECASE)
_LINUX_OS_RE = re.compile(
    r"\b(red\s*hat|rhel|centos|ubuntu|debian|suse|sles|oracle\s+linux|rocky\s*linux|almalinux|fedora|net-snmp)\b",
    re.IGNORECASE,
)
_ESXI_VENDOR_MODEL_RE = re.compile(r"\b(vmware\s+esxi?|esxi\s*\d|vcenter|vcsa|vmware\s+photon|vsphere)\b", re.IGNORECASE)
_SERVER_OS_GROUP_RE = re.compile(r"^os_(?:windows|rhel|centos|ubuntu|debian|sles|suse|linux|vmware)\b", re.IGNORECASE)
_SYSOID_ENT_RE = re.compile(r"^(?:\.?1\.3\.6\.1\.4\.1|enterprises)\.(\d+)(?:\.|\Z)", re.IGNORECASE)

# Name token -> (weight, class_hint)
_NET_NAME_TOKENS = {
    "sw": (25, "Switch"), "switch": (25, "Switch"), "asw": (25, "Switch"), "csw": (25, "Switch"),
    "dsw": (25, "Switch"), "tor": (25, "Switch"), "nexus": (25, "Switch"), "cat": (20, "Switch"),
    "catalyst": (25, "Switch"), "qfx": (25, "Switch"),
    "rtr": (25, "Router"), "router": (25, "Router"), "gw": (20, "Router"), "wan": (20, "Router"),
    "isr": (25, "Router"), "asr": (25, "Router"),
    "fw": (25, "Firewall"), "fwl": (25, "Firewall"), "firewall": (25, "Firewall"), "asa": (25, "Firewall"),
    "ftd": (25, "Firewall"), "fgt": (25, "Firewall"), "srx": (25, "Firewall"), "pan": (20, "Firewall"),
    "ngfw": (25, "Firewall"), "vpn": (20, "Firewall"),
    "lb": (25, "Load balancer"), "ltm": (25, "Load balancer"), "gtm": (25, "Load balancer"),
    "f5": (25, "Load balancer"), "bigip": (25, "Load balancer"), "adc": (20, "Load balancer"),
    "netscaler": (25, "Load balancer"),
    "wlc": (25, "Wireless"), "ap": (20, "Wireless"), "wap": (25, "Wireless"), "wlan": (25, "Wireless"),
    "wifi": (20, "Wireless"), "aruba": (25, "Wireless"),
    "ups": (25, "Power (UPS/PDU)"), "pdu": (25, "Power (UPS/PDU)"), "rpdu": (25, "Power (UPS/PDU)"),
    "ats": (20, "Power (UPS/PDU)"), "apc": (25, "Power (UPS/PDU)"),
    "oob": (25, "Out-of-band / console"), "con": (20, "Out-of-band / console"),
    "console": (25, "Out-of-band / console"), "ts": (20, "Out-of-band / console"),
    "kvm": (20, "Out-of-band / console"), "opengear": (25, "Out-of-band / console"),
    "avocent": (25, "Out-of-band / console"), "raritan": (25, "Power (UPS/PDU)"),
    "ipam": (25, "Network appliance"), "ddi": (25, "Network appliance"), "ibx": (25, "Network appliance"),
    "infoblox": (25, "Network appliance"), "bluecat": (25, "Network appliance"),
    "gigamon": (25, "Network appliance"), "ixia": (25, "Network appliance"),
    "npb": (25, "Network appliance"), "tap": (20, "Network appliance"),
    "riverbed": (25, "Network appliance"), "wanopt": (25, "Network appliance"),
    "steelhead": (25, "Network appliance"),
    "ntw": (25, ""), "netdev": (25, ""), "core": (15, ""), "dist": (15, ""),
}

_CLASS_MODEL_RULES = (
    ("Firewall", re.compile(r"\b(palo\s*alto|pa-\d+|panorama|fortinet|fortigate|fgt|check\s*point|sonicwall|watchguard|cisco\s+asa|\basa\b|firepower|ftd\b|srx\d*|firewall|ngfw)\b", re.IGNORECASE)),
    ("Load balancer", re.compile(r"\b(f5|big-?ip|netscaler|citrix\s+adc|a10|load\s*balancer|ltm|gtm)\b", re.IGNORECASE)),
    ("Wireless", re.compile(r"\b(wlc|aironet|wireless|access\s*point|meraki\s+mr|fortiap|ruckus|aruba\s*(?:ap|7\d{3}|mobility|controller)|ubiquiti|unifi\s+ap)\b", re.IGNORECASE)),
    ("Out-of-band / console", re.compile(r"\b(opengear|avocent|digi\b|perle\b|dominion|console\s*server|terminal\s*server|out-of-band|\boob\b|\bkvm\b)\b", re.IGNORECASE)),
    ("Power (UPS/PDU)", re.compile(r"\b(apc|schneider|eaton|smart-?ups|symmetra|rack\s*pdu|raritan\s*px|px[23]\b|vertiv|liebert|tripp\s*lite|server\s+technology|geist|\bups\b|\bpdu\b)\b", re.IGNORECASE)),
    ("Network appliance", re.compile(r"\b(infoblox|nios|trinzic|bluecat|gigamon|gigavue|ixia|keysight|netoptics|packet\s*broker|network\s*tap|riverbed|steelhead|silver\s*peak|wanopt|ipam|ddi|clearpass|cisco\s+ise)\b", re.IGNORECASE)),
    ("Router", re.compile(r"\b(router|asr\s*\d|isr\s*\d|csr\s*\d|ncs\s*\d|mx\d{2,4}|ptx\d*|acx\d*|mikrotik|vyos|wan\s+edge)\b", re.IGNORECASE)),
    ("Switch", re.compile(r"\b(switch|catalyst|nexus|n[3579]k|c[239]\d{3}|ex\d{3,4}|qfx\d*|dcs-?7\d+|arista|procurve|arubaos-?cx|comware|flexfabric|fortiswitch|brocade|icx\d*|extreme|netgear)\b", re.IGNORECASE)),
)


def _norm_host_keys(val):
    """Return lowercased full + short host keys (stripping trailing '$' for AD computer accounts)."""
    s = str(val or "").strip().rstrip(".").rstrip("$").lower()
    if not s:
        return ()
    short = s.split(".", 1)[0]
    return (s, short) if short != s else (s,)


def extract_network_context(view=None, ad_run=None, swis_snap=None, fleet=None, ad_computers=None):
    """Build cross-source negative-evidence & interface-count context from existing wall/AD/SWIS reads."""
    vc_vm_names = set()
    vc_vm_ips = set()
    esxi_names = set()
    esxi_ips = set()
    ad_set = set()
    if_counts = {}

    if isinstance(view, dict):
        for sk, src in (view.get("sources") or {}).items():
            if not isinstance(src, dict) or src.get("kind") != "vcenter":
                continue
            for raw_vc in (src.get("name"), sk[8:] if isinstance(sk, str) and sk.startswith("vcenter:") else ""):
                hs = str(raw_vc or "").strip()
                if hs:
                    if hs.startswith("[") and "]" in hs:
                        hs = hs[1:hs.index("]")]
                    elif ":" in hs:
                        hs = hs.split(":", 1)[0]
                    esxi_names.update(_norm_host_keys(hs))
            snap = src.get("snap") or {}
            for h in snap.get("hosts") or ():
                if not isinstance(h, dict):
                    continue
                esxi_names.update(_norm_host_keys(h.get("name")))
                hip = str(h.get("ip") or "").strip()
                if hip:
                    esxi_ips.add(hip)
            for v in snap.get("vms") or ():
                if not isinstance(v, dict):
                    continue
                for nm in (v.get("name"), v.get("guest")):
                    vc_vm_names.update(_norm_host_keys(nm))
                raw_ips = v.get("ip")
                if isinstance(raw_ips, str):
                    raw_ips = [raw_ips]
                for ip_s in (raw_ips or ()):
                    ip_c = str(ip_s or "").strip()
                    if ip_c:
                        vc_vm_ips.add(ip_c)

    if isinstance(ad_run, dict):
        for d in ad_run.get("dcs") or ():
            if isinstance(d, dict):
                for k in ("dc", "dns_host", "name"):
                    ad_set.update(_norm_host_keys(d.get(k)))
            elif isinstance(d, str):
                ad_set.update(_norm_host_keys(d))
        for c in ad_run.get("computers") or ():
            if isinstance(c, dict):
                for k in ("name", "dns_host", "dNSHostName", "sAMAccountName", "cn", "host"):
                    ad_set.update(_norm_host_keys(c.get(k)))
            elif isinstance(c, str):
                ad_set.update(_norm_host_keys(c))

    for c in (ad_computers or ()):
        if isinstance(c, dict):
            for k in ("name", "dns_host", "dNSHostName", "sAMAccountName", "cn", "host"):
                ad_set.update(_norm_host_keys(c.get(k)))
        elif isinstance(c, str):
            ad_set.update(_norm_host_keys(c))

    if isinstance(swis_snap, dict):
        if_ctr = collections.Counter()
        for iface in swis_snap.get("interfaces") or ():
            if isinstance(iface, dict):
                nid = iface.get("node_id") if iface.get("node_id") is not None else iface.get("NodeID")
                if nid is not None:
                    if_ctr[str(nid)] += 1
        for k, v in if_ctr.items():
            if_counts[k] = max(if_counts.get(k, 0), v)
        for n in swis_snap.get("nodes") or ():
            if isinstance(n, dict):
                nid = n.get("id") if n.get("id") is not None else n.get("NodeID")
                ic = n.get("interface_count") if n.get("interface_count") is not None else n.get("InterfaceCount")
                if nid is not None and isinstance(ic, (int, float)) and not isinstance(ic, bool) and ic > 0:
                    if_counts[str(nid)] = max(if_counts.get(str(nid), 0), int(ic))

    if isinstance(fleet, dict):
        for nid, meta in (fleet.get("node_meta") or {}).items():
            if isinstance(meta, dict):
                ic = meta.get("if_count")
                if isinstance(ic, (int, float)) and not isinstance(ic, bool) and ic > 0:
                    if_counts[str(nid)] = max(if_counts.get(str(nid), 0), int(ic))
        for k, target in (("vc_vm_names", vc_vm_names), ("esxi_names", esxi_names), ("ad_computers", ad_set)):
            for item in fleet.get(k) or ():
                target.update(_norm_host_keys(item))
        for k, target in (("vc_vm_ips", vc_vm_ips), ("esxi_ips", esxi_ips)):
            for item in fleet.get(k) or ():
                s = str(item or "").strip()
                if s:
                    target.add(s)
        for nid, cnt in (fleet.get("if_counts") or {}).items():
            if isinstance(cnt, (int, float)) and not isinstance(cnt, bool) and cnt > 0:
                if_counts[str(nid)] = max(if_counts.get(str(nid), 0), int(cnt))

    return {
        "vc_vm_names": vc_vm_names,
        "vc_vm_ips": vc_vm_ips,
        "esxi_names": esxi_names,
        "esxi_ips": esxi_ips,
        "ad_computers": ad_set,
        "if_counts": if_counts,
    }


def _merge_network_context(base, extra):
    if not extra:
        return base
    out = {
        "vc_vm_names": set(base.get("vc_vm_names") or ()),
        "vc_vm_ips": set(base.get("vc_vm_ips") or ()),
        "esxi_names": set(base.get("esxi_names") or ()),
        "esxi_ips": set(base.get("esxi_ips") or ()),
        "ad_computers": set(base.get("ad_computers") or ()),
        "if_counts": dict(base.get("if_counts") or {}),
    }
    for k in ("vc_vm_names", "vc_vm_ips", "esxi_names", "esxi_ips", "ad_computers"):
        for item in extra.get(k) or ():
            if k.endswith("_ips"):
                s = str(item or "").strip()
                if s:
                    out[k].add(s)
            else:
                out[k].update(_norm_host_keys(item))
    for nid, cnt in (extra.get("if_counts") or {}).items():
        if isinstance(cnt, (int, float)) and not isinstance(cnt, bool) and cnt > 0:
            out["if_counts"][str(nid)] = max(out["if_counts"].get(str(nid), 0), int(cnt))
    return out


def _extract_name_tokens(short_name):
    """Extract normalized hostname tokens (delimiter-separated + ANCC site-coded role token)."""
    s = str(short_name or "").strip().lower()
    if not s:
        return []
    tokens = []
    seen = set()

    def _add(tok):
        t = re.sub(r"\d+$", "", tok.strip().lower())
        if t and t not in seen:
            seen.add(t)
            tokens.append(t)

    for part in re.split(r"[-_.\s]+", s):
        if part:
            _add(part)
    sc = site_code_of(s)
    if sc and len(s) > 6:
        m = re.match(r"([a-z]+)", s[6:])
        if m:
            _add(m.group(1))
    return tokens


def _match_glob_any(patterns, candidates):
    for pat in patterns or ():
        p_cf = str(pat or "").strip().casefold()
        if not p_cf:
            continue
        for cand in candidates:
            if cand and fnmatch.fnmatchcase(cand.casefold(), p_cf):
                return pat
    return ""


def _resolve_device_class(node_name_cands, vendor, model, oid_hint, name_tokens, class_overrides):
    """Determine canonical NETWORK_CLASSES label for a network device."""
    for pat, cls in (class_overrides or {}).items():
        if _match_glob_any([pat], node_name_cands):
            norm = normalize_network_class(cls)
            if norm:
                return norm
    vm_text = ("%s %s" % (vendor, model)).strip()
    for cls, rx in _CLASS_MODEL_RULES:
        if vm_text and rx.search(vm_text):
            return cls
    # Check Raritan Dominion vs PDU when vendor is Raritan
    if oid_hint:
        for tok in name_tokens:
            if tok in _NET_NAME_TOKENS and _NET_NAME_TOKENS[tok][1]:
                if oid_hint == "Power (UPS/PDU)" and _NET_NAME_TOKENS[tok][1] == "Out-of-band / console":
                    return "Out-of-band / console"
                if oid_hint == "Wireless" and _NET_NAME_TOKENS[tok][1] == "Switch":
                    return "Switch"
        return oid_hint
    for tok in name_tokens:
        if tok in _NET_NAME_TOKENS and _NET_NAME_TOKENS[tok][1]:
            return _NET_NAME_TOKENS[tok][1]
    return "Other network"


def classify_network_equipment(node, context=None, opts=None):
    """1.149.0: Single authoritative network equipment classifier shared by every view.

    Weighs SolarWinds Vendor / MachineType / sysObjectID enterprise number, ObjectSubType / NodeType,
    interface count, net_ groups, and hostname tokens against hard negative evidence (vCenter VM,
    ESXi host, AD computer object, Windows/Linux OS in SolarWinds) and operator overrides
    (portal_wall_network_force, portal_wall_network_never, portal_wall_network_class).
    """
    n = node if isinstance(node, dict) else {}
    ctx = context if isinstance(context, dict) else {}
    o = opts if isinstance(opts, dict) else {}

    nid = str(n.get("nid") if n.get("nid") is not None else (n.get("id") if n.get("id") is not None else (n.get("NodeID") if n.get("NodeID") is not None else "")))
    name = str(n.get("name") or n.get("Caption") or n.get("caption") or n.get("dns") or n.get("DNS") or "").strip()
    dns = str(n.get("dns") or n.get("DNS") or "").strip()
    ip_s = str(n.get("ip") or n.get("IPAddress") or "").strip()
    short = name.split(".", 1)[0].lower() if name else ""
    dns_short = dns.split(".", 1)[0].lower() if dns else ""
    name_cands = [x for x in (name, short, dns, dns_short) if x]
    host_keys = set(_norm_host_keys(name)) | set(_norm_host_keys(dns))

    vendor = str(n.get("vendor") or n.get("Vendor") or "").strip()
    model = str(n.get("machine_type") or n.get("MachineType") or n.get("model") or "").strip()
    if not vendor and " · " in model:
        v_part, m_part = model.split(" · ", 1)
        vendor, model = v_part.strip(), m_part.strip()
    sys_oid = str(n.get("sys_object_id") or n.get("SysObjectID") or "").strip()
    obj_sub = str(n.get("object_sub_type") or n.get("ObjectSubType") or "").strip()
    node_type = str(n.get("node_type") or n.get("NodeType") or "").strip()
    os_str = str(n.get("os") or n.get("OS") or n.get("OperatingSystem") or n.get("os_name") or "").strip()
    groups = [str(g).strip() for g in (n.get("groups") or ()) if str(g or "").strip()]
    if_count = n.get("interface_count") if n.get("interface_count") is not None else (n.get("if_count") if n.get("if_count") is not None else n.get("InterfaceCount"))
    if if_count is None and nid and isinstance(ctx.get("if_counts"), dict):
        if_count = ctx["if_counts"].get(nid)
    try:
        if_count = int(if_count) if (if_count is not None and not isinstance(if_count, bool)) else None
    except (TypeError, ValueError):
        if_count = None

    force_globs = o.get("network_force") if isinstance(o.get("network_force"), (list, tuple)) else ()
    never_globs = o.get("network_never") if isinstance(o.get("network_never"), (list, tuple)) else ()
    class_map = o.get("network_class") if isinstance(o.get("network_class"), dict) else {}

    never_hit = _match_glob_any(never_globs, name_cands)
    if never_hit:
        reason = "excluded by portal_wall_network_never (%s)" % never_hit
        return {
            "is_network": False,
            "maybe_network": False,
            "score": -100,
            "device_class": "",
            "reasons": [reason],
            "evidence": [{"kind": "override_never", "weight": -100, "reason": reason}],
            "override": "never",
            "vetoed": True,
            "summary": "",
        }

    force_hit = _match_glob_any(force_globs, name_cands)

    evidence = []
    score = 0
    oid_hint = ""
    oid_strong = False
    vendor_model_strong = False
    is_server_hw = bool(_SERVER_HW_RE.search(model) or _SERVER_HW_RE.search(vendor))

    # 1. sysObjectID enterprise number
    ent = None
    m_oid = _SYSOID_ENT_RE.match(sys_oid)
    if m_oid:
        ent = int(m_oid.group(1))
        clean_oid = sys_oid.lstrip(".")
        if ent == 11 and clean_oid.startswith("1.3.6.1.4.1.11.2.3.7.11"):
            oid_strong = True
            oid_hint = "Switch"
            score += 55
            evidence.append({"kind": "sysobjectid", "weight": 55, "reason": "sysObjectID enterprise 11 (HPE/Aruba switch)"})
        elif ent in NET_ENTERPRISE_OIDS:
            v_lbl, w, hint = NET_ENTERPRISE_OIDS[ent]
            if ent == 11 and is_server_hw:
                pass
            elif ent == 9 and is_server_hw:
                pass
            else:
                if w >= 50:
                    oid_strong = True
                if hint:
                    oid_hint = hint
                score += w
                evidence.append({"kind": "sysobjectid", "weight": w, "reason": "sysObjectID enterprise %d (%s)" % (ent, v_lbl)})

    # 2. SolarWinds Vendor / MachineType (skipping compute server hardware like Cisco UCS / HPE ProLiant)
    vm_combined = ("%s %s" % (vendor, model)).strip()
    if vm_combined and not is_server_hw:
        v_hit = bool(_NET_VENDOR_RE.search(vendor) or _NET_VENDOR_RE.search(model))
        hpe_hit = bool(_NET_HPE_VENDOR_RE.search(vendor) and _NET_HPE_MODEL_RE.search(model))
        m_hit = bool(_NET_MODEL_KW_RE.search(model))
        if v_hit or hpe_hit or m_hit:
            vendor_model_strong = True
            w = 15 if oid_strong else 50
            lbl = (vendor + " · " + model).strip(" ·") if (vendor and model and model.lower() != vendor.lower()) else (model or vendor)
            score += w
            evidence.append({"kind": "vendor_model", "weight": w, "reason": "SolarWinds vendor/model (%s)" % lbl[:70]})

    # 3. net_ SolarWinds group
    net_grp = next((g for g in groups if NET_GROUP_RE.match(g)), "")
    if net_grp:
        score += 50
        evidence.append({"kind": "net_group", "weight": 50, "reason": "SolarWinds group %s" % net_grp})

    # 4. NodeType / ObjectSubType (SNMP/ICMP-only vs Agent/WMI)
    poll_raw = obj_sub or node_type
    poll_low = poll_raw.lower()
    if poll_low:
        if "snmp" in poll_low:
            score += 15
            evidence.append({"kind": "poll_type", "weight": 15, "reason": "SNMP polling (%s)" % poll_raw})
        elif "icmp" in poll_low:
            score += 10
            evidence.append({"kind": "poll_type", "weight": 10, "reason": "ICMP-only polling (%s)" % poll_raw})
        elif "wmi" in poll_low or "agent" in poll_low:
            score -= 40
            evidence.append({"kind": "poll_type", "weight": -40, "reason": "server polling (%s)" % poll_raw})

    # 5. Interface count
    if if_count is not None and if_count >= 4:
        w = 30 if if_count >= 16 else (20 if if_count >= 8 else 10)
        score += w
        evidence.append({"kind": "interfaces", "weight": w, "reason": "%d interfaces" % if_count})

    # 6. Name tokens
    name_tokens = _extract_name_tokens(short or dns_short)
    tok_score = 0
    matched_toks = []
    for tok in name_tokens:
        if tok in _NET_NAME_TOKENS:
            tw = _NET_NAME_TOKENS[tok][0]
            add_w = min(tw, 35 - tok_score)
            if add_w > 0:
                tok_score += add_w
                matched_toks.append(tok)
    if matched_toks:
        score += tok_score
        evidence.append({"kind": "name_token", "weight": tok_score, "reason": "name token '%s'" % "/".join(matched_toks)})

    # 7. NEGATIVE evidence (hard vetoes unless forced)
    vetoed = False
    vc_vm_names = ctx.get("vc_vm_names") or ()
    vc_vm_ips = ctx.get("vc_vm_ips") or ()
    esxi_names = ctx.get("esxi_names") or ()
    esxi_ips = ctx.get("esxi_ips") or ()
    ad_set = ctx.get("ad_computers") or ()

    is_esxi = bool(
        n.get("is_esxi") or n.get("is_esxi_host") or n.get("is_infra")
        or (host_keys & set(esxi_names))
        or (ip_s and ip_s in esxi_ips)
        or _ESXI_VENDOR_MODEL_RE.search(vm_combined)
        or ent == 6876
    )
    if is_esxi:
        vetoed = True
        score -= 100
        evidence.append({"kind": "esxi_host", "weight": -100, "reason": "ESXi/vCenter host"})

    is_vc_vm = (not is_esxi) and bool(
        n.get("is_vm")
        or (host_keys & set(vc_vm_names))
        or (ip_s and ip_s in vc_vm_ips)
    )
    if is_vc_vm:
        vetoed = True
        score -= 100
        evidence.append({"kind": "vcenter_vm", "weight": -100, "reason": "VM in vCenter"})

    is_ad_comp = bool(n.get("is_ad_computer") or (host_keys & set(ad_set)))
    if is_ad_comp:
        vetoed = True
        score -= 100
        evidence.append({"kind": "ad_computer", "weight": -100, "reason": "computer object in AD"})

    # Windows / Linux OS from SolarWinds
    win_hit = bool(
        _WIN_OS_RE.search(os_str)
        or _WIN_OS_RE.search(vendor)
        or _WIN_OS_RE.search(model)
        or ent == 311
    )
    linux_hit = bool(
        _LINUX_OS_RE.search(os_str)
        or _LINUX_OS_RE.search(vendor)
        or _LINUX_OS_RE.search(model)
        or (os_str.lower() == "linux" and not (oid_strong or vendor_model_strong))
        or (vendor.lower() == "linux" and not oid_strong)
        or (model.lower() == "linux" and not oid_strong)
        or (ent == 8072 and not vendor_model_strong)
    )
    os_grp_hit = next((g for g in groups if _SERVER_OS_GROUP_RE.match(g)), "")
    if win_hit:
        vetoed = True
        score -= 100
        evidence.append({"kind": "windows_os", "weight": -100, "reason": "Windows OS in SolarWinds"})
    elif linux_hit:
        vetoed = True
        score -= 100
        evidence.append({"kind": "linux_os", "weight": -100, "reason": "Linux OS in SolarWinds"})
    elif os_grp_hit:
        vetoed = True
        score -= 100
        evidence.append({"kind": "server_os_group", "weight": -100, "reason": "SolarWinds OS group %s" % os_grp_hit})

    if force_hit:
        f_reason = "forced by portal_wall_network_force (%s)" % force_hit
        evidence.insert(0, {"kind": "override_force", "weight": 100, "reason": f_reason})
        dev_cls = _resolve_device_class(name_cands, vendor, model, oid_hint, name_tokens, class_map)
        pos_reasons = [e["reason"] for e in evidence if e["weight"] > 0]
        return {
            "is_network": True,
            "maybe_network": False,
            "score": max(100, score + 100),
            "device_class": dev_cls,
            "reasons": [e["reason"] for e in evidence],
            "evidence": evidence,
            "override": "force",
            "vetoed": False,
            "summary": "classified as network equipment: " + "; ".join(pos_reasons),
        }

    if vetoed:
        return {
            "is_network": False,
            "maybe_network": False,
            "score": score,
            "device_class": "",
            "reasons": [e["reason"] for e in evidence],
            "evidence": evidence,
            "override": "",
            "vetoed": True,
            "summary": "",
        }

    is_net = score >= NET_SCORE_THRESHOLD
    maybe_net = (not is_net) and score >= NET_MAYBE_MIN
    dev_cls = _resolve_device_class(name_cands, vendor, model, oid_hint, name_tokens, class_map) if (is_net or maybe_net) else ""
    pos_reasons = [e["reason"] for e in evidence if e["weight"] > 0]
    summary = (
        ("classified as network equipment: " + "; ".join(pos_reasons)) if is_net
        else (("maybe network equipment (score %d): " % score + "; ".join(pos_reasons)) if maybe_net else "")
    )
    return {
        "is_network": is_net,
        "maybe_network": maybe_net,
        "score": score,
        "device_class": dev_cls,
        "reasons": [e["reason"] for e in evidence],
        "evidence": evidence,
        "override": "",
        "vetoed": False,
        "summary": summary,
    }


def _group_network_classes(net_nodes, now, feed_stale=False, mem_stale=False, feed_valid_until=None):
    """Group network equipment nodes by NETWORK_CLASSES, sorted worst-first (class and nodes)."""
    rank_node = {"down": 0, "warn": 1, "stale": 2, "up": 3, "unmgd": 4}
    class_order = {c: i for i, c in enumerate(NETWORK_CLASSES)}
    by_cls = collections.defaultdict(list)
    for n in net_nodes:
        cls = normalize_network_class(n.get("network_class")) or "Other network"
        by_cls[cls].append(n)
    classes = []
    for cls, items in by_cls.items():
        items.sort(key=lambda x: (rank_node.get(x.get("status"), 9), -(x.get("mins_ago") or 0), str(x.get("name") or "").casefold()))
        ev = evaluate_members(
            items, now,
            board_stale=feed_stale,
            incomplete=mem_stale,
            feed_valid_until=feed_valid_until,
        )
        c = ev["counts"]
        classes.append({
            "id": _slug(cls, "other"),
            "name": cls,
            "status": ev["status"],
            "counts": {"up": c["up"], "warn": c["warn"], "down": c["down"], "unmgd": c["unmgd"], "stale": c["stale"], "total": c["total"]},
            "nodes": items,
        })
    classes.sort(key=lambda g: (
        0 if g["counts"]["down"] > 0 else (1 if g["counts"]["warn"] > 0 else (2 if g["counts"]["stale"] > 0 else 3)),
        -g["counts"]["down"],
        -g["counts"]["warn"],
        -g["counts"]["stale"],
        class_order.get(g["name"], 99),
    ))
    return classes


def classify_fleet_nodes(fleet, o, now, context=None):
    """Classify SolarWinds nodes using hostname, service-host and group rules, plus network evidence."""
    from wall_fleet import _is_vi_hostname
    o = opts_of(o) if not (isinstance(o, dict) and "service_priority" in o and "service_names" in o and "service_hosts" in o and "site_order" in o and "service_from" in o) else o
    svc_kind, svc_pat, svc_err = parse_source_rule(o.get("service_from"), DEFAULTS["service_from"])
    site_kind, site_pat, site_err = parse_source_rule(o.get("site_from"), DEFAULTS["site_from"])
    pri_map, pri_errs = (o.get("service_priority"), []) if isinstance(o.get("service_priority"), dict) else parse_service_priority(o.get("service_priority"))
    snames_map, sn_errs = (o.get("service_names"), []) if isinstance(o.get("service_names"), dict) and o.get("service_names") else parse_service_names(o.get("service_names"))
    raw_sh = o.get("service_hosts")
    if isinstance(raw_sh, dict) and raw_sh and all(isinstance(v, dict) and "name" in v for v in raw_sh.values()):
        shosts_map, sh_errs = raw_sh, []
    else:
        shosts_map, sh_errs = parse_service_hosts(raw_sh)
    site_order = parse_site_order(o.get("site_order"))
    warnings = list(o.get("_ancc_warnings") or [])
    for err in [svc_err, site_err] + list(pri_errs) + list(sn_errs) + list(sh_errs):
        if err and err not in warnings:
            warnings.append(err)

    fleet = fleet if isinstance(fleet, dict) else {}
    feed = fleet.get("feed") if isinstance(fleet.get("feed"), dict) else {}
    sw_state = feed.get("state") or "never"
    sw_asof = feed.get("asof")
    sw_late = float(fleet.get("late") or feed.get("late") or LATE_S)
    sw_stale = float(fleet.get("stale") or feed.get("stale") or STALE_S)
    if sw_state != "ok" or sw_asof is None:
        feed_fresh = "stale"
    else:
        age = max(0.0, float(now) - float(sw_asof))
        feed_fresh = "ok" if age < sw_late else ("late" if age < sw_stale else "stale")
    uses_groups = (svc_kind == "group" or site_kind == "group")
    mem_stale = False
    mem_why = ""
    mem_until = None
    fleet_gb = str(fleet.get("group_by") or "groups")
    if uses_groups:
        if fleet.get("groups_incomplete"):
            mem_stale = True
            mem_why = str(fleet.get("groups_incomplete"))
        elif isinstance(fleet.get("all_groups"), dict) and fleet["all_groups"].get("cut"):
            mem_stale = True
            mem_why = "the group membership read was incomplete"
        if "membership_until" in fleet or "groups_until" in fleet:
            mem_until = fleet.get("membership_until") if fleet.get("membership_until") is not None else fleet.get("groups_until")
            if mem_until is None:
                if fleet_gb == "groups" or not fleet.get("all_groups"):
                    mem_stale = True
                    mem_why = mem_why or "SolarWinds group membership is not current"
            elif float(now) >= float(mem_until):
                mem_stale = True
                mem_why = mem_why or "SolarWinds group membership is not current"
        for inc_msg in (fleet.get("incomplete") or ()):
            low_msg = str(inc_msg).lower()
            if "group membership" in low_msg or "groups were not read" in low_msg:
                mem_stale = True
                if not mem_why:
                    mem_why = str(inc_msg)
    feed_stale = (feed_fresh != "ok")
    board_stale = feed_stale or mem_stale
    feed_why = feed.get("why") or (mem_why if mem_stale else "")
    feed_mins = int(max(0.0, float(now) - float(sw_asof)) // 60) if sw_asof is not None else None
    node_feed_valid_until = None
    mem_valid_until = None
    if not feed_stale and sw_state == "ok" and sw_asof is not None:
        node_feed_valid_until = float(sw_asof) + float(sw_late)
        if uses_groups and mem_until is not None and not mem_stale:
            mem_valid_until = float(mem_until)

    fgroups = fleet.get("groups") or []
    all_g = fleet.get("all_groups") if isinstance(fleet.get("all_groups"), dict) else None
    all_g_names = all_g.get("names") or [] if all_g else []
    all_g_by_node = all_g.get("by_node") or {} if all_g else {}
    node_props = fleet.get("node_props") if isinstance(fleet.get("node_props"), dict) else {}
    models_tab = fleet.get("models") or []
    hosts_tab = fleet.get("hosts") or []
    vcs_tab = fleet.get("vcs") or []
    vmw_map = fleet.get("vmw") if isinstance(fleet.get("vmw"), dict) else {}
    raw_vm_ex = o.get("vm_exclude")
    if raw_vm_ex is None:
        cmp_ex = (fleet.get("cmp") or {}).get("vm_exclude") if isinstance(fleet.get("cmp"), dict) else None
        if isinstance(cmp_ex, str):
            raw_vm_ex = [] if cmp_ex.strip() in ("", "(none)") else [x.strip() for x in cmp_ex.split(",") if x.strip()]
        elif isinstance(cmp_ex, (list, tuple)):
            raw_vm_ex = [str(x).strip() for x in cmp_ex if str(x).strip()]
        else:
            raw_vm_ex = list(DEFAULT_VM_EXCLUDE)
    vm_exclude = [str(x).strip() for x in (raw_vm_ex or ()) if isinstance(x, str) and x.strip()]

    net_ctx = _merge_network_context(extract_network_context(fleet=fleet), context)
    nodes_out = []
    for r in (fleet.get("nodes") or []):
        if not isinstance(r, (list, tuple)) or len(r) < 19:
            continue
        flags = str(r[12] or "")
        if "v" in flags:
            continue
        nid = str(r[13] if len(r) > 13 and r[13] is not None else r[1] or "")
        name = str(r[1] or r[2] or nid)
        ip_s = str(r[2] or "")
        code = str(r[3] or "x")
        rt = r[4]
        loss = r[5]
        since = r[6] or 0
        why = str(r[8] or "") or ("Node status is Up" if code == "u" else "Status unknown")
        vm_code = str(r[9] or "")
        host_idx = r[10] if isinstance(r[10], int) else -1
        vci = r[11] if isinstance(r[11], int) else -1
        host_name = hosts_tab[host_idx] if 0 <= host_idx < len(hosts_tab) else ""
        vc_name = vcs_tab[vci][0] if 0 <= vci < len(vcs_tab) and isinstance(vcs_tab[vci], (list, tuple)) else ""
        model_idx = r[17] if len(r) > 17 and isinstance(r[17], int) else -1
        model_str = models_tab[model_idx] if 0 <= model_idx < len(models_tab) else ""
        nmeta = (fleet.get("node_meta") or {}).get(nid) or {}
        vm_excluded = bool(nmeta.get("is_infra")) or _is_vi_hostname(name, nmeta.get("dns")) or (bool(vm_exclude) and any(
            fnmatch.fnmatchcase(v.casefold(), p.casefold())
            for p in vm_exclude for v in (name, model_str) if v
        ))
        vm_desc = ""
        if vm_excluded:
            host_name = ""
        elif vm_code:
            vword = vmw_map.get(vm_code) or vm_code
            vm_desc = "%s (%s%s)" % (name, vword, (" · " + vc_name) if vc_name else "")
        polled = r[15] if len(r) > 15 else None
        verdict = str(r[18] or "unk")
        until = r[19] if len(r) > 19 else None
        since_exact = bool(r[7]) if len(r) > 7 else False
        unmanaged_flag = bool(nmeta.get("unmanaged")) or (code == "m")
        unmanage_from = nmeta.get("unmanage_from")
        unmanage_until = nmeta.get("unmanage_until")
        down_since_src = str(nmeta.get("down_since_src") or "")

        gidxs = [r[0]] + list(r[14] or () if len(r) > 14 else ())
        c_groups = [
            fgroups[gi][0] for gi in gidxs
            if isinstance(gi, int) and 0 <= gi < len(fgroups)
            and isinstance(fgroups[gi], (list, tuple)) and len(fgroups[gi]) >= 2
            and fgroups[gi][1] == "c" and fgroups[gi][0]
        ]
        if all_g is not None:
            raw_groups = [all_g_names[idx] for idx in (all_g_by_node.get(nid) or ())
                          if isinstance(idx, int) and 0 <= idx < len(all_g_names)]
        else:
            raw_groups = [fgroups[gi][0] for gi in gidxs
                          if isinstance(gi, int) and 0 <= gi < len(fgroups)
                          and isinstance(fgroups[gi], (list, tuple)) and len(fgroups[gi]) >= 2
                          and fgroups[gi][1] in ("g", "c") and fgroups[gi][0]]

        # Source rules: os_* ignored for services, MAPS-<GUID> hidden; raw_groups kept for classifier OS checks
        clean_groups = [g for g in raw_groups if g and not is_os_group(g) and not is_map_guid_group(g)]

        is_vm_flag = (not vm_excluded) and bool(vm_desc)
        cl_tab = fleet.get("cl_tab") or ()

        def _cl_str(meta_d, key, alt_key):
            v = meta_d.get(key)
            if isinstance(v, int) and 0 <= v < len(cl_tab):
                return str(cl_tab[v])
            if isinstance(v, str) and v:
                return v
            av = meta_d.get(alt_key)
            return str(av) if av else ""

        node_for_cls = {
            "nid": nid,
            "name": name,
            "dns": nmeta.get("dns") or "",
            "ip": ip_s,
            "vendor": nmeta.get("vendor") or "",
            "machine_type": nmeta.get("machine_type") or "",
            "model": model_str,
            "sys_object_id": _cl_str(nmeta, "oid", "sys_object_id"),
            "object_sub_type": _cl_str(nmeta, "sub", "object_sub_type"),
            "node_type": _cl_str(nmeta, "nt", "node_type"),
            "os": _cl_str(nmeta, "os", "os"),
            "groups": raw_groups,
            "if_count": nmeta.get("if_count"),
            "is_vm": is_vm_flag,
            "is_esxi": bool(vm_excluded),
            "is_infra": bool(vm_excluded),
        }
        net_cls = classify_network_equipment(node_for_cls, context=net_ctx, opts=o)
        is_network = bool(net_cls["is_network"])

        np_arg = (node_props.get(nid) or {}) if nid in node_props else (None if not node_props else {})
        resolved = resolve_node_service_site(
            name,
            groups=clean_groups,
            service_names=snames_map,
            svc_rule=(svc_kind, svc_pat),
            site_rule=(site_kind, site_pat),
            node_props=np_arg,
            pri_map=pri_map,
            is_network=is_network,
            fleet_gb=fleet_gb,
            c_groups=c_groups,
            service_hosts=shosts_map,
            is_infra=vm_excluded,
        )
        # Network equipment NEVER appears inside any service, even if a svc_ group or name token would match.
        if is_network:
            svc_meta_list = []
            svcs = []
        else:
            svc_meta_list = resolved["services"]
            svcs = [(s["name"], s["source"], s["raw_name"]) for s in svc_meta_list]
        sites = resolved["sites"]

        managed = (not unmanaged_flag) and code not in ("m", "p")
        raw_status = ("down" if code == "d" else "warn" if code == "w" else "unmgd" if (unmanaged_flag or code in ("m", "p"))
                      else "up" if code == "u" else "stale")
        base_st = "unmgd" if (unmanaged_flag or code in ("m", "p")) else (verdict if ("o" not in flags and verdict in ("down", "warn", "up")) else "stale")
        # Truncated/expired group membership suppresses green ('up') via incomplete rollups,
        # while a fresh confirmed down/warn node poll still wins until its own / node-feed deadline.
        node_until = None if (mem_stale and base_st == "up") else until
        status = member_effective_status(
            {"status": base_st, "valid_until": node_until}, now, board_stale=feed_stale, feed_valid_until=node_feed_valid_until
        )

        mins_ago = max(0, int((float(now) - float(since)) // 60)) if since else 0
        nodes_out.append({
            "key": nid,
            "nid": nid,
            "name": name,
            "ip": ip_s,
            "status": status,
            "raw_status": raw_status,
            "managed": managed,
            "unmanaged": bool(unmanaged_flag or code == "m"),
            "unmanage_from": unmanage_from,
            "unmanage_until": unmanage_until,
            "since": since or None,
            "since_exact": since_exact,
            "down_since_src": down_since_src,
            "mins_ago": mins_ago,
            "rt": rt,
            "loss": loss,
            "why": why,
            "vm": vm_desc,
            "is_vm": is_vm_flag,
            "is_infra": bool(vm_excluded),
            "host": host_name,
            "model": model_str or "SolarWinds node",
            "services": svcs,
            "service_meta": svc_meta_list,
            "sites": sites,
            "naming": resolved["naming"],
            "is_network": is_network,
            "maybe_network": bool(net_cls["maybe_network"]),
            "network_class": net_cls["device_class"],
            "network_score": net_cls["score"],
            "network_reasons": list(net_cls["reasons"]),
            "network_summary": net_cls["summary"],
            "network_override": net_cls["override"],
            "polled": polled,
            "until": float(node_until) if node_until is not None else None,
        })

    incomplete_out = list(fleet.get("incomplete") or [])
    if mem_stale and mem_why and mem_why not in incomplete_out:
        incomplete_out.append(mem_why)
    return {
        "nodes": nodes_out,
        "feed": {"name": feed.get("name") or "SolarWinds", "asof": sw_asof, "state": sw_state,
                 "fresh": feed_fresh, "stale": board_stale, "feed_stale": feed_stale, "mem_stale": mem_stale, "why": feed_why,
                 "mins": feed_mins, "valid_until": node_feed_valid_until, "mem_valid_until": mem_valid_until,
                 "seconds": int(fleet.get("seconds") or o.get("seconds") or 60),
                 "late": sw_late, "stale_s": sw_stale},
        "incomplete": incomplete_out,
        "pri_map": pri_map,
        "service_names": snames_map,
        "service_hosts": shosts_map,
        "site_order": site_order,
        "source_rules": {"service_from": "%s:%s" % (svc_kind, svc_pat), "site_from": "%s:%s" % (site_kind, site_pat)},
        "warnings": warnings,
    }


def _service_id_map(nodes):
    """Assign deterministic, collision-free service IDs shared by Ops board and Services."""
    labels_by_cf = {}
    for n in nodes:
        for lbl, _src, _raw_name in n.get("services") or ():
            cf = lbl.casefold()
            if cf not in labels_by_cf:
                labels_by_cf[cf] = lbl
    used_ids = {"net", "unknown"}
    id_map = {}
    for cf in sorted(labels_by_cf.keys()):
        base = _slug(labels_by_cf[cf], "svc")
        sid = base
        idx = 2
        while sid in used_ids:
            sid = "%s-%d" % (base, idx)
            idx += 1
        used_ids.add(sid)
        id_map[cf] = sid
    return id_map


def build_services_board(fleet, opts, now, enclave="", title="", zone="UTC", context=None):
    """1.147.0 / 1.148.0 / 1.149.0: Build /api/wall/services JSON for ANCC Services & Service Detail views."""
    o = opts_of(opts)
    if isinstance(opts, dict) and "vm_exclude" in opts and opts["vm_exclude"] is not None:
        o["vm_exclude"] = opts["vm_exclude"]
    cl = classify_fleet_nodes(fleet, o, now, context=context)
    nodes = cl["nodes"]
    pri_map = cl["pri_map"]
    site_order = cl["site_order"]
    rank_node = {"down": 0, "warn": 1, "stale": 2, "up": 3, "unmgd": 4}
    svc_id_map = _service_id_map(nodes)

    def _node_dict(n, svc_id, svc_name, meta=None, svc_pri=None, svc_unassigned=False):
        m = meta or {}
        eff_pri = svc_pri if svc_pri is not None else m.get("pri")
        return {
            "key": svc_id + ":" + n["key"],
            "nid": n["nid"],
            "svcId": svc_id,
            "svcName": svc_name,
            "pri": eff_pri if eff_pri is not None else (0 if (svc_id == "unknown" or svc_unassigned) else 3),
            "is_unassigned": bool(svc_unassigned),
            "site": ", ".join(n["sites"]) or "??", "sites": n["sites"],
            "name": n["name"],
            "ip": n["ip"],
            "status": n["status"],
            "raw_status": n["raw_status"],
            "managed": n["managed"],
            "unmanaged": bool(n.get("unmanaged")),
            "unmanage_from": n.get("unmanage_from"),
            "unmanage_until": n.get("unmanage_until"),
            "since": n["since"],
            "since_exact": bool(n.get("since_exact")),
            "down_since_src": n.get("down_since_src") or "",
            "mins_ago": n["mins_ago"],
            "rt": n["rt"],
            "loss": n["loss"],
            "why": n["why"],
            "vm": n["vm"],
            "is_vm": bool(n.get("is_vm")),
            "is_infra": bool(n.get("is_infra")),
            "host": n.get("host") or "",
            "model": n["model"],
            "naming": n.get("naming") or "legacy",
            "source_kind": m.get("source_kind") or "",
            "source_tag": m.get("source_tag") or "",
            "raw_group": (m.get("raw_name") or "") if m.get("source_kind") == "sw_group" else "",
            "service_host_glob": (m.get("raw_name") or "") if m.get("source_kind") == "service_hosts" else "",
            "node_type": m.get("node_type") or "",
            "valid_until": n.get("until"),
            "is_network": bool(n.get("is_network")),
            "network_class": n.get("network_class") or "",
            "network_reasons": list(n.get("network_reasons") or ()),
            "network_summary": n.get("network_summary") or "",
        }

    feed_stale = bool(cl["feed"].get("feed_stale", cl["feed"]["stale"] and not cl["feed"].get("mem_stale")))
    mem_stale = bool(cl["feed"].get("mem_stale"))

    def _counts_of(nlist):
        ev = evaluate_members(
            nlist, now,
            board_stale=feed_stale,
            incomplete=mem_stale,
            feed_valid_until=cl["feed"].get("valid_until"),
        )
        c = ev["counts"]
        return {"up": c["up"], "warn": c["warn"], "down": c["down"], "unmgd": c["unmgd"], "stale": c["stale"], "total": c["total"]}

    buckets = collections.OrderedDict()
    net_nodes = []
    maybe_nodes = []

    def _get_bucket(lbl, src, raw_name, pri=None, source_kind="", fixed_id=None):
        cf = lbl.casefold()
        if cf not in buckets:
            bid = fixed_id if fixed_id else svc_id_map[cf]
            buckets[cf] = {
                "id": bid,
                "name": lbl,
                "raw_name": raw_name,
                "source": src,
                "pri": pri if pri is not None else service_priority_of(lbl, raw_name, pri_map),
                "source_kind": source_kind,
                "nodes": [],
            }
        elif pri in (1, 2, 3) and buckets[cf]["id"] != "unknown" and buckets[cf]["source_kind"] != "unassigned":
            cur_p = buckets[cf]["pri"]
            if cur_p not in (1, 2, 3) or pri < cur_p:
                buckets[cf]["pri"] = pri
        return buckets[cf]

    srv_unique = []
    for n in nodes:
        if n["is_network"]:
            net_nodes.append(_node_dict(n, "net", "Network equipment"))
            continue
        if n.get("maybe_network"):
            svc_lbl = n["services"][0][0] if n.get("services") else "Service Unknown"
            maybe_nodes.append({
                "nid": n["nid"],
                "name": n["name"],
                "ip": n["ip"],
                "site": ", ".join(n["sites"]) or "??", "sites": n["sites"],
                "status": n["status"],
                "svc": svc_lbl,
                "device_class": n.get("network_class") or "Other network",
                "score": n.get("network_score") or 0,
                "reasons": list(n.get("network_reasons") or ()),
                "summary": n.get("network_summary") or "",
            })
        if n["services"]:
            srv_unique.append(n)
            metas = n.get("service_meta") or []
            for idx_s, (lbl, src, raw_name) in enumerate(n["services"]):
                meta = metas[idx_s] if idx_s < len(metas) else {}
                b = _get_bucket(lbl, src, raw_name, pri=meta.get("pri"), source_kind=meta.get("source_kind") or "")
                b["nodes"].append(_node_dict(
                    n, b["id"], b["name"], meta=meta,
                    svc_pri=b["pri"],
                    svc_unassigned=(b["source_kind"] == "unassigned" or b["name"].startswith("Unassigned (")),
                ))
        else:
            srv_unique.append(n)
            b = _get_bucket("Service Unknown", "No matching group or property", "", pri=0, source_kind="unknown", fixed_id="unknown")
            b["nodes"].append(_node_dict(n, "unknown", "Service Unknown", svc_pri=0))

    services = []
    for b in buckets.values():
        for nd in b["nodes"]:
            nd["pri"] = b["pri"]
        b["nodes"].sort(key=lambda x: (rank_node.get(x["status"], 9), -(x["mins_ago"] or 0), x["name"].casefold()))
        c = _counts_of(b["nodes"])
        svc_sites = order_sites({site for x in b["nodes"] for site in x["sites"]}, site_order)
        sw_grp_n = sum(1 for x in b["nodes"] if x.get("source_kind") == "sw_group")
        name_pref_n = sum(1 for x in b["nodes"] if x.get("source_kind") == "name")
        host_glob_n = sum(1 for x in b["nodes"] if x.get("source_kind") == "service_hosts")
        unass_n = sum(1 for x in b["nodes"] if x.get("source_kind") == "unassigned")
        vm_n = sum(1 for x in b["nodes"] if x.get("is_vm"))
        services.append({
            "id": b["id"],
            "name": b["name"],
            "raw_name": b["raw_name"],
            "source": b["source"],
            "source_kind": b["source_kind"],
            "is_unassigned": b["source_kind"] == "unassigned" or b["name"].startswith("Unassigned ("),
            "pri": b["pri"],
            "sites": svc_sites,
            "sw_group_count": sw_grp_n,
            "name_prefix_count": name_pref_n,
            "service_hosts_count": host_glob_n,
            "unassigned_count": unass_n,
            "vm_count": vm_n,
            "counts": c,
            "nodes": b["nodes"],
        })

    def _svc_pri_rank(pri, is_unassigned, is_unknown):
        if is_unknown:
            return 4
        if is_unassigned:
            return 3
        return {1: 0, 2: 1, 3: 2}.get(pri, 2)

    services.sort(key=lambda s: (
        _svc_pri_rank(s["pri"], s["is_unassigned"], s["id"] == "unknown" or s["name"] == "Service Unknown"),
        0 if s["counts"]["down"] > 0 else (1 if s["counts"]["warn"] > 0 else (2 if s["counts"].get("stale", 0) > 0 else 3)),
        -s["counts"]["down"],
        -s["counts"]["warn"],
        -s["counts"].get("stale", 0),
        s["name"].casefold(),
    ))

    net_nodes.sort(key=lambda x: (rank_node.get(x["status"], 9), -(x["mins_ago"] or 0), x["name"].casefold()))
    net_classes = _group_network_classes(
        net_nodes, now,
        feed_stale=feed_stale,
        mem_stale=mem_stale,
        feed_valid_until=cl["feed"].get("valid_until"),
    )
    maybe_nodes.sort(key=lambda x: (-(x.get("score") or 0), x["name"].casefold()))
    net_counts = _counts_of(net_nodes)
    summary_counts = _counts_of(srv_unique)
    down_count = sum(1 for n in nodes if n["managed"] and (n["status"] == "down" or (cl["feed"]["stale"] and n["raw_status"] == "down")))

    return {
        "v": 1,
        "now": now,
        "zone": zone,
        "title": title or "Operations",
        "enclave": enclave,
        "tile_shape": o["tile_shape"],
        "site_order": site_order,
        "feed": cl["feed"],
        "incomplete": cl["incomplete"],
        "source_rules": cl["source_rules"],
        "warnings": cl["warnings"],
        "summary": summary_counts,
        "down_count": down_count,
        "services": services,
        "network": {
            "id": "net",
            "name": "Network equipment",
            "source": "Classified by SolarWinds, vCenter & AD (collapsed by default)",
            "counts": net_counts,
            "classes": net_classes,
            "nodes": net_nodes,
            "maybe_network": maybe_nodes,
        },
        "maybe_network": maybe_nodes,
    }


def build_lights_grid(result, fleet, health, o, now):
    """Legacy ?style=lights 5-area overview grid (ANCC Lights matrix replaced by build_ops_board in 1.149.0)."""
    del fleet
    feeds = result.get("feeds") or {}
    conds = [c for c in (result.get("conds") or []) if isinstance(c, dict) and c.get("end") is None]
    areas_by = {a["id"]: a for a in (result.get("areas") or []) if isinstance(a, dict) and a.get("id")}
    site_map = collections.OrderedDict()
    for s in (result.get("sites") or []):
        if isinstance(s, dict) and s.get("id"):
            site_map[s["id"]] = s.get("place") or place_of(s["id"], o)
    if isinstance(health, dict):
        for s in (health.get("sites") or []):
            sid = s.get("id") if isinstance(s, dict) else str(s or "")
            if sid and sid not in site_map:
                site_map[sid] = (s.get("place") if isinstance(s, dict) else "") or place_of(sid, o)
    sites = [{"id": k, "place": v} for k, v in sorted(site_map.items())]
    vm_hosts = (result.get("vmware") or {}).get("hosts") or []
    vm_sites = {(h.get("site") or "") for h in vm_hosts if h.get("site")}
    vm_hosts_by_site = collections.defaultdict(list)
    for h in vm_hosts:
        if h.get("site"):
            vm_hosts_by_site[str(h["site"]).upper()].append(h)
    ds_by_site = collections.defaultdict(list)
    for d in ((result.get("storage") or {}).get("ds") or []):
        dsid = str(d.get("site") or _node_site(d.get("n") or "", o) or "").upper()
        if dsid and isinstance(d.get("v"), (int, float)):
            ds_by_site[dsid].append(float(d["v"]))
    fleet_sites = {}

    late_s, stale_s = result.get("late") or LATE_S, result.get("stale") or STALE_S
    svc_feeds = {
        "storage": [k for k in feeds if k.startswith("ontap:") or k == "netapp-run"],
        "vmware": [k for k in feeds if k.startswith("vc:")],
        "network": ["sw:health"] if "sw:health" in feeds else [],
        "ad": ["ad:db"] if "ad:db" in feeds else [],
        "monitor": ["sw:fleet"] if "sw:fleet" in feeds else [],
    }
    health_incomplete = bool(isinstance(health, dict) and (health.get("incomplete") or []))
    area_complete = {
        "storage": bool((areas_by.get("storage") or {}).get("complete")) and all(k in feeds for k in ((areas_by.get("storage") or {}).get("feeds") or [])),
        "vmware": bool((areas_by.get("vmware") or {}).get("complete")) and all(k in feeds for k in ((areas_by.get("vmware") or {}).get("feeds") or [])),
        "network": bool(isinstance(health, dict) and ("sw:health" in feeds) and not health_incomplete),
        "ad": bool(isinstance(health, dict) and ("ad:db" in feeds) and not health_incomplete),
        "monitor": False,
    }
    rows = []
    for svc in LIGHTS_SERVICES:
        sid_key = svc["id"]
        fv, fwhy = _feed_verdict(feeds, svc_feeds[sid_key], late_s, stale_s, now)
        complete = area_complete[sid_key]
        cells = {}
        crit_n = warn_n = stale_n = ok_n = 0
        for s in sites:
            site_id = s["id"]
            site_up = site_id.upper()
            rel = [c for c in conds if _svc_cond_match(c, sid_key)
                   and (str(c.get("site") or "").upper() == site_up or (not c.get("site") and _node_site(c.get("obj") or "", o) == site_up))]
            crits = [c for c in rel if c.get("sev") == "crit"]
            warns = [c for c in rel if c.get("sev") == "warn"]
            total_n = up_n = 0
            if sid_key == "vmware":
                vh = vm_hosts_by_site.get(site_up, [])
                total_n = len(vh)
                up_n = sum(1 for h in vh if h.get("st") != "crit")
            elif sid_key == "monitor":
                fr = fleet_sites.get(site_id, [])
                total_n = len(fr)
                up_n = sum(1 for r in fr if r[18] != "down")
                if not rel and fr:
                    fdowns = [r for r in fr if r[18] == "down"]
                    fwarns = [r for r in fr if r[18] == "warn"]
                    if fdowns:
                        crits = [{"t": "%d node(s) down (%s)" % (len(fdowns), ", ".join(r[1] for r in fdowns[:3]))}]
                    elif fwarns:
                        warns = [{"t": "%d node(s) warning (%s)" % (len(fwarns), ", ".join(r[1] for r in fwarns[:3]))}]
            open_ref = ("c:" + str(crits[0]["id"])) if (crits and crits[0].get("id")) else (("c:" + str(warns[0]["id"])) if (warns and warns[0].get("id")) else "")
            if crits:
                st, detail = "crit", str(crits[0].get("t") or "")
                crit_n += 1
            elif warns:
                st, detail = "warn", str(warns[0].get("t") or "")
                warn_n += 1
            elif fv != "ok" or not complete or any(c.get("last_known") for c in rel):
                st, detail = "stale", (fwhy or "not read")
                stale_n += 1
            elif sid_key == "vmware" and vm_sites and site_id not in vm_sites:
                st, detail = "off", "no ESXi host at site"
            else:
                st, detail = "ok", "current"
                ok_n += 1

            site_max_pct = max(ds_by_site.get(site_up, []), default=None)
            if st == "stale":
                ratio = ("?/%d" % total_n) if total_n else "?"
                note = fwhy or "not read"
            elif st == "off":
                ratio, note = "-", "no hosts"
            elif sid_key in ("vmware", "monitor") and total_n:
                ratio = "%d/%d" % (up_n, total_n)
                note = str((crits or warns)[0].get("obj") or (crits or warns)[0].get("t") or "") if (crits or warns) else "all up"
            elif sid_key == "storage" and site_max_pct is not None:
                ratio = "%.0f%%" % site_max_pct
                note = str((crits or warns)[0].get("obj") or (crits or warns)[0].get("t") or "") if (crits or warns) else "within limit"
            elif crits:
                ratio = "%d crit" % len(crits)
                note = str(crits[0].get("obj") or crits[0].get("t") or "")
            elif warns:
                ratio = "%d warn" % len(warns)
                note = str(warns[0].get("obj") or warns[0].get("t") or "")
            else:
                ratio, note = "OK", "all ok"

            cells[site_id] = {
                "state": st, "label": ratio, "ratio": ratio, "note": note, "detail": detail,
                "count": len(crits) + len(warns), "open_ref": open_ref,
                "counts": {"crit": len(crits), "warn": len(warns), "total": total_n, "up": up_n},
            }
        row_state = "crit" if crit_n else "warn" if warn_n else "stale" if (stale_n or fv != "ok" or not complete) else ("ok" if ok_n else "stale")
        rows.append({"id": sid_key, "name": svc["name"], "sub": svc.get("sub") or "", "view": svc["view"], "state": row_state,
                     "feed_state": fv, "why": fwhy, "cells": cells,
                     "counts": {"crit": crit_n, "warn": warn_n, "stale": stale_n, "ok": ok_n}})
    for s in sites:
        sid = s["id"]
        cstates = [r["cells"][sid]["state"] for r in rows if sid in r["cells"] and r["cells"][sid]["state"] != "off"]
        s["status"] = "crit" if "crit" in cstates else "warn" if "warn" in cstates else "stale" if ("stale" in cstates or not cstates) else "ok"
    return {"services": rows, "sites": sites}


def area_code_of(site_code, area_mode="country"):
    """Map a site code (e.g. xa01, xa01) to Ops board area code ('DE'/'XA' in country mode, 'XA01' in site mode, or '??')."""
    sc = str(site_code or "").strip()
    if not sc or sc == "??":
        return "??"
    if str(area_mode or "country").strip().lower() == "site":
        return sc.upper()
    m = re.match(r"^([A-Za-z]{2})", sc)
    return m.group(1).upper() if m else "??"


def order_areas(areas, site_order=None, area_mode="country"):
    """Sort Ops board area columns using portal_wall_site_order prefix match, then A-Z, then '??' last."""
    order = list(DEFAULT_SITE_ORDER) if site_order is None else parse_site_order(site_order)
    mode = str(area_mode or "country").strip().lower()

    def _key(code):
        sc = str(code or "").strip()
        low = sc.lower()
        if not low or low == "??":
            return (2, 0, "??")
        for idx, pref in enumerate(order):
            if low == pref or low.startswith(pref) or (mode == "country" and len(low) == 2 and pref.startswith(low)):
                return (0, idx, low)
        return (1, 0, low)

    seen = {}
    for c in areas or ():
        s = str(c or "").strip()
        if not s:
            continue
        cf = s.casefold()
        if cf not in seen:
            seen[cf] = s
    return sorted(seen.values(), key=_key)


def _fmt_zulu(ts, with_sec=False):
    if ts is None:
        return ""
    try:
        dt = datetime.datetime.fromtimestamp(float(ts), datetime.timezone.utc)
        return dt.strftime("%Y-%m-%d %H:%M:%SZ" if with_sec else "%Y-%m-%d %H:%MZ")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def build_ops_board(fleet, opts, now, enclave="", title="", zone="UTC", context=None):
    """1.149.0: Build /api/wall/ops-board JSON for ANCC Ops board view."""
    o = opts_of(opts)
    if isinstance(opts, dict) and "vm_exclude" in opts and opts["vm_exclude"] is not None:
        o["vm_exclude"] = opts["vm_exclude"]
    area_mode = o["ops_board_area"]
    owner_prop = o["ops_board_owner_property"]
    cl = classify_fleet_nodes(fleet if isinstance(fleet, dict) else {}, o, now, context=context)
    nodes = cl["nodes"]
    pri_map = cl["pri_map"]
    site_order = cl["site_order"]
    board_stale = cl["feed"]["stale"]
    feed_stale = bool(cl["feed"].get("feed_stale", board_stale and not cl["feed"].get("mem_stale")))
    mem_stale = bool(cl["feed"].get("mem_stale"))
    feed_valid_until = cl["feed"].get("valid_until")
    mem_valid_until = cl["feed"].get("mem_valid_until")
    rank_node = {"down": 0, "warn": 1, "stale": 2, "up": 3, "unmgd": 4}
    node_props = (fleet or {}).get("node_props") or {}

    for n in nodes:
        np_entry = node_props.get(n["nid"]) or {}
        n["owner"] = str(np_entry.get("owner") or "") if owner_prop else ""

    svc_nodes = [n for n in nodes if not n["is_network"]]
    svc_id_map = _service_id_map(nodes)

    area_set = set()
    for n in svc_nodes:
        n_areas = []
        seen_a = set()
        for sc in (n.get("sites") or ["??"]):
            ac = area_code_of(sc, area_mode)
            if ac not in seen_a:
                seen_a.add(ac)
                n_areas.append(ac)
            area_set.add(ac)
        n["areas"] = n_areas or ["??"]
    areas_order = order_areas(area_set, site_order, area_mode)

    svc_meta = collections.OrderedDict()
    cell_nodes = collections.defaultdict(list)
    by_nid = {}
    by_name_cf = {}

    def _ensure_svc(lbl, raw_name, src, pri=None, source_kind="", fixed_id=None):
        cf = lbl.casefold()
        sid = fixed_id if fixed_id else svc_id_map[cf]
        is_unass = source_kind == "unassigned" or lbl.startswith("Unassigned (")
        is_unk = sid == "unknown" or lbl == "Service Unknown"
        raw_pri = pri if pri is not None else service_priority_of(lbl, raw_name, pri_map)
        eff_pri = 4 if (is_unass or is_unk or raw_pri not in (1, 2, 3)) else raw_pri
        if cf not in svc_meta:
            svc_meta[cf] = {
                "id": sid,
                "name": lbl,
                "raw_name": raw_name,
                "src": src,
                "source_kind": source_kind,
                "pri": eff_pri,
                "is_unassigned": is_unass,
                "is_unknown": is_unk,
            }
        else:
            svc_meta[cf]["pri"] = min(svc_meta[cf]["pri"], eff_pri)
        return svc_meta[cf]

    for n in nodes:
        nid_s = str(n["nid"])
        by_nid[nid_s] = n
        nm_cf = str(n["name"] or "").strip().casefold()
        if nm_cf:
            by_name_cf[nm_cf] = n
            by_name_cf.setdefault(nm_cf.split(".", 1)[0], n)

    for n in svc_nodes:
        metas = n.get("service_meta") or []
        if n["services"]:
            for idx_s, (lbl, src, raw_name) in enumerate(n["services"]):
                m = metas[idx_s] if idx_s < len(metas) else {}
                meta = _ensure_svc(lbl, raw_name, src, pri=m.get("pri"), source_kind=m.get("source_kind") or "")
                for ac in n["areas"]:
                    cell_nodes[(meta["id"], ac)].append(n)
        else:
            meta = _ensure_svc("Service Unknown", "", "No matching group or property", pri=4, source_kind="unknown", fixed_id="unknown")
            for ac in n["areas"]:
                cell_nodes[(meta["id"], ac)].append(n)

    def _node_summary(x, area_code, svc_name, svc_id, svc_pri):
        meta = next((m for m in x["service_meta"] if m["name"].casefold() == svc_name.casefold()), {})
        return {
            "nid": x["nid"],
            "name": x["name"],
            "ip": x["ip"],
            "site": x["sites"][0] if x.get("sites") else "??",
            "area": area_code,
            "svc": svc_name,
            "svcId": svc_id,
            "pri": svc_pri,
            "source_kind": meta.get("source_kind") or "",
            "source_tag": meta.get("source_tag") or "",
            "service_host_glob": meta.get("raw_name") if meta.get("source_kind") == "service_hosts" else "",
            "owner": x.get("owner") or "",
            "status": x["status"],
            "raw_status": x["raw_status"],
            "managed": x["managed"],
            "unmanaged": bool(x.get("unmanaged")),
            "unmanage_from": x.get("unmanage_from"),
            "unmanage_until": x.get("unmanage_until"),
            "since": x["since"],
            "since_exact": bool(x.get("since_exact")),
            "down_since_src": x.get("down_since_src") or "",
            "mins_ago": x["mins_ago"],
            "rt": x["rt"],
            "loss": x["loss"],
            "why": x["why"],
            "vm": x["vm"],
            "model": x["model"],
            "valid_until": x.get("until"),
            "is_network": bool(x.get("is_network")),
            "network_class": x.get("network_class") or "",
            "network_reasons": list(x.get("network_reasons") or ()),
            "network_summary": x.get("network_summary") or "",
        }

    area_worst = {ac: "blank" for ac in areas_order}
    area_worst_rank = {ac: 9 for ac in areas_order}
    st_rank = {"down": 0, "warn": 1, "stale": 2, "gray": 3, "unmgd": 3, "up": 4, "blank": 9}
    rows = []
    for s in svc_meta.values():
        cells = {}
        svc_counts = {"up": 0, "warn": 0, "down": 0, "stale": 0, "unmgd": 0, "total": 0}
        for ac in areas_order:
            nlist = cell_nodes.get((s["id"], ac))
            if not nlist:
                cells[ac] = None
                continue
            nlist_sorted = sorted(nlist, key=lambda x: (rank_node.get(x["status"], 9), -(x["mins_ago"] or 0), x["name"].casefold()))
            ev = evaluate_members(
                nlist_sorted, now,
                board_stale=feed_stale,
                incomplete=mem_stale,
                feed_valid_until=feed_valid_until,
            )
            cst = ev["status"]
            cnt = {
                "up": ev["counts"]["up"],
                "warn": ev["counts"]["warn"],
                "down": ev["counts"]["down"],
                "gray": ev["counts"]["gray"],
                "unmgd": ev["counts"]["unmgd"],
                "stale": ev["counts"]["stale"],
                "total": ev["counts"]["total"],
            }
            for k in ("up", "warn", "down", "stale", "unmgd", "total"):
                svc_counts[k] += cnt[k]
            if st_rank.get(cst, 9) < area_worst_rank[ac]:
                area_worst_rank[ac] = st_rank.get(cst, 9)
                area_worst[ac] = cst
            extra_members = [[x["status"], x.get("until")] for x in nlist_sorted[80:]] if len(nlist_sorted) > 80 else []
            cell_valid_until = ev["valid_until"]
            if cst == "up" and mem_valid_until is not None:
                cell_valid_until = min(cell_valid_until, mem_valid_until) if cell_valid_until is not None else mem_valid_until
            cell_next_change = ev["next_change_at"]
            if mem_valid_until is not None and mem_valid_until > float(now):
                cell_next_change = min(cell_next_change, mem_valid_until) if cell_next_change is not None else mem_valid_until
            cell_obj = {
                "status": cst,
                "valid_until": cell_valid_until,
                "next_change_at": cell_next_change,
                "counts": cnt,
                "nodes": [_node_summary(x, ac, s["name"], s["id"], s["pri"]) for x in nlist_sorted[:80]],
                "more": max(0, len(nlist_sorted) - 80),
            }
            if extra_members:
                cell_obj["extra_members"] = extra_members
            cells[ac] = cell_obj
        worst_row = ("down" if svc_counts["down"] > 0 else ("warn" if svc_counts["warn"] > 0
                     else ("stale" if svc_counts["stale"] > 0 else ("unmgd" if svc_counts["unmgd"] > 0 else "up"))))
        rows.append({
            "id": s["id"],
            "name": s["name"],
            "pri": s["pri"],
            "is_unassigned": s["is_unassigned"],
            "is_unknown": s["is_unknown"],
            "worst": worst_row,
            "counts": svc_counts,
            "total": svc_counts["total"],
            "cells": cells,
        })

    rows.sort(key=lambda r: (
        r["pri"],
        1 if r["is_unassigned"] else (2 if r["is_unknown"] else 0),
        r["name"].casefold(),
    ))

    # Alerts (optional SWIS read)
    raw_alerts = (fleet or {}).get("alerts") if isinstance(fleet, dict) else None
    alerts_why = str((fleet or {}).get("alerts_why") or "") if isinstance(fleet, dict) else "SolarWinds feed not available"
    if raw_alerts is None:
        alerts_status = {"read": False, "why": alerts_why or "SolarWinds alerts not read"}
        alerts_out = {"node_down": [], "other": [], "acknowledged": []}
    else:
        alerts_status = {"read": True, "why": ""}
        a_down, a_other, a_ack = [], [], []
        for a in raw_alerts:
            if not isinstance(a, dict):
                continue
            nid_a = str(a.get("node_id") or "").strip()
            ncap = str(a.get("node_caption") or a.get("entity_caption") or "").strip()
            mnode = by_nid.get(nid_a) or by_name_cf.get(ncap.casefold()) or by_name_cf.get(ncap.casefold().split(".", 1)[0])
            svc_lbl = ""
            svc_id_a = ""
            svc_pri_a = 4
            area_a = "??"
            owner_a = ""
            node_st = ""
            node_raw_st = ""
            if mnode:
                node_st = mnode.get("status") or ""
                node_raw_st = mnode.get("raw_status") or ""
                area_a = area_code_of(mnode["sites"][0] if mnode.get("sites") else "??", area_mode)
                owner_a = mnode.get("owner") or ""
                if mnode.get("services"):
                    svc_lbl = mnode["services"][0][0]
                    cf_l = svc_lbl.casefold()
                    if cf_l in svc_meta:
                        svc_id_a = svc_meta[cf_l]["id"]
                        svc_pri_a = svc_meta[cf_l]["pri"]
                elif not mnode.get("is_network"):
                    svc_lbl = "Service Unknown"
                    svc_id_a = "unknown"
            trig_ts = _to_ts(a.get("triggered_at"))
            mins_in_state = max(0, int((float(now) - trig_ts) // 60)) if trig_ts is not None else None
            entry = {
                "id": a.get("id"),
                "node": (mnode["name"] if mnode else ncap) or "Unknown node",
                "nid": nid_a or (mnode["nid"] if mnode else ""),
                "service": svc_lbl or ("Network equipment" if (mnode and mnode.get("is_network")) else "Unassigned"),
                "svcId": svc_id_a or ("net" if (mnode and mnode.get("is_network")) else ""),
                "is_network": bool(mnode and mnode.get("is_network")),
                "network_class": (mnode.get("network_class") or "") if mnode else "",
                "network_summary": (mnode.get("network_summary") or "") if mnode else "",
                "pri": svc_pri_a,
                "area": area_a,
                "message": str(a.get("message") or a.get("alert_name") or "Alert active"),
                "triggered_at": trig_ts,
                "triggered_zulu": _fmt_zulu(trig_ts) or str(a.get("triggered_raw") or ""),
                "owner": owner_a if owner_prop else "",
                "mins": mins_in_state,
                "acknowledged": bool(a.get("acknowledged")),
                "status": node_st or "unknown",
                "entity_type": str(a.get("entity_type") or ""),
            }
            is_node_entity = str(a.get("entity_type") or "").strip().lower() == "orion.nodes"
            is_down_node = (node_st == "down") or (node_raw_st == "down")
            if entry["acknowledged"]:
                a_ack.append(entry)
            elif is_node_entity and is_down_node:
                a_down.append(entry)
            else:
                a_other.append(entry)
        for lst in (a_down, a_other, a_ack):
            lst.sort(key=lambda x: (-(x["mins"] if x["mins"] is not None else -1), x["node"].casefold()))
        alerts_out = {"node_down": a_down, "other": a_other, "acknowledged": a_ack}

    # Device Temperatures (optional SWIS read)
    raw_temps = (fleet or {}).get("temps") if isinstance(fleet, dict) else None
    temps_why = str((fleet or {}).get("temps_why") or "") if isinstance(fleet, dict) else "SolarWinds feed not available"
    if raw_temps is None:
        temps_status = {"read": False, "why": temps_why or "SolarWinds temperatures not read"}
        temps_out = []
    else:
        temps_status = {"read": True, "why": ""}
        temps_out = []
        for t in raw_temps:
            if not isinstance(t, dict):
                continue
            nid_t = str(t.get("node_id") or "").strip()
            mnode = by_nid.get(nid_t)
            area_t = area_code_of(mnode["sites"][0] if (mnode and mnode.get("sites")) else "??", area_mode) if mnode else "??"
            svc_t = mnode["services"][0][0] if (mnode and mnode.get("services")) else ""
            temps_out.append({
                "nid": nid_t,
                "name": mnode["name"] if mnode else (str(t.get("name") or "") or ("Node " + nid_t)),
                "service": svc_t,
                "area": area_t,
                "owner": (mnode.get("owner") or "") if (mnode and owner_prop) else "",
                "min": t.get("min"),
                "avg": t.get("avg"),
                "max": t.get("max"),
                "unit": str(t.get("unit") or "°C"),
                "status": str(t.get("status") or "up"),
                "sensor_count": int(t.get("sensor_count") or 1),
            })
        temps_out.sort(key=lambda x: (-(x["max"] if isinstance(x["max"], (int, float)) else -999), x["name"].casefold()))

    # Flat node list for "View Nodes" + unique owner filter list
    nodes_out = []
    owners_set = set()
    for n in sorted(svc_nodes, key=lambda x: (rank_node.get(x["status"], 9), -(x["mins_ago"] or 0), x["name"].casefold())):
        own = n.get("owner") or ""
        if owner_prop and own:
            owners_set.add(own)
        svc_lbl = n["services"][0][0] if n.get("services") else "Service Unknown"
        svc_id_n = svc_meta[svc_lbl.casefold()]["id"] if svc_lbl.casefold() in svc_meta else "unknown"
        svc_pri_n = svc_meta[svc_lbl.casefold()]["pri"] if svc_lbl.casefold() in svc_meta else 4
        nodes_out.append(_node_summary(n, n["areas"][0], svc_lbl, svc_id_n, svc_pri_n))

    areas_out = [{"code": ac, "worst": area_worst[ac]} for ac in areas_order]
    svc_ev = evaluate_members(
        svc_nodes, now,
        board_stale=feed_stale,
        incomplete=mem_stale,
        feed_valid_until=feed_valid_until,
    )
    sc_tot = svc_ev["counts"]
    summary_out = {
        "total": sc_tot["total"],
        "up": sc_tot["up"],
        "warn": sc_tot["warn"],
        "down": sc_tot["down"],
        "stale": sc_tot["stale"],
        "unmgd": sc_tot["unmgd"],
        "not_up": sc_tot["down"] + sc_tot["warn"] + sc_tot["stale"] + sc_tot["unmgd"],
        "last_down": sc_tot.get("last_down", 0),
    }
    net_only = sorted(
        [n for n in nodes if n["is_network"]],
        key=lambda x: (rank_node.get(x["status"], 9), -(x["mins_ago"] or 0), x["name"].casefold()),
    )
    net_ev = evaluate_members(
        net_only, now,
        board_stale=feed_stale,
        incomplete=mem_stale,
        feed_valid_until=feed_valid_until,
    )
    net_w = net_ev["worst"] if (net_ev["worst"] and net_ev["worst"]["status"] in ("down", "warn", "stale")) else None
    net_valid_until = net_ev["valid_until"]
    if net_ev["status"] == "up" and mem_valid_until is not None:
        net_valid_until = min(net_valid_until, mem_valid_until) if net_valid_until is not None else mem_valid_until
    net_node_summaries = [
        _node_summary(
            x,
            area_code_of(x["sites"][0] if x.get("sites") else "??", area_mode),
            "Network equipment",
            "net",
            4,
        )
        for x in net_only
    ]
    net_classes = _group_network_classes(
        net_node_summaries, now,
        feed_stale=feed_stale,
        mem_stale=mem_stale,
        feed_valid_until=feed_valid_until,
    )
    maybe_net_ob = []
    for n in svc_nodes:
        if n.get("maybe_network"):
            svc_lbl = n["services"][0][0] if n.get("services") else "Service Unknown"
            maybe_net_ob.append({
                "nid": n["nid"],
                "name": n["name"],
                "ip": n["ip"],
                "site": n["sites"][0] if n.get("sites") else "??",
                "area": n["areas"][0] if n.get("areas") else "??",
                "status": n["status"],
                "svc": svc_lbl,
                "device_class": n.get("network_class") or "Other network",
                "score": n.get("network_score") or 0,
                "reasons": list(n.get("network_reasons") or ()),
                "summary": n.get("network_summary") or "",
            })
    maybe_net_ob.sort(key=lambda x: (-(x.get("score") or 0), x["name"].casefold()))
    net_summary = {
        "status": net_ev["status"],
        "total": net_ev["counts"]["total"],
        "up": net_ev["counts"]["up"],
        "down": net_ev["counts"]["down"],
        "warn": net_ev["counts"]["warn"],
        "unmgd": net_ev["counts"]["unmgd"],
        "stale": net_ev["counts"]["stale"],
        "valid_until": net_valid_until,
        "next_change_at": net_ev["next_change_at"],
        "nodes": [
            {"name": x["name"], "ip": x["ip"], "status": x["status"], "unmanaged": bool(x.get("unmanaged")),
             "why": x["why"], "mins_ago": x["mins_ago"], "valid_until": x.get("until"),
             "network_class": x.get("network_class") or "", "network_summary": x.get("network_summary") or ""}
            for x in net_only[:80]
        ],
        "worst": {
            "name": net_w["name"], "ip": net_w["ip"], "status": net_w["status"],
            "why": net_w["why"], "mins_ago": net_w["mins_ago"],
        } if net_w else None,
        "maybe_count": len(maybe_net_ob),
    }
    if len(net_only) > 80:
        net_summary["extra_members"] = [[x["status"], x.get("until")] for x in net_only[80:]]
    net_equipment = {
        "id": "net",
        "name": "Network equipment",
        "status": net_ev["status"],
        "valid_until": net_valid_until,
        "counts": {
            "up": net_ev["counts"]["up"],
            "warn": net_ev["counts"]["warn"],
            "down": net_ev["counts"]["down"],
            "stale": net_ev["counts"]["stale"],
            "unmgd": net_ev["counts"]["unmgd"],
            "total": net_ev["counts"]["total"],
        },
        "classes": net_classes,
        "nodes": net_node_summaries,
        "maybe_network": maybe_net_ob,
    }
    sw_asof = cl["feed"].get("asof")
    return {
        "v": 1,
        "now": now,
        "zone": zone,
        "title": title or "Operations",
        "enclave": enclave,
        "updated_zulu": _fmt_zulu(sw_asof if sw_asof is not None else now, with_sec=True),
        "area_mode": area_mode,
        "owner_property": owner_prop,
        "site_order": site_order,
        "feed": cl["feed"],
        "incomplete": cl["incomplete"],
        "warnings": cl["warnings"],
        "summary": summary_out,
        "network_summary": net_summary,
        "network_equipment": net_equipment,
        "maybe_network": maybe_net_ob,
        "areas": areas_out,
        "rows": rows,
        "alerts": alerts_out,
        "alerts_status": alerts_status,
        "temperatures": temps_out,
        "temperatures_status": temps_status,
        "owners": sorted(owners_set, key=lambda s: s.casefold()) if owner_prop else [],
        "nodes": nodes_out,
    }


def build_down_summary(result, fleet, health, now, o=None, context=None):
    """1.144.0 / 1.147.0 / 1.149.0: Combine all currently down nodes + ESXi affected VMs for persistent ANCC 'Report nodes down (n)' button."""
    esxi_hosts = ((result.get("cards") or {}).get("esxi") or {}).get("hosts") or []
    esxi_by_name = {}
    esxi_by_ip = {}
    for h in esxi_hosts:
        nm = str(h.get("name") or "").strip().casefold()
        ip_k = str(h.get("ip") or "").strip().casefold()
        if nm:
            esxi_by_name[nm] = h
        if ip_k:
            esxi_by_ip[ip_k] = h
    nodes_out, seen_names, seen_ips = [], set(), set()

    def _mark_seen(name_str, ip_str=""):
        nk = str(name_str or "").strip().casefold()
        ik = str(ip_str or "").strip().casefold()
        if nk:
            seen_names.add(nk)
        if ik:
            seen_ips.add(ik)

    def _is_seen(name_str, ip_str=""):
        nk = str(name_str or "").strip().casefold()
        ik = str(ip_str or "").strip().casefold()
        return (nk and nk in seen_names) or (ik and ik in seen_ips)

    if isinstance(fleet, dict):
        cl_by_nid = {}
        try:
            cl = classify_fleet_nodes(fleet, o or {}, now, context=context)
            for cn in cl["nodes"]:
                cl_by_nid[cn["nid"]] = cn
        except Exception:  # pylint: disable=broad-except
            cl_by_nid = {}
        gnames = fleet.get("groups") or []
        for r in (fleet.get("nodes") or []):
            if not isinstance(r, (list, tuple)) or len(r) < 19 or "v" in str(r[12]) or r[18] != "down":
                continue
            row_until = r[19] if len(r) > 19 else None
            if row_until is not None and float(now) >= float(row_until):
                continue
            name = str(r[1] or "")
            ip_s = str(r[2] or "")
            key = name.strip().casefold()
            ip_k = ip_s.strip().casefold()
            eh = esxi_by_name.get(key) or (esxi_by_ip.get(ip_k) if ip_k else None)
            eh_name = str(eh.get("name") or "") if eh else ""
            eh_ip = str(eh.get("ip") or "") if eh else ""
            if _is_seen(name, ip_s) or (eh and _is_seen(eh_name, eh_ip)):
                continue
            _mark_seen(name, ip_s)
            if eh:
                _mark_seen(eh_name, eh_ip)
            gi = r[0]
            gname = gnames[gi][0] if isinstance(gi, int) and 0 <= gi < len(gnames) and gnames[gi][1] in ("g", "c") else ""
            nid = str(r[13] if len(r) > 13 and r[13] is not None else r[1] or "")
            cnode = cl_by_nid.get(nid)
            is_net_node = bool(cnode and cnode.get("is_network"))
            c_svc = "Network equipment" if is_net_node else (cnode["services"][0][0] if (cnode and cnode["services"]) else "")
            c_pri = (cnode["service_meta"][0].get("pri") if (cnode and cnode.get("service_meta")) else None)
            if c_pri is None:
                c_pri = 1 if eh else 3
            c_site = cnode["sites"][0] if (cnode and cnode["sites"] and cnode["sites"][0] != "??") else ""
            vms = list(eh.get("vms") or []) if eh else []
            entry_d = {
                "name": name, "ip": ip_s or eh_ip,
                "svc": c_svc or gname or (eh.get("svc") if eh else "") or "",
                "pri": c_pri,
                "site": c_site or (eh.get("site") if eh else "") or "",
                "since": r[6] or (eh.get("since") if eh else None),
                "kind": "esxi" if eh else ("network" if is_net_node else "node"),
                "affected_vms": [{"name": v.get("name") or "", "power": v.get("power") or "",
                                  "ha_restarted": bool(v.get("ha_restarted")), "ha_host": v.get("ha_host") or ""}
                                 for v in vms],
            }
            if is_net_node and cnode:
                entry_d["network_class"] = cnode.get("network_class") or ""
                entry_d["network_summary"] = cnode.get("network_summary") or ""
            nodes_out.append(entry_d)
    for h in esxi_hosts:
        name = str(h.get("name") or "")
        ip_s = str(h.get("ip") or "")
        if _is_seen(name, ip_s):
            continue
        _mark_seen(name, ip_s)
        vms = list(h.get("vms") or [])
        nodes_out.append({
            "name": name, "ip": ip_s, "svc": h.get("svc") or "Virtual Infrastructure",
            "pri": 1,
            "site": h.get("site") or "", "since": h.get("since"), "kind": "esxi",
            "affected_vms": [{"name": v.get("name") or "", "power": v.get("power") or "",
                              "ha_restarted": bool(v.get("ha_restarted")), "ha_host": v.get("ha_host") or ""}
                             for v in vms],
        })
    for c in (result.get("conds") or []):
        if not isinstance(c, dict) or c.get("end") is not None:
            continue
        cid = str(c.get("id") or "")
        kind = str(c.get("kind") or "")
        if cid.startswith("net:down:"):
            svc = "Network"
            c_pri = 2
            name = str(c.get("obj") or cid).strip()
        elif cid.startswith("ad:dc:"):
            svc = "Active Directory"
            c_pri = 1
            name = str(c.get("obj") or cid).strip()
        elif kind == "node" or cid.startswith("node:"):
            svc = "NetApp"
            c_pri = 1
            name = str(c.get("obj_name") or c.get("cluster") or cid.split(":", 1)[-1]).strip()
        else:
            continue
        if name and not _is_seen(name):
            _mark_seen(name)
            nodes_out.append({"name": name, "ip": "", "svc": svc, "pri": c_pri, "site": c.get("site") or "",
                              "since": c.get("start"), "kind": "node", "affected_vms": []})
    _ds_pri_rank = {1: 0, 2: 1, 3: 2, 0: 3}
    nodes_out.sort(key=lambda item: (
        _ds_pri_rank.get(item.get("pri"), 2),
        str(item.get("svc") or "").casefold(),
        str(item.get("name") or "").casefold(),
    ))
    total_vms = sum(len(n["affected_vms"]) for n in nodes_out)
    return {"count": len(nodes_out), "vms_affected": total_vms, "nodes": nodes_out}


# ---- 1.135.0: the areas in short, for the portal's looks (the Actions page's "Ops center" section) ---------------------------
# The same rule as the wall page (static/wall-page.js areaState / status): green only when every feed of the area is current
# (read OK, younger than LATE), its read whole and no condition open; a stale feed or a last-known condition is grey, never green.
def _feed_fresh(m, k, now):
    f = (m.get("feeds") or {}).get(k)
    if not isinstance(f, dict) or f.get("state") != "ok" or f.get("asof") is None:
        return "stale"
    late = f.get("late") if isinstance(f.get("late"), (int, float)) else (m.get("late") or LATE_S)
    stale = f.get("stale") if isinstance(f.get("stale"), (int, float)) else (m.get("stale") or STALE_S)
    return fstate(max(0.0, now - float(f["asof"])), {"late": late, "stale": stale})


def _home(k):
    return "vmware" if k.startswith("vc:") else "storage" if k.startswith("ontap:") else "ad" if k == "ad:db" else "health" if k == "sw:health" else ""


def _home_ok(m, k, now, by):
    a = _home(k)
    if not a:
        return True
    ar = by.get(a)
    if not ar or ar.get("complete") is not True or k not in (ar.get("feeds") or []):
        return False
    feeds = m.get("feeds") or {}
    return all(_feed_fresh(m, x, now) == "ok" for x in feeds if _home(x) == a) and \
        all(x in feeds for x in (ar.get("feeds") or []) if _home(x) == a)


def _status(m, st, k, now, by):
    """the wall's one rule for a value from feed k: stale feed -> stale; ok only when the feed is current and its area whole"""
    if not k:
        return "off" if st == "ok" else st
    fr = _feed_fresh(m, k, now)
    if fr == "stale":
        return "stale"
    if st == "ok" and (not isinstance(m.get("conds"), list) or fr != "ok" or not _home_ok(m, k, now, by)):
        return "stale"
    return st


def _cond_stale(m, c, now):
    return bool(c.get("last_known")) or bool(c.get("feed") and _feed_fresh(m, c["feed"], now) == "stale")


def _metric(label, obj, v, warn, crit, unit, feed, m, now, by):
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return None
    st = "crit" if crit is not None and v >= crit else "warn" if warn is not None and v >= warn else "ok"
    f = (m.get("feeds") or {}).get(feed) if feed else None
    return {"label": label, "obj": obj, "v": round(float(v), 1), "warn": warn, "crit": crit, "unit": unit, "feed": feed,
            "state": _status(m, st, feed, now, by), "asof": f.get("asof") if isinstance(f, dict) else None}


def summary(m, now):
    """the wall's model (build()) -> {"state", "areas": [{id, name, state, crit, warn, big, unit, note, metric, worst, asof, why}]}.
    No value is made up: an area not on the wall is "off" ("Not on the wall yet"); a metric only from what the model read."""
    areas = [a for a in (m.get("areas") or []) if isinstance(a, dict) and a.get("id")]
    by = dict((a.get("id"), a) for a in m.get("areas") or [] if isinstance(a, dict))
    conds = m.get("conds") if isinstance(m.get("conds"), list) else None
    th = m.get("thresholds") or {}
    rank = {"crit": 3, "warn": 2, "stale": 1, "ok": 0, "off": -1}
    out, overall = [], "off"
    for a in areas:
        aid = a.get("id")
        feeds = [k for k in (a.get("feeds") or []) if isinstance(k, str)]
        opened = [c for c in conds or [] if isinstance(c, dict) and c.get("end") is None and
                  (c.get("area") == aid or (aid == "health" and c.get("feed") in ("sw:health", "ad:db")))]
        cur = [c for c in opened if not _cond_stale(m, c, now)]
        n = {"crit": sum(1 for c in cur if c.get("sev") == "crit"), "warn": sum(1 for c in cur if c.get("sev") == "warn")}
        if not a.get("on") or not a.get("built"):
            st = "off"
        elif conds is None:
            st = "stale"
        elif n["crit"]:
            st = "crit"
        elif n["warn"]:
            st = "warn"
        elif any(_cond_stale(m, c, now) for c in opened) or not feeds or a.get("complete") is not True or \
                any(_feed_fresh(m, k, now) != "ok" or _status(m, "ok", k, now, by) != "ok" for k in feeds):
            st = "stale"
        else:
            st = "ok"
        asofs = [float((m.get("feeds") or {}).get(k, {}).get("asof")) for k in feeds
                 if isinstance((m.get("feeds") or {}).get(k), dict) and (m.get("feeds") or {})[k].get("asof") is not None]
        why = ""
        if st == "stale":
            bad = []
            for k in feeds:
                f = (m.get("feeds") or {}).get(k)
                if not isinstance(f, dict):
                    bad.append(k + ": source missing")
                elif f.get("state") != "ok":
                    bad.append("%s: %s" % (f.get("name") or k, f.get("why") or {"never": "not read yet", "auth": "login refused",
                                                                                     "error": "not answering", "paused": "login paused"}.get(f.get("state"), "not read")))
                elif _feed_fresh(m, k, now) != "ok":
                    bad.append(("%s: last read %d min ago" % (f.get("name") or k, int((now - float(f["asof"])) // 60))) if f.get("asof") is not None
                               else "%s: not read yet" % (f.get("name") or k))
            if not bad and a.get("complete") is not True:
                bad = list(a.get("incomplete") or [])[:2] or ["read not whole"]
            why = " · ".join(bad[:2])
        elif st == "off":
            why = a.get("not_on_wall") or "not on the wall yet."
        big = unit = note = ""
        metric = None
        if st != "off" and aid == "storage":
            st_ = m.get("storage") or {}
            ag = [x for x in st_.get("aggr") or [] if isinstance(x, dict) and isinstance(x.get("v"), (int, float))]
            aw, ac = (th.get("aggr") or [85, 97])[:2]
            dw, dc = (th.get("ds") or [85, 95])[:2]
            if ag:
                w_ = max(ag, key=lambda x: x["v"])
                metric = _metric("fullest aggregate", w_.get("n"), w_["v"], aw, ac, "%", w_.get("feed"), m, now, by)
            else:
                ds = [x for x in st_.get("ds") or [] if isinstance(x, dict) and isinstance(x.get("v"), (int, float)) and x.get("capacity_watched") is not False]
                if ds:
                    # an inaccessible datastore is critical whatever its fill (the wall's dsLevel): it is the one shown
                    bad = [x for x in ds if x.get("accessible") is False]
                    w_ = bad[0] if bad else max(ds, key=lambda x: x["v"])
                    metric = _metric("fullest datastore" if not bad else "datastore inaccessible", w_.get("n"), w_["v"], dw, dc, "%", w_.get("feed"), m, now, by)
                    if bad and metric:
                        metric["state"] = _status(m, "crit", w_.get("feed"), now, by)
                        metric["forced"] = "inaccessible (vCenter)"
            if metric:
                big, unit = _n(metric["v"]), "% used · " + str(metric["obj"] or "")
            nodes = st_.get("nodes") if isinstance(st_.get("nodes"), list) and len(st_.get("nodes")) == 2 else None
            note = ("%d of %d storage nodes up" % (nodes[0], nodes[1])) if nodes else ""
        elif st != "off" and aid == "vmware":
            vm = m.get("vmware") or {}
            cl = [x for x in vm.get("clusters") or [] if isinstance(x, dict)]
            up = sum(int(x.get("up") or 0) for x in cl)
            of = sum(int(x.get("of") or 0) for x in cl)
            if of:
                big, unit = "%d/%d" % (up, of), "hosts up"
            hw = (th.get("high") or [90, 15])[0]
            busy = [x for x in cl if isinstance(x.get("cpu"), (int, float))]
            if busy:
                w_ = max(busy, key=lambda x: x["cpu"])
                metric = _metric("busiest cluster CPU", w_.get("n"), w_["cpu"], hw, None, "%", w_.get("feed"), m, now, by)
            note = "%d VMs on %d hosts" % (sum(int(h.get("nvms") or 0) for h in vm.get("hosts") or [] if isinstance(h, dict)), of) if of else ""
        elif st != "off" and aid in ("health", "ad", "network"):
            # 1.138.0: summarize live Network & AD health KPIs on Actions Ops center strip
            hm = m.get("health") if isinstance(m.get("health"), dict) else {}
            kby = {k.get("id"): k for k in (hm.get("kpis") or []) if isinstance(k, dict)}
            if aid == "ad" and kby.get("ad"):
                big, unit, note = str(kby["ad"].get("value") or ""), "AD repl pairs", str(kby["ad"].get("sub") or "")
            elif aid == "network" and kby.get("nodes"):
                big, unit, note = str(kby["nodes"].get("value") or ""), "nodes up", str(kby["nodes"].get("sub") or "")
            elif aid == "health" and kby.get("conds"):
                big, unit, note = str(kby["conds"].get("value") or ""), "wall conditions", str(kby["conds"].get("sub") or "")
        worst = sorted(cur, key=lambda c: (-rank.get(c.get("sev"), 0), c.get("start") or 0))[:3]
        # until when the page may show this as it is, on its own clock (the wall's rule, between two reads): OK until the oldest
        # source of the area passes LATE; a current condition until its own source passes STALE (a condition with no feed of its
        # own - a vCenter or cluster not answering - stays until the next read says otherwise)
        late_s, stale_s = float(m.get("late") or LATE_S), float(m.get("stale") or STALE_S)
        ok_until = min(float(m["feeds"][k]["asof"]) + (m["feeds"][k].get("late") or late_s) for k in feeds) if st == "ok" and feeds and len(asofs) == len(feeds) else None
        live = []                                  # each current condition: its severity, until when (None: until the next read)
        for c in cur:
            f = (m.get("feeds") or {}).get(c.get("feed")) if c.get("feed") else None
            live.append([c.get("sev"), (float(f["asof"]) + stale_s) if isinstance(f, dict) and f.get("asof") is not None else None])
        out.append({"id": aid, "name": a.get("name"), "short": a.get("short") or a.get("name"), "team": a.get("team") or "",
                    "ok_until": ok_until, "live": live,
                    "state": st, "crit": n["crit"], "warn": n["warn"], "big": big, "unit": unit, "note": note, "metric": metric,
                    "worst": [{"t": c.get("t"), "sev": c.get("sev"), "start": c.get("start")} for c in worst],
                    "asof": min(asofs) if asofs else None, "why": why})
        if rank[st] > rank[overall]:
            overall = st
    return {"now": now, "state": overall, "areas": out, "late": m.get("late") or LATE_S, "stale": m.get("stale") or STALE_S,
            "title": m.get("title") or "", "enclave": m.get("enclave") or ""}
