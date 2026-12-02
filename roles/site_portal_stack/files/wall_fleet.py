"""1.136.0: the ops wall's "Ops monitor" area (/portal/wall?area=monitor, docs/SITE_PORTAL.md "The wall"): every node
SolarWinds watches, up or down, grouped by service, compared with what vCenter says of the same VM.

  Reader   reads SolarWinds itself (plugins/module_utils/site_swis.py: one SWQL SELECT per call, never anything else) every
           portal_wall_monitor_seconds while the wall is open: Orion.Nodes (status, response,
           loss, last poll) every read; the groups (Orion.Container, Orion.ContainerMembers) every GROUPS_EVERY s. Its own
           thread - never the vCenter collector's (a SolarWinds refusal never stops a vCenter login, a slow Orion never
           delays one). A refused login waits auth_retry s; any other failure backs off. The last good read is kept (grey).
  model()  that read and the wall collector's vCenter view -> the area's answer (/api/wall/fleet): groups, one compact row per
           node, the SolarWinds-vs-vCenter counts. Standard library, no I/O: the tests drive it with made-up reads.
  conds()  the area's wall conditions: one per group with a node down (critical) or warning - never one per node.

The rules, one place for all of them:
  - status from SolarWinds (Orion's own status codes; unmanaged grey); a node in no group: "Workloads (no group)";
  - 1.140.0: a unique, current powered-off VM may explain a SolarWinds down verdict.
  - a stale source (the wall's LATE / STALE) is grey on the page, never green; a read cut short is not whole: never green."""
from collections import Counter
import fnmatch
import heapq
import ipaddress
import json
import os
import re

UP_DESC = re.compile(r"node status is up\.?", re.IGNORECASE)
WARN_DESC = re.compile(r"node status is warning\.?", re.IGNORECASE)
import threading
import time

try:
    import site_swis                       # the network map's SolarWinds reader (plugins/module_utils): SWQL SELECTs only
except ImportError:                        # pragma: no cover - the portal image has it
    site_swis = None

UP, WARN, DOWN, OFF, UNMANAGED, UNKNOWN = "u", "w", "d", "p", "m", "x"
VERDICTS = {UP: "up", WARN: "warn", DOWN: "down", OFF: "off", UNMANAGED: "off", UNKNOWN: "unk"}
NO_GROUP = "Workloads (no group)"
VC_ONLY = "vCenter only"
GROUPS_EVERY = 900                         # the groups change seldom: read again every 15 min (and at the first read)
IDLE = 300                                 # no viewer for this long: SolarWinds is not read until the next one
LATE_S, STALE_S = 180, 600                 # the wall's own (wall_model.LATE_S / STALE_S)
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}\Z")      # a custom property's name goes into the SWQL text: nothing else
DEFAULTS = {"seconds": 60, "group_by": "groups", "groups": [], "vm_match": ["*VMware*"],
            "vm_exclude": ["*ESX*", "*ESXi*", "*vCenter*", "*VCSA*", "*vSphere*", "*Photon*", "*vCenter Server*"],
            "max_nodes": 10000, "page": 1000, "poll_stale_minutes": 15,
            "service_from": "group:svc_*", "site_from": "group:loc_*", "owner_property": "Owner"}
NODE_COLS = ["N.NodeID", "N.Caption", "N.DNS", "N.IPAddress", "N.Status", "N.StatusDescription", "N.Vendor", "N.MachineType",
             "N.ResponseTime", "N.PercentLoss", "N.UnManaged"]
OPTIONAL = [
    ("N.LastSync", "LastSync", "the last poll time (LastSync)"),
    ("N.UnManageFrom", "UnManageFrom", "the unmanage start time (UnManageFrom)"),
    ("N.UnManageUntil", "UnManageUntil", "the unmanage end time (UnManageUntil)"),
    ("N.LastSystemUpTimePollUtc", "LastSystemUpTimePollUtc", "the last system uptime poll (LastSystemUpTimePollUtc)"),
    ("N.SysObjectID", "SysObjectID", "the SNMP SysObjectID (SysObjectID)"),
    ("N.ObjectSubType", "ObjectSubType", "the polling method (ObjectSubType)"),
]
MAX_TEXT = 80
# one row per node in the answer (/api/wall/fleet "nodes"; static/wall-fleet.js reads them by these places)
ROW = ["group", "name", "ip", "code", "response_ms", "loss_pct", "since", "since_exact", "why", "vcenter_vm", "host", "vcenter", "flags",
       "key", "also_in", "polled_at", "solarwinds_says", "model", "verdict", "valid_until"]


def opts_of(o):
    """the Ops monitor settings (PORTAL_WALL_MONITOR_OPTS) with their defaults -> (opts, [what was wrong])"""
    if not isinstance(o, dict):
        return dict(DEFAULTS), ["monitor settings need an object; defaults used"]
    out, bad = dict(DEFAULTS), []
    for key, low, high in (("seconds", 60, 3600), ("max_nodes", 100, 50000), ("poll_stale_minutes", 5, 1440)):
        value = o.get(key, DEFAULTS[key])
        if type(value) is int:
            out[key] = max(low, min(high, value))
        else:
            bad.append("portal_wall_monitor_%s needs an integer; default used" % key)
    gb = o.get("group_by", "groups")
    gb = gb.strip() if isinstance(gb, str) else ""
    if gb.lower() == "groups":
        out["group_by"] = "groups"
    elif gb.lower().startswith("custom:") and IDENT.match(gb.split(":", 1)[1].strip()):
        out["group_by"] = "custom:" + gb.split(":", 1)[1].strip()
    else:
        bad.append("portal_wall_monitor_group_by is groups or custom:<a node custom property> (letters, digits and _): %r - groups used" % gb[:64])
    for k in ("groups", "vm_match", "vm_exclude"):
        v = o.get(k, DEFAULTS[k])
        if isinstance(v, list) and all(isinstance(y, str) for y in v):
            seen = set()                        # once each, any case (a duplicate would draw an empty tile)
            out[k] = [x for x in (_txt(y, 200) for y in v) if x and not (x.casefold() in seen or seen.add(x.casefold()))]
        else:
            bad.append("portal_wall_monitor_%s needs a list of strings; default used" % k)
    for key in ("service_from", "site_from"):
        raw_src = o.get(key, DEFAULTS[key])
        src_s = raw_src.strip() if isinstance(raw_src, str) else ""
        low = src_s.lower()
        if low.startswith("group:") and src_s.split(":", 1)[1].strip():
            out[key] = "group:" + src_s.split(":", 1)[1].strip()
        elif low.startswith("property:") and IDENT.match(src_s.split(":", 1)[1].strip()):
            out[key] = "property:" + src_s.split(":", 1)[1].strip()
        else:
            out[key] = DEFAULTS[key]
            bad.append("portal_wall_%s needs group:<glob> or property:<name>; default used" % key)
    raw_owner = o.get("owner_property", DEFAULTS["owner_property"])
    if raw_owner is None:
        out["owner_property"] = DEFAULTS["owner_property"]
    elif isinstance(raw_owner, str):
        op = raw_owner.strip()
        if not op:
            out["owner_property"] = ""
        elif IDENT.match(op):
            out["owner_property"] = op
        else:
            out["owner_property"] = DEFAULTS["owner_property"]
            bad.append("portal_ops_board_owner_property needs an identifier or empty string; default used")
    else:
        out["owner_property"] = DEFAULTS["owner_property"]
        bad.append("portal_ops_board_owner_property needs a string; default used")
    for key in ("swis_url", "ca"):
        value = o.get(key, "")
        if not isinstance(value, str):
            raise ValueError("%s needs a string" % key)
        out[key] = value.strip()
    return out, bad


def limits(seconds):
    """(late, stale) for the Ops monitor feed: the wall's 3 / 10 min, longer when SolarWinds is read less often than that"""
    return max(LATE_S, 2 * int(seconds) + 30), max(STALE_S, 4 * int(seconds))


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _txt(v, n=MAX_TEXT):
    v = re.sub(r"[\ud800-\udfff]", "\ufffd", str(v if v is not None else ""))
    return re.sub(r"[\x00-\x1f\x7f]+", " ", v).strip()[:n]


def valid_id(value):
    return type(value) is int and value > 0 or isinstance(value, str) and bool(re.fullmatch(r"[1-9][0-9]{0,9}", value))


def epoch(v):
    """a SWIS date ('2026-11-26T05:21:00.1234567Z', '...+00:00', no zone = UTC) -> epoch seconds, or None (any Python 3)"""
    t = str(v or "").strip()
    m = re.match(r"^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(\.\d+)?(Z|[+-](?:[01]\d|2[0-3]):?[0-5]\d)?\Z", t)
    if not m:
        return None
    import calendar
    fields = tuple(int(x) for x in m.groups()[:6])
    try:
        sec = calendar.timegm(fields + (0, 0, 0))
        if time.gmtime(sec)[:6] != fields:
            return None
        sec += float(m.group(7) or 0)
    except (ValueError, OverflowError, OSError):
        return None
    z = m.group(8)
    if z and z != "Z":
        sign = -1 if z[0] == "-" else 1
        z = z[1:].replace(":", "")
        sec -= sign * (int(z[:2]) * 3600 + int(z[2:]) * 60)
    return float(sec)


def _valid_sw_ts(v):
    """Parse a SWIS UTC timestamp -> int epoch seconds, or None for missing / SolarWinds sentinel dates (<1971 or >=9999)."""
    sec = epoch(v)
    if sec is None or sec < 31536000 or sec >= 253370764800:
        return None
    return round(sec)

# ---- the reads ------------------------------------------------------------------------------------------------------------
def _cap_rows(rows, cap):
    if len(rows) <= cap:
        return rows
    kept = rows[:cap]
    # Model inputs can also be supplied directly, without the SWQL paging reader.
    owners = {str(r["NodeID"]): i for i, r in enumerate(kept) if isinstance(r, dict) and valid_id(r.get("NodeID"))}
    for row in rows[cap:]:
        if not isinstance(row, dict) or not valid_id(row.get("NodeID")):
            continue
        i = owners.get(str(row["NodeID"]))
        if i is not None:
            if kept[i] is rows[i]:
                kept[i] = dict(kept[i], _duplicate=True, _claimed_groups=list(kept[i].get("_claimed_groups", ())))
            kept[i]["_claimed_groups"].append(_txt(row.get("cp_group"), None))
    return kept


def read_nodes(client, o, prop="", refused=None, clock=time.time, extra_props=None):
    """-> (rows, cut, [not read]). Orion.Nodes, named columns only, paged; an optional column this Orion refuses is left out
    (said) - and, with refused (a set kept by the caller), not asked again at the next reads. prop: a node custom property
    (IDENT checked) read as cp_group."""
    refused = refused if refused is not None else set()
    extra = [x for x in OPTIONAL if x[1] not in refused]
    notes = ["%s: not read (this Orion refused it earlier)" % x[2] for x in OPTIONAL if x[1] in refused]
    if prop:
        if not IDENT.match(prop):
            raise ValueError("not a property name: %r" % prop[:64])
        if "cp_group" in refused:
            notes.append("custom property %s: not read (this Orion refused it earlier) - is it one of your node custom properties? (the case counts)" % prop)
        else:
            extra.append(("N.CustomProperties.%s AS cp_group" % prop, "cp_group", "custom property %s" % prop))
    for pname, alias, lbl in (extra_props or ()):
        if not pname:
            continue
        if not IDENT.match(pname):
            raise ValueError("not a property name: %r" % pname[:64])
        if alias in refused:
            notes.append("%s: not read (this Orion refused it earlier) - is it one of your node custom properties? (the case counts)" % lbl)
        else:
            extra.append(("N.CustomProperties.%s AS %s" % (pname, alias), alias, lbl))
    def pages(columns):
        fields = ", ".join(NODE_COLS + [x[0] for x in columns])
        rows, last, overlap = [], -1, 0
        cap = o["max_nodes"]
        while True:
            # Re-read the trailing ID. Its complete set may straddle the previous limit.
            size = min(o["page"] + int(bool(overlap)), cap + 1 - len(rows) + overlap)
            op = ">=" if overlap else ">"
            query = "SELECT TOP %d %s FROM Orion.Nodes N WHERE N.NodeID %s @last ORDER BY N.NodeID" % (size, fields, op)
            page = client.query(query, {"last": last})
            at = clock()
            if overlap and page and isinstance(page[0], dict) and str(page[0].get("NodeID")) == str(last):
                del rows[-overlap:]
            rows.extend(dict(r, _read_at=at) if isinstance(r, dict) else r for r in page)
            cursor = page[-1].get("NodeID") if page and isinstance(page[-1], dict) else None
            boundary_only = overlap and valid_id(cursor) and int(cursor) == last
            if boundary_only:
                rows[-1]["_duplicate"] = True
            if len(rows) > cap or (len(page) < size and not boundary_only):
                return _cap_rows(rows, cap), len(rows) > cap, notes
            if not valid_id(cursor) or int(cursor) < last:
                return rows, True, notes
            if boundary_only and len(page) == size and any(col[1] == "cp_group" for col in columns):
                # Other rows with this same ID cannot be paged by ID. Only their group names
                # can change the verdict: every service claimed by this duplicate is grey.
                claims = client.query("SELECT DISTINCT N.CustomProperties.%s AS cp_group FROM Orion.Nodes N "
                                      "WHERE N.NodeID = @last" % prop, {"last": last})
                rows[-1]["_claimed_groups"] = [_txt(r.get("cp_group"), None) for r in claims]
            overlap = 0
            if int(cursor) != last:
                for row in reversed(page):
                    if not isinstance(row, dict) or str(row.get("NodeID")) != str(cursor):
                        break
                    overlap += 1
            last = int(cursor)

    try:
        return pages(extra)
    except site_swis.SwisError as e:
        if getattr(e, "kind", "") != "query":
            raise
    good = []
    for x in extra:                             # which optional column this Orion refuses: each asked for alone, once
        try:
            client.query("SELECT TOP 1 N.NodeID, %s FROM Orion.Nodes N" % x[0])
            good.append(x)
        except site_swis.SwisError as e2:
            if getattr(e2, "kind", "") != "query":
                raise
            refused.add(x[1])
            notes.append("%s: not read (%s)%s" % (x[2], e2, " - is it one of your node custom properties? (the case counts)" if x[1].startswith("cp_") else ""))
    return pages(good)


def read_groups(client, o):
    """-> {"list": [[ContainerID, Name, Status]], "members": {NodeID: [ContainerID]}, "cut": bool}. Raises SwisError."""
    have = set(r.get("FullName") for r in client.query("SELECT FullName FROM Metadata.Entity WHERE FullName IN @names",
                                                       {"names": ["Orion.Container", "Orion.ContainerMembers"]}))
    if not {"Orion.Container", "Orion.ContainerMembers"} <= have:
        raise site_swis.SwisError("this Orion has no groups (Orion.Container / Orion.ContainerMembers)", "query")
    cap = o["max_nodes"]
    groups, gcut = client.paged("SELECT ContainerID, Name, Status FROM Orion.Container", "ContainerID", None, o["page"], cap)
    valid_groups = [g for g in groups if isinstance(g, dict) and valid_id(g.get("ContainerID"))]
    gcut = gcut or len(valid_groups) != len(groups)
    group_ids = {str(g["ContainerID"]) for g in valid_groups}
    members, mcut = [], False
    params = {"node_type": "orion.nodes"}
    predicate = ""
    while True:
        size = min(o["page"], cap * 20 + 1 - len(members))
        page = client.query("SELECT TOP %d ContainerID, MemberPrimaryID, MemberEntityType FROM Orion.ContainerMembers "
                            "WHERE ToLower(MemberEntityType) = @node_type%s ORDER BY ContainerID, MemberPrimaryID" % (size, predicate), params)
        members.extend(page)
        if len(members) > cap * 20:
            members.pop()
            mcut = True
            break
        if len(page) < size:
            break
        end = page[-1] if isinstance(page[-1], dict) else {}
        container, member = end.get("ContainerID"), end.get("MemberPrimaryID")
        if not valid_id(container) or not valid_id(member) or (container, member) == (params.get("container"), params.get("member")):
            mcut = True
            break
        predicate = " AND (ContainerID > @container OR (ContainerID = @container AND MemberPrimaryID > @member))"
        params = dict(params, container=container, member=member)
    by = {}
    for m in members:
        if not isinstance(m, dict):
            mcut = True
            continue
        entity = m.get("MemberEntityType")
        if entity is not None and str(entity).casefold() != "orion.nodes":
            continue                            # the WHERE says so; an Orion that answers more: never a node by another's id
        nid, gid = m.get("MemberPrimaryID"), m.get("ContainerID")
        if not valid_id(nid) or not valid_id(gid) or str(gid) not in group_ids:
            mcut = True
            continue
        gid = int(gid)
        by.setdefault(str(nid), [])
        if gid not in by[str(nid)]:
            by[str(nid)].append(gid)
    return {"list": [[g.get("ContainerID"), _txt(g.get("Name"), None), g.get("Status")] for g in valid_groups],
            "members": by, "cut": bool(gcut or mcut)}


def _sw_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return str(v or "").strip().lower() in ("true", "1", "yes")


def read_alerts(client, o=None):
    """Optional read-only SWQL read of Orion.AlertActive / AlertObjects / AlertConfigurations -> (list|None, why)."""
    try:
        act = client.query(
            "SELECT TOP 500 AlertActiveID, AlertObjectID, TriggeredDateTime, TriggeredMessage, Acknowledged "
            "FROM Orion.AlertActive ORDER BY TriggeredDateTime DESC"
        )
    except Exception as e:  # pylint: disable=broad-except
        if getattr(e, "kind", "") == "auth":
            raise
        return None, "SolarWinds alerts not read: %s" % _txt(e, 180)
    if not act:
        return [], ""
    act = [r for r in act if isinstance(r, dict) and r.get("AlertObjectID") is not None]
    if not act:
        return [], ""
    obj_ids = sorted({int(r["AlertObjectID"]) for r in act if valid_id(r.get("AlertObjectID"))})
    objs = {}
    if obj_ids:
        for i in range(0, len(obj_ids), 200):
            batch = obj_ids[i:i + 200]
            try:
                rows = client.query(
                    "SELECT AlertObjectID, AlertID, EntityType, EntityCaption, RelatedNodeId, RelatedNodeCaption "
                    "FROM Orion.AlertObjects WHERE AlertObjectID IN @ids",
                    {"ids": batch},
                )
            except Exception as e:  # pylint: disable=broad-except
                if getattr(e, "kind", "") == "auth":
                    raise
                if getattr(e, "kind", "") == "query":
                    try:
                        rows = client.query(
                            "SELECT AlertObjectID, AlertID, EntityType, EntityCaption, RelatedNodeID, RelatedNodeCaption "
                            "FROM Orion.AlertObjects WHERE AlertObjectID IN @ids",
                            {"ids": batch},
                        )
                    except Exception as e2:  # pylint: disable=broad-except
                        if getattr(e2, "kind", "") == "auth":
                            raise
                        return None, "SolarWinds alerts not read: %s" % _txt(e2, 180)
                else:
                    return None, "SolarWinds alerts not read: %s" % _txt(e, 180)
            for row in rows or ():
                if isinstance(row, dict) and row.get("AlertObjectID") is not None:
                    objs[str(row["AlertObjectID"])] = row
    confs = {}
    if objs:
        aids = sorted({int(ob["AlertID"]) for ob in objs.values() if valid_id(ob.get("AlertID"))})
        for i in range(0, len(aids), 200):
            batch = aids[i:i + 200]
            try:
                crows = client.query(
                    "SELECT AlertID, Name, Severity FROM Orion.AlertConfigurations WHERE AlertID IN @ids",
                    {"ids": batch},
                )
                for cr in crows or ():
                    if isinstance(cr, dict) and cr.get("AlertID") is not None:
                        confs[str(cr["AlertID"])] = cr
            except Exception as e:  # pylint: disable=broad-except
                if getattr(e, "kind", "") == "auth":
                    raise
                break
    out = []
    for r in act:
        oid = str(r.get("AlertObjectID") or "")
        ob = objs.get(oid) or {}
        aid = str(ob.get("AlertID") or "")
        cf = confs.get(aid) or {}
        rnid = ob.get("RelatedNodeId") if ob.get("RelatedNodeId") is not None else ob.get("RelatedNodeID")
        out.append({
            "id": r.get("AlertActiveID"),
            "object_id": r.get("AlertObjectID"),
            "alert_id": ob.get("AlertID"),
            "alert_name": _txt(cf.get("Name"), 160),
            "severity": cf.get("Severity"),
            "entity_type": _txt(ob.get("EntityType"), 80),
            "entity_caption": _txt(ob.get("EntityCaption"), 160),
            "node_id": str(rnid) if valid_id(rnid) else "",
            "node_caption": _txt(ob.get("RelatedNodeCaption") or ob.get("EntityCaption"), 160),
            "message": _txt(r.get("TriggeredMessage") or cf.get("Name") or ob.get("EntityCaption"), 240),
            "triggered_at": epoch(r.get("TriggeredDateTime")),
            "triggered_raw": _txt(r.get("TriggeredDateTime"), 40),
            "acknowledged": _sw_bool(r.get("Acknowledged")),
        })
    return out, ""


def read_temperatures(client, o=None, now=None, history=None):
    """Optional read-only SWQL read of Orion.HardwareHealth temperature sensors -> (list|None, why)."""
    rows = None
    last_err = None
    for ent in ("Orion.HardwareHealth.HardwareItem", "Orion.HardwareHealth.HardwareItemBase"):
        try:
            rows = client.query(
                "SELECT TOP 2000 NodeID, Name, Value, Unit, Status, HardwareCategoryName FROM %s "
                "WHERE (IsDeleted = 0 OR IsDeleted IS NULL) AND (IsDisabled = 0 OR IsDisabled IS NULL) AND Value IS NOT NULL" % ent
            )
            break
        except Exception as e:  # pylint: disable=broad-except
            if getattr(e, "kind", "") == "auth":
                raise
            if getattr(e, "kind", "") == "query":
                try:
                    rows = client.query("SELECT TOP 2000 NodeID, Name, Value, Unit, Status FROM %s WHERE Value IS NOT NULL" % ent)
                    break
                except Exception as e2:  # pylint: disable=broad-except
                    if getattr(e2, "kind", "") == "auth":
                        raise
                    last_err = e2
            else:
                return None, "SolarWinds temperatures not read: %s" % _txt(e, 180)
    if rows is None:
        return None, "SolarWinds temperatures not read: %s" % _txt(last_err or "entity unavailable", 180)

    ts_now = float(now if now is not None else time.time())
    cutoff = ts_now - 3600.0
    temp_units = {"c", "°c", "degc", "celsius", "f", "°f", "degf", "fahrenheit"}
    temp_words = ("temp", "thermal", "inlet", "exhaust", "ambient")

    def _to_c(v, u_low):
        fv = _num(v)
        if fv is None:
            return None
        if u_low.startswith(("f", "°f")) or "fahrenheit" in u_low:
            fv = (fv - 32.0) * 5.0 / 9.0
        if fv < -60.0 or fv > 200.0:
            return None
        return fv

    by_node = {}
    for r in rows or ():
        if not isinstance(r, dict) or not valid_id(r.get("NodeID")):
            continue
        cat = str(r.get("HardwareCategoryName") or "").strip().lower()
        unit = str(r.get("Unit") or "").strip().lower()
        sname = str(r.get("Name") or "").strip().lower()
        is_temp = ("temp" in cat) or (unit in temp_units) or (not cat and any(w in sname for w in temp_words))
        if not is_temp:
            continue
        val_c = _to_c(r.get("Value"), unit)
        if val_c is None:
            continue
        nid = str(r["NodeID"])
        ent_n = by_node.setdefault(nid, {"vals": [], "mins": [], "avgs": [], "maxs": [], "worst": "up", "sensors": 0})
        ent_n["vals"].append(val_c)
        ent_n["sensors"] += 1
        vmin = _to_c(r.get("MinValue"), unit)
        vavg = _to_c(r.get("AvgValue"), unit)
        vmax = _to_c(r.get("MaxValue"), unit)
        if vmin is not None:
            ent_n["mins"].append(vmin)
        if vavg is not None:
            ent_n["avgs"].append(vavg)
        if vmax is not None:
            ent_n["maxs"].append(vmax)
        st = sw_code(r.get("Status"))
        if st == DOWN:
            ent_n["worst"] = "down"
        elif st == WARN and ent_n["worst"] != "down":
            ent_n["worst"] = "warn"

    if history is not None:
        for nid_h in list(history.keys()):
            kept_h = [(t, v) for (t, v) in history[nid_h] if t >= cutoff]
            if kept_h:
                history[nid_h] = kept_h
            else:
                del history[nid_h]
        for nid, info in by_node.items():
            lst = history.setdefault(nid, [])
            for v in info["vals"]:
                lst.append((ts_now, v))

    out = []
    for nid, info in by_node.items():
        samples = [v for (_t, v) in history.get(nid, ())] if (history is not None and history.get(nid)) else info["vals"]
        vmin = min(info["mins"]) if info["mins"] else min(samples)
        vmax = max(info["maxs"]) if info["maxs"] else max(samples)
        vavg = (sum(info["avgs"]) / len(info["avgs"])) if info["avgs"] else (sum(samples) / len(samples))
        out.append({
            "node_id": nid,
            "min": round(vmin, 1),
            "avg": round(vavg, 1),
            "max": round(vmax, 1),
            "unit": "°C",
            "status": info["worst"],
            "sensor_count": info["sensors"],
        })
    return out, ""


class Reader(object):
    """SolarWinds for the Ops monitor, read by this server alone while someone looks (viewed()): one read every `seconds`, the
    groups every GROUPS_EVERY s. snapshot() -> what the model reads. A refused login: no read for auth_retry s (said)."""

    def __init__(self, client_fn, opts, log=None, clock=time.time, auth_retry=900):
        self.client_fn, self.o = client_fn, opts
        self.log = log or (lambda d: None)
        self.clock, self.auth_retry = clock, max(60, int(auth_retry))
        self.lock, self.wake = threading.Lock(), threading.Event()
        self.thread, self.seen = None, 0.0
        self.st = {"state": "never", "why": "", "at": None, "tried": None, "fail_since": None, "next_try": None,
                   "nodes": None, "cut": False, "notes": [], "groups": None, "groups_at": None, "groups_tried": None, "groups_why": "",
                   "alerts": None, "alerts_why": "", "alerts_at": None, "temps": None, "temps_why": "", "temps_at": None, "reads": 0}
        self.fails = 0
        self.refused = set()                    # optional columns this Orion refused: not asked again (Site portal - deploy restarts it)
        self._temp_hist = {}

    def viewed(self):
        now = self.clock()
        with self.lock:
            idle = now - self.seen > IDLE
            self.seen = now
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name="wall-fleet", daemon=True)
                self.thread.start()
            elif idle:
                self.wake.set()

    def _run(self):
        while True:
            now = self.clock()
            with self.lock:
                idle, due = now - self.seen > IDLE, self.st["next_try"] or 0
            if idle:
                self.wake.wait(3600)
                self.wake.clear()
                continue
            if now >= due:
                try:
                    self.read_once()
                except Exception as e:  # pylint: disable=broad-except  - never kills the thread: said, tried again
                    self._failed(e, self.clock())         # the wait counts from the failure's end, never from the read's start
            self.wake.wait(max(1.0, min(30.0, (self.st["next_try"] or now + 30) - self.clock())))
            self.wake.clear()

    def _failed(self, e, now):
        kind = getattr(e, "kind", "other")
        why = (site_swis.explain(e, getattr(self, "url", ""), getattr(self, "timeout", 60)) if site_swis is not None and isinstance(e, getattr(site_swis, "SwisError", ())) else
               "%s: %s" % (e.__class__.__name__, _txt(e, 200)))
        kind_state = "auth" if kind == "auth" else "error"
        with self.lock:
            first = self.st["state"] != kind_state             # every change of state is said (an error that becomes a refusal too)
            self.fails += 1
            wait = self.auth_retry if kind == "auth" else min(self.o["seconds"] * 4, 15 * 2 ** min(self.fails, 6))
            self.st.update(state="auth" if kind == "auth" else "error", why=_txt(why, 300), tried=now, next_try=now + wait,
                           fail_since=self.st["fail_since"] or now)
        if first:
            self.log({"event": "wall", "source": "solarwinds-monitor", "state": "not read", "why": _txt(why, 300),
                      "again_in": int(wait)})

    def read_once(self):
        """one read (the groups too when due) -> the snapshot. Raises on a failed node read (the last good one is kept)."""
        o, now = self.o, self.clock()
        client = self.client_fn()
        self.url, self.timeout = getattr(client, "url", ""), getattr(client, "timeout", 60)
        prop = o["group_by"].split(":", 1)[1] if o["group_by"].startswith("custom:") else ""
        svc_from = str(o.get("service_from") or "group:svc_*").strip()
        site_from = str(o.get("site_from") or "group:loc_*").strip()
        svc_prop = svc_from.split(":", 1)[1].strip() if svc_from.lower().startswith("property:") else ""
        site_prop = site_from.split(":", 1)[1].strip() if site_from.lower().startswith("property:") else ""
        if svc_prop and not IDENT.match(svc_prop):
            svc_prop = ""
        if site_prop and not IDENT.match(site_prop):
            site_prop = ""
        extra_props = []
        if svc_prop and svc_prop != prop:
            extra_props.append((svc_prop, "cp_service", "custom property %s" % svc_prop))
        if site_prop and site_prop != prop and site_prop != svc_prop:
            extra_props.append((site_prop, "cp_site", "custom property %s" % site_prop))
        owner_prop_raw = o.get("owner_property", DEFAULTS["owner_property"])
        owner_prop = str(owner_prop_raw).strip() if isinstance(owner_prop_raw, str) else ""
        if owner_prop and not IDENT.match(owner_prop):
            owner_prop = ""
        if owner_prop and owner_prop not in (prop, svc_prop, site_prop):
            extra_props.append((owner_prop, "cp_owner", "owner custom property %s" % owner_prop))
        need_groups = (not prop) or svc_from.lower().startswith("group:") or site_from.lower().startswith("group:")
        with self.lock:
            groups, gwhy, gat, gtried = self.st["groups"], self.st["groups_why"], self.st["groups_at"], self.st["groups_tried"]
        if need_groups and (gtried is None or now - gtried >= GROUPS_EVERY):
            gtried = now                        # an attempt, good or not: the next one GROUPS_EVERY s later (never each minute)
            try:
                groups, gwhy, gat = read_groups(client, o), "", now
            except Exception as e:  # pylint: disable=broad-except  - the nodes still read; the groups said not read
                if getattr(e, "kind", "") == "auth":
                    raise
                gwhy = "the groups were not read: %s" % _txt(e, 200) + (" - the last read's groups are shown" if groups else "")
            with self.lock:                     # the attempt and what it gave, together - kept even when the node read fails
                self.st.update(groups=groups, groups_why=gwhy, groups_at=gat, groups_tried=gtried)
        rows, cut, notes = (read_nodes(client, o, prop, self.refused, self.clock, extra_props=extra_props)
                            if extra_props else read_nodes(client, o, prop, self.refused, self.clock))
        done = self.clock()
        # A forbidden optional query can follow a successful node read.
        try:
            alerts, alerts_why = read_alerts(client, o)
        except Exception as e:  # pylint: disable=broad-except
            if getattr(e, "kind", "") == "auth" and "(HTTP 403)" not in str(e):
                raise
            alerts, alerts_why = None, "SolarWinds alerts not read: %s" % _txt(e, 180)
        alerts_at = self.clock() if alerts is not None else None
        try:
            temps, temps_why = read_temperatures(client, o, now=done, history=self._temp_hist)
        except Exception as e:  # pylint: disable=broad-except
            if getattr(e, "kind", "") == "auth" and "(HTTP 403)" not in str(e):
                raise
            temps, temps_why = None, "SolarWinds temperatures not read: %s" % _txt(e, 180)
        temps_at = self.clock() if temps is not None else None
        with self.lock:
            was = self.st["state"]
            self.fails = 0
            self.st.update(state="ok", why="", at=done, tried=now, fail_since=None, next_try=done + o["seconds"], nodes=rows, cut=bool(cut),
                           notes=notes, groups=groups if need_groups else None, groups_at=gat, groups_tried=gtried, groups_why=gwhy,
                           alerts=alerts, alerts_why=alerts_why, alerts_at=alerts_at,
                           temps=temps, temps_why=temps_why, temps_at=temps_at, reads=self.st["reads"] + 1)
        if was in ("auth", "error"):
            self.log({"event": "wall", "source": "solarwinds-monitor", "state": "read again"})
        return self.snapshot()

    def snapshot(self):
        with self.lock:
            return dict(self.st)


# ---- the since-tracker: when each node left "up" (kept across restarts) -------------------------------------------------
class Since(object):
    """{key: [code, since, exact]} - since: when this code was first seen; exact: the read before said otherwise (else the
    node was already so at the first read: "since then or earlier"). Kept in path (0600, written whole) when given."""

    GAP = STALE_S                       # no update for longer than this (a portal stopped): a change seen after it is not exact

    def __init__(self, path=None, log=None):
        self.path, self.log = path, log or (lambda d: None)
        self.d, self.last = {}, {}
        if path:
            try:
                with open(path, encoding="utf-8") as fh:
                    f = json.load(fh)
                d = f.get("d") if isinstance(f, dict) else None
                if isinstance(d, dict):
                    def timestamp(v):
                        return type(v) in (int, float) and 0 <= v < 253402300800  # through year 9999
                    self.last = dict((str(k), float(v)) for k, v in f["at"].items() if timestamp(v)) if isinstance(f.get("at"), dict) else {}
                    self.d = dict((str(k), v) for k, v in d.items()
                                  if isinstance(v, list) and len(v) == 3 and isinstance(v[0], str) and timestamp(v[1]))
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as e:
                self.log({"event": "wall", "fleet": "since file not read", "why": _txt(e, 200)})

    def update(self, codes, at, whole=True, gaps=None):
        """codes: {key: code} or {key: (code, when it was read)} -> {key: (since, exact)}. at: the read's time for a key without
        its own. whole: True (every key), False (none) or a set of key prefixes ("sw:", "vc:") whose reads cover every node -
        only a key of those is forgotten when not in this read (a cut read, an unread vCenter keep theirs)."""
        prefixes = ("",) if whole is True else tuple(whole or ())
        out, new = {}, dict((k, v) for k, v in self.d.items() if not any(k.startswith(p) for p in prefixes))
        changed = False
        # each source (the key's prefix) has its own last update: a change seen after a longer silence than its own limit
        # (a portal stopped, a vCenter not read for an hour) is not exact
        gaps = gaps or {}
        last = self.last if isinstance(self.last, dict) else {}
        gap = {}
        for k, c in codes.items():
            c, t = (c if isinstance(c, tuple) else (c, at))
            t = float(t if t is not None else at)
            src = k.split(":", 1)[0]
            if src not in gap:
                gap[src] = src in last and t - float(last[src]) > max(self.GAP, gaps.get(src, 0))
            old = self.d.get(k)
            if old and old[0] == c:
                new[k] = old
            else:
                new[k] = [c, t, bool(old) and not gap[src]]
                changed = True
            out[k] = (new[k][1], new[k][2])
            last[src] = max(t, float(last.get(src) or 0))
        self.last = last
        gap = any(gap.values())
        if changed or len(new) != len(self.d) or gap:
            self.d = new
            self._save()
        return out

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        try:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"at": self.last, "d": self.d}, fh, separators=(",", ":"))
            os.replace(tmp, self.path)
        except OSError as e:
            self.log({"event": "wall", "fleet": "since file not written", "why": _txt(e, 200)})


# ---- the model --------------------------------------------------------------------------------------------------------------
def sw_code(status):
    if type(status) is not int:
        return UNKNOWN
    if status == 1:
        return UP
    w = site_swis.status_of(status) if site_swis is not None else None
    return {"Warning": WARN, "Down": DOWN}.get(w, UNKNOWN)


# what vCenter says of a VM, as one letter in each row (the words go once, in the answer's "vmw")
VMW = {"1": "powered on · heartbeat OK", "2": "powered on · heartbeat lost", "3": "powered on · heartbeat intermittent",
       "4": "powered on · Tools not running", "5": "powered on · no VMware Tools", "6": "powered on · heartbeat not read",
       "o": "powered off", "s": "suspended", "?": "power state not read"}


def _vm_code(v):
    p, hb = v.get("power"), v.get("heartbeat")
    if p in ("poweredOff", "suspended"):
        return "o" if p == "poweredOff" else "s"
    if p != "poweredOn":
        return "?"
    if v.get("tools") == "guestToolsNotRunning":
        return "4"
    if v.get("tools_version") == "guestToolsNotInstalled":
        return "5"
    return {"green": "1", "red": "2", "yellow": "3"}.get(hb, "6")


def _generic(name):
    """a guest host name that says nothing (a fresh install's): never a match key"""
    return str(name or "").strip().casefold().split(".", 1)[0] in ("", "localhost", "localhost-live")


def vcenter_vms(view, now, late=LATE_S, owners=None):
    """the collector's view -> (vms, vcenters): each VM {vc, current, name, host, power, heartbeat, tools, ip[], guest, id};
    vcenters [[name, current, at, state]]. current: that vCenter's last read worked and is younger than LATE."""
    vms, vcs = [], []
    for k, s in sorted(((view or {}).get("sources") or {}).items()):
        if not isinstance(s, dict) or s.get("kind") != "vcenter":
            continue
        at = _num(s.get("fleet_read_at", s.get("at")))
        inventory = s.get("snap")
        rows = inventory.get("vms") if isinstance(inventory, dict) else None
        whole = isinstance(rows, list) and all(isinstance(v, dict) for v in rows)
        if whole:
            for v in rows:
                if "_read_at" in v:
                    read_at = _num(v["_read_at"])
                    if read_at is None or not 0 < read_at <= now:
                        whole = False
                        break
                    if at is not None:
                        at = min(at, read_at)
        cur = whole and not s.get("vcenter_omitted") and s.get("state") == "ok" and at is not None and 0 < at <= now < at + late
        vcs.append([_txt(s.get("name") or k, 120), bool(cur), at, _txt(s.get("state") or "never")])
        for v in rows if isinstance(rows, list) else []:
            if owners is not None and isinstance(v, dict):
                owners.update(_identity(v.get("name"), v.get("guest"), v.get("ip"))[0])
            if not isinstance(v, dict) or v.get("template") is True or v.get("vcls") is True:
                continue                        # a template, a vCLS agent: never a workload
            ips = v.get("ip")
            fields = {key: _txt(v[key], None) if isinstance(v.get(key), str) else None
                      for key in ("name", "host", "power", "heartbeat", "tools", "tools_version", "guest", "id",
                                  "os", "guest_os", "guest_id")}
            if v.get("template") is not False and fields["power"] != "poweredOn":
                continue                        # its template flag not read and not running: maybe a template - left out
            if _generic(fields["guest"]):
                fields["guest"] = None
            fields.update(vc=len(vcs) - 1, current=bool(cur),
                          ip=[_txt(ip, None) for ip in (ips if isinstance(ips, list) else [ips]) if isinstance(ip, str)])
            vms.append(fields)
    return vms, vcs


def _full(name):
    n = str(name or "").strip().rstrip(".").casefold()
    try:
        ipaddress.ip_address(n)
        return ""
    except ValueError:
        labels = n.split(".")
        return n if len(labels) > 1 and len(n) <= 253 and all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels) else ""


def _ip(v):
    try:
        addr = ipaddress.ip_address(str(v or "").strip())
    except ValueError:
        return ""
    addr = getattr(addr, "ipv4_mapped", None) or addr
    if (addr.is_unspecified or addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_reserved
            or (addr.version == 4 and addr.packed[0] == 0)):
        return ""
    return str(addr)


def _identity(name, alias, ip):
    # A short name can disqualify a namesake, but cannot establish identity.
    names = {s.strip().removesuffix(".").lower() for s in (name, alias) if isinstance(s, str) and s.strip()}
    names = {s for s in names if s.split(".")[0] not in ("localhost", "localhost-live")}
    fqdns = {s for s in names if s and _full(s) == s}
    ips = set(filter(None, map(_ip, ip if isinstance(ip, list) else [ip])))
    return names | ips, fqdns, ips


def override_match(node, vm, solar_owners, vm_owners):
    node_keys, node_names, node_ips = _identity(node["name"], node["dns"], node["ip"])
    vm_keys, vm_names, vm_ips = _identity(vm["name"], vm["guest"], vm["ip"])
    if len(node_names) > 1 or len(vm_names) > 1 or (node_names and vm_names and node_names != vm_names):
        return False
    if node_ips and vm_ips and node_ips.isdisjoint(vm_ips):
        return False
    if not (node_names & vm_names or node_ips & vm_ips):
        return False
    for key in node_keys | vm_keys:
        if solar_owners[key] != (1 if key in node_keys else 0) or vm_owners[key] != (1 if key in vm_keys else 0):
            return False
    return True


def _vm_glob(patterns, *values):
    return bool(patterns) and any(
        fnmatch.fnmatchcase(x.casefold(), p.casefold())
        for p in patterns for x in values if x
    )


_VI_SITE_RE = re.compile(r"^[a-z][ptd][a-z]{2}\d{2}([a-z]+)", re.IGNORECASE)


def _is_vi_hostname(*values):
    """True when a new-style site-coded hostname carries Virtual Infrastructure token vmp or vcv."""
    for v in values:
        s = str(v or "").strip().split(".", 1)[0].lower()
        m = _VI_SITE_RE.match(s)
        if not m:
            continue
        letters = m.group(1)
        svc_part = letters[:-3] if len(letters) > 3 else letters
        if svc_part.startswith(("vmp", "vcv")) or letters in ("vmp", "vcv"):
            return True
    return False


def match(nodes, vms):
    """Only a one-to-one identity across both inventories supplies a note. Index keys once, even for shared names."""
    vm_keys = [({_full(v["name"]), _full(v["guest"])} | set(map(_ip, v["ip"]))) - {""} for v in vms]
    node_keys = [{_full(n["name"]), _full(n["dns"]), _ip(n["ip"])} - {""} for n in nodes]
    def index(keysets):
        owners = {}
        for i, keys in enumerate(keysets):
            for key in keys:
                owners[key] = None if key in owners else i
        return owners
    guests, solar = index(vm_keys), index(node_keys)
    used = {i for i, keys in enumerate(vm_keys) if any(k in solar for k in keys)}
    pairs = {}
    for i, keys in enumerate(node_keys):
        fits = {guests[k] for k in keys if k in guests}
        if fits:
            vi = next(iter(fits))
            unique = len(fits) == 1 and vi is not None and all(solar[k] == i for k in vm_keys[vi] if k in solar)
            pairs[i] = vi if unique else None
    return pairs, used


def _since_words(c, rt, loss):
    if c == DOWN:
        return "not answering (100% loss)" if loss is not None and loss >= 100 else "down in SolarWinds"
    if c == WARN:
        if loss:
            return "packet loss %d%%" % round(loss)
        if rt is not None and rt >= 0:
            return "response %d ms" % round(rt)
        return "warning in SolarWinds"
    if c == UNMANAGED:
        return "unmanaged in SolarWinds"
    if c == UNKNOWN:
        return "status unknown"
    return ""


def model(snap, view, o, now, since=None, late=LATE_S):
    """snap (Reader.snapshot()), view (the wall collector's), opts (opts_of) -> the Ops monitor answer (compact: see the page)"""
    snap = snap or {}
    at = _num(snap.get("at"))
    sw_late, sw_stale = limits(o["seconds"])
    rows = snap.get("nodes")
    feed = {"name": "SolarWinds", "asof": at, "state": snap.get("state") or "never", "why": _txt(snap.get("why"), 500),
            "src": "live, read every %d s while the wall is open" % o["seconds"], "fail_since": snap.get("fail_since"),
            "next_try": snap.get("next_try"), "late": sw_late, "stale": sw_stale}
    out = {"v": 1, "now": now, "seconds": o["seconds"], "late": sw_late, "stale": sw_stale, "feed": feed, "group_by": o["group_by"],
           "groups_configured": bool(o["groups"]), "service_from": o.get("service_from", "group:svc_*"), "site_from": o.get("site_from", "group:loc_*"),
           "poll_stale": o["poll_stale_minutes"] * 60, "row": ROW, "vmw": VMW, "groups": [], "nodes": [], "vcs": [], "hosts": [], "models": [], "incomplete": [], "notes": [_txt(note, 500) for note in snap.get("notes") or []], "counts": {},
           "cmp": {"vc_only": 0, "not_in_vc": 0, "not_in_vc_names": [], "ambiguous": 0, "matched": 0,
                   "vm_rule": ", ".join(o["vm_match"]) or "(none)",
                   "vm_exclude": ", ".join(o["vm_exclude"]) or "(none)", "vc_read": False}}
    if snap.get("groups_why"):
        out["notes"].append(_txt(snap["groups_why"], 500))
    membership_until = None
    groups_until = None
    groups_incomplete = ""
    if rows is not None and (o["group_by"] == "groups" or snap.get("groups") is not None or snap.get("groups_at") is not None or snap.get("groups_why")):
        gat = _num(snap.get("groups_at"))
        groups_until = gat + GROUPS_EVERY + 2 * o["seconds"] if gat is not None else None
        if not snap.get("groups") or snap.get("groups_why"):
            groups_incomplete = _txt(snap.get("groups_why"), 500) or "the SolarWinds groups were not read"
        elif isinstance(snap.get("groups"), dict) and snap["groups"].get("cut"):
            groups_incomplete = "the group membership read was incomplete"
        if groups_incomplete:
            groups_until = None
    if rows is not None and o["group_by"] == "groups":       # the services need their members: not read or cut is not whole
        membership_until = groups_until
        if groups_incomplete:
            out["incomplete"].append(groups_incomplete)
    out["membership_until"] = membership_until
    out["groups_until"] = groups_until
    if groups_incomplete:
        out["groups_incomplete"] = groups_incomplete
    membership_old = o["group_by"] == "groups" and not groups_incomplete and (membership_until is None or now >= membership_until)
    if any(n.startswith("custom property") for n in snap.get("notes") or []):
        out["incomplete"].append("the custom property %s was not read - nodes not in their services" % o["group_by"][7:])
    if rows is None:
        out["incomplete"].append("SolarWinds not read yet" if feed["state"] == "never" else "SolarWinds: " + feed["why"])
        rows = []
    nodes_cut = snap.get("cut") or len(rows) > o["max_nodes"]
    if nodes_cut:
        out["incomplete"].append("only the first %d nodes were read (portal_wall_monitor_max_nodes)" % o["max_nodes"])
        rows = _cap_rows(rows, o["max_nodes"])
    if rows == [] and feed["state"] == "ok":
        out["incomplete"].append("SolarWinds answered with no node (does the account see the nodes?)")
    prop = o["group_by"].split(":", 1)[1] if o["group_by"].startswith("custom:") else ""
    svc_from = str(o.get("service_from") or "group:svc_*").strip()
    site_from = str(o.get("site_from") or "group:loc_*").strip()
    svc_prop = svc_from.split(":", 1)[1].strip() if svc_from.lower().startswith("property:") else ""
    site_prop = site_from.split(":", 1)[1].strip() if site_from.lower().startswith("property:") else ""
    owner_prop_raw = o.get("owner_property", DEFAULTS["owner_property"])
    owner_prop = str(owner_prop_raw).strip() if isinstance(owner_prop_raw, str) else ""
    if owner_prop and not IDENT.match(owner_prop):
        owner_prop = ""
    out["owner_property"] = owner_prop
    out["alerts"] = snap.get("alerts")
    out["alerts_why"] = str(snap.get("alerts_why") or "")
    out["temps"] = snap.get("temps")
    out["temps_why"] = str(snap.get("temps_why") or "")
    by_id, odd = {}, 0
    lastsync = not any("LastSync" in x for x in snap.get("notes") or [])     # this Orion gives a node's last poll
    for r in rows:
        if not isinstance(r, dict) or not valid_id(r.get("NodeID")):
            odd += 1
            continue
        rt, loss = _num(r.get("ResponseTime")), _num(r.get("PercentLoss"))
        um = r.get("UnManaged")
        status = sw_code(r.get("Status"))
        unmanaged = str(um).strip().lower() in ("true", "1")
        desc = _txt(r.get("StatusDescription"), None)
        up = (status == UP and not unmanaged and loss is not None and loss < 100 and rt is not None and rt >= 0
              and (not desc or UP_DESC.fullmatch(desc.strip())))   # only SolarWinds' own "Node status is Up." - a
        #                                                   history ("previous status: Up") or any other text is not up
        warn = (status == WARN and not unmanaged and (loss is None or loss < 100)
                and (not desc or WARN_DESC.fullmatch(desc.strip())))
        c = UP if up else DOWN if status == DOWN and not unmanaged else WARN if warn else UNKNOWN
        nid = str(r["NodeID"])
        svc_val = _txt(r.get("cp_service") if svc_prop and svc_prop != prop else r.get("cp_group"), 80) if svc_prop else ""
        site_val = _txt(r.get("cp_site") if site_prop and site_prop not in (prop, svc_prop) else (r.get("cp_service") if site_prop and site_prop == svc_prop else r.get("cp_group")), 80) if site_prop else ""
        if owner_prop:
            raw_own = (r.get("cp_group") if owner_prop == prop else
                       (r.get("cp_service") if owner_prop == svc_prop else
                        (r.get("cp_site") if owner_prop == site_prop else
                         (r.get("cp_owner") if "cp_owner" in r else r.get(owner_prop)))))
            owner_val = _txt(raw_own, 80)
        else:
            owner_val = ""
        if nid in by_id:
            by_id[nid].update(c=UNKNOWN, desc="")
            by_id[nid]["cp"].add(_txt(r.get("cp_group"), None))
            by_id[nid]["cp"].update(r.get("_claimed_groups", ()))
            if svc_val and not by_id[nid].get("svc_cp"):
                by_id[nid]["svc_cp"] = svc_val
            if site_val and not by_id[nid].get("site_cp"):
                by_id[nid]["site_cp"] = site_val
            if owner_val and not by_id[nid].get("owner_cp"):
                by_id[nid]["owner_cp"] = owner_val
            continue
        um_from = _valid_sw_ts(r.get("UnManageFrom")) if unmanaged else None
        um_until = _valid_sw_ts(r.get("UnManageUntil")) if unmanaged else None
        last_up_poll = _valid_sw_ts(r.get("LastSystemUpTimePollUtc"))
        by_id[nid] = {"id": nid, "name": _txt(r.get("Caption") or r.get("DNS"), None),
                      "at": _num(r.get("_read_at", at)), "dns": _txt(r.get("DNS"), None), "ip": _txt(r.get("IPAddress"), None), "c": UNKNOWN if r.get("_duplicate") else c, "rt": rt, "loss": loss,
                      "desc": desc[:MAX_TEXT], "vendor": _txt(r.get("Vendor"), 60), "model": _txt(r.get("MachineType"), 60),
                      "sys_object_id": _txt(r.get("SysObjectID"), 80),
                      "object_sub_type": _txt(r.get("ObjectSubType"), 40),
                      "node_type": _txt(r.get("NodeType"), 40),
                      "if_count": r.get("InterfaceCount") if isinstance(r.get("InterfaceCount"), int) else (r.get("if_count") if isinstance(r.get("if_count"), int) else None),
                      "os": _txt(r.get("OS") or r.get("OperatingSystem"), 60),
                      "polled": epoch(r.get("LastSync")) if lastsync else None, "cp": {_txt(r.get("cp_group"), None)} if prop else set(),
                      "svc_cp": svc_val, "site_cp": site_val, "owner_cp": owner_val,
                      "unmanaged": unmanaged, "um_from": um_from, "um_until": um_until, "last_up_poll": last_up_poll}
        by_id[nid]["cp"].update(r.get("_claimed_groups", ()))
    nodes = list(by_id.values())
    if odd:
        out["incomplete"].append("%d SolarWinds rows without a NodeID" % odd)
    structural_gap = bool(out["incomplete"])
    if membership_old:
        out["incomplete"].append("SolarWinds group membership is not current")
    unknown = sum(1 for n in nodes if n["c"] == UNKNOWN)
    if unknown:
        out["incomplete"].append("%d node%s with a status SolarWinds does not know (grey)" % (unknown, "" if unknown == 1 else "s"))
    # ---- groups: SolarWinds groups (direct node members) or a node custom property's value; portal_wall_monitor_groups limits and orders
    gnames, member, ambiguous_names = {}, {}, set()
    if prop:
        for n in nodes:
            for group in sorted(n["cp"]):
                if group:
                    gnames.setdefault(group.casefold(), group)
                member.setdefault(n["id"], []).append(group.casefold())
        swst = {}
    else:
        g = snap.get("groups") or {}
        swst, names_by_id = {}, {}
        for gid, name, st in g.get("list") or []:
            name = _txt(name, None)
            key = name.casefold()
            names_by_id.setdefault(str(gid), set()).add(name)
            if name:
                gnames.setdefault(key, name)
            code = sw_code(st)
            swst[key] = code if swst.get(key, code) == code else UNKNOWN
        for names in names_by_id.values():
            if len(names) > 1:
                ambiguous_names.update(name.casefold() for name in names)
        swst.update(dict.fromkeys(ambiguous_names, UNKNOWN))
        for nid, gids in (g.get("members") or {}).items():
            member[str(nid)] = [name.casefold() for gid in gids for name in names_by_id.get(str(gid), ())]
    if ambiguous_names:
        out["incomplete"].append("conflicting names for a SolarWinds container ID")
    missing = member.keys() - {n["id"] for n in nodes}
    if missing:
        out["incomplete"].append("%d group members not in the node read" % len(missing))
    want = [x.casefold() for x in o["groups"]]
    used = {k for claims in member.values() for k in claims}
    if want:
        order = [k for k in want if k in gnames]
    else:
        order = sorted((k for k in gnames if k in used), key=lambda k: gnames[k].casefold())
    gi_of = dict((k, i) for i, k in enumerate(order))
    groups = [[gnames[k], "c" if prop else "g", swst.get(k, "")] for k in order]
    nog = len(groups)
    # A filtered or blank claim belongs to the ungrouped tile.
    def group_indices(nid):
        return sorted({gi_of.get(k, nog) for k in member.get(nid, ())}) or [nog]

    ambiguous_groups = {gi_of.get(k, nog) for k in ambiguous_names}
    fallback_status = worst_status(swst[k] for k in (used | ambiguous_names) - gi_of.keys() if k in swst)
    groups.append([NO_GROUP, "n", fallback_status])
    # ---- vCenter
    rx = o["vm_match"]
    ex = o["vm_exclude"]
    vm_owners = Counter()
    vms, vcs = vcenter_vms(view, now, late, vm_owners)
    vc_ident = set()
    esxi_ident = set()
    for sk, sv in ((view or {}).get("sources") or {}).items():
        if not isinstance(sv, dict) or sv.get("kind") != "vcenter":
            continue
        for raw_host in (sv.get("name"), sk[8:] if isinstance(sk, str) and sk.startswith("vcenter:") else sk):
            hs = str(raw_host or "").strip().rstrip(".").casefold()
            if not hs:
                continue
            if hs.startswith("[") and "]" in hs:
                hs = hs[1:hs.index("]")]
            elif ":" in hs:
                hs = hs.split(":", 1)[0]
            fqdn_h = _full(hs)
            if fqdn_h:
                vc_ident.add(fqdn_h)
        for h_rec in ((sv.get("snap") or {}).get("hosts") or ()):
            if isinstance(h_rec, dict):
                fq_esx = _full(h_rec.get("name"))
                if fq_esx:
                    esxi_ident.add(fq_esx)

    def _is_vc_appliance(v):
        # Exact rules only: vm_exclude globs on name/guest/guest OS/guest_id, vmp/vcv infra hostnames,
        # and exact vCenter FQDN match (never IP, never short-name prefix, never free-text annotation words).
        if _vm_glob(ex, v.get("name"), v.get("guest"), v.get("os"), v.get("guest_os"), v.get("guest_id")):
            return True
        if _is_vi_hostname(v.get("name"), v.get("guest")):
            return True
        if vc_ident:
            for cand in (v.get("name"), v.get("guest")):
                fq = _full(cand)
                if fq and fq in vc_ident:
                    return True
        return False

    excluded_vms = []
    kept_vms = []
    for v in vms:
        if _is_vc_appliance(v):
            excluded_vms.append(v)
        else:
            kept_vms.append(v)
    vms = kept_vms
    excluded_vc_ident = set(vc_ident)
    for v in excluded_vms:
        excluded_vc_ident.update({_full(v["name"]), _full(v["guest"])} - {""})
    solar_owners = Counter()
    for n in nodes if vms else []:
        solar_owners.update(_identity(n["name"], n["dns"], n["ip"])[0])
    out["vcs"] = [[v[0], v[2], v[3]] for v in vcs]
    # "not found in vCenter" only when every vCenter's read is current (else a VM may just be unread there)
    out["cmp"]["vc_read"] = bool(vcs) and all(v[1] for v in vcs)
    # SolarWinds whole and current: only then may a VM be said "not monitored in SolarWinds"
    sw_whole = rows is not None and not out["incomplete"] and feed["state"] == "ok" and at is not None and now < at + sw_late
    deadlines = [membership_until] if membership_until is not None else []
    if feed["state"] == "ok" and at is not None and now < at + sw_late:
        deadlines.append(at + sw_late)
    poll_stale = out["poll_stale"]
    excluded_nodes = {
        ni for ni, n in enumerate(nodes)
        if _vm_glob(ex, n["vendor"], n["model"], n["name"], n["dns"], n.get("os"))
        or _is_vi_hostname(n["name"], n["dns"])
        or (excluded_vc_ident and (({_full(n["name"]), _full(n["dns"])} - {""}) & excluded_vc_ident))
        or (esxi_ident and (({_full(n["name"]), _full(n["dns"])} - {""}) & esxi_ident))
    }
    excluded_nids = {nodes[ni]["id"] for ni in excluded_nodes}
    excluded_ident = set()
    for ni in excluded_nodes:
        n = nodes[ni]
        excluded_ident.update({_full(n["name"]), _full(n["dns"])} - {""})
    if excluded_ident:
        vms = [v for v in vms if not (({_full(v["name"]), _full(v["guest"])} - {""}) & excluded_ident)]
    vm_cand_idx = [ni for ni in range(len(nodes)) if ni not in excluded_nodes]
    raw_pairs, used_vm = match([nodes[ni] for ni in vm_cand_idx], vms) if (vms and vm_cand_idx) else ({}, set())
    pairs = {vm_cand_idx[k]: v for k, v in raw_pairs.items()}
    identities_complete = not nodes_cut and not odd and not missing and all(v[2] is not None for v in vcs)
    override_until = None
    sources = (view or {}).get("sources") or {}
    # A collapsed endpoint no longer gets an independent read. A cloned vCenter can share the UUID and moIds.
    collapsed = any(s.get("aliases") for s in sources.values() if isinstance(s, dict) and s.get("kind") == "vcenter")
    if (identities_complete and out["cmp"]["vc_read"] and not collapsed and len(rows) == len(nodes)
            and nodes and not any(r.get("_duplicate") for r in rows)
            and all(n["at"] is not None and 0 < n["at"] <= now < n["at"] + sw_late for n in nodes)):
        override_until = min(min(v[2] + late for v in vcs), min(n["at"] + sw_late for n in nodes))
    codes = {}
    built = []
    tabs = {"hosts": {}, "models": {}}

    def idx(t, v):
        if not v:
            return -1
        d = tabs[t]
        if v not in d:
            d[v] = len(d)
            out[t].append(v)
        return d[v]
    for ni, n in enumerate(nodes):
        gl = group_indices(n["id"])
        gi = gl[0]
        c, why, flags, vcode, host, vci = n["c"], "", "", "", "", -1
        why = _since_words(c, n["rt"], n["loss"])
        vi = pairs.get(ni)
        if ni in pairs and vi is None:
            flags += "a"
            out["cmp"]["ambiguous"] += 1
        pa = now - n["polled"] if n["polled"] is not None else None
        expired = pa is not None and now >= n["polled"] + poll_stale
        page_until = n["at"] + sw_late if n["at"] is not None else None
        page_current = feed["state"] == "ok" and page_until is not None and now < page_until
        if pa is None or n["at"] is None or n["polled"] > n["at"] + 120 or expired:
            flags += "o"                        # Orion's own poll of it is old: its status is not current (never green)
            why = (why + " · " if why else "") + ("SolarWinds last polled it %d min ago" % (pa // 60) if expired else
                                                  "SolarWinds gives no reliable last poll time for it")
        if c == UNKNOWN and page_current and "o" not in flags:
            deadlines.append(n["polled"] + poll_stale)
        if vi is not None and identities_complete:
            v = vms[vi]
            out["cmp"]["matched"] += 1
            vcode, host, vci = _vm_code(v), v["host"], v["vc"]
        elif (ni not in pairs and ni not in excluded_nodes and out["cmp"]["vc_read"]
              and _vm_glob(rx, n["vendor"], n["model"])):
            flags += "n"
            out["cmp"]["not_in_vc"] += 1
            if len(out["cmp"]["not_in_vc_names"]) < 20:
                out["cmp"]["not_in_vc_names"].append(_txt(n["name"]))
        until = None
        if page_current and c != UNKNOWN and "o" not in flags and not (structural_gap and c == UP):
            until = min(page_until, n["polled"] + poll_stale)
        if (until is not None and c == DOWN and override_until is not None and vi is not None
                and vcode == "o" and override_match(n, vms[vi], solar_owners, vm_owners)):
            c = OFF
            until = min(until, override_until)
            why = "Powered off (vCenter, as of %s)" % time.strftime("%H:%M", time.gmtime(vcs[vci][2]))
        verdict = VERDICTS[c] if until is not None else "unk"
        said = n["desc"] if verdict not in ("up", "unk") else ""
        words = re.findall(r"\b(up|down|warning|unmanaged|unknown)\b", said.lower())
        if any(word != {"warn": "warning", "off": "unmanaged"}.get(verdict, verdict) for word in words):
            said = ""
        codes["sw:" + n["id"]] = (c, n["at"])
        built.append([gi, _txt(n["name"] or n["ip"] or n["id"]), n["ip"], c, None if n["rt"] is None or n["rt"] < 0 else round(n["rt"]), None if n["loss"] is None else round(n["loss"]),
                      0, 0, why, vcode, idx("hosts", host), vci, flags, n["id"], [x for x in gl if x != gi],
                      n["polled"], said,
                      idx("models", (n["vendor"] + " · " + n["model"]).strip(" ·")), verdict, until])
    if any(n["at"] is None or now >= n["at"] + sw_late for n in nodes):
        out["incomplete"].append("SolarWinds node page not current")
        sw_whole = False
    room = min(200, o["max_nodes"] - len(built))
    for nid in heapq.nsmallest(room, missing):
        missing.remove(nid)  # remaining IDs count in the totals without a placeholder row
        gl = group_indices(nid)
        built.append([gl[0], "Node " + nid, "", UNKNOWN, None, None, 0, 0, "group member not in the node read",
                      "", -1, -1, "", nid, gl[1:], None, "", -1, "unk", None])
    old = sum(1 for r in built if "o" in r[12])
    if old:
        out["incomplete"].append("%d node%s without a current SolarWinds poll (LastSync, limit %d min)" %
                                 (old, "" if old == 1 else "s", o["poll_stale_minutes"]))
        sw_whole = False
    # ---- vCenter inventory without a monitored node
    vco, vc_count = [], 0
    for i, v in enumerate(vms if sw_whole else []):
        if i in used_vm:
            continue
        vc_count += 1
        if len(built) + len(vco) >= o["max_nodes"]:
            continue
        key = "vc:%s:%s" % (vcs[v["vc"]][0], v["id"])
        vco.append([nog + 1, _txt(v["name"]), (v["ip"] or [""])[0], UNKNOWN, None, None, 0, 0, "", "", -1,
                    v["vc"], "v", key, [], None, "", -1, "info", None])
    if vc_count > len(vco):
        out["notes"].append("%d vCenter-only VMs beyond the display limit" % (vc_count - len(vco)))
    if vco:
        groups.append([VC_ONLY, "v", ""])
    out["cmp"]["vc_only"] = vc_count if sw_whole else None        # None: SolarWinds not whole and current - not counted
    built.extend(vco)
    # ---- since: when each left its last code (the tracker, each source by its own read's time), only for what is not up
    # Fallback for DOWN when tracker has no exact transition: Orion.Nodes.LastSystemUpTimePollUtc (single-query SWIS column).
    sn = (since.update(codes, at, whole=sw_whole, gaps={"sw": sw_stale}) if since is not None and at else {})
    node_meta = {}
    cl_tab = []
    cl_idx = {}

    def _cl_i(val):
        if not val:
            return None
        i = cl_idx.get(val)
        if i is None:
            i = len(cl_tab)
            cl_idx[val] = i
            cl_tab.append(val)
        return i

    for row in built:
        nid = row[13]
        node_rec = by_id.get(nid)
        s = sn.get("sw:" + nid)
        src_lbl = ""
        if row[3] == DOWN:
            lup = node_rec.get("last_up_poll") if node_rec else None
            if s and s[1]:
                row[6], row[7], src_lbl = round(s[0]), 1, "tracker"
            elif lup is not None and lup <= now and (not s or lup <= s[0]):
                row[6], row[7], src_lbl = lup, 1, "LastSystemUpTimePollUtc"
            elif s:
                row[6], row[7], src_lbl = round(s[0]), 0, "tracker_first_seen"
        elif s and row[3] in (WARN, UNKNOWN, UNMANAGED):
            row[6], row[7] = round(s[0]), 1 if s[1] else 0
        is_inf = nid in excluded_nids
        if node_rec:
            m_entry = {}
            if is_inf:
                m_entry["is_infra"] = 1
            if node_rec.get("unmanaged"):
                m_entry["unmanaged"] = 1
                if node_rec.get("um_from") is not None:
                    m_entry["unmanage_from"] = node_rec["um_from"]
                if node_rec.get("um_until") is not None:
                    m_entry["unmanage_until"] = node_rec["um_until"]
            if src_lbl:
                m_entry["down_since_src"] = src_lbl
            for mk, rk in (("oid", "sys_object_id"), ("sub", "object_sub_type"), ("nt", "node_type"), ("os", "os")):
                if node_rec.get(rk):
                    m_entry[mk] = _cl_i(node_rec[rk])
            dns_v = node_rec.get("dns") or ""
            nm_v = node_rec.get("name") or ""
            if dns_v and dns_v.split(".", 1)[0].lower() != nm_v.split(".", 1)[0].lower():
                m_entry["dns"] = dns_v
            if node_rec.get("if_count") is not None:
                m_entry["if_count"] = node_rec["if_count"]
            if m_entry:
                node_meta[nid] = m_entry
    if node_meta:
        out["node_meta"] = node_meta
    if cl_tab:
        out["cl_tab"] = cl_tab
    esxi_names = set()
    for _sk, _sv in ((view or {}).get("sources") or {}).items():
        if isinstance(_sv, dict) and _sv.get("kind") == "vcenter":
            for _h in ((_sv.get("snap") or {}).get("hosts") or ()):
                if isinstance(_h, dict) and _h.get("name"):
                    esxi_names.add(str(_h["name"]).strip())
    if esxi_names:
        out["esxi_names"] = sorted(esxi_names)
    built.sort(key=lambda r: (r[0], r[1].casefold()))
    out["groups"], out["nodes"] = groups, built
    cnt = dict((k, 0) for k in (UP, WARN, DOWN, OFF, UNMANAGED, UNKNOWN))
    per = [[] for g in groups]
    solar = []
    for r in built:
        if "v" not in r[12]:
            solar.append(r)
            cnt[UNKNOWN if r[18] == "unk" else r[3]] += 1
        for gi in [r[0]] + r[14]:
            per[gi].append(r)
        if r[19] is not None:
            deadlines.append(r[19])
    omitted = [0] * len(groups)
    for nid in missing:
        for gi in group_indices(nid):
            omitted[gi] += 1
    if vco:
        omitted[-1] = vc_count - len(vco)
    for gi, g in enumerate(groups):
        # An empty group is confirmed only by a current, complete read.
        incomplete = structural_gap or (not per[gi] and not sw_whole)
        if g[1] == "v":
            g.append(dict(state="info", label="information only", total=vc_count, up=0, down=0, warn=0, valid_until=None))
            continue
        if gi in ambiguous_groups:
            # Member status is known fleet-wide, but its attribution to this service is uncertain.
            g.append(rollup([], len(per[gi]) + omitted[gi], True, None))
            continue
        g.append(rollup(per[gi], omitted[gi], incomplete or membership_old, at + sw_late if at is not None else None, g[2]))
    area_status = worst_status(g[2] for g in groups)
    if area_status == UNKNOWN and not ambiguous_groups:
        out["incomplete"].append("unknown SolarWinds container status")
    out["verdict"] = rollup(solar, len(missing), structural_gap or membership_old or not solar, None,
                            area_status)
    if membership_until is not None:
        for verdict in [out["verdict"]] + [g[3] for g in groups]:
            if verdict["valid_until"] is not None:
                verdict["valid_until"] = min(verdict["valid_until"], membership_until)
    out["next_expiry"] = min((d for d in deadlines if d > now), default=None)
    cnt[UNKNOWN] += len(missing)
    out["counts"] = cnt
    out["complete"] = not out["incomplete"]
    if svc_prop or site_prop or owner_prop:
        nprops = {}
        for n in nodes:
            entry = {}
            if n.get("svc_cp"):
                entry["service"] = n["svc_cp"]
            if n.get("site_cp"):
                entry["site"] = n["site_cp"]
            if owner_prop and n.get("owner_cp"):
                entry["owner"] = n["owner_cp"]
            if entry:
                nprops[n["id"]] = entry
        if nprops:
            out["node_props"] = nprops
    if (o["groups"] or prop) and isinstance(snap.get("groups"), dict) and snap["groups"].get("list"):
        raw_g = snap["groups"]
        all_names, raw_idx_by_gid = [], {}
        for gid, gname, _ in raw_g.get("list") or []:
            gn = _txt(gname, None)
            if gn:
                if gn not in raw_idx_by_gid.get("_names", {}):
                    raw_idx_by_gid.setdefault("_names", {})[gn] = len(all_names)
                    all_names.append(gn)
                raw_idx_by_gid[str(gid)] = raw_idx_by_gid["_names"][gn]
        by_node = {}
        for nid, gids in (raw_g.get("members") or {}).items():
            idxs = sorted({raw_idx_by_gid[str(gid)] for gid in gids if str(gid) in raw_idx_by_gid})
            if idxs:
                by_node[str(nid)] = idxs
        out["all_groups"] = {"names": all_names, "by_node": by_node, "cut": bool(raw_g.get("cut"))}
    return out


def worst_status(codes):
    present = set(codes)
    return next((code for code in (UNKNOWN, DOWN, WARN, UP) if code in present), "")


def rollup(rows, missing, incomplete, empty_until, container_status=""):
    counts = Counter(r[18] for r in rows)
    until = min((r[19] for r in rows if r[19] is not None), default=empty_until)
    if incomplete or missing or counts["unk"]:
        state, until = "stale", None
    elif container_status == UNKNOWN:
        state = "stale"
    elif container_status == DOWN or counts["down"]:
        state = "crit"
    elif container_status == WARN or counts["warn"]:
        state = "warn"
    else:
        state = "ok" if rows and counts["up"] and counts["up"] + counts["off"] == len(rows) else "off"
    label = {"crit": "down", "warn": "warning", "ok": "up", "off": "powered off" if counts["off"] else "no monitored nodes",
             "stale": "unknown" if container_status == UNKNOWN and until is not None else "not current"}[state]
    return dict(state=state, label=label, total=len(rows) + missing, up=counts["up"], down=counts["down"],
                warn=counts["warn"], valid_until=until, powered_off=counts["off"])


def conds(fm, now):
    """the Ops monitor wall conditions: per group, one for its nodes down (critical) and one for its nodes warning - a node in two
    groups counts in both; the vCenter-only group none (the VMware area has those VMs). -> (conds, ok ids)."""
    cs, ok = [], []
    if not fm or fm["feed"].get("state") != "ok" and fm["feed"].get("asof") is None:
        return cs, ok
    if fm["group_by"] == "groups" and (fm["membership_until"] is None or now >= fm["membership_until"]):
        return cs, ok
    per = {}
    for r in fm["nodes"]:
        if "v" in r[12]:
            continue
        for gi in [r[0]] + list(r[14] or []):
            per.setdefault(gi, []).append(r)
    for gi, g in enumerate(fm["groups"]):
        if g[1] == "v":
            continue
        rs = per.get(gi, [])
        verdict = g[3]
        can_clear = verdict["state"] == "ok" and now < (_num(verdict.get("valid_until")) or 0)
        for state, kind, word, sev in (("down", "fleetdown", "down", "crit"), ("warn", "fleetwarn", "warning", "warn")):
            if not verdict[state] and not can_clear:
                continue
            bad = sorted([r for r in rs if r[18] == state and now < (_num(r[19]) or 0)], key=lambda r: (r[6] or now, r[1]))
            cid = "fleet:%s:%s" % (kind[5:], g[0])
            if not bad:
                if can_clear:
                    ok.append(cid)
                continue
            names = ", ".join(r[1] for r in bad[:3]) + (" +%d more" % (len(bad) - 3) if len(bad) > 3 else "")
            starts = [r[6] for r in bad if r[6]]
            node_details = [{"name": r[1], "ip": r[2], "status": "down" if state == "down" else "warn",
                             "since": r[6] or None, "exact": bool(r[7])} for r in bad[:10]]
            cs.append({"id": cid, "kind": kind, "sev": sev, "t": "%s: %d node%s %s - %s" % (g[0], len(bad), "" if len(bad) == 1 else "s", word, names),
                       "obj": " · ".join("%s %s%s" % (r[1], r[2] or "no IP", (" - " + r[8]) if r[8] else "") for r in bad[:2]) + (" · SolarWinds group" if g[1] == "g" else ""),
                       "feed": "sw:fleet", "group": g[0], "n": len(bad), "start": min(starts) if starts else None,
                       "nodes": node_details})
    return cs, ok


def summary(fm):
    """the area in short for the wall's own answer (/api/wall): counts and the worst groups - the page's Strata / Relay / Metro tiles"""
    if not fm:
        return None
    worst = [[g[0], g[3]["down"], g[3]["warn"]] for g in fm["groups"] if g[1] != "v" and (g[3]["down"] or g[3]["warn"])]
    worst.sort(key=lambda group: (-group[1], -group[2], group[0]))
    return {**fm["verdict"], "counts": fm["counts"],
            "groups": len([g for g in fm["groups"] if g[1] in ("g", "c")]), "worst": worst[:6],
            "cmp": dict((k, fm["cmp"][k]) for k in ("vc_only", "not_in_vc", "ambiguous")), "complete": fm.get("complete", False)}

def extend(wall, fleet, why, tracker, now):
    """Add the preview area after building the base wall. Track its conditions independently."""
    from wall_model import Tracker, fstate
    kinds = {
        "fleetdown": {"area": "monitor", "sev": "crit", "label": "A node of a service group down in SolarWinds", "grp": "fleet"},
        "fleetwarn": {"area": "monitor", "sev": "warn", "label": "A node of a service group warning in SolarWinds", "grp": "fleet"},
    }
    inc = fleet["incomplete"] if fleet is not None else [why]
    area = dict(id="monitor", name="Ops monitor", short="Monitor", sub="SolarWinds", team="Service owners",
                on=fleet is not None, built=True, feeds=["sw:fleet"] if fleet is not None else [],
                complete=not inc, incomplete=inc[:5], not_on_wall="Individual node alerts and SolarWinds events.")
    wall["areas"].append(area)
    wall["kinds"].update(kinds)
    if fleet is None:
        area["why"] = why
        return
    feed = dict(fleet["feed"])
    feed["fresh"] = fstate(None if feed["asof"] is None else max(0, now - feed["asof"]), feed)
    wall["feeds"]["sw:fleet"] = feed
    wall["fleet"] = summary(fleet)
    conditions, recovered = conds(fleet, now)
    for c in conditions:
        c.update(area="monitor", sev=kinds[c["kind"]]["sev"], seen=feed["asof"], end=None)
    if tracker is not None:
        if not hasattr(tracker, "fleet"):
            tracker.fleet = Tracker()
        conditions = tracker.fleet.update(conditions, now, set(recovered))
    wall["conds"].extend(conditions)
    # 1.141.0: enrich ESXi outage card hosts (IP) and affected VMs (SolarWinds service group) when Ops monitor is active
    esxi = (wall.get("cards") or {}).get("esxi")
    if isinstance(esxi, dict) and esxi.get("hosts"):
        gnames = fleet.get("groups") or []
        by_name = {}
        for row in fleet.get("nodes") or ():
            if not isinstance(row, (list, tuple)) or len(row) < 13 or "v" in str(row[12]):
                continue
            gi = row[0]
            ginfo = gnames[gi] if isinstance(gi, int) and 0 <= gi < len(gnames) else None
            gname = ginfo[0] if ginfo and ginfo[1] in ("g", "c") else ""
            nm = str(row[1] or "").strip().casefold()
            ip = str(row[2] or "").strip()
            if nm:
                by_name.setdefault(nm, (gname, ip))
                short_nm = nm.split(".", 1)[0]
                if short_nm and short_nm != nm:
                    by_name.setdefault(short_nm, (gname, ip))
        for h in esxi["hosts"]:
            if not h.get("ip"):
                hn = str(h.get("name") or "").strip().casefold()
                hit = by_name.get(hn) or by_name.get(hn.split(".", 1)[0])
                if hit and hit[1]:
                    h["ip"] = hit[1]
            for v in h.get("vms") or ():
                if not v.get("service"):
                    vn = str(v.get("name") or "").strip().casefold()
                    hit = by_name.get(vn) or by_name.get(vn.split(".", 1)[0])
                    if hit and hit[0]:
                        v["service"] = hit[0]


def ordering(data, log):
    """Reserve a boot number before publishing the first board response."""
    from itertools import count
    import tempfile
    path = os.path.join(data, "wall-fleet-boot")
    import fcntl
    try:
        directory = os.open(data, os.O_RDONLY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            try:
                with open(path) as source:
                    boot = int(source.read()) + 1
            except FileNotFoundError:
                boot = 1
            with tempfile.NamedTemporaryFile(mode="w", dir=data, delete=False) as target:
                target.write(str(boot))
            try:
                os.replace(target.name, path)
            finally:
                if os.path.exists(target.name):
                    os.unlink(target.name)
        finally:
            os.close(directory)
    except (OSError, ValueError) as err:
        boot = int(time.time())
        log({"event": "wall", "fleet": "using clock for boot counter", "why": str(err)})
    return boot, count(1)

class Board:
    """Monitor reader, cached join and ordered answers. The caller holds the wall lock for model and answer."""
    def __init__(self, cfg, log, reader=None):
        self.cfg, self.log, self.reader = cfg, log, reader
        self.boot, self.seq = ordering(cfg.data, log)
        self.cached, self.key, self.body, self.since = None, None, "", None
        if reader is None and not cfg.wall_fleet_why:
            opts = cfg.wall_fleet_opts
            client = None

            def get_client():
                nonlocal client
                if client is None:
                    client = site_swis.Client(opts["swis_url"], cfg.swis_user, cfg.swis_password, verify=cfg.swis_verify,
                                              ca_path=opts["ca"], timeout=cfg.swis_timeout)
                return client
            self.reader = Reader(get_client, opts, log=log, auth_retry=cfg.wall_auth_retry)
        if self.reader is not None:
            self.since = Since(os.path.join(cfg.data, "wall-fleet-since.json"), log=log)

    def viewed(self):
        if self.reader is not None:
            self.reader.viewed()

    def model(self, view, now):
        """Cache the join under the wall lock until a source changes or the first freshness deadline."""
        if self.reader is None:
            return None
        snap = self.reader.snapshot()
        vcs = tuple(sorted((k, s.get("at"), s.get("fleet_read_at"), bool(s.get("aliases")), s.get("state")) for k, s in ((view or {}).get("sources") or {}).items()
                           if isinstance(s, dict) and s.get("kind") == "vcenter"))
        key = (snap.get("at"), snap.get("state"), snap.get("reads"), snap.get("why"),
               snap.get("groups_why"), snap.get("groups_at"), snap.get("groups_tried"),
               snap.get("alerts_at"), snap.get("alerts_why"), snap.get("temps_at"), snap.get("temps_why"), vcs)
        expiry = (self.cached or {}).get("next_expiry")
        if key != self.key or self.cached is None or (expiry is not None and now >= expiry):
            self.cached = model(snap, view, self.cfg.wall_fleet_opts, now, since=self.since)
            self.key, self.body = key, ""
        return self.cached

    def answer(self, collector):
        now, seq = time.time(), next(self.seq)
        try:
            self.viewed()
            fm = self.model(collector.view() if collector is not None else None, now)
            if fm is None:
                return 404, json.dumps(dict(boot=self.boot, seq=seq, error=self.cfg.wall_fleet_why))
            if not self.body:
                fields = dict(fm, zone=self.cfg.tz_name or "UTC", title=self.cfg.wall_title, enclave=self.cfg.wall_enclave)
                del fields["now"]
                self.body = json.dumps(fields, separators=(",", ":"), default=str)[1:]
            return 200, '{"now":%s,"boot":%d,"seq":%d,%s' % (now, self.boot, seq, self.body)
        except Exception as err:
            self.log({"event": "wall", "fleet": "not made", "why": _txt(err, 200)})
            return 503, json.dumps(dict(boot=self.boot, seq=seq, error="The Ops monitor answer could not be made."))
