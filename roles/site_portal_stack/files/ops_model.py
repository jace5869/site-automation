"""1.150.0 / 1.153.0 / 1.157.0: Operations VI & NetApp model (read-only alerts) and feedback store.

Reads real live feeds from wall_live Collector (vCenters, clusters, hosts, datastores,
VMs, ONTAP aggregates/volumes/LUNs/SnapMirror/nodes/versions), SolarWinds fleet snapshot
(host status, unmanaged windows, service/priority tags, AD DC identification), wall_model
conditions & capacity trend, and NetApp report DB (growth, days-to-full, disks/spares,
EMS events, perf top-10). Standard library only.
"""
import collections
import csv
import datetime
import fnmatch
import hashlib
import io
import json
import math
import os
import re
import threading

from netapp_live import PARTS as NETAPP_PARTS
from ontap_keys import lun_rel      # 1.157.0: the one LUN identity rule (a tiny standalone module)
import time
from urllib.parse import quote

from ops_glance import (VOLUME_DOWN, counted_storage, problem_members, page_causes, tv_rows, ALERT_SEV_CSS, ALERT_SEV_RANK,
                        build_glance, chain_id as _chain_id)

try:
    import ops_match
except ImportError:
    ops_match = None

try:
    import wall_model
except ImportError:
    wall_model = None

try:
    from ask_vmware import ask_row_key as _ask_row_key
except ImportError:
    def _ask_row_key(kind, vc="", name="", dc=""):
        prefix = {"vm": "vm", "host": "h", "cluster": "cl", "datastore": "ds", "alarm": "al"}.get(str(kind or "").lower(), "r")
        parts = [str(vc or "").strip().casefold(), str(dc or "").strip().casefold(), str(name or "").strip().casefold()]
        return "%s-%s" % (prefix, hashlib.sha256("\x1f".join(parts).encode("utf-8", "replace")).hexdigest()[:16])

DOWN_STATES = ("notResponding", "disconnected")
LUN_BAD_STATES = (
    "offline", "restricted", "error", "mixed", "nvfail",
    "space_error", "foreign_lun_error", "aggregate_offline", "volume_offline",
)
VALID_RATINGS = ("useful", "wrong", "noisy")
VALID_ITEM_TYPES = ("tile", "alert", "host", "datastore", "netapp", "page", "cluster", "volume", "aggregate")
VALID_LAYOUTS = ("split", "grid", "tabbed", "overview", "vmware", "netapp", "whatbreaks")
VALID_ACTIONS = ("unmanage", "remanage", "enter_maintenance", "exit_maintenance")
VALID_DURATIONS = ("1h", "4h", "8h", "until")
HOST_NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")
FEEDBACK_KEEP = 2000
FEEDBACK_COMMENT_MAX = 500
ALERT_SEV_WORD = {"P3": "Info", "P2": "Warning", "P1": "Critical"}
OPS_MODEL_VERSION = 1
TB = float(1024 ** 4)
GB = float(1024 ** 3)


def _clean(s, maxlen=200):
    t = re.sub(r"[\r\n\t\x00-\x1f\x7f]+", " ", str(s or "")).strip()
    return t[:maxlen]


def _slug(s, fallback="item"):
    out = re.sub(r"[^a-z0-9]+", "-", str(s or "").strip().lower()).strip("-")
    return (out or fallback)[:80]


def _short(name):
    s = str(name or "").strip()
    return s.split(".", 1)[0] if "." in s else s


def _iso_epoch(v):
    if v is None or v == "" or v is False:
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        if not math.isfinite(f) or f <= 0:
            return None
        if f > 1e11:
            f = f / 1000.0
        if f < 31536000 or f >= 253370764800:
            return None
        return f
    s = str(v).strip()
    if not s:
        return None
    if re.match(r"^\d+(?:\.\d+)?$", s):
        return _iso_epoch(float(s))
    try:
        t = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.datetime.fromisoformat(t)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        ts = dt.timestamp()
        if ts < 31536000 or ts >= 253370764800:
            return None
        return ts
    except ValueError:
        return None


def _fmt_dur(sec):
    if sec is None or not isinstance(sec, (int, float)) or not math.isfinite(sec) or sec < 0:
        return ""
    m = max(0, int(sec // 60))
    if m < 60:
        return "%dm" % m
    if m < 1440:
        h, rm = divmod(m, 60)
        return ("%dh %dm" % (h, rm)) if rm else ("%dh" % h)
    d, rem_m = divmod(m, 1440)
    h = rem_m // 60
    return ("%dd %dh" % (d, h)) if h else ("%dd" % d)


def _fmt_utc(ts, zone="UTC"):
    if not ts or not isinstance(ts, (int, float)):
        return "Not read"
    try:
        dt = datetime.datetime.fromtimestamp(float(ts), datetime.timezone.utc)
        if zone and zone != "UTC":
            try:
                from zoneinfo import ZoneInfo
                dt = dt.astimezone(ZoneInfo(zone))
                return dt.strftime("%Y-%m-%d %H:%M %Z")
            except Exception:  # pylint: disable=broad-except
                pass
        return dt.strftime("%Y-%m-%d %H:%M UTC")
    except (OSError, ValueError, OverflowError):
        return "Not read"


def _alert_key(source, object_id, condition):
    """Stable collision-free alert key: source|sha256(full_object_id)|condition (never truncates object_id)."""
    src = _clean(source, 40).lower().replace("|", "_") or "ops"
    obj_hash = hashlib.sha256(str(object_id or "").encode("utf-8")).hexdigest()
    raw_cond = re.sub(r"[\r\n\t\x00-\x1f\x7f]+", " ", str(condition or "")).strip().lower().replace("|", "_")
    if len(raw_cond) > 60:
        cond = "%s:%s" % (raw_cond[:20], hashlib.sha256(raw_cond.encode("utf-8")).hexdigest()[:32])
    else:
        cond = raw_cond or "alert"
    return "%s|%s|%s" % (src, obj_hash, cond)


def _stale_sev(raw_sev, is_stale):
    """Stale never improves: an aged crit/warn sample keeps its severity; only ok becomes unknown."""
    if is_stale and raw_sev == "ok":
        return "unknown"
    return raw_sev


def _unread_clusters_label(count):
    n = int(count or 0)
    if n <= 0:
        return ""
    return "1 cluster not read" if n == 1 else "%d clusters not read" % n


def _n_plus_one(hosts, members, cpu_crit, mem_crit):
    """Test the loss of the largest active capacity independently for CPU and RAM."""
    if set(members or ()) - {h["name"] for h in hosts}:
        return None
    if any(h.get("state") not in ("connected", "notResponding", "disconnected") for h in hosts):
        return None
    if any(h.get("state") == "connected" and h.get("maint") is None for h in hosts):
        return None
    active = [h for h in hosts if not h.get("maint") and h.get("state") == "connected"]
    if len(active) < 2:
        return False if hosts else None
    for capacity, usage, scale, limit in (("cpu_capacity", "cpu_used_mhz", 1, cpu_crit),
                                         ("mem_capacity", "mem_used_mb", 1048576, mem_crit)):
        if any(not isinstance(h.get(capacity), (float, int)) or h[capacity] <= 0 or
               not isinstance(h.get(usage), (float, int)) or h[usage] < 0 for h in active):
            return None
        remaining = sum(h[capacity] for h in active) - max(h[capacity] for h in active)
        if sum(h[usage] for h in active) * scale * 100 >= remaining * limit:
            return False
    return True


def _dedup_ds_vm_totals(ds_list):
    """Deduplicate affected VMs and P1 counts across a list of matched datastores."""
    uniq = {}
    max_vms = 0
    max_p1 = 0
    for d in ds_list or ():
        for vid in d.get("unread_vm_ids") or ():
            uniq.setdefault((d.get("vc") or "", vid), False)
        for v in d.get("vms") or ():
            vid = v.get("id") or v.get("name")
            if not vid:
                continue
            k = (d.get("vc") or "", vid)
            uniq[k] = uniq.get(k, False) or (v.get("pri") == "P1")
        max_vms = max(max_vms, int(d.get("vm_count") or 0))
        max_p1 = max(max_p1, int(d.get("p1_count") or 0))
    return max(len(uniq), max_vms), max(sum(1 for is_p1 in uniq.values() if is_p1), max_p1)


def _fmt_tb(b):
    if b is None or not isinstance(b, (int, float)) or b < 0:
        return "—"
    if b >= TB:
        return "%.1f TB" % (b / TB)
    return "%.0f GB" % (b / GB)


def _fmt_window(span_s):
    """Format a sample history span in seconds as a human-readable observation window."""
    if span_s is None or not isinstance(span_s, (int, float)) or not math.isfinite(span_s) or span_s <= 0:
        return ""
    if span_s < 45.0:
        return "last %ds" % max(1, int(round(span_s)))
    if span_s < 120.0 * 60.0:
        return "last %d min" % max(1, int(round(span_s / 60.0)))
    if span_s >= 23.5 * 3600.0:
        return "last 24h"
    return "last %dh" % max(2, int(round(span_s / 3600.0)))


def _sample_window(samples, now, points=12):
    """Downsample (ts, val) history over the last 24h -> (values, window_label, span_seconds)."""
    if not samples:
        return [], "", 0.0
    cutoff = float(now) - 86400.0
    valid = []
    has_ts = False
    for item in samples:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            t, v = item[0], item[1]
            if isinstance(t, (int, float)) and isinstance(v, (int, float)) and math.isfinite(v) and t >= cutoff:
                valid.append((float(t), round(float(v), 1)))
                has_ts = True
        elif isinstance(item, (int, float)) and math.isfinite(item):
            valid.append((float(now), round(float(item), 1)))
    if not valid:
        return [], "", 0.0
    valid.sort(key=lambda x: x[0])
    span_s = max(0.0, valid[-1][0] - valid[0][0]) if (has_ts and len(valid) >= 2) else 0.0
    win_lbl = _fmt_window(span_s) if span_s > 0 else ("current" if len(valid) <= 1 else "recent")
    vals = [v for _, v in valid]
    if len(vals) <= points:
        return vals, win_lbl, span_s
    step = float(len(vals) - 1) / float(points - 1)
    return [vals[int(round(i * step))] for i in range(points)], win_lbl, span_s


def _sample_24h(samples, now, points=12):
    """Downsample (ts, val) history over the last 24h into <= points numeric values."""
    vals, _, _ = _sample_window(samples, now, points=points)
    return vals


def _fresh_state(age_s, late_s=180, stale_s=600):
    if age_s is None or age_s < 0:
        return "stale"
    if age_s >= stale_s:
        return "stale"
    if age_s >= late_s:
        return "late"
    return "ok"


def _pri_label(pri_num):
    if pri_num == 1:
        return "P1"
    if pri_num == 2:
        return "P2"
    return "P3"


def _build_fleet_lookup(fleet_snap, opts):
    """Build case-insensitive lookup maps from SolarWinds fleet snapshot."""
    by_key = {}
    ad_dcs = set()
    if not isinstance(fleet_snap, dict):
        return by_key, ad_dcs
    nodes = fleet_snap.get("nodes") or []
    node_meta = fleet_snap.get("node_meta") or {}
    fleet_groups = fleet_snap.get("groups") or []
    all_groups = fleet_snap.get("all_groups") or {}
    group_names = all_groups.get("names") or []
    groups_by_node = all_groups.get("by_node") or {}
    by_short = {}
    if wall_model:
        svc_rule = wall_model.parse_source_rule(opts.get("service_from"))[:2]
        pri_map = wall_model.parse_service_priority(opts.get("service_priority"))[0]
    for n in nodes:
        props = None
        if isinstance(n, (list, tuple)) and len(n) >= 15:
            # wall_fleet.ROW: use its freshness-aware verdict for status.
            if "v" in (n[12] or ""):       # VMware-only entry
                continue
            nid = str(n[13])
            if all_groups:
                groups = [group_names[i] for i in groups_by_node.get(nid, ())
                          if isinstance(i, int) and 0 <= i < len(group_names)]
            else:
                groups = [fleet_groups[i][0] for i in [n[0], *(n[14] or ())]
                          if isinstance(i, int) and 0 <= i < len(fleet_groups) and fleet_groups[i][1] in ("g", "c")]
            props = (fleet_snap.get("node_props") or {}).get(nid)
            meta = node_meta.get(nid) or {}
            verdict = n[18] if len(n) > 18 else "unk"
            n = dict(meta, caption=n[1], ip=n[2], status=verdict, since=n[6], groups=groups)
        if not isinstance(n, dict):
            continue
        cap = str(n.get("caption") or n.get("Caption") or n.get("name") or "").strip()
        dns = str(n.get("dns") or n.get("DNS") or "").strip()
        ip = str(n.get("ip") or n.get("IPAddress") or "").strip()
        if not cap and not dns:
            continue
        groups = list(n.get("groups") or ())
        memberships = []
        if wall_model:
            resolved = wall_model.resolve_node_service_site(
                cap or dns, groups=groups, svc_rule=svc_rule, pri_map=pri_map,
                service_names=opts.get("service_names"), service_hosts=opts.get("service_hosts"),
                node_props=props or n, fleet_gb=fleet_snap.get("group_by"), c_groups=groups,
            )
            memberships = sorted((item["pri"], item["name"]) for item in resolved["services"] if item["pri"])
        else:
            memberships = [(3, g[4:].replace("_", " ").strip()) for g in groups
                           if isinstance(g, str) and g.lower().startswith("svc_")]
        svc_pri, svc_name = memberships[0] if memberships else (3, "")
        is_dc = False
        low_cap = _short(cap or dns).lower()
        if any("directory" in str(g or "").lower() or "active directory" in str(g or "").lower() for g in groups):
            is_dc = True
        if "active directory" in svc_name.lower() or "directory" in svc_name.lower():
            is_dc = True
        if re.match(r"^(?:[a-z]{2}[a-z0-9]{4})?(?:adir)?dc\d+$", low_cap):
            is_dc = True
        if is_dc:
            if not svc_name:
                svc_pri = 1
                svc_name = "Active Directory"
            for tok in (cap, dns, _short(cap), _short(dns)):
                if tok:
                    ad_dcs.add(tok.lower())

        rec = {
            "caption": cap,
            "dns": dns,
            "ip": ip,
            "status": n.get("status") if n.get("status") is not None else n.get("Status"),
            "raw_status": str(n.get("raw_status") or n.get("status_text") or "").strip(),
            "unmanaged": bool(n.get("unmanaged") or n.get("UnManaged") or str(n.get("status") or "").lower() in ("unmanaged", "unmgd", "9")),
            "unmanage_from": n.get("unmanage_from") if n.get("unmanage_from") is not None else n.get("UnManageFrom"),
            "unmanage_until": n.get("unmanage_until") if n.get("unmanage_until") is not None else n.get("UnManageUntil"),
            "unmanage_reason": str(n.get("unmanage_reason") or n.get("CustomComment") or n.get("Comments") or "").strip(),
            "since": n.get("since") if n.get("since") is not None else n.get("down_since"),
            "service": svc_name or "",
            "memberships": [{"name": name, "pri": _pri_label(pri)} for pri, name in memberships[1:]],
            "pri": svc_pri,
            "is_dc": is_dc,
        }
        for tok in (cap, dns):
            k = tok.strip().lower()
            if k:
                by_key.setdefault(k, rec)
                by_short.setdefault(_short(k), rec)
    for k, rec in by_short.items():
        by_key.setdefault(k, rec)
    return by_key, ad_dcs


def _parse_unmanaged(sw_rec, h_raw, now, flag_hours):
    """Build unmanaged descriptor from host snapshot or SolarWinds node."""
    raw_u = h_raw.get("unmanaged")
    if isinstance(raw_u, dict):
        elapsed = raw_u.get("elapsed_hrs")
        since_ts = _iso_epoch(raw_u.get("since") or raw_u.get("from"))
        until_ts = _iso_epoch(raw_u.get("until"))
        if elapsed is None and since_ts is not None:
            elapsed = max(0.0, (float(now) - since_ts) / 3600.0)
        elapsed = float(elapsed or 0.0)
        left_text = str(raw_u.get("left_text") or "").strip()
        if not left_text:
            if until_ts is not None and until_ts > float(now):
                left_text = "%s left" % _fmt_dur(until_ts - float(now))
            elif until_ts is not None and until_ts <= float(now):
                left_text = "Window ended (%s ago)" % _fmt_dur(float(now) - until_ts)
            else:
                left_text = "Until re-manage (%s)" % _fmt_dur(elapsed * 3600.0)
        return {
            "since": since_ts,
            "until": until_ts,
            "elapsed_hrs": round(elapsed, 2),
            "left_text": left_text,
            "flagged": elapsed >= float(flag_hours),
            "reason": _clean(raw_u.get("reason") or "Unmanaged in SolarWinds", 160),
        }
    if sw_rec and sw_rec.get("unmanaged"):
        since_ts = _iso_epoch(sw_rec.get("unmanage_from"))
        until_ts = _iso_epoch(sw_rec.get("unmanage_until"))
        elapsed = max(0.0, (float(now) - since_ts) / 3600.0) if since_ts is not None else 0.0
        if until_ts is not None and until_ts > float(now):
            left_text = "%s left" % _fmt_dur(until_ts - float(now))
        elif until_ts is not None and until_ts <= float(now):
            left_text = "Window ended (%s ago)" % _fmt_dur(float(now) - until_ts)
        elif since_ts is not None:
            left_text = "Until re-manage (%s)" % _fmt_dur(elapsed * 3600.0)
        else:
            left_text = "Until re-manage"
        return {
            "since": since_ts,
            "until": until_ts,
            "elapsed_hrs": round(elapsed, 2),
            "left_text": left_text,
            "flagged": elapsed >= float(flag_hours),
            "reason": _clean(sw_rec.get("unmanage_reason") or "SolarWinds unmanaged", 160),
        }
    return None


def _parse_snapshots(h_raw, host_vms, warn_days, crit_days, warn_gb, crit_gb):
    raw = h_raw.get("snapshots")
    if isinstance(raw, dict):
        cnt = int(raw.get("count") or 0)
        oldest = int(raw.get("oldest_days") or 0)
        size_gb = round(float(raw.get("size_gb") or 0.0), 1)
    else:
        cnt, oldest, size_gb = 0, 0, 0.0
        for v in host_vms:
            vs = v.get("snapshots")
            if isinstance(vs, dict):
                count = int(vs.get("count") or 0)
                if count <= 0:
                    continue
                cnt += count
                oldest = max(oldest, int(vs.get("oldest_days") or 0))
                size_gb += float(vs.get("size_gb") or 0.0)
            elif isinstance(vs, list):
                for s in vs:
                    if isinstance(s, dict):
                        cnt += 1
                        oldest = max(oldest, int(s.get("age_days") or 0))
                        size_gb += float(s.get("size_gb") or 0.0)
        size_gb = round(size_gb, 1)
    if cnt <= 0:
        return {"count": 0, "oldest_days": 0, "size_gb": 0, "sev": "ok"}
    if oldest >= crit_days or size_gb >= crit_gb:
        sev = "crit"
    elif oldest >= warn_days or size_gb >= warn_gb:
        sev = "warn"
    else:
        sev = "ok"
    return {"count": cnt, "oldest_days": oldest, "size_gb": size_gb, "sev": sev}


def _vm_locked_info(vm, host_down=False):
    """Detect locked-up VM signs (heartbeat red, Tools stopped, CPU stuck >=99%)."""
    power = str(vm.get("power") or "")
    conn = str(vm.get("conn") or "")
    hb = str(vm.get("heartbeat") or "").lower()
    tools = str(vm.get("tools") or "")
    cpu = vm.get("cpu_pct")
    if host_down or conn in ("disconnected", "inaccessible", "orphaned"):
        return False, "Unreachable" if conn == "inaccessible" else ("Down" if host_down else conn.capitalize())
    if power != "poweredOn":
        return False, "Powered Off" if power == "poweredOff" else (power or "Unknown")
    if isinstance(cpu, (int, float)) and cpu >= 99.0:
        return True, "CPU Stuck %.0f%%" % cpu
    if hb == "red":
        return True, "Heartbeat Lost"
    if tools == "guestToolsNotRunning" and vm.get("tools_seen") is not False:
        return True, "Tools Not Responding"
    if hb == "yellow":
        return False, "Tools Degraded"
    return False, "Powered On"


def _vc_cert_info(snap, cert_warn, cert_crit):
    days = snap.get("cert_days")
    if days is None and isinstance(snap.get("vcenter_health"), dict):
        days = snap["vcenter_health"].get("cert_days")
    if isinstance(days, (int, float)) and math.isfinite(days):
        d = int(round(days))
        if d <= cert_crit:
            return d, "crit", "Expires in %dd (critical <= %dd)" % (d, cert_crit)
        if d <= cert_warn:
            return d, "warn", "Expires in %dd (warn <= %dd)" % (d, cert_warn)
        return d, "ok", "Valid (%dd remaining)" % d
    return None, "unknown", "Cert expiry not read"


def _host_cert_info(host, now, cert_warn, cert_crit):
    expiry = _iso_epoch(host.get("cert_not_after")) if host.get("state") == "connected" else None
    if expiry is None:
        return None, "unknown", "Not read"
    days = math.floor((expiry - now) / 86400)
    if days < 0:
        return days, "crit", "Expired %dd ago" % -days
    state = "crit" if days <= cert_crit else "warn" if days <= cert_warn else "ok"
    date = datetime.datetime.fromtimestamp(expiry, datetime.timezone.utc).date()
    return days, state, "Expires %s (in %dd)" % (date, days)


def _vc_svc_info(snap, up, why):
    if not up:
        return "Unreachable", "crit", why or "vCenter not answering", False
    sh = snap.get("svc_health")
    if sh is None and isinstance(snap.get("vcenter_health"), dict):
        sh = snap["vcenter_health"].get("svc_health")
    if isinstance(sh, dict):
        try:
            ok_n = int(sh.get("healthy") or 0)
            tot = int(sh.get("total") or 0)
        except (TypeError, ValueError, OverflowError):
            tot = 0
        note = str(sh.get("note") or "").strip()
        if tot > 0 and not isinstance(sh.get("total"), bool):
            if ok_n < tot:
                sev = "crit" if ok_n <= max(0, tot - 2) or sh.get("critical") else "warn"
                return "%d/%d Degraded" % (ok_n, tot), sev, note or "%d service(s) unhealthy" % (tot - ok_n), True
            return "%d/%d Healthy" % (ok_n, tot), "ok", note or "All vCenter services running", True
    elif isinstance(sh, str) and sh.strip():
        low = sh.lower()
        sev = "crit" if ("down" in low or "crit" in low or "fail" in low) else ("warn" if "degrad" in low or "warn" in low else "ok")
        return sh.strip(), sev, str(snap.get("svc_note") or sh).strip(), False
    return "Connected", "ok", "vCenter API answering (service summary not reported)", False


def _cap_samples(cap_hist, *keys):
    if not isinstance(cap_hist, dict):
        return []
    for k in keys:
        pts = cap_hist.get(k)
        if pts:
            return pts
    return []


def _ols_growth_gb_day(samples, max_days=7, anchor=None):
    """Estimate daily growth (GB/day) via OLS on (ts, used_bytes[, size_bytes]) samples."""
    pts = []
    for p in samples or ():
        if isinstance(p, (list, tuple)) and len(p) >= 2:
            t, u = p[0], p[1]
            if isinstance(t, (int, float)) and isinstance(u, (int, float)) and math.isfinite(t) and math.isfinite(u):
                pts.append((float(t), float(u)))
    if len(pts) < 2:
        return None
    pts.sort(key=lambda x: x[0])
    ref = float(anchor) if isinstance(anchor, (int, float)) else pts[-1][0]
    cut = ref - float(max(1, int(max_days or 7))) * 86400.0
    pts = [p for p in pts if p[0] >= cut]
    if len(pts) < 2 or (pts[-1][0] - pts[0][0]) < 3600.0:
        return None
    t0 = pts[0][0]
    xs = [(t - t0) / 86400.0 for t, _ in pts]
    ys = [u / GB for _, u in pts]
    n = float(len(xs))
    mx = sum(xs) / n
    my = sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den <= 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den
    return round(slope, 1) if math.isfinite(slope) else None


def _fmt_growth(g):
    if g is None or not isinstance(g, (int, float)) or not math.isfinite(g):
        return "—"
    if abs(g) < 0.05:
        return "0 GB/d"
    return "%+.1f GB/d" % g


def _fmt_days(d):
    if d is None or not isinstance(d, (int, float)) or not math.isfinite(d):
        return "—"
    if d < 1.0:
        return "<1d"
    if d > 365.0:
        return ">365d"
    return "%dd" % int(round(d))


def _calc_runway(
    samples, size, free, max_days=7, anchor=None, db_days=None, db_growth=None, db_rate_why="",
    days_warn=30.0, days_crit=7.0,
):
    """Compute (days_num, days_text, days_sev, growth_gb_day, growth_text) from live cap_history or DB."""
    if isinstance(size, (int, float)) and size > 0 and isinstance(free, (int, float)) and free <= 0:
        g_val = _ols_growth_gb_day(samples, max_days=max_days, anchor=anchor) if samples else None
        if g_val is None and isinstance(db_growth, (int, float)) and math.isfinite(db_growth):
            g_val = round(float(db_growth), 1)
        return 0.0, "<1d", "crit", g_val, _fmt_growth(g_val)
    d_num, d_txt, d_sev = None, "Not enough history", "unknown"
    g_val = None
    if samples and wall_model is not None and hasattr(wall_model, "days_to_full"):
        d_num, d_txt, d_sev = wall_model.days_to_full(
            samples, size, free, max_days=max_days, anchor=anchor, days_warn=days_warn, days_crit=days_crit,
        )
        g_val = _ols_growth_gb_day(samples, max_days=max_days, anchor=anchor)
    if g_val is None and isinstance(db_growth, (int, float)) and math.isfinite(db_growth):
        g_val = round(float(db_growth), 1)
    if d_num is None and isinstance(db_days, (int, float)) and math.isfinite(db_days):
        d_num = round(float(db_days), 1)
        d_txt = _fmt_days(d_num)
        d_sev = "crit" if d_num <= float(days_crit) else ("warn" if d_num <= float(days_warn) else "ok")
    elif d_num is None and db_rate_why:
        d_txt = str(db_rate_why)
    return d_num, d_txt, d_sev, g_val, _fmt_growth(g_val)


def _vol_id(cl, svm, vname, lun=""):
    return _chain_id(cl, svm, vname, lun) if lun else _chain_id(cl, svm, vname)


def _worst_sev(*sevs):
    rank = {"crit": 3, "warn": 2, "unknown": 1, "ok": 0}
    best, best_r = "ok", -1
    for s in sevs:
        if s in rank and rank[s] > best_r:
            best, best_r = s, rank[s]
    return best if best_r >= 0 else "unknown"


def _takeover_info(tk, db_val="", db_st=""):
    """Normalize live boolean or report-DB takeover text -> (display_text, is_possible, is_bad)."""
    if tk is True:
        return "Possible", True, False
    if tk is False:
        return "Not possible", False, True
    txt = str(db_val or "").strip()
    if not txt:
        return "Not read", False, (str(db_st or "").lower() == "warning")
    low = txt.lower()
    if (
        low in ("no", "false", "disabled")
        or low.startswith("no ")
        or low.startswith("no-")
        or low.startswith("no:")
        or ("not" in low and "read" not in low)
        or "disabled" in low
        or "impossible" in low
    ):
        return txt, False, True
    if low in ("yes", "true", "possible") or low.startswith("yes ") or ("possible" in low and "not" not in low):
        return txt, True, False
    return ("Not read" if txt == "?" else txt), False, (str(db_st or "").lower() == "warning")


def _snap_reserve_info(snap_reserve, snap_used):
    """Compute snapshot reserve usage % and overflow status from ONTAP live space.snapshot.* fields."""
    if not isinstance(snap_reserve, (int, float)) or not isinstance(snap_used, (int, float)):
        return None, False, "Not read", "unknown"
    sr, su = float(snap_reserve), float(snap_used)
    if sr <= 0:
        if su > 0:
            return None, False, "%s included in used space" % _fmt_tb(su), "info"
        return 0.0, False, "0% (no reserve)", "ok"
    pct = round(100.0 * su / sr, 1)
    if su > sr:
        return pct, True, "Overflow (+%s spill)" % _fmt_tb(su - sr), "crit"
    if pct >= 80.0:
        return pct, False, "High (%s / %s)" % (_fmt_tb(su), _fmt_tb(sr)), "warn"
    return pct, False, "Normal (%s / %s)" % (_fmt_tb(su), _fmt_tb(sr)), "ok"


def _majority_baseline(values):
    """Return (majority_value, majority_count, total_count) from non-empty version strings."""
    cleaned = [str(v).strip() for v in values if str(v or "").strip() and str(v).strip() not in ("ESXi", "Not read", "Unknown", "—")]
    if not cleaned:
        return "", 0, 0
    counts = collections.Counter(cleaned)
    best_val, best_cnt = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0]
    return best_val, best_cnt, len(cleaned)


def _site_of_name(name, site_pattern="", fallback=""):
    return (wall_model.center_code(name, site_pattern) if wall_model else "") or fallback


def _mirror_route(row, reader, pattern):
    """The live destination read may omit its local cluster. A saved row has no reader."""
    def endpoint(side, alias, default):
        cluster = row.get(side + "_cluster") or (row.get(alias) if alias else "")
        if not cluster:
            path = str(row.get(side) or "")
            if "://" in path or path.count(":") > 1:
                cluster = path.split(":", 1)[0]
        return str(cluster or default)

    source_only = row.get("seen") == "source"
    dst = endpoint("dst", None if source_only else "dc", reader)
    # ONTAP can omit the local endpoint on either side of the transfer.
    local = row.get("dc") if source_only else (reader if reader.casefold() != dst.casefold() else "")
    src = endpoint("src", "sc", local or "")
    return {"src_cluster": src, "dst_cluster": dst,
            "src_site": _site_of_name(src, pattern), "dst_site": _site_of_name(dst, pattern)}


def _mirror_key(cluster, src, dst):
    try:
        from snapmirror_page import norm_path
    except ImportError:
        norm_path = str.casefold
    return cluster.casefold(), norm_path(src), norm_path(dst)


def _memberships(vm):
    yield {"name": vm["svc"], "pri": vm["pri"]}
    yield from vm.get("memberships") or ()


def _alert_sources(a, netapp_sources):
    """Absence needs a complete NetApp refresh or a complete read of the owning vCenter."""
    if a["source"] == "ontap":
        return netapp_sources
    vc = "vc:" + a["object_id"].partition(":")[0]
    if a["source"] == "vcenter":
        field = {"services": "svc_health", "cert_expiry": "cert_days", "alarm": "vc_alarms"}.get(
            a["condition"].partition(":")[0])
        if field:
            return [vc, vc + ":" + field]
    return [vc, "sw:fleet"] if a["condition"] == "unmanaged" else [vc]


def _storage_services(datastores, volumes, aggregates, alerts):
    """Index verified objects once. Shared storage affects every dependent chain,
    but a volume alert must never propagate to a sibling on the same aggregate.
    """
    vols = {v["id"]: v for v in volumes}
    aggrs = {a["id"]: a for a in aggregates}
    by_object = collections.defaultdict(list)
    kinds = {"aggr_capacity": "aggr", "vol_health": "vol", "vol_snapshot": "vol", "perf_latency": "vol",
             "lun_state": "vol", "ds_capacity": "ds", "ds_inaccessible": "ds"}
    for alert in alerts:
        kind = kinds.get(alert["condition"])
        obj = alert.get("volume_id") or alert["object_id"]
        if alert["condition"] == "lun_state":
            obj = obj.rsplit(":", 1)[0]
        if kind:
            by_object[kind, obj].append(alert)
        elif alert["condition"] == "ems":
            obj = obj.rsplit(":", 1)[0]
        alert["chain_id"] = _chain_id(alert["site"], kind or alert["source"], obj)

    rows = {}
    vm_ids = {}
    paths = collections.defaultdict(list)
    levels = {"crit": 3, "warn": 2, "unknown": 1, "ok": 0}
    for ds in datastores:
        site = ds["site"] if ds["site"] not in ("VI", "unknown") else ""
        hits = []
        states = []
        volume = vols.get(ds["vol_id"])
        # A FlexGroup has multiple constituent aggregates. Show the worst on
        # its single card and include alerts on all its verified constituents.
        aids = (volume or {}).get("aggr_ids") or [ds["aggr_id"]]
        for kind, objects in (("aggr", [aggrs.get(aid) for aid in dict.fromkeys(aids)]),
                              ("vol", [volume]), ("ds", [ds])):
            candidates = []
            for obj in objects:
                state = (obj or {}).get("sev") or "unknown"
                if obj:
                    for alert in by_object[kind, obj["id"]]:
                        hits.append(alert["key"])
                        if alert["pri"] == "P1":
                            state = "crit"
                        elif state != "crit" and alert["pri"] == "P2":
                            state = "warn"
                candidates.append((levels[state], (obj or {}).get("pct") or 0, (obj or {}).get("id", ""), state))
            _, _, worst_id, state = max(candidates)
            if kind == "aggr":
                ds["chain_aggr_id"] = worst_id
            states.append(state)
        ds["chain_states"] = states
        ds["chain_alerts"] = hits
        rank = max({"crit": 2, "warn": 1}.get(x, 0) for x in states)
        for key in hits:
            paths[key].append(ds)
        for vm in ds["vms"]:
            identity = (ds["vc_id"], vm["id"] or vm["name"])
            vm_index = vm_ids.setdefault(identity, len(vm_ids))
            for member in _memberships(vm):
                name = member["name"].strip()
                pri = member["pri"] if member["pri"] in ALERT_SEV_RANK else "P3"
                row = rows.setdefault((site, name.casefold()), {
                    "site": site, "name": name, "pri": pri, "chains": {}, "vm_ids": set(), "rank": 0,
                })
                row["pri"] = min(pri, row["pri"])
                row["rank"] = max(rank, row["rank"])
                row["chains"][ds["id"]] = rank
                row["vm_ids"].add(vm_index)
    # Only roll an alert into a single path when its owner is unambiguous.
    # Shared objects keep one independent row in the Overview alert list.
    for alert in alerts:
        stores = paths.get(alert["key"])
        if stores and len(stores) == 1 and stores[0]["site"] == alert["site"]:
            alert["chain_id"] = _chain_id(alert["site"], "ds", stores[0]["id"])
            alert["chain_label"] = stores[0]["name"]
        if stores:
            affected = collections.defaultdict(set)
            for store in stores:
                for vm in store["vms"]:
                    for member in _memberships(vm):
                        if member["pri"] == "P1":
                            affected[member["name"]].add((store["vc_id"], vm["id"] or vm["name"]))
            alert["services_hit"] = [{"name": name, "pri": "P1", "vms": len(ids)}
                                     for name, ids in affected.items()]
    for row in rows.values():
        row["vm_ids"] = sorted(row["vm_ids"])
        row["vms"] = len(row["vm_ids"])
        row["chains"] = sorted(row["chains"], key=row["chains"].get, reverse=True)
    return sorted(rows.values(), key=lambda r: (r["pri"], -r["rank"], -r["vms"], r["site"], r["name"]))


def _sm_judge(state, healthy, lag_s, status, per_s, warn_s, crit_s):
    """1.157.0: snapmirror_page.judge when it is there (the SnapMirror page's rule, one for both); else the same rule inline"""
    try:
        import snapmirror_page  # noqa: E402  pylint: disable=import-outside-toplevel
        return snapmirror_page.judge(state, healthy, lag_s, status, per_s, warn_s, crit_s)
    except ImportError:
        pass
    st_l = str(state or "").lower().replace("-", "_")
    status_l = str(status or "").lower()
    transferring = "transferring" in status_l or status_l in ("finalizing", "preparing")
    lag = float(lag_s) if isinstance(lag_s, (int, float)) and not isinstance(lag_s, bool) else None
    behind = lag is not None and (lag >= warn_s or (per_s and lag > 2 * per_s))
    if healthy is False or st_l == "broken_off" or (lag is not None and lag >= crit_s):
        return "critical", "Broken off" if st_l == "broken_off" else ("Unhealthy" if healthy is False else "Lagging")
    if behind or st_l in ("paused", "quiesced", "uninitialized", "out_of_sync"):
        return "warning", "Lagging" if behind else st_l.replace("_", " ").capitalize()
    if healthy is None and lag is None:
        return "unknown", "Transferring" if transferring else "Unknown"
    if transferring:
        return "ok", "Transferring"
    return "ok", "Healthy"


def build_ops_model(
    view,
    wall_m=None,
    fleet_snap=None,
    nal_shown=None,
    ad_dcs=None,
    opts=None,
    now=None,
    zone="UTC",
    enclave="",
    me=None,
    expand_url="",
    nal_msg="",
    hide=None,
):
    """Build the unified Operations VI & NetApp model (Overview, VMware, NetApp, What breaks)."""
    now = float(now if now is not None else time.time())
    opts = opts if isinstance(opts, dict) else {}
    late_s = int(opts.get("late", 180))
    # 1.157.0: vm_health_alarm_info patterns (1.156.1) - an alarm the site expects is info "expected", never P1/P2, never a tile colour
    alarm_info_pats = [str(x).strip().lower() for x in (opts.get("alarm_info") or ()) if str(x).strip()]

    def _expected_alarm(name):
        return any(fnmatch.fnmatchcase(str(name or "").lower(), pat) for pat in alarm_info_pats)
    stale_s = int(opts.get("stale", 600))
    ds_warn = float(opts.get("ds_warn", 85))
    ds_crit = float(opts.get("ds_crit", 95))
    aggr_warn = float(opts.get("aggr_warn", 85))
    aggr_crit = float(opts.get("aggr_crit", 97))
    cap_trend_days = int(opts.get("cap_trend_days", 7))
    site_pat = str(opts.get("site_pattern") or "")
    cluster_sites = set()
    sm_warn_h = float(opts.get("snapmirror_lag_warn_hours", 24))
    sm_crit_h = float(opts.get("snapmirror_lag_crit_hours", 72))
    unmanage_flag_hours = float(opts.get("unmanage_flag_hours", 8))
    cpu_warn = float(opts.get("host_cpu_warn", 80))
    cpu_crit = float(opts.get("host_cpu_crit", 92))
    mem_warn = float(opts.get("host_mem_warn", 85))
    mem_crit = float(opts.get("host_mem_crit", 95))
    lat_warn = float(opts.get("host_lat_warn", 15))
    lat_crit = float(opts.get("host_lat_crit", 25))
    snap_warn_d = int(opts.get("snap_warn_days", 14))
    snap_crit_d = int(opts.get("snap_crit_days", 30))
    snap_warn_gb = float(opts.get("snap_warn_gb", 350))
    snap_crit_gb = float(opts.get("snap_crit_gb", 700))
    cert_warn = int(opts.get("cert_warn_days", 30))
    cert_crit = int(opts.get("cert_crit_days", 14))

    sources = (view or {}).get("sources") if isinstance(view, dict) else {}
    sources = sources if isinstance(sources, dict) else {}
    history = (view or {}).get("history") if isinstance(view, dict) else {}
    history = history if isinstance(history, dict) else {}
    cap_hist = (view or {}).get("cap_history") if isinstance(view, dict) else {}
    cap_hist = cap_hist if isinstance(cap_hist, dict) else {}

    sw_by_key, fleet_dcs = _build_fleet_lookup(fleet_snap, opts)
    dc_names = set(fleet_dcs)
    for d in (ad_dcs or ()):
        ds = str(d or "").strip().lower()
        if ds:
            dc_names.add(ds)
            dc_names.add(_short(ds))

    # Collect ONTAP live data via ops_match if available (fresh current-cycle reads only for Backed by)
    if ops_match is not None:
        on_vols, on_luns, on_lifs, live_aggr_pct, on_status = ops_match.collect_ontap_from_view(
            view, now=now, stale_s=stale_s, fresh_only=True,
        )
        nal_by_vol, nal_by_lun, nal_aggrs, aggr_max_pct = ops_match._build_nal_indexes(nal_shown, default_aggr_max=aggr_crit)
    else:
        on_vols, on_luns, on_lifs, live_aggr_pct, on_status = None, None, None, {}, {"configured": False, "any_ok": False, "unread": [], "fresh_by_cluster": {}, "why_by_cluster": {}}
        nal_by_vol, nal_by_lun, nal_aggrs, aggr_max_pct = {}, {}, {}, aggr_crit

    nal_run = (nal_shown.get("run") or {}) if isinstance(nal_shown, dict) else {}
    nal_opts = (nal_run.get("opts") or {}) if isinstance(nal_run, dict) else {}
    nal_parts = (nal_shown.get("parts") or {}) if isinstance(nal_shown, dict) else {}

    db_aggr_warn = float(nal_opts.get("aggr_warn_pct", 85) or 85)
    db_aggr_crit = float(nal_opts.get("aggr_crit_pct", 90) or 90)
    db_vol_warn = float(nal_opts.get("volume_warn_pct", 85) or 85)
    db_vol_crit = float(nal_opts.get("volume_crit_pct", 90) or 90)
    db_days_warn = float(nal_opts.get("days_warn", 30) or 30)
    db_days_crit = float(nal_opts.get("days_crit", 7) or 7)
    vol_warn = float(opts["volume_warn"]) if opts.get("volume_warn") is not None else db_vol_warn
    vol_crit = float(opts["volume_crit"]) if opts.get("volume_crit") is not None else (
        float(nal_opts["volume_crit_pct"]) if nal_opts.get("volume_crit_pct") is not None else 95.0
    )

    # Index wall conditions by host / datastore
    conds_by_host = {}
    for c in ((wall_m or {}).get("conds") or ()):
        if not isinstance(c, dict) or c.get("end") is not None:
            continue
        hn = str(c.get("host") or "").strip()
        if hn:
            conds_by_host.setdefault(hn, []).append(c)

    feeds_out = []
    vcenters_out = []
    datastores_out = []
    ds_by_id = {}
    all_hosts_flat = []
    vmware_clusters_out = []
    vmware_host_alarms = []
    orphaned_vms_out = []
    p1_alerts, p2_alerts, p3_alerts = [], [], []
    extra = {}
    snapshot_inputs = {}
    snap_limits = (snap_warn_d, snap_crit_d, snap_warn_gb, snap_crit_gb)

    def snapshot_alert(host, members, complete=True):
        snaps = host["snaps"]
        if not snaps["count"]:
            return
        hid, short = host["id"], host["short"]
        # A host total belongs to its contributing VMs, independent of poll order.
        refs = sorted(ref or hid + ":" + quote(vm["name"], safe="") for ref, vm in members)
        aid = _alert_key("vcenter", "|".join(refs) or hid, "snapshots")
        warn = snaps["sev"] in ("warn", "crit")
        days, size = snaps["oldest_days"], snaps["size_gb"]
        alert = dict(id=aid, key=aid, source="vcenter", object_id=hid, condition="snapshots",
                     pri="P2" if warn else "P3", site=host["site"], asset=host["name"],
                     age="%dd" % days, since=now, ad_impact=False, ad_dc="", stale=host["stale"],
                     target_slide=0, item_type="alert")
        if complete and len(members) == 1 and members[0][0]:
            ref, raw = members[0]
            alert.update(vm_ref=ref, vm_name=raw["name"])
        if warn:
            label = host["stale_label"]
            alert.update(title="%s Snapshots (%dd / %.0f GB)" % (short, days, size), stale_label=label,
                         desc="%d snapshot(s) exceeding policy threshold%s" % (snaps["count"], " · " + label if label else ""))
            p2_alerts.append(alert)
        else:
            alert.update(title="%s snapshot watch" % short, desc="%d snap · %dd / %.0f GB" % (snaps["count"], days, size))
            p3_alerts.append(alert)

    vc_srcs = sorted(
        [(k, s) for k, s in sources.items() if isinstance(s, dict) and s.get("kind") == "vcenter"],
        key=lambda x: str(x[1].get("name") or x[0]),
    )

    mapping_available = bool(vc_srcs) and ops_match is not None
    for src_key, src in vc_srcs:
        vc_name = str(src.get("name") or src_key)
        vc_id = quote(vc_name.casefold(), safe="")
        state = str(src.get("state") or "never")
        at = src.get("at")
        age_s = max(0.0, now - float(at)) if isinstance(at, (int, float)) else None
        fresh = _fresh_state(age_s, late_s, stale_s) if state == "ok" else "stale"
        vc_stale_lbl = ("stale, last read %s" % _fmt_utc(at, zone)) if fresh == "stale" else ""
        why = str(src.get("why") or "").strip()
        snap = src.get("snap") if isinstance(src.get("snap"), dict) else {}
        up = state == "ok" and bool(snap)
        cert_days, cert_state, cert_note = _vc_cert_info(snap, cert_warn, cert_crit)
        svc_health, svc_state, svc_note, svc_read = _vc_svc_info(snap, up, why)
        if hide is not None and up and fresh == "ok":
            if (not snap.get("failed") and
                    all(isinstance(snap.get(k), list) for k in ("hosts", "vms", "clusters", "datastores"))):
                vc = "vc:" + vc_id
                hide.complete.add(vc)
                if svc_read:
                    hide.complete.add(vc + ":svc_health")
                if cert_days is not None:
                    hide.complete.add(vc + ":cert_days")
                if isinstance(snap.get("vc_alarms"), list):
                    hide.complete.add(vc + ":vc_alarms")
            for kind, field in (("ds", "datastores"), ("host", "hosts"), ("vm", "vms")):
                if snap.get(field) is not None:
                    hide.read_sources.add((kind, vc_name.casefold()))
        feeds_out.append({
            "key": src_key, "kind": "vcenter", "name": "vCenter " + vc_name,
            "read": up and fresh == "ok",
            "state": state, "fresh": fresh, "age_s": round(age_s, 1) if age_s is not None else None,
            "age_text": _fmt_dur(age_s) + " ago" if age_s is not None else "Not read",
            "as_of": _fmt_utc(at, zone), "why": why,
        })
        mapping_available = mapping_available and up and fresh != "stale"
        # Child names can contain another site's prefix. Only the owner identifies a center.
        site_lbl = _site_of_name(vc_name, site_pat, "" if up else "unknown")

        if not up:
            fail_since_raw = _iso_epoch(src.get("fail_since"))
            fail_since = fail_since_raw or now
            k_vc = _alert_key("vcenter", vc_id, "unreachable")
            p1_alerts.append({
                "id": k_vc, "key": k_vc, "source": "vcenter", "object_id": vc_id, "condition": "unreachable",
                "pri": "P1", "site": site_lbl, "asset": vc_name,
                "title": "%s vCenter unreachable" % _short(vc_name),
                "desc": why or "vCenter collector login/connection error",
                "age": _fmt_dur(max(0.0, now - float(fail_since))) or "Now",
                "since": fail_since, "onset": fail_since_raw,
                "ad_impact": False, "ad_dc": "",
                "target_slide": 0, "item_type": "alert",
            })
        else:
            if cert_state in ("crit", "warn"):
                k_cert = _alert_key("vcenter", vc_id, "cert_expiry")
                is_c = cert_state == "crit"
                (p1_alerts if is_c else p2_alerts).append({
                    "id": k_cert, "key": k_cert, "source": "vcenter", "object_id": vc_id, "condition": "cert_expiry",
                    "pri": "P1" if is_c else "P2", "site": site_lbl, "asset": vc_name,
                    "title": "%s SSL Cert: %dd left" % (_short(vc_name), cert_days),
                    "desc": "%s · %s%s" % (vc_name, cert_note, (" · " + vc_stale_lbl) if vc_stale_lbl else ""),
                    "age": "%dd" % cert_days, "since": now, "ad_impact": False, "ad_dc": "",
                    "stale": fresh == "stale", "stale_label": vc_stale_lbl,
                    "target_slide": 0, "item_type": "alert",
                })
            if svc_state in ("crit", "warn"):
                k_svc = _alert_key("vcenter", vc_id, "services")
                is_c = svc_state == "crit"
                (p1_alerts if is_c else p2_alerts).append({
                    "id": k_svc, "key": k_svc, "source": "vcenter", "object_id": vc_id, "condition": "services",
                    "pri": "P1" if is_c else "P2", "site": site_lbl, "asset": vc_name,
                    "title": "%s Services %s (%s)" % (_short(vc_name), "Critical" if is_c else "Degraded", svc_health),
                    "desc": "%s · %s%s" % (vc_name, svc_note, (" · " + vc_stale_lbl) if vc_stale_lbl else ""),
                    "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
                    "stale": fresh == "stale", "stale_label": vc_stale_lbl,
                    "target_slide": 0, "item_type": "alert",
                })

        vc_alarms = []
        for al in (snap.get("vc_alarms") or ()):
            if not isinstance(al, dict):
                continue
            aname = _clean(al.get("name") or "vCenter alarm", 120)
            acol = str(al.get("color") or al.get("sev") or "yellow").lower()
            asev = "crit" if acol in ("red", "crit", "critical") else "warn"
            asince_raw = _iso_epoch(al.get("since"))
            asince = asince_raw or now
            aage = str(al.get("age") or _fmt_dur(max(0.0, now - asince)) or "Active")
            if _clean(al.get("name") or "", 120) and _expected_alarm(aname):      # a fallback name never matches
                vc_alarms.append({"name": aname, "sev": "info", "age": aage, "expected": True})
                continue
            vc_alarms.append({"name": aname, "sev": asev, "age": aage, "expected": False})
            target_list = p1_alerts if asev == "crit" else p2_alerts
            al_cond = "alarm:" + aname
            k_vca = _alert_key("vcenter", vc_id, al_cond)
            target_list.append({
                "id": k_vca, "key": k_vca, "source": "vcenter", "object_id": vc_id, "condition": al_cond,
                "pri": "P1" if asev == "crit" else "P2",
                "site": site_lbl, "asset": vc_name,
                "title": "%s: %s" % (_short(vc_name), aname),
                "desc": "vCenter triggered alarm on %s%s" % (vc_name, (" · " + vc_stale_lbl) if vc_stale_lbl else ""),
                "age": aage, "since": asince, "onset": asince_raw, "ad_impact": False, "ad_dc": "",
                "stale": fresh == "stale", "stale_label": vc_stale_lbl,
                "target_slide": 0, "item_type": "alert",
            })

        # Index workload VMs (excluding templates and vCLS) and excluded VM refs for exact workload counts
        all_snap_vms = [v for v in (snap.get("vms") or ()) if isinstance(v, dict) and v.get("name")]
        excluded_vm_ids = {v["id"] for v in all_snap_vms if v.get("id") and (v.get("template") or v.get("vcls"))}
        excluded_vm_names = {str(v["name"]) for v in all_snap_vms if v.get("template") or v.get("vcls")}
        raw_vms = [v for v in all_snap_vms if not v.get("template") and not v.get("vcls")]
        vm_uuid_counts = collections.Counter(str(v.get("vm_uuid") or "").strip().casefold() for v in all_snap_vms if str(v.get("vm_uuid") or "").strip())
        vm_by_name = {str(v["name"]): v for v in raw_vms}
        vm_by_id = {v["id"]: v for v in raw_vms if v.get("id")}
        name_counts = collections.Counter(v["name"] for v in raw_vms)
        vms_by_host = {}
        for v in raw_vms:
            vh = str(v.get("host") or "").strip()
            if vh:
                vms_by_host.setdefault(vh, []).append(v)

        # Live-only match of datastores to ONTAP: verified ONLY when both vCenter and ONTAP succeeded fresh in current cycle
        raw_dss = [dict(d, vc=vc_name) for d in (snap.get("datastores") or ()) if isinstance(d, dict) and d.get("name")]
        vc_current_ok = bool(up and fresh != "stale")
        if ops_match is not None and raw_dss and vc_current_ok:
            cand_dss = [d for d in raw_dss if str(d.get("type") or "").lower() not in ("vsan", "local")]
            ds_backing_map, _ = ops_match.match_all(cand_dss, on_vols, on_luns, on_lifs)
        else:
            ds_backing_map = {}

        # Cluster metadata
        raw_hosts = [h for h in snap.get("hosts") or () if isinstance(h, dict) and h.get("name")]
        host_dcs = {h["name"]: h.get("datacenter") for h in raw_hosts}
        cl_meta = {}
        member_keys = {}
        for c_item in snap.get("clusters") or ():
            if isinstance(c_item, dict) and c_item.get("name"):
                members = c_item.get("hosts") or ()
                dc = c_item.get("datacenter") or next((host_dcs[n] for n in members if host_dcs.get(n)), "")
                cl_key = (c_item.get("ref") or dc or "", str(c_item["name"]))   # the cluster's own reference first: names repeat
                cl_meta[cl_key] = c_item
                for n in members:
                    member_keys[(n, cl_key[1])] = cl_key

        # Cluster keys are local to this vCenter.
        clusters_map = {}
        capacity_hosts = {}
        for h in raw_hosts:
            hname = str(h["name"])
            hshort = _short(hname)
            hid = "%s:%s" % (vc_id, quote(hname.casefold(), safe=""))
            cl_name = str(h.get("cluster") or "(standalone)")
            cl_key = ((h["cluster_ref"], cl_name) if h.get("cluster_ref") else
                      member_keys.get((hname, cl_name), (h.get("datacenter") or "", cl_name)))
            capacity_hosts.setdefault(cl_key, []).append(h)
            raw_state = str(h.get("state") or "")
            maint = h.get("maint") is True
            down = (not maint) and (raw_state in DOWN_STATES)

            sw_rec = sw_by_key.get(hname.lower()) or sw_by_key.get(hshort.lower())
            unmanaged = _parse_unmanaged(sw_rec, h, now, unmanage_flag_hours)
            if maint:
                sw_status = "Planned Maintenance"
            elif unmanaged:
                sw_status = "Unmanaged"
            elif sw_rec:
                st_str = str(sw_rec.get("raw_status") or sw_rec.get("status") or "").lower()
                sw_status = {"down": "Down", "2": "Down", "unk": "Unknown"}.get(st_str, "Managed")
            else:
                sw_status = "Not in SolarWinds"

            # Enrich VMs on this host (workload inventory only: no templates, no vCLS)
            h_raw_vms = list(vms_by_host.get(hname) or ())
            if not h_raw_vms and h.get("vms"):
                for vn in h.get("vms") or ():
                    if isinstance(vn, str) and vn in vm_by_name:
                        h_raw_vms.append(vm_by_name[vn])
                    elif isinstance(vn, dict) and vn.get("name") and not vn.get("template") and not vn.get("vcls"):
                        h_raw_vms.append(vn)

            host_vms_out = []
            host_ad_dcs = []
            locked_vms = []
            snapshot_vms = []
            for v in h_raw_vms:
                vname = str(v.get("name") or "")
                vshort = _short(vname)
                vsw = sw_by_key.get(vname.lower()) or sw_by_key.get(vshort.lower())
                is_dc = (
                    vname.lower() in dc_names
                    or vshort.lower() in dc_names
                    or bool(vsw and vsw.get("is_dc"))
                    or bool(v.get("ad_dc"))
                )
                svc_lbl = str(v.get("svc") or (vsw["service"] if vsw and vsw.get("service") else "") or ("Active Directory" if is_dc else "VMware Workload"))
                pri_lbl = str(v.get("pri") or ("P1" if is_dc else _pri_label(vsw["pri"]) if vsw and vsw["service"] else "P3"))
                locked, pow_lbl = _vm_locked_info(v, host_down=down)
                if is_dc:
                    host_ad_dcs.append(vname)
                ref = vc_id + ":" + quote(str(v.get("id") or ""), safe="") if v.get("id") else ""
                v_vcpu = v.get("vcpu")
                v_mem_mb = v.get("mem_mb")
                v_sizing = ""
                if isinstance(v_vcpu, int) and v_vcpu > 0 and isinstance(v_mem_mb, int) and v_mem_mb > 0:
                    mem_gb = v_mem_mb / 1024.0
                    v_sizing = "%d vCPU · %s GB" % (v_vcpu, ("%d" % mem_gb) if mem_gb == int(mem_gb) else ("%.1f" % mem_gb))
                v_uuid = str(v.get("vm_uuid") or "").strip()
                if v_uuid and vm_uuid_counts.get(v_uuid.casefold(), 0) != 1:
                    v_uuid = ""
                vm_rec = {
                    "id": str(v.get("id") or ""),
                    "key": ref,
                    "vm_uuid": v_uuid,
                    "name": vname,
                    "short": vshort,
                    "svc": svc_lbl,
                    "pri": pri_lbl,
                    "power": pow_lbl,
                    "locked": locked,
                    "ad_dc": is_dc,
                    "host": hshort,
                    "vcpu": v_vcpu if isinstance(v_vcpu, int) else None,
                    "mem_mb": v_mem_mb if isinstance(v_mem_mb, int) else None,
                    "sizing": v_sizing,
                    "ha": "Protected" if v.get("das_protected") is True else "",
                }
                host_vms_out.append(vm_rec)
                # A VM reference is only unique within its vCenter.
                if ref and hide is not None:
                    extra["vm", ref] = dict(id=ref, name=vname, site=site_lbl, vc=vc_name, cluster=cl_name,
                                            sev="crit" if locked else "ok", stale=fresh == "stale")
                if v.get("snapshots") and _parse_snapshots({}, [v], *snap_limits)["count"]:
                    snapshot_vms.append((ref, v))
                if locked and not maint and not down:
                    locked_vms.append(vm_rec)
            host_vms_out.sort(key=lambda x: ({"P1": 0, "P2": 1, "P3": 2}.get(x["pri"], 3), not x["locked"], x["name"].lower()))

            # Metrics & 24h sparklines
            cpu = h.get("cpu_pct")
            mem = h.get("mem_pct")
            lat = h.get("latency_ms") if h.get("latency_ms") is not None else h.get("disk_latency_ms")
            net_gbps = h.get("net_gbps")
            if down:
                cpu_val = 0.0
                mem_val = 0.0
                lat_val = 0.0
            else:
                cpu_val = round(float(cpu), 1) if isinstance(cpu, (int, float)) else None
                mem_val = round(float(mem), 1) if isinstance(mem, (int, float)) else None
                lat_val = round(float(lat), 1) if isinstance(lat, (int, float)) else None

            cpu_hist = history.get((src_key, "host", hname, "cpu")) or h.get("cpu_24h") or []
            mem_hist = history.get((src_key, "host", hname, "mem")) or h.get("mem_24h") or []
            cpu_24h, cpu_win, cpu_span_s = _sample_window(cpu_hist, now, 12)
            mem_24h, mem_win, mem_span_s = _sample_window(mem_hist, now, 12)
            if not cpu_24h and cpu_val is not None:
                cpu_24h = [cpu_val, cpu_val]
                cpu_win = "current"
            if not mem_24h and mem_val is not None:
                mem_24h = [mem_val, mem_val]
                mem_win = "current"

            snaps = _parse_snapshots(h, h_raw_vms, *snap_limits)

            # Significant host alarms (suppressed when in planned maintenance!)
            host_alarms = []
            if not maint:
                for trg in (h.get("triggered") or ()):
                    if isinstance(trg, (list, tuple)) and len(trg) >= 2:
                        aname = _clean(trg[0] or "Host alarm", 120)
                        acol = str(trg[1] or "").lower()
                        asev = "crit" if acol == "red" else ("warn" if acol == "yellow" else "info")
                        a_expected = asev in ("crit", "warn") and bool(_clean(trg[0] or "", 120)) and _expected_alarm(aname)   # a fallback name never matches
                        if a_expected:
                            asev = "info"
                        if asev in ("crit", "warn") or a_expected:
                            t_since = _iso_epoch(trg[2]) if len(trg) >= 3 and trg[2] else None
                            if t_since is None:
                                for c in conds_by_host.get(hname, ()):
                                    if c.get("kind") != "maint" and isinstance(c.get("start"), (int, float)):
                                        ct = str(c.get("t") or "").lower()
                                        if aname.lower() in ct or ct in aname.lower():
                                            t_since = float(c["start"])
                                            break
                            a_age = _fmt_dur(max(0.0, now - t_since)) if t_since is not None else "Active"
                            host_alarms.append({"name": aname, "sev": asev, "age": a_age, "since": t_since, "expected": a_expected})
                for c in conds_by_host.get(hname, ()):
                    if c.get("kind") == "maint":
                        continue
                    t_str = _clean(c.get("t") or c.get("kind") or "Host condition", 120)
                    csev = "crit" if c.get("sev") == "crit" else "warn"
                    if not any(t_str.lower() in a["name"].lower() for a in host_alarms):
                        c_start = c.get("start")
                        c_age = _fmt_dur(max(0.0, now - float(c_start))) if isinstance(c_start, (int, float)) else "Active"
                        host_alarms.append({"name": t_str, "sev": csev, "age": c_age,
                                            "since": float(c_start) if isinstance(c_start, (int, float)) else None, "expected": False})

            # Host state: Maintenance is ALWAYS grey planned (never alarm!); stale never lowers down/warn
            if maint:
                h_state = "maint"
            elif down:
                h_state = "down"
            elif (
                any(a["sev"] in ("crit", "warn") for a in host_alarms)
                or (cpu_val is not None and cpu_val >= cpu_warn)
                or (mem_val is not None and mem_val >= mem_warn)
                or (lat_val is not None and lat_val >= lat_warn)
                or snaps["sev"] in ("warn", "crit")
                or bool(locked_vms)
            ):
                h_state = "warn"
            elif fresh == "stale" or raw_state != "connected":
                h_state = "unknown"
            else:
                h_state = "ok"

            down_since = _iso_epoch(h.get("since")) or (_iso_epoch(sw_rec.get("since")) if (down and sw_rec) else None)
            if down and down_since is None:
                for c in conds_by_host.get(hname, ()):
                    if c.get("kind") == "host" and isinstance(c.get("start"), (int, float)):
                        down_since = float(c["start"])
                        break
            down_age = _fmt_dur(max(0.0, now - down_since)) if (down and down_since is not None) else ("Active" if down else "")
            maint_reason = _clean(h.get("maint_reason") or "Planned maintenance mode", 140) if maint else ""
            ad_impact = bool(host_ad_dcs and (down or any(v["ad_dc"] and v["locked"] for v in host_vms_out)))
            ad_dc_name = host_ad_dcs[0] if host_ad_dcs else ""

            ip_str = str(h.get("ip") or (sw_rec["ip"] if sw_rec else "") or "")
            if host_vms_out:
                vm_cnt = len(host_vms_out)
            elif h.get("vms"):
                vm_cnt = sum(
                    1 for vn in (h.get("vms") or ())
                    if (isinstance(vn, dict) and not vn.get("template") and not vn.get("vcls"))
                    or (isinstance(vn, str) and not (vn in excluded_vm_names and vn not in vm_by_name))
                )
            else:
                vm_cnt = 0
            h_ver = str(h.get("version") or "ESXi")
            h_ds_names = sorted(str(dn) for dn in (h.get("datastores") or ()) if dn)
            h_site = site_lbl
            build_number = re.search(r"\bbuild[- ]+(\d+)\b", h_ver, re.IGNORECASE)
            boot = _iso_epoch(h.get("boot_time")) if raw_state == "connected" else None
            h_days, h_cert_state, h_cert_note = _host_cert_info(h, now, cert_warn, cert_crit)
            host_obj = {
                "id": hid,
                "ask_key": _ask_row_key("host", vc_name, hname, str(h.get("datacenter") or "")),
                "name": hname,
                "short": hshort,
                "vc": vc_name,
                "vc_id": vc_id,
                "datacenter": str(h.get("datacenter") or ""),
                "cluster": cl_name,
                "site": h_site,
                "ip": ip_str,
                "version": h_ver,
                "build_number": build_number.group(1) if build_number else None,
                "uptime": _fmt_dur(at - boot) if boot and isinstance(at, (int, float)) and at >= boot else None,
                "build": h_ver,
                "build_drift": False,
                "cert_days": h_days,
                "cert_state": h_cert_state,
                "cert_note": h_cert_note,
                "raw_state": raw_state,
                "state": h_state,
                "maint": maint,
                "maint_reason": maint_reason,
                "down_since": down_since,
                "down_age": down_age,
                "cpu": cpu_val,
                "mem": mem_val,
                "lat": lat_val,
                "cpu_mhz": h.get("cpu_mhz"),
                "net_gbps": round(float(net_gbps), 1) if isinstance(net_gbps, (int, float)) else None,
                "limits": {"cpu": [cpu_warn, cpu_crit], "mem": [mem_warn, mem_crit], "lat": [lat_warn, lat_crit]},
                "cpu_24h": cpu_24h,
                "mem_24h": mem_24h,
                "cpu_window": cpu_win or "current",
                "mem_window": mem_win or "current",
                "spark_span_s": round(max(cpu_span_s, mem_span_s), 1),
                "vm_count": vm_cnt,
                "vms": host_vms_out[:40],
                "datastores": h_ds_names,
                "snaps": snaps,
                "unmanaged": unmanaged,
                "sw_status": sw_status,
                "alarms": host_alarms,
                "ad_impact": ad_impact,
                "ad_dc": ad_dc_name,
                "stale": fresh == "stale",
                "stale_label": vc_stale_lbl,
            }
            all_hosts_flat.append(host_obj)
            clusters_map.setdefault(cl_key, []).append(host_obj)
            for ha_idx, ha in enumerate(host_alarms):
                vmware_host_alarms.append({
                    "ask_key": _ask_row_key("alarm", vc_name, "%s:%s:%d" % (hname, ha["name"], ha_idx), str(h.get("datacenter") or "")),
                    "host": hname, "short": hshort, "vc": vc_name, "cluster": cl_name, "site": h_site,
                    "alarm": ha["name"], "sev": ha["sev"], "age": ha["age"], "expected": bool(ha.get("expected")),
                })

            # Generate priority alerts for this host (stable key = source|object_id|condition)
            if maint:
                # Maintenance = grey planned, NEVER P1 or P2 alarm!
                k_m = _alert_key("vcenter", hid, "maint")
                p3_alerts.append({
                    "id": k_m, "key": k_m, "source": "vcenter", "object_id": hid, "condition": "maint",
                    "pri": "P3", "site": h_site, "asset": hname,
                    "stale": fresh == "stale",
                    "title": "%s planned maintenance" % hshort,
                    "desc": "%s · %s (grey planned, alarms suppressed)" % (cl_name, maint_reason),
                    "age": "Planned", "since": now, "ad_impact": False, "ad_dc": "",
                    "target_slide": 0, "item_type": "alert",
                })
            else:
                if h_cert_state in ("crit", "warn"):
                    k_cert = _alert_key("host", hid, "cert_expiry")
                    critical = h_cert_state == "crit"
                    (p2_alerts if critical else p3_alerts).append({
                        "id": k_cert, "key": k_cert, "source": "host", "object_id": hid, "condition": "cert_expiry",
                        "pri": "P2" if critical else "P3", "site": h_site, "asset": hname,
                        "title": "%s SSL Cert: %s" % (hshort, "expired" if h_days < 0 else "%dd left" % h_days),
                        "desc": "%s · %s%s" % (hname, h_cert_note, (" · " + vc_stale_lbl) if vc_stale_lbl else ""),
                        "age": "%dd" % abs(h_days), "since": now, "ad_impact": False, "ad_dc": "",
                        "stale": fresh == "stale", "stale_label": vc_stale_lbl,
                        "share_host": hid, "target_slide": 0, "item_type": "alert",
                    })
                if down:
                    k_dn = _alert_key("vcenter", hid, "host_down")
                    p1_alerts.append({
                        "id": k_dn, "key": k_dn, "source": "vcenter", "object_id": hid, "condition": "host_down",
                        "pri": "P1", "site": h_site, "asset": hname,
                        "title": "%s HOST DOWN" % hshort,
                        "desc": "%s/%s · %d VMs impacted%s%s" % (
                            _short(vc_name), cl_name, vm_cnt,
                            (" (" + down_age + ")") if down_age else "",
                            (" · " + vc_stale_lbl) if vc_stale_lbl else "",
                        ),
                        "age": down_age or "Active",
                        "since": down_since or now, "onset": down_since,
                        "stale": fresh == "stale", "stale_label": vc_stale_lbl,
                        "ad_impact": bool(host_ad_dcs),
                        "ad_dc": ad_dc_name,
                        "share_host": hid,
                        "target_slide": 0,
                        "item_type": "alert",
                    })
                for lv in locked_vms:
                    lv_moref = str(lv.get("id") or "")
                    lv_obj = "%s/%s/%s" % (hid, lv_moref, lv["name"])
                    k_lv = _alert_key("vcenter", lv_obj, "vm_locked")
                    vm_ref = vc_id + ":" + quote(lv_moref, safe="") if lv_moref else ""
                    p1_alerts.append({
                        "id": k_lv, "key": k_lv, "source": "vcenter", "object_id": lv_obj, "condition": "vm_locked",
                        "vm_ref": vm_ref, "vm_name": lv["name"],
                        "pri": "P1", "site": h_site, "asset": "%s · %s" % (lv["name"], hshort),
                        "title": "%s %s" % (lv["short"], lv["power"].upper()),
                        "desc": "%s on %s · Possible locked-up VM%s" % (lv["svc"], hshort, (" · " + vc_stale_lbl) if vc_stale_lbl else ""),
                        "age": "Active",
                        "since": now,
                        "stale": fresh == "stale", "stale_label": vc_stale_lbl,
                        "ad_impact": bool(lv["ad_dc"]),
                        "ad_dc": lv["name"] if lv["ad_dc"] else "",
                        "share_host": hid,
                        "target_slide": 0,
                        "item_type": "alert",
                    })
                for ha in host_alarms:
                    if ha["sev"] not in ("crit", "warn"):
                        continue        # expected (vm_health_alarm_info) alarms are info only: never P1/P2
                    if down and ("not responding" in ha["name"].lower() or "disconnected" in ha["name"].lower()):
                        continue
                    is_p1 = ha["sev"] == "crit"
                    cond_ha = "host_alarm:" + ha["name"]
                    k_ha = _alert_key("vcenter", hid, cond_ha)
                    (p1_alerts if is_p1 else p2_alerts).append({
                        "id": k_ha, "key": k_ha, "source": "vcenter", "object_id": hid, "condition": cond_ha,
                        "pri": "P1" if is_p1 else "P2",
                        "site": h_site, "asset": "%s · %s" % (hname, cl_name),
                        "title": "%s: %s" % (hshort, ha["name"]),
                        "desc": "%s/%s · Host alarm%s" % (_short(vc_name), cl_name, (" · " + vc_stale_lbl) if vc_stale_lbl else ""),
                        "age": ha["age"], "since": ha.get("since") or now, "onset": ha.get("since"),
                        "stale": fresh == "stale", "stale_label": vc_stale_lbl,
                        "ad_impact": bool(host_ad_dcs) if is_p1 else False,
                        "ad_dc": ad_dc_name if is_p1 else "",
                        "share_host": hid if is_p1 else "",
                        "target_slide": 0, "item_type": "alert",
                    })
                if not down and (
                    (cpu_val is not None and cpu_val >= cpu_warn)
                    or (mem_val is not None and mem_val >= mem_warn)
                    or (lat_val is not None and lat_val >= lat_warn)
                ):
                    parts = []
                    if cpu_val is not None and cpu_val >= cpu_warn:
                        parts.append("CPU %.0f%%" % cpu_val)
                    if mem_val is not None and mem_val >= mem_warn:
                        parts.append("MEM %.0f%%" % mem_val)
                    if lat_val is not None and lat_val >= lat_warn:
                        parts.append("Latency %.1fms" % lat_val)
                    k_ld = _alert_key("vcenter", hid, "host_load")
                    p2_alerts.append({
                        "id": k_ld, "key": k_ld, "source": "vcenter", "object_id": hid, "condition": "host_load",
                        "pri": "P2", "site": h_site, "asset": "%s · %s" % (hname, cl_name),
                        "title": "%s %s" % (hshort, " / ".join(parts)),
                        "desc": "%s · High host utilization%s" % (cl_name, (" · " + vc_stale_lbl) if vc_stale_lbl else ""),
                        "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
                        "stale": fresh == "stale", "stale_label": vc_stale_lbl,
                        "target_slide": 0, "item_type": "alert",
                    })
                # Do not let a partial VM list attribute or hide the entire host total.
                complete = True
                if isinstance(h.get("snapshots"), dict) and snapshot_vms:
                    known = _parse_snapshots({}, [v for _, v in snapshot_vms], *snap_limits)
                    complete = known["count"] == snaps["count"]
                snapshot_alert(host_obj, snapshot_vms, complete)
                if snapshot_vms and complete:
                    snapshot_inputs[hid] = (host_obj, snapshot_vms)
                if unmanaged:
                    k_um = _alert_key("solarwinds", hid, "unmanaged")
                    if unmanaged["flagged"]:
                        p2_alerts.append({
                            "id": k_um, "key": k_um, "source": "solarwinds", "object_id": hid, "condition": "unmanaged",
                            "pri": "P2", "site": h_site, "asset": hname,
                            "title": "%s Unmanaged >%gh FLAG" % (hshort, unmanage_flag_hours),
                            "desc": "%s · %s" % (unmanaged["left_text"], unmanaged["reason"]),
                            "age": "%.0fh" % unmanaged["elapsed_hrs"], "since": unmanaged["since"] or now, "onset": unmanaged["since"],
                            "ad_impact": False, "ad_dc": "", "target_slide": 0, "item_type": "alert",
                        })
                    else:
                        p3_alerts.append({
                            "id": k_um, "key": k_um, "source": "solarwinds", "object_id": hid, "condition": "unmanaged",
                            "pri": "P3", "site": h_site, "asset": hname,
                            "title": "%s unmanaged (active window)" % hshort,
                            "desc": "%s (%s)" % (unmanaged["left_text"], unmanaged["reason"]),
                            "age": _fmt_dur(unmanaged["elapsed_hrs"] * 3600.0) or "Active", "since": unmanaged["since"] or now, "onset": unmanaged["since"],
                            "ad_impact": False, "ad_dc": "", "target_slide": 0, "item_type": "alert",
                        })

        clusters_out = []
        for cl_key in sorted(clusters_map.keys() | cl_meta.keys()):
            dc, cl_name = cl_key
            cl_hosts = sorted(clusters_map.get(cl_key, []), key=lambda x: x["name"].lower())
            cm = cl_meta.get(cl_key) or {}
            is_vsan = bool(cm.get("vsan")) or any("vsan" in str(d.get("type") or "").lower() for d in raw_dss if any(h["name"] in (d.get("hosts") or ()) for h in cl_hosts))
            raw_ha = cm.get("ha") if "ha" in cm else None
            ha_label = "Enabled" if raw_ha is True else ("Disabled" if raw_ha is False else "Not read")
            cl_id = ":".join(quote(part, safe="") for part in (vc_name.casefold(), dc, cl_name))
            if cl_hosts:
                clusters_out.append({
                    "id": cl_id,
                    "name": cl_name,
                    "vc": vc_name,
                    "vc_id": vc_id,
                    "vsan": is_vsan,
                    "ha": bool(cm.get("ha", True)),
                    "hosts": cl_hosts,
                })
            cl_online = sum(1 for h in cl_hosts if h["state"] in ("ok", "warn"))
            cl_down = sum(1 for h in cl_hosts if h["state"] == "down")
            cl_maint = sum(1 for h in cl_hosts if h["state"] == "maint")
            cl_unk = sum(1 for h in cl_hosts if h["state"] == "unknown")
            cpus = [h["cpu"] for h in cl_hosts if h["state"] in ("ok", "warn") and isinstance(h["cpu"], (int, float))]
            mems = [h["mem"] for h in cl_hosts if h["state"] in ("ok", "warn") and isinstance(h["mem"], (int, float))]
            # A member vCenter names but did not send is a host not read, not a smaller cluster.
            cl_total = max(len(cl_hosts), len(cm.get("hosts") or ()))
            if cl_hosts:
                cl_unk += cl_total - len(cl_hosts)
            cl_n1 = _n_plus_one(capacity_hosts.get(cl_key, []), cm.get("hosts"), cpu_crit, mem_crit) if cm and vc_current_ok else None
            # HA has nowhere to restart the VMs of a one-host cluster: off is its normal state.
            no_ha = raw_ha is False and cl_total > 1
            no_n1 = cl_n1 is False and cl_total > 1
            raw_cl_sev = "unknown" if not cl_hosts else (
                "crit" if cl_down > 0 else (
                    "warn" if (no_ha or no_n1 or cl_maint > 0 or cl_unk > 0 or any(h["state"] == "warn" for h in cl_hosts)) else "ok"
                )
            )
            cl_sev = _stale_sev(raw_cl_sev, fresh == "stale")
            cl_site = site_lbl
            cl_dc = str(cm.get("datacenter") or next((h.get("datacenter") for h in capacity_hosts.get(cl_key, []) if h.get("datacenter")), "") or "")
            # A host that is down already says in its own row that no spare is left.
            for cond, bad, words in (("cluster_ha", no_ha, "HA is off"),
                                     ("cluster_n1", no_n1 and not cl_down, "no spare host")):
                if bad:
                    k_cl = _alert_key("vcenter", cl_id, cond)
                    p2_alerts.append({
                        "id": k_cl, "key": k_cl, "source": "vcenter", "object_id": cl_id, "condition": cond,
                        "pri": "P2", "site": cl_site, "asset": "%s · %s" % (cl_name, vc_name),
                        "title": "%s: %s" % (cl_name, words),
                        "desc": "%s · %d hosts%s" % (vc_name, cl_total, (" · " + vc_stale_lbl) if vc_stale_lbl else ""),
                        "age": "Active", "since": now, "stale": fresh == "stale", "stale_label": vc_stale_lbl,
                        "ad_impact": False, "ad_dc": "", "target_slide": 0, "item_type": "alert",
                    })
            vmware_clusters_out.append({
                "id": cl_id,
                "ask_key": _ask_row_key("cluster", vc_name, cl_name, cl_dc),
                "name": cl_name,
                "vc": vc_name,
                "ref": str(cm.get("ref") or ""),
                "datacenter": cl_dc,
                "site": cl_site,
                "vsan": is_vsan,
                "drs": cm.get("drs"),
                "n_plus_one": cl_n1,
                "ha": raw_ha,
                "ha_label": ha_label,
                "hosts_total": cl_total,
                "hosts_online": cl_online,
                "hosts_down": cl_down,
                "hosts_maint": cl_maint,
                "hosts_unknown": cl_unk,
                "cpu_avg": round(sum(cpus) / len(cpus), 1) if cpus else None,
                "mem_avg": round(sum(mems) / len(mems), 1) if mems else None,
                "cpu_unread": cl_online + cl_unk - len(cpus),
                "mem_unread": cl_online + cl_unk - len(mems),
                "sev": cl_sev,
            })

        # Orphaned / inaccessible VMs from existing VM connection state
        vm_dss = {}
        for d in raw_dss:
            dn_i = str(d.get("name") or "")
            for vn_i in (d.get("vm_names") or ()):
                vm_dss.setdefault(str(vn_i), []).append(dn_i)
        host_cl_by_name = {h["name"]: h["cluster"] for h in all_hosts_flat if h["vc"] == vc_name}
        for v in raw_vms:
            vconn = str(v.get("conn") or "").strip().lower()
            if vconn in ("orphaned", "inaccessible"):
                vname = str(v.get("name") or "")
                vh = str(v.get("host") or "")
                orphaned_vms_out.append({
                    "ask_key": _ask_row_key("vm", vc_name, vname, str(next((h.get("datacenter") for h in all_hosts_flat if h["vc"] == vc_name and h["name"] == vh), "") or "")),
                    "name": vname,
                    "short": _short(vname),
                    "conn": vconn,
                    "conn_label": "Orphaned" if vconn == "orphaned" else "Inaccessible",
                    "power": str(v.get("power") or "unknown"),
                    "host": _short(vh) if vh else "—",
                    "cluster": host_cl_by_name.get(vh, "—"),
                    "vc": vc_name,
                    "site": site_lbl,
                    "datastores": sorted(set(vm_dss.get(vname, []))),
                    "sev": "crit",
                })

        vcenters_out.append({
            "id": vc_id,
            "vc_uuid": str(src.get("vc_uuid") or snap.get("vc_uuid") or ""),
            "name": vc_name,
            "short": _short(vc_name),
            "site": site_lbl,
            "up": up,
            "state": state,
            "fresh": fresh,
            "why": why,
            "version": snap.get("version"), "build": snap.get("build"),
            "age_text": _fmt_dur(age_s) + " ago" if age_s is not None else "Not read",
            "alarms_read": isinstance(snap.get("vc_alarms"), list),
            "cert_days": cert_days,
            "cert_state": cert_state,
            "cert_note": cert_note,
            "svc_health": svc_health,
            "svc_state": svc_state,
            "svc_note": svc_note,
            "alarms": vc_alarms,
            "clusters": clusters_out,
        })

        # Datastores ("What Breaks")
        down_shorts = {h["short"] for hosts in clusters_map.values() for h in hosts if h["state"] == "down"}
        stale_ontap_whys = [w for w in (on_status.get("why_by_cluster") or {}).values() if w and "stale" in w.lower()]
        for d in raw_dss:
            dname = str(d["name"])
            ds_dc = str(d.get("datacenter") or d.get("dc") or "")
            ds_id = (
                "%s:%s:%s" % (vc_id, quote(ds_dc, safe=""), quote(dname, safe=""))
                if ds_dc else ("%s:%s" % (vc_id, quote(dname, safe="")))
            )
            if ds_id in ds_by_id:
                continue
            cap = d.get("capacity")
            free = d.get("free")
            used = (cap - free) if (isinstance(cap, (int, float)) and isinstance(free, (int, float)) and cap > 0 and 0 <= free <= cap) else None
            used_pct = round(100.0 * float(used) / float(cap), 1) if (used is not None and cap) else None
            acc = d.get("accessible")
            if acc is False:
                raw_dsev = "crit"
            elif used_pct is None:
                raw_dsev = "unknown"
            elif used_pct >= ds_crit:
                raw_dsev = "crit"
            elif used_pct >= ds_warn:
                raw_dsev = "warn"
            else:
                raw_dsev = "ok"
            dsev = _stale_sev(raw_dsev, fresh == "stale")

            if not vc_current_ok:
                backing = {"matched": False, "reason": "Not verified (vCenter %s)" % ("read failed" if not up else "data stale")}
            else:
                backing = ds_backing_map.get((vc_name, ds_dc, dname)) or {"matched": False, "reason": "Not verified"}
                if not backing.get("matched") and stale_ontap_whys and "stale" not in str(backing.get("reason") or "").lower():
                    backing = dict(backing, reason="Not verified (%s)" % stale_ontap_whys[0])
            vol_name = ""
            vol_id = ""
            aggr_name = ""
            aggr_id = ""
            if backing.get("matched"):
                cl_b = backing.get("cluster") or ""
                v_b = backing.get("volume") or ""
                aggr_name = str(backing.get("aggr") or "")
                vol_name = ("%s:%s" % (cl_b, v_b)) if cl_b else v_b
                vol_id = _vol_id(cl_b, backing.get("svm") or "", v_b)
                if aggr_name:
                    aggr_id = _chain_id(cl_b, aggr_name)

            # Days-to-full from live cap_history, else report DB volume match (only when live backing matched!)
            ds_samples = _cap_samples(cap_hist, ("ds", src_key, dname), ("ds", vc_name, dname))
            db_match_v = None
            if backing.get("matched"):
                b_cl, b_svm, b_vol, b_lun = backing.get("cluster") or "", backing.get("svm") or "", backing.get("volume") or "", backing.get("lun") or ""
                db_match_v = nal_by_lun.get((b_cl, b_svm, b_vol, b_lun)) if b_lun else nal_by_vol.get((b_cl, b_svm, b_vol))
            ds_days, ds_days_txt, ds_days_sev, ds_growth, ds_growth_txt = _calc_runway(
                ds_samples, cap, free, max_days=cap_trend_days, anchor=at,
                db_days=(db_match_v or {}).get("days"),
                db_growth=(db_match_v or {}).get("g"),
                db_rate_why=(db_match_v or {}).get("rate_why") or "",
                days_warn=db_days_warn, days_crit=db_days_crit,
            )

            # Workload inventory & count: exact same filter (no templates, no vCLS)
            ds_vms = []
            raw_vm_ids = list(d.get("vm_ids") or ())
            raw_vm_names = list(d.get("vm_names") or ())
            unread_ids = []
            if raw_vm_ids:
                non_excl_ids = [i for i in raw_vm_ids if i not in excluded_vm_ids]
                unread_ids = [i for i in non_excl_ids if i not in vm_by_id]
                members = (vm_by_id.get(i) for i in non_excl_ids)
                ds_vm_count = len(non_excl_ids)
            elif raw_vm_names:
                non_excl_names = [n for n in raw_vm_names if not (n in excluded_vm_names and n not in vm_by_name)]
                members = (vm_by_name.get(n) for n in non_excl_names if name_counts[n] == 1)
                ds_vm_count = len(non_excl_names)
            else:
                members = ()
                ds_vm_count = int(d.get("vms") or 0)
            for v in members:
                if not v:
                    continue
                vname = v["name"]
                vshort = _short(vname)
                vsw = sw_by_key.get(vname.lower()) or sw_by_key.get(vshort.lower())
                is_dc = vname.lower() in dc_names or vshort.lower() in dc_names or bool(vsw and vsw.get("is_dc"))
                vh = _short(v.get("host") or "")
                h_down = vh in down_shorts
                locked, pow_lbl = _vm_locked_info(v, host_down=h_down)
                sizing_parts = []
                if v.get("vcpu") is not None:
                    sizing_parts.append("%s vCPU" % v["vcpu"])
                if v.get("mem_mb") is not None:
                    sizing_parts.append("%s GB" % max(1, int(round(float(v["mem_mb"]) / 1024.0))))
                ha_str = "HA failover" if v.get("failover") else ("HA protected" if v.get("das_protected") else "Unprotected")
                ds_vms.append({
                    "committed": (v.get("committed_by_ds") or {}).get(d.get("ref")),
                    "id": v.get("id"),
                    "name": vname,
                    "short": vshort,
                    "memberships": vsw["memberships"] if vsw and not v.get("svc") else [],
                    "svc": str(v.get("svc") or (vsw["service"] if vsw and vsw.get("service") else "") or ("Active Directory" if is_dc else "VMware Workload")),
                    "pri": str(v.get("pri") or ("P1" if is_dc else _pri_label(vsw["pri"]) if vsw and vsw["service"] else "P3")),
                    "power": pow_lbl,
                    "conn": str(v.get("conn") or ""),
                    "ha": ha_str,
                    "sizing": " · ".join(sizing_parts) or "—",
                    "locked": locked,
                    "host": vh or "—",
                    "ad_dc": is_dc,
                })
            ds_vms.sort(key=lambda x: ({"P1": 0, "P2": 1, "P3": 2}.get(x["pri"], 3), x["name"].lower()))

            ds_mount = (
                ("%s:%s" % (", ".join(d.get("nas_hosts") or ()), d.get("nas_path") or ""))
                if (d.get("nas_hosts") or d.get("nas_path"))
                else (", ".join(d.get("vmfs_extents") or ()) or "—")
            )
            ds_services = []
            for v_it in ds_vms:
                for member in _memberships(v_it):
                    lbl = "%s (%s)" % (member["name"], member["pri"])
                    if lbl not in ds_services:
                        ds_services.append(lbl)
            ds_ad_dcs = [v_it["name"] for v_it in ds_vms if v_it["ad_dc"]]
            ds_site = site_lbl
            ds_obj = {
                "id": ds_id,
                "ask_key": _ask_row_key("datastore", vc_name, dname, ds_dc),
                "name": dname,
                "vc": vc_name,
                "vc_id": vc_id,
                "datacenter": ds_dc,
                "site": ds_site,
                "type": str(d.get("type") or "—"),
                "mount_or_extent": ds_mount,
                "hosts": sorted(str(hn) for hn in (d.get("hosts") or ()) if hn),
                "used_pct": used_pct,
                "used_tb": round(float(used) / TB, 1) if used is not None else None,
                "total_tb": round(float(cap) / TB, 1) if isinstance(cap, (int, float)) and cap > 0 else None,
                "cap_text": ("%s / %s" % (_fmt_tb(used), _fmt_tb(cap))) if used is not None else "Unknown",
                "free_text": _fmt_tb(free) if isinstance(free, (int, float)) else "Unknown",
                "size_text": _fmt_tb(cap) if isinstance(cap, (int, float)) and cap > 0 else "Unknown",
                "days": ds_days,
                "days_text": ds_days_txt,
                "days_sev": ds_days_sev,
                "growth_gb_day": ds_growth,
                "growth_text": ds_growth_txt,
                "warn": ds_warn,
                "crit": ds_crit,
                "accessible": acc,
                "sev": dsev,
                "stale": fresh == "stale",
                "stale_label": vc_stale_lbl,
                "vol_id": vol_id,
                "vol_name": vol_name or "Not verified",
                "aggr_id": aggr_id,
                "aggr_name": aggr_name,
                "backed_by": backing,
                "proof": str(backing.get("proof") or backing.get("reason") or "Not verified"),
                "services": ds_services,
                "ad_dcs": ds_ad_dcs,
                "unread_vm_ids": unread_ids,
                "vm_count": max(len(ds_vms), ds_vm_count),
                "p1_count": sum(1 for v in ds_vms if v["pri"] == "P1"),
                "vms": ds_vms,
            }
            datastores_out.append(ds_obj)
            ds_by_id[ds_id] = ds_obj

            if acc is False:
                k_dsi = _alert_key("vcenter", ds_id, "ds_inaccessible")
                p1_alerts.append({
                    "id": k_dsi, "key": k_dsi, "source": "vcenter", "object_id": ds_id, "condition": "ds_inaccessible",
                    "pri": "P1", "site": ds_site, "asset": "%s · %s" % (dname, _short(vc_name)),
                    "title": "%s INACCESSIBLE" % dname,
                    "desc": "%s · %d VMs (%d P1) affected%s" % (vol_name or vc_name, ds_obj["vm_count"], ds_obj["p1_count"], (" · " + vc_stale_lbl) if vc_stale_lbl else ""),
                    "age": "Active", "since": now,
                    "stale": fresh == "stale", "stale_label": vc_stale_lbl,
                    "ad_impact": any(v["ad_dc"] for v in ds_vms),
                    "ad_dc": next((v["name"] for v in ds_vms if v["ad_dc"]), ""),
                    "share_ds": ds_id, "target_slide": 2, "item_type": "alert",
                })
            elif dsev in ("crit", "warn"):
                k_ds = _alert_key("vcenter", ds_id, "ds_capacity")
                is_c = dsev == "crit"
                (p1_alerts if is_c else p2_alerts).append({
                    "id": k_ds, "key": k_ds, "source": "vcenter", "object_id": ds_id, "condition": "ds_capacity",
                    "pri": "P1" if is_c else "P2", "site": ds_site, "asset": "%s · %s" % (dname, _short(vc_name)),
                    "title": ("%s at %.0f%% (CRIT)" if is_c else "%s at %.0f%%") % (dname, used_pct),
                    "desc": (("%s · %d VMs (%d P1) · %s" % (vol_name or vc_name, ds_obj["vm_count"], ds_obj["p1_count"], ds_obj["cap_text"])) if is_c
                             else ("%s · >%.0f%% warn (%s)" % (vol_name or vc_name, ds_warn, ds_obj["cap_text"])))
                    + ((" · " + vc_stale_lbl) if vc_stale_lbl else ""),
                    "age": "Active", "since": now,
                    "stale": fresh == "stale", "stale_label": vc_stale_lbl,
                    "ad_impact": any(v["ad_dc"] for v in ds_vms) if is_c else False,
                    "ad_dc": next((v["name"] for v in ds_vms if v["ad_dc"]), "") if is_c else "",
                    "share_ds": ds_id, "target_slide": 2, "item_type": "alert",
                })

    datastores_out.sort(key=lambda d: ({"crit": 0, "warn": 1, "unknown": 2, "ok": 3}.get(d["sev"], 4), -(d["used_pct"] if d["used_pct"] is not None else -1), d["name"].lower()))

    # ESXi build drift vs majority across all hosts with reported build
    build_baseline, build_maj_cnt, build_ver_total = _majority_baseline(h["build"] for h in all_hosts_flat)
    for h in all_hosts_flat:
        b = str(h.get("build") or "").strip()
        h["build_drift"] = bool(build_baseline and b and b not in ("ESXi", "Not read", "Unknown") and b != build_baseline)
    build_drift_hosts = [h for h in all_hosts_flat if h["build_drift"]]

    vmware_host_alarms.sort(key=lambda a: (0 if a["sev"] == "crit" else 1, a["host"].lower(), a["alarm"].lower()))
    orphaned_vms_out.sort(key=lambda v: (0 if v["conn"] == "orphaned" else 1, v["name"].lower()))

    # NetApp Aggregates, Volumes, SnapMirror, HA Nodes, Disks/Spares, Version Drift, Perf (live ONTAP + report DB)
    aggrs_out, vols_out, sm_out, na_nodes_out, na_versions_raw = [], [], [], [], []
    ontap_srcs = sorted(
        [(k, s) for k, s in sources.items() if isinstance(s, dict) and s.get("kind") == "ontap"],
        key=lambda x: str(x[1].get("name") or x[0]),
    )
    na_source = "none"
    na_why = ""
    ds_by_vol_key = collections.defaultdict(list)
    for d in datastores_out:
        b = d.get("backed_by") or {}
        if b.get("matched"):
            b_cl = str(b.get("cluster") or "")
            b_svm = str(b.get("svm") or "")
            b_vol = str(b.get("volume") or "")
            ds_by_vol_key[(b_cl, b_svm, b_vol)].append(d)

    # Index DB nodes/clusters for merging with live ONTAP
    db_nodes_by_key = {}
    db_nodes_part = nal_parts.get("nodes") if isinstance(nal_parts.get("nodes"), dict) else {}
    for nr in (db_nodes_part.get("rows") or ()):
        if isinstance(nr, dict) and nr.get("node"):
            db_nodes_by_key[(str(nr.get("cluster") or ""), str(nr["node"]))] = nr
            db_nodes_by_key[("", str(nr["node"]))] = nr

    db_read_at = _iso_epoch(nal_run.get("read_at")) if isinstance(nal_run, dict) else None
    db_age_s = max(0.0, now - db_read_at) if db_read_at is not None else None
    db_old = bool(nal_run.get("old")) if isinstance(nal_run, dict) else False
    db_stale = db_old or bool(nal_msg) or (bool(nal_shown) and db_read_at is None)
    if isinstance(nal_shown, dict) and nal_run:
        feeds_out.append({
            "key": "ontap:db", "kind": "ontap_db", "name": "ONTAP DB",
            "state": "error" if nal_msg else ("ok" if db_read_at is not None else "never"),
            "fresh": ("stale" if db_stale else "ok") if db_read_at is not None else "stale",
            "age_s": round(db_age_s, 1) if db_age_s is not None else None,
            "age_text": ((_fmt_dur(db_age_s) + " ago (stale)") if (db_age_s is not None and nal_msg)
                         else ((_fmt_dur(db_age_s) + " ago") if db_age_s is not None else "Not read")),
            "as_of": str(nal_run.get("as_of") or _fmt_utc(db_read_at, zone)),
            "why": nal_msg or "",
        })

    st_map_rep = {"critical": "crit", "warning": "warn", "ok": "ok", "unknown": "unknown"}

    lun_rows = {}
    volume_checks = {}
    without_snap = {}

    def _lun_summary(key, live_luns, db_luns, stale=False):
        lun_map = {}
        for li in (live_luns or ()):
            if not isinstance(li, dict) or not (li.get("name") or li.get("path")):
                continue
            lname = lun_rel(li.get("path") or li["name"], li.get("volume")) or str(li["name"])    # qtree/lun: two LUNs of one basename stay two
            st_raw = str(li.get("state") or "").strip().lower()
            cst_raw = str(li.get("container_state") or "").strip().lower()
            # a retained (stale) live sample is judged in full: its own usage counts like any retained live value
            l_sz, l_used = li.get("size"), li.get("used")
            l_pct = (100.0 * float(l_used) / float(l_sz)) if (stale and isinstance(l_sz, (int, float)) and l_sz > 0 and isinstance(l_used, (int, float)) and not isinstance(l_used, bool) and l_used >= 0) else None
            use_sev = "" if l_pct is None else ("crit" if l_pct >= vol_crit else ("warn" if l_pct >= vol_warn else ""))
            if st_raw in LUN_BAD_STATES:
                lsev, lstate = "crit", st_raw
            elif cst_raw in LUN_BAD_STATES:
                lsev, lstate = "crit", cst_raw
            elif use_sev and st_raw == "online":
                lsev, lstate = use_sev, "online (%.0f%% used)" % l_pct
            elif stale:
                lsev, lstate = "unknown", st_raw or "state unknown"
            elif st_raw == "online":
                lsev, lstate = "ok", "online"
            else:
                lsev, lstate = "unknown", st_raw or "state unknown"
            lun_map[lname] = dict(state=lstate, sev=lsev, stale=stale, size=l_sz, path=li.get("path") or lname)
        for lname, db_r in (db_luns or ()):
            db_st = str((db_r or {}).get("state") or "").strip().lower()
            rep_sev = st_map_rep.get(str((db_r or {}).get("st") or "").lower(), "")
            if lname in lun_map:
                continue        # a LUN the live read has seen: its live reading only (the DB fills in unseen LUNs)
            if db_st in LUN_BAD_STATES:
                lsev, lstate = "crit", db_st
            elif db_st == "online":
                lsev = rep_sev if rep_sev in ("crit", "warn", "ok") else "ok"
                lstate = "online"
            elif rep_sev in ("crit", "warn"):
                lsev, lstate = rep_sev, db_st or "state unknown"
            else:
                # LUN online/offline state was not read: NEVER mark healthy from DB capacity "ok"
                lsev, lstate = "unknown", db_st or "state unknown"
            size = db_r.get("size") if db_r.get("src") in (None, "LUN written") else None
            lun_map[lname] = dict(state=lstate, sev=lsev, stale=db_stale, size=size, path=db_r.get("lun") or lname)
        rows = []
        for name, row in sorted(lun_map.items()):
            rows.append(dict(row, name=name, id=_vol_id(*key, name), size_text=_fmt_tb(row.pop("size"))))
        lun_rows[_vol_id(*key)] = rows
        return _lun_fields(rows)

    def _lun_fields(rows):
        lun_map = {r["name"]: r for r in rows}
        names = list(lun_map)
        cnt = len(names)
        if not cnt:
            return [], 0, "", "", "", []
        label = "1 LUN" if cnt == 1 else "%d LUNs" % cnt
        worst_sev = _worst_sev(*(lun_map[n]["sev"] for n in names))
        worst_state = "state unknown"
        for want_sev in ("crit", "warn", "unknown", "ok"):
            hit = next((lun_map[n]["state"] for n in names if lun_map[n]["sev"] == want_sev), None)
            if hit is not None:
                worst_state = hit
                break
        states_list = [{"name": n, "state": lun_map[n]["state"], "sev": lun_map[n]["sev"]} for n in names]
        return names, cnt, label, worst_sev, worst_state, states_list

    def _lun_capacity(rows):
        return [l for l in rows if l["state"] not in LUN_BAD_STATES and l["sev"] in ("crit", "warn")]

    def _vol_alert_sev(own_sev, lun_states):
        """The volume's own alert severity: its own checks plus LUN capacity readings. An offline LUN has its own P1
        (lun_state) and never makes a second one for the volume."""
        cap = [x["sev"] for x in _lun_capacity(lun_states)]
        return _worst_sev(own_sev, *cap) if cap else own_sev

    seen_aggrs = set()
    seen_vols = set()
    fresh_vols = set()
    seen_luns = set()
    seen_sm = set()
    seen_nodes = set()
    seen_clusters_ver = set()
    db_lun_rows = collections.defaultdict(list)
    for (cl, svm, vol, lun), db_lr in nal_by_lun.items():
        db_lun_rows[(cl, svm, vol)].append((lun, db_lr))

    db_stale_lbl = (
        "stale, last read %s" % (str(nal_run.get("as_of") or _fmt_utc(db_read_at, zone)))
        if db_stale else ""
    )

    mirror_roles = {}
    netapp_sources = []
    clusters_complete = True
    if ontap_srcs:
        na_source = "live"
        for src_key, src in ontap_srcs:
            addr = str(src.get("name") or src_key)
            state = str(src.get("state") or "never")
            at = src.get("at")
            age_s = max(0.0, now - float(at)) if isinstance(at, (int, float)) else None
            fresh = _fresh_state(age_s, late_s, stale_s) if state == "ok" else "stale"
            na_stale_lbl = ""
            if fresh == "stale":
                na_stale_lbl = "stale, last read %s" % _fmt_utc(at, zone) + ((" (%s ago)" % _fmt_dur(age_s)) if age_s is not None else "")
            why = str(src.get("why") or "").strip()
            snap = src.get("snap") if isinstance(src.get("snap"), dict) else {}
            cl = str(snap.get("cluster") or addr)
            cl_site = _site_of_name(cl, site_pat, "")
            cl_ver = str(snap.get("version") or "").strip()
            netapp_sources.append("ontap:" + addr.casefold())
            # The best-effort source-side read supplies mirror labels only.
            failed = snap.get("failed")
            if isinstance(failed, dict):
                failed = failed.keys() - {"snapmirror_src"}
            if (fresh != "ok" or failed or not snap.get("cluster") or not cl_ver
                    or not isinstance(snap.get("schedules"), dict)
                    or not all(isinstance(snap.get(k), list) for k in
                               ("aggrs", "volumes", "luns", "interfaces", "snapmirror", "nodes"))):
                clusters_complete = False
            if hide is not None and state == "ok" and fresh == "ok":
                for kind, field in (("aggr", "aggrs"), ("vol", "volumes"), ("lun", "luns"),
                                    ("snap", "volumes"), ("copy", "snapmirror")):
                    if snap.get(field) is not None and field not in (snap.get("failed") or {}):
                        hide.read_sources.add((kind, cl))
            feeds_out.append({
                "key": src_key, "kind": "ontap", "name": "ONTAP " + addr, "cluster": cl,
                "site": cl_site, "read": bool(snap) and state == "ok" and fresh == "ok",
                "state": state, "fresh": fresh, "age_s": round(age_s, 1) if age_s is not None else None,
                "age_text": _fmt_dur(age_s) + " ago" if age_s is not None else "Not read",
                "as_of": _fmt_utc(at, zone), "why": why,
            })
            cluster_sites.add(cl_site)
            # A failed poll keeps the last live sample: every object live has seen shows that sample (all checks, its own
            # thresholds, its runway), marked stale with its read time; the report DB fills in only objects live never saw
            if state != "ok":
                na_why = why or "ONTAP %s not read" % addr
                fail_since_raw = _iso_epoch(src.get("fail_since"))
                k_on = _alert_key("ontap", addr.casefold(), "unreachable")
                p1_alerts.append({
                    "id": k_on, "key": k_on, "source": "ontap", "object_id": addr.casefold(), "condition": "unreachable",
                    "pri": "P1", "site": cl_site, "asset": _short(addr),
                    "title": "ONTAP %s unreachable" % _short(addr),
                    "desc": na_why, "age": "Active", "since": fail_since_raw or now, "onset": fail_since_raw,
                    "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
                })
            if not snap:
                continue
            # A failed poll keeps the last snapshot: its rows stay (marked stale, age shown) so a 99% P1 never disappears

            # Cluster ONTAP version
            live_nodes = [n for n in (snap.get("nodes") or ()) if isinstance(n, dict) and n.get("name")]
            if cl_ver:
                seen_clusters_ver.add(cl)
                na_versions_raw.append({
                    "cluster": cl, "site": cl_site,
                    "nodes": ", ".join(str(n["name"]) for n in live_nodes) or cl,
                    "version": cl_ver, "stale": fresh == "stale",
                })

            # Live HA nodes (enriched with DB partner/model/uptime if present; stale never improves crit/warn)
            for n in live_nodes:
                nname = str(n.get("name") or "")
                seen_nodes.add((cl, nname))
                db_n = db_nodes_by_key.get((cl, nname)) or db_nodes_by_key.get(("", nname)) or {}
                nst = str(n.get("state") or db_n.get("state") or "unknown").strip()
                tk_txt, tk_ok, tk_bad = _takeover_info(n.get("takeover"), db_n.get("takeover"), db_n.get("st"))
                if nst.lower() != "up":
                    raw_nsev = "crit" if nst.lower() not in ("", "unknown") else "unknown"
                elif tk_bad:
                    raw_nsev = "warn"
                else:
                    raw_nsev = "ok"
                nsev = _stale_sev(raw_nsev, fresh == "stale")
                up_s = db_n.get("up_s")
                na_nodes_out.append({
                    "node": nname, "cluster": cl, "site": cl_site,
                    "partner": str(db_n.get("partner") or "—"),
                    "model": str(db_n.get("model") or ""),
                    "state": nst.capitalize() if nst else "Unknown",
                    "takeover": tk_txt, "takeover_ok": tk_ok,
                    "up_days": int(round(float(up_s) / 86400.0)) if isinstance(up_s, (int, float)) else None,
                    "sev": nsev, "stale": fresh == "stale", "stale_label": na_stale_lbl,
                })

            for a in (snap.get("aggrs") or ()):
                if not isinstance(a, dict) or a.get("is_root") is True:
                    continue
                aname = str(a.get("name") or "")
                seen_aggrs.add((cl, aname))
                sz, used = a.get("size"), a.get("used")
                free_b = (sz - used) if (isinstance(sz, (int, float)) and isinstance(used, (int, float)) and sz > 0 and 0 <= used <= sz) else None
                pct = round(100.0 * float(used) / float(sz), 1) if (isinstance(sz, (int, float)) and sz > 0 and isinstance(used, (int, float)) and 0 <= used <= sz) else None
                db_ag = nal_aggrs.get((cl, aname)) or {}
                raw_asev = "unknown" if pct is None else ("crit" if pct >= aggr_crit else ("warn" if pct >= aggr_warn else "ok"))
                asev = _stale_sev(raw_asev, fresh == "stale")
                ag_g = db_ag.get("g")
                ag_days = db_ag.get("full")
                ag_d97 = db_ag.get("d97")
                ag_days_txt = _fmt_days(ag_days) if ag_days is not None else (db_ag.get("rate_why") or "—")
                ag_site = cl_site
                ag_id = _chain_id(cl, aname)
                aggrs_out.append({
                    "id": ag_id, "ask_key": _ask_row_key("aggregate", cl, aname, ""),
                    "age_text": _fmt_dur(age_s) + " ago" if age_s is not None else "Not read",
                    "name": aname, "node": str(a.get("node") or cl), "cluster": cl, "site": ag_site,
                    "pct": pct, "cap_text": ("%s / %s" % (_fmt_tb(used), _fmt_tb(sz))) if pct is not None else "Unknown",
                    "free_text": _fmt_tb(free_b) if free_b is not None else "Unknown",
                    "size_text": _fmt_tb(sz) if isinstance(sz, (int, float)) and sz > 0 else "Unknown",
                    "growth_gb_day": round(float(ag_g), 1) if isinstance(ag_g, (int, float)) else None,
                    "growth_text": _fmt_growth(ag_g),
                    "days": round(float(ag_days), 1) if isinstance(ag_days, (int, float)) else None,
                    "d97": round(float(ag_d97), 1) if isinstance(ag_d97, (int, float)) else None,
                    "days_text": ag_days_txt,
                    "expand_blocked": bool(pct is not None and pct > aggr_max_pct),
                    "warn": aggr_warn, "crit": aggr_crit, "expand_max_pct": aggr_max_pct,
                    "sev": asev, "stale": fresh == "stale", "stale_label": na_stale_lbl,
                })

            luns_by_vol = {}
            for l_item in (snap.get("luns") or ()):
                if not isinstance(l_item, dict):
                    continue
                l_svm = str(l_item.get("svm") or "")
                l_vol = str(l_item.get("volume") or "")
                l_path = str(l_item.get("path") or l_item.get("name") or "").strip()
                l_name = l_path.rsplit("/", 1)[-1]
                l_full = lun_rel(l_path, l_vol) or l_name          # qtree/lun inside its volume: the alert object
                if l_vol:
                    luns_by_vol.setdefault((l_svm, l_vol), []).append(l_item)
                # Offline/bad LUN P1 alert comes directly from the LUN list, independent of volume inventory
                st_raw = str(l_item.get("state") or "").strip().lower()
                cst_raw = str(l_item.get("container_state") or "").strip().lower()
                bad_st = st_raw if st_raw in LUN_BAD_STATES else (cst_raw if cst_raw in LUN_BAD_STATES else "")
                if l_full:
                    seen_luns.add((cl, l_svm, l_vol, l_full))        # a LUN live has seen: the DB row never adds a second alert
                if bad_st:
                    l_site = cl_site
                    l_obj = _vol_id(cl, l_svm, l_vol or l_name, l_full)
                    k_lun = _alert_key("ontap", l_obj, "lun_state")
                    p1_alerts.append({
                        "id": k_lun, "key": k_lun, "source": "ontap", "object_id": l_obj, "condition": "lun_state",
                        "pri": "P1", "site": l_site, "asset": "%s · %s" % (l_vol or l_name, cl),
                        "title": "%s LUN %s" % (l_vol or l_name, bad_st.upper()),
                        "desc": "%s/%s · LUN %s (%s)%s" % (cl, l_svm, l_full, bad_st, (" · " + na_stale_lbl) if na_stale_lbl else ""),
                        "age": "Active", "since": now,
                        "stale": fresh == "stale", "stale_label": na_stale_lbl,
                        "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
                    })

            for v in (snap.get("volumes") or ()):
                if not isinstance(v, dict) or v.get("is_svm_root") is True or v.get("is_node_root") is True:
                    continue
                vname = str(v.get("name") or "")
                svm = str(v.get("svm") or "")
                ag_n = str(v.get("aggr") or "")
                sz, used = v.get("size"), v.get("used")
                snap_pct, snap_overflow, snap_note, snap_sev = _snap_reserve_info(v.get("snap_reserve"), v.get("snap_used"))
                key = (cl, svm, vname)
                seen_vols.add(key)
                if fresh != "stale":
                    fresh_vols.add(key)
                live_luns_for_vol = luns_by_vol.get((svm, vname), ())
                lun_names, lun_count, lun_label, lun_sev, lun_state, lun_states = _lun_summary(
                    key, live_luns_for_vol, db_lun_rows.get(key), stale=(fresh == "stale"),
                )
                free_b = max(0, sz - used) if (isinstance(sz, (int, float)) and isinstance(used, (int, float)) and sz > 0) else None
                pct = round(100.0 * float(used) / float(sz), 1) if (isinstance(sz, (int, float)) and sz > 0 and isinstance(used, (int, float)) and used >= 0) else None
                raw_cap_sev = "unknown" if pct is None else ("crit" if pct >= vol_crit else ("warn" if pct >= vol_warn else "ok"))
                cap_sev = _stale_sev(raw_cap_sev, fresh == "stale")
                vol_own_sev = cap_sev
                vol_state = str(v.get("state") or "").lower()
                if vol_state in VOLUME_DOWN:
                    vol_own_sev = "crit"
                linked_dss = ds_by_vol_key.get(key) or []
                linked_ds = linked_dss[0] if linked_dss else None
                v_vms, v_p1 = _dedup_ds_vm_totals(linked_dss)
                db_v = nal_by_vol.get(key) or {}
                vid = _vol_id(cl, svm, vname)
                v_samples = _cap_samples(cap_hist, ("vol", src_key, svm, vname), ("vol", addr, svm, vname), ("vol", cl, svm, vname))
                # the runway of a live-seen volume comes from its live history and used only: a retained sample without
                # a used value has no runway (never a DB estimate labelled with the live read time)
                v_days, v_days_txt, v_days_sev, v_g, v_g_txt = _calc_runway(
                    v_samples if free_b is not None else (), sz, free_b, max_days=cap_trend_days, anchor=at,
                    days_warn=db_days_warn, days_crit=db_days_crit,
                )
                if v_days_sev in ("crit", "warn"):
                    vol_own_sev = _worst_sev(vol_own_sev, v_days_sev)
                without_snap[vid] = vol_own_sev
                if snap_overflow:
                    vol_own_sev = _worst_sev(vol_own_sev, "crit")
                elif snap_sev == "warn":
                    vol_own_sev = _worst_sev(vol_own_sev, "warn")
                volume_checks[vid] = (vol_own_sev, db_stale and fresh != "stale")
                vsev = _worst_sev(vol_own_sev, lun_sev) if lun_sev in ("crit", "warn") else vol_own_sev
                proto = "VMFS LUN" if (lun_names or any((ld.get("backed_by") or {}).get("is_san") for ld in linked_dss)) else ("NFS" if (v.get("junction") or linked_dss) else "Volume")
                v_site = cl_site
                vols_out.append({
                    "id": vid, "ask_key": _ask_row_key("volume", cl, vname, svm),
                    "name": vname, "svm": svm, "node": cl, "cluster": cl, "site": v_site,
                    "aggr": ag_n, "aggr_id": _chain_id(cl, ag_n) if ag_n else "",
                    "aggr_ids": [_chain_id(cl, name) for name in v.get("aggrs") or ([ag_n] if ag_n else [])],
                    "proto": proto,
                    "luns": lun_names, "lun_count": lun_count, "lun_label": lun_label,
                    "lun_sev": lun_sev, "lun_state": lun_state, "lun_states": lun_states,
                    "pct": pct, "cap_text": ("%s / %s" % (_fmt_tb(used), _fmt_tb(sz))) if pct is not None else "Unknown",
                    "free_text": _fmt_tb(free_b) if free_b is not None else "Unknown",
                    "size_text": _fmt_tb(sz) if isinstance(sz, (int, float)) and sz > 0 else "Unknown",
                    "growth_gb_day": v_g, "growth_text": v_g_txt,
                    "days": v_days, "days_text": v_days_txt, "days_sev": v_days_sev,
                    "warn": vol_warn, "crit": vol_crit, "state": vol_state,
                    "snap_reserve": v.get("snap_reserve"), "snap_used": v.get("snap_used"),
                    "snap_pct": snap_pct, "snap_overflow": snap_overflow, "snap_note": snap_note, "snap_sev": snap_sev,
                    "datastores": [{"id": ld["id"], "name": ld["name"], "vc": ld["vc"], "sev": ld["sev"], "used_pct": ld["used_pct"]} for ld in linked_dss],
                    "ds_ids": [ld["id"] for ld in linked_dss],
                    "ds_names": [ld["name"] for ld in linked_dss],
                    "ds_id": linked_ds["id"] if linked_ds else "",
                    "ds_name": ", ".join(ld["name"] for ld in linked_dss) if linked_dss else "—",
                    "vm_count": v_vms,
                    "p1_count": v_p1,
                    # A fresh volume must not confirm an old DB-only LUN reading.
                    "sev": vsev, "alert_sev": vol_own_sev if db_stale and fresh != "stale" else _vol_alert_sev(vol_own_sev, lun_states),
                    "stale": fresh == "stale", "stale_label": na_stale_lbl,
                })

            for source_side, rels in ((False, snap.get("snapmirror")), (True, snap.get("snapmirror_src"))):
                for rel in rels or ():
                    if not isinstance(rel, dict):
                        continue
                    for endpoint, role in (("src", "source"), ("dst", "destination")):
                        owner = rel.get(endpoint + "_cluster")
                        if not owner and role == ("source" if source_side else "destination"):
                            owner = cl
                        if owner and rel.get(endpoint):
                            mirror_roles.setdefault((owner, rel[endpoint]), set()).add(role)
            for sm in (snap.get("snapmirror") or ()):
                if not isinstance(sm, dict):
                    continue
                src_p = str(sm.get("src") or "")
                dst_p = str(sm.get("dst") or "")
                route = _mirror_route(sm, cl, site_pat)
                sm_cl = route["dst_cluster"]
                sm_key = _mirror_key(sm_cl, src_p, dst_p)
                if sm_key in seen_sm:
                    continue
                seen_sm.add(sm_key)
                lag_s = sm.get("lag_s")
                lag_min = round(float(lag_s) / 60.0, 1) if isinstance(lag_s, (int, float)) and lag_s >= 0 else None
                healthy = sm.get("healthy")
                st_s = str(sm.get("state") or "Unknown")
                st_l = st_s.lower().replace("-", "_")
                # 1.157.0: the one SnapMirror judge (snapmirror_page.judge, the SnapMirror page's too): the schedule period counts
                sm_scheds = snap.get("schedules") if isinstance(snap.get("schedules"), dict) else {}
                sm_per = sm_scheds.get(str(sm.get("sched") or "")) if sm.get("sched") else None
                _st, _word = _sm_judge(st_s, healthy, lag_s, sm.get("status"), sm_per, sm_warn_h * 3600.0, sm_crit_h * 3600.0)
                sm_sev = {"critical": "crit", "warning": "warn", "ok": "ok"}.get(_st, "unknown")
                sm_health = "Lagging (crit)" if (_st, _word) == ("critical", "Lagging") else ("Not read" if _word == "Unknown" else _word)   # the dashboard's words
                if fresh == "stale" and sm_sev == "ok":
                    sm_sev, sm_health = "unknown", "Not read"
                lag_txt = _fmt_dur(lag_s) if isinstance(lag_s, (int, float)) else "Unknown"
                sm_id = _chain_id("sm", sm_cl, dst_p)
                sm_obj = {
                    "id": sm_id, "ask_key": _ask_row_key("snapmirror", sm_cl, dst_p, ""),
                    "kind": "Load-sharing" if str(sm.get("type")).lower() == "ls" else sm.get("kind", ""),
                    **route, "src": src_p, "dst": dst_p, "cluster": sm_cl, "site": route["dst_site"],
                    "lag_text": lag_txt, "lag_min": lag_min,
                    "limit_min": int(round(sm_warn_h * 60.0)),
                    "limit_text": "%gh" % sm_warn_h,
                    "state": st_s, "healthy": healthy, "health_label": sm_health, "sev": sm_sev,
                    "why": str(sm.get("why") or ""),
                    "stale": fresh == "stale", "stale_label": na_stale_lbl,
                }
                sm_out.append(sm_obj)
                if sm_sev in ("crit", "warn"):
                    is_p1 = sm_sev == "crit"
                    sm_full_obj = "%s|%s" % (sm_cl.casefold(), dst_p)
                    k_sm = _alert_key("ontap", sm_full_obj, "snapmirror")
                    (p1_alerts if is_p1 else p2_alerts).append({
                        "id": k_sm, "key": k_sm, "source": "ontap", "object_id": sm_full_obj, "condition": "snapmirror",
                        "pri": "P1" if is_p1 else "P2", "site": route["dst_site"], "asset": dst_p or sm_cl,
                        "title": "SnapMirror %s %s (%s)" % (sm_health, lag_txt, dst_p.split(":")[-1] if ":" in dst_p else dst_p),
                        "desc": "%s → %s · %s%s" % (src_p, dst_p, sm_obj["why"] or st_s, (" · " + na_stale_lbl) if na_stale_lbl else ""),
                        "age": lag_txt, "since": now,
                        "stale": fresh == "stale", "stale_label": na_stale_lbl,
                        "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
                    })

    if hide is not None:
        # Every currently configured cluster must be complete, even for DB-only acks.
        if clusters_complete:
            hide.complete.update(netapp_sources)
            # Runs store only the enabled parts, but must cover every cluster.
            if (not db_stale and db_read_at is not None and not nal_run.get("not_read")
                    and all(isinstance(nal_shown.get(k), list) for k in ("aggrs", "volumes"))
                    and all(isinstance(part, dict) and isinstance(part.get("rows"), list)
                            and not part.get("errors") for part in nal_parts.values())):
                hide.complete.add("db:netapp")
        # Save the DB dependency only for shown rows (even stale ones).
        # A later complete report can be empty.
        if isinstance(nal_shown, dict) and (nal_shown.get("aggrs") or nal_shown.get("volumes") or
                any(isinstance(nal_parts.get(k), dict) and nal_parts[k].get("rows") for k in NETAPP_PARTS)):
            netapp_sources.append("db:netapp")

    # Merge any NetApp DB aggregates, volumes, LUNs, SnapMirror, HA nodes, cluster versions not covered by live ONTAP
    if isinstance(nal_shown, dict) and (nal_shown.get("aggrs") or nal_shown.get("volumes") or nal_parts):
        if na_source == "none":
            na_source = "report_db"
        for (l_cl, l_svm, l_vol, l_name), db_lr in nal_by_lun.items():
            if (l_cl, l_svm, l_vol, l_name) in seen_luns:
                continue
            db_lst = str((db_lr or {}).get("state") or "").strip().lower()
            # Keep stale DB capacity separate so a live volume warning still counts as P2.
            db_lun_sev = st_map_rep.get(str(db_lr.get("st") or "").lower())
            stale_capacity = db_stale and (l_cl, l_svm, l_vol) in fresh_vols and db_lun_sev in ("crit", "warn")
            if db_lst in LUN_BAD_STATES or stale_capacity:
                critical = db_lst in LUN_BAD_STATES or db_lun_sev == "crit"
                reason = db_lst.upper() if db_lst in LUN_BAD_STATES else "capacity " + db_lun_sev
                seen_luns.add((l_cl, l_svm, l_vol, l_name))
                l_site = _site_of_name(l_cl, site_pat)
                l_obj = _vol_id(l_cl, l_svm, l_vol or l_name, l_name)
                k_lun = _alert_key("ontap", l_obj, "lun_state")
                (p1_alerts if critical else p2_alerts).append({
                    "id": k_lun, "key": k_lun, "source": "ontap", "object_id": l_obj, "condition": "lun_state",
                    "pri": "P1" if critical else "P2", "site": l_site, "asset": "%s · %s" % (l_vol or l_name, l_cl),
                    "title": "%s LUN %s" % (l_vol or l_name, reason),
                    "desc": "%s/%s · LUN %s (%s)%s" % (l_cl, l_svm, l_name, db_lst, (" · " + db_stale_lbl) if db_stale_lbl else ""),
                    "age": "Active", "since": now,
                    "stale": db_stale, "stale_label": db_stale_lbl,
                    "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
                })
        for a in (nal_shown.get("aggrs") or ()):
            if not isinstance(a, dict):
                continue
            cl = str(a.get("c") or "")
            aname = str(a.get("a") or "")
            if (cl, aname) in seen_aggrs:
                continue
            pct = a.get("pct")
            pct_sev = "unknown" if pct is None else ("crit" if pct >= db_aggr_crit else ("warn" if pct >= db_aggr_warn else "ok"))
            rep_sev = st_map_rep.get(str(a.get("st") or "").lower(), "")
            asev = "unknown" if pct is None else (_worst_sev(pct_sev, rep_sev) if rep_sev else pct_sev)
            aggrs_out.append({
                "id": _chain_id(cl, aname), "ask_key": _ask_row_key("aggregate", cl, aname, ""),
                "age_text": _fmt_dur(db_age_s) + " ago" if db_age_s is not None else "Not read",
                "name": aname, "node": str(a.get("node") or cl), "cluster": cl,
                "site": _site_of_name(cl, site_pat),
                "pct": pct, "cap_text": ("%s free" % _fmt_tb(a.get("free"))) if (pct is not None and isinstance(a.get("free"), (int, float))) else "Unknown",
                "free_text": _fmt_tb(a.get("free")) if isinstance(a.get("free"), (int, float)) else "Unknown",
                "size_text": _fmt_tb(a.get("size")) if isinstance(a.get("size"), (int, float)) and a.get("size") > 0 else "Unknown",
                "growth_gb_day": round(float(a["g"]), 1) if isinstance(a.get("g"), (int, float)) else None,
                "growth_text": _fmt_growth(a.get("g")),
                "days": round(float(a["full"]), 1) if isinstance(a.get("full"), (int, float)) else None,
                "d97": round(float(a["d97"]), 1) if isinstance(a.get("d97"), (int, float)) else None,
                "days_text": _fmt_days(a.get("full")) if a.get("full") is not None else (a.get("rate_why") or "—"),
                "expand_blocked": bool(pct is not None and pct > aggr_max_pct),
                "warn": db_aggr_warn, "crit": db_aggr_crit, "expand_max_pct": aggr_max_pct,
                "sev": asev, "stale": db_stale, "stale_label": db_stale_lbl,
            })
        for v in (nal_shown.get("volumes") or ()):
            if not isinstance(v, dict):
                continue
            cl = str(v.get("c") or "")
            svm = str(v.get("svm") or "")
            vname = str(v.get("v") or "")
            key = (cl, svm, vname)
            if key in seen_vols:
                continue
            seen_vols.add(key)
            v = nal_by_vol.get(key, v)
            if v.get("lun") or v.get("src") == "datastore used":
                size, used = v.get("vol_size"), v.get("vol_used")
                pct = round(100.0 * used / size, 1) if (isinstance(size, (int, float)) and size > 0 and isinstance(used, (int, float)) and 0 <= used <= size) else None
                v = dict(v, size=size, used=used, pct=pct, free=(size - used) if pct is not None else None,
                         days=0 if (isinstance(size, (int, float)) and size > 0 and used == size) else None, g=None, st="", rate_why="")
            pct = v.get("pct")
            days_v = round(float(v["days"]), 1) if isinstance(v.get("days"), (int, float)) else None
            d_sev = "crit" if (days_v is not None and days_v <= db_days_crit) else ("warn" if (days_v is not None and days_v <= db_days_warn) else "ok")
            pct_sev = "unknown" if pct is None else ("crit" if pct >= db_vol_crit else ("warn" if pct >= db_vol_warn else "ok"))
            rep_sev = st_map_rep.get(str(v.get("st") or "").lower(), "")
            lun_names, lun_count, lun_label, lun_sev, lun_state, lun_states = _lun_summary(key, (), db_lun_rows.get(key), stale=False)
            own_sevs = [pct_sev]
            if d_sev in ("crit", "warn"):
                own_sevs.append(d_sev)
            if rep_sev in ("crit", "warn"):
                own_sevs.append(rep_sev)
            elif rep_sev == "unknown" and pct is None:
                own_sevs.append("unknown")
            vol_state = "" if v.get("lun") else str(v.get("state") or "").lower()
            if vol_state in VOLUME_DOWN:
                own_sevs.append("crit")
            vol_own_sev = _worst_sev(*own_sevs)
            volume_checks[_vol_id(*key)] = (vol_own_sev, False)
            vsev = _worst_sev(vol_own_sev, lun_sev) if lun_sev in ("crit", "warn") else vol_own_sev
            linked_dss = ds_by_vol_key.get(key) or []
            linked_ds = linked_dss[0] if linked_dss else None
            v_vms, v_p1 = _dedup_ds_vm_totals(linked_dss)
            ag_n = str(v.get("aggr") or "")
            has_cap = isinstance(v.get("size"), (int, float)) and v.get("size") > 0 and isinstance(v.get("used"), (int, float))
            vols_out.append({
                "id": _vol_id(cl, svm, vname), "ask_key": _ask_row_key("volume", cl, vname, svm),
                "name": vname,
                "svm": svm, "node": cl, "cluster": cl,
                "site": _site_of_name(cl, site_pat),
                "aggr": ag_n, "aggr_id": _chain_id(cl, ag_n) if ag_n else "",
                "proto": "VMFS LUN" if (lun_names or any((ld.get("backed_by") or {}).get("is_san") for ld in linked_dss)) else ("NFS" if (v.get("ds") or linked_dss) else "Volume"),
                "luns": lun_names, "lun_count": lun_count, "lun_label": lun_label,
                "lun_sev": lun_sev, "lun_state": lun_state, "lun_states": lun_states,
                "pct": pct, "cap_text": ("%s / %s" % (_fmt_tb(v.get("used")), _fmt_tb(v.get("size")))) if has_cap else "Unknown",
                "free_text": _fmt_tb(v.get("free")) if isinstance(v.get("free"), (int, float)) else "Unknown",
                "size_text": _fmt_tb(v.get("size")) if isinstance(v.get("size"), (int, float)) and v.get("size") > 0 else "Unknown",
                "growth_gb_day": round(float(v["g"]), 1) if isinstance(v.get("g"), (int, float)) else None,
                "growth_text": _fmt_growth(v.get("g")),
                "days": days_v,
                "days_text": _fmt_days(v.get("days")) if v.get("days") is not None else (v.get("rate_why") or "—"),
                "days_sev": d_sev,
                "warn": db_vol_warn, "crit": db_vol_crit,
                "snap_reserve": None, "snap_used": None, "snap_pct": None, "snap_overflow": False, "snap_note": "Not read (DB only)", "snap_sev": "unknown",
                "datastores": [{"id": ld["id"], "name": ld["name"], "vc": ld["vc"], "sev": ld["sev"], "used_pct": ld["used_pct"]} for ld in linked_dss],
                "ds_ids": [ld["id"] for ld in linked_dss],
                "ds_names": [ld["name"] for ld in linked_dss],
                "ds_id": linked_ds["id"] if linked_ds else "",
                "ds_name": ", ".join(ld["name"] for ld in linked_dss) if linked_dss else "—",
                "vm_count": v_vms,
                "p1_count": v_p1,
                "sev": vsev, "alert_sev": _vol_alert_sev(vol_own_sev, lun_states),
                "stale": db_stale, "stale_label": db_stale_lbl,
            })
            if vol_state in VOLUME_DOWN:
                vols_out[-1]["state"] = vol_state
        if isinstance(nal_parts.get("snapmirror"), dict):
            for s in (nal_parts["snapmirror"].get("rows") or ()):
                if not isinstance(s, dict):
                    continue
                route = _mirror_route(s, "", site_pat)
                for side, role in (("src", "source"), ("dst", "destination")):
                    mirror_roles.setdefault((route[side + "_cluster"], s.get(side)), set()).add(role)
                sm_cl = route["dst_cluster"]
                sm_dst = str(s.get("dst") or "")
                sm_key = _mirror_key(sm_cl, str(s.get("src") or ""), sm_dst)
                if sm_key in seen_sm:
                    continue
                seen_sm.add(sm_key)
                lag_s = s.get("lag")
                sm_sev = st_map_rep.get(str(s.get("st") or "").lower(), "unknown")
                sm_word = str(s.get("word") or "").strip()
                sm_st_s = str(s.get("state") or "Unknown")
                if not sm_word:
                    if sm_st_s.lower().replace("-", "_") == "broken_off":
                        sm_word = "Broken off"
                    elif sm_sev == "crit":
                        sm_word = "Lagging (crit)" if s.get("healthy") is True else "Unhealthy"
                    elif sm_sev == "warn":
                        sm_word = "Lagging"
                    elif sm_sev == "ok":
                        sm_word = "Healthy"
                    else:
                        sm_word = "Not read"
                sm_healthy = s.get("healthy") if "healthy" in s else (
                    True if sm_sev == "ok" else (False if sm_word.lower() in ("broken off", "unhealthy") else None)
                )
                if (s.get("healthy") is None and lag_s is None
                        and (sm_word.lower() == "healthy" or sm_sev not in ("crit", "warn"))):
                    sm_word, sm_sev, sm_healthy = "Unknown", "unknown", None
                sm_site = route["dst_site"]
                lag_txt = _fmt_dur(lag_s) if isinstance(lag_s, (int, float)) else "Unknown"
                sm_id = _chain_id("sm", sm_cl, sm_dst)
                sm_obj = {
                    "id": sm_id, "ask_key": _ask_row_key("snapmirror", sm_cl, sm_dst, ""),
                    "kind": "Load-sharing" if str(s.get("type")).lower() == "ls" else s.get("kind", ""),
                    "src": str(s.get("src") or ""), "dst": sm_dst,
                    **route, "cluster": sm_cl, "site": sm_site,
                    "lag_text": lag_txt,
                    "lag_min": round(float(lag_s) / 60.0, 1) if isinstance(lag_s, (int, float)) else None,
                    "limit_min": int(round(sm_warn_h * 60.0)),
                    "limit_text": str(s.get("sched") or ("%gh" % sm_warn_h)),
                    "state": sm_st_s,
                    "healthy": sm_healthy,
                    "health_label": sm_word,
                    "sev": sm_sev, "why": str(s.get("why") or ""),
                    "stale": db_stale, "stale_label": db_stale_lbl,
                }
                sm_out.append(sm_obj)
                if sm_sev in ("crit", "warn"):
                    is_p1 = sm_sev == "crit"
                    sm_full_obj = "%s|%s" % (sm_cl.casefold(), sm_dst)
                    k_sm = _alert_key("ontap", sm_full_obj, "snapmirror")
                    (p1_alerts if is_p1 else p2_alerts).append({
                        "id": k_sm, "key": k_sm, "source": "ontap", "object_id": sm_full_obj, "condition": "snapmirror",
                        "pri": "P1" if is_p1 else "P2", "site": sm_site, "asset": sm_dst or sm_cl,
                        "title": "SnapMirror %s %s (%s)" % (sm_word, lag_txt, sm_dst.split(":")[-1] if ":" in sm_dst else sm_dst),
                        "desc": "%s → %s · %s%s" % (sm_obj["src"], sm_dst, sm_obj["why"] or sm_st_s, (" · " + db_stale_lbl) if db_stale_lbl else ""),
                        "age": lag_txt, "since": now,
                        "stale": db_stale, "stale_label": db_stale_lbl,
                        "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
                    })
        for nr in (db_nodes_part.get("rows") or ()):
            if not isinstance(nr, dict) or not nr.get("node"):
                continue
            cl = str(nr.get("cluster") or "")
            nname = str(nr["node"])
            if (cl, nname) in seen_nodes:
                continue
            up_s = nr.get("up_s")
            tk_txt, tk_ok, tk_bad = _takeover_info(None, nr.get("takeover"), nr.get("st"))
            n_sev = st_map_rep.get(str(nr.get("st") or "").lower(), "unknown")
            if n_sev == "ok" and tk_bad:
                n_sev = "warn"
            na_nodes_out.append({
                "node": nname, "cluster": cl, "site": _site_of_name(cl, site_pat),
                "partner": str(nr.get("partner") or "—"), "model": str(nr.get("model") or ""),
                "state": str(nr.get("state") or "Unknown").capitalize(),
                "takeover": tk_txt,
                "takeover_ok": tk_ok,
                "up_days": int(round(float(up_s) / 86400.0)) if isinstance(up_s, (int, float)) else None,
                "sev": n_sev, "stale": db_stale, "stale_label": db_stale_lbl,
            })
        db_cl_part = nal_parts.get("clusters") if isinstance(nal_parts.get("clusters"), dict) else {}
        for cr in (db_cl_part.get("rows") or ()):
            if not isinstance(cr, dict) or not cr.get("name"):
                continue
            cl = str(cr["name"])
            if cl in seen_clusters_ver:
                continue
            ver_s = str(cr.get("ontap") or cr.get("version") or "").strip()
            if ver_s:
                seen_clusters_ver.add(cl)
                na_versions_raw.append({
                    "cluster": cl, "site": _site_of_name(cl, site_pat),
                    "nodes": ", ".join(n["node"] for n in na_nodes_out if n["cluster"] == cl) or cl,
                    "version": ver_s, "stale": db_stale,
                })
    elif na_source == "none":
        na_why = "NetApp ONTAP live feed and report DB not configured."

    # ONTAP version drift vs majority
    na_ver_base, na_ver_maj, na_ver_tot = _majority_baseline(v["version"] for v in na_versions_raw)
    na_versions_out = []
    for vr in sorted(na_versions_raw, key=lambda x: x["cluster"].lower()):
        drift = bool(na_ver_base and vr["version"] != na_ver_base)
        na_versions_out.append({
            "cluster": vr["cluster"], "site": vr["site"], "nodes": vr["nodes"],
            "version": vr["version"], "drift": drift, "stale": vr["stale"],
            "sev": "warn" if drift else "ok",
            "note": "Differs from most clusters (%s)" % na_ver_base if drift else "Same as most clusters",
        })

    def _source_known_sev(rows, errors, available):
        known = [r.get("sev") for r in rows if r.get("sev") in ("crit", "warn")]
        if "crit" in known:
            return "crit"
        if "warn" in known:
            return "warn"
        if not available or errors:
            return "unknown"
        if rows and all(r.get("sev") == "unknown" for r in rows):
            return "unknown"
        return "ok"

    # NetApp disks/spares from DB part
    db_disks_part = nal_parts.get("disks") if isinstance(nal_parts.get("disks"), dict) else {}
    disk_rows_out = []
    st_map_d = {"critical": "crit", "warning": "warn", "ok": "ok"}
    for dr in (db_disks_part.get("rows") or ()):
        if not isinstance(dr, dict):
            continue
        disk_rows_out.append({
            "node": str(dr.get("node") or ""), "cluster": str(dr.get("cluster") or ""),
            "site": _site_of_name(dr.get("cluster"), site_pat),
            "failed": int(dr.get("failed") or 0), "rebuild": int(dr.get("rebuild") or 0),
            "spares": int(dr.get("spares") or 0), "shared": bool(dr.get("shared")),
            "why": str(dr.get("why") or ""), "sev": st_map_d.get(str(dr.get("st") or ""), "unknown"),
        })
    disk_errors = list(db_disks_part.get("errors") or ())
    disks_avail = bool(disk_rows_out or disk_errors)
    na_disks_out = {
        "available": disks_avail,
        "rows": disk_rows_out,
        "counts": db_disks_part.get("counts") or {"failed": sum(d["failed"] for d in disk_rows_out), "spares": sum(d["spares"] for d in disk_rows_out), "nodes": len(disk_rows_out)},
        "min_spares": int(nal_opts.get("min_spares", 2) or 2),
        "errors": disk_errors,
        "unread_count": len(disk_errors),
        "unread_label": _unread_clusters_label(len(disk_errors)),
        "sev": _source_known_sev(disk_rows_out, disk_errors, disks_avail),
    }

    # NetApp EMS events from DB part (emergency / alert / error)
    db_ems_part = nal_parts.get("ems") if isinstance(nal_parts.get("ems"), dict) else {}
    ems_rows_out = []
    for er in (db_ems_part.get("rows") or ()):
        if not isinstance(er, dict):
            continue
        er_lbl = str(er.get("sev") or "Error")
        er_sev = st_map_d.get(str(er.get("st") or "").lower()) or ("crit" if er_lbl.lower() in ("emergency", "alert", "critical") else "warn")
        ev, msg = str(er.get("ev") or ""), str(er.get("msg") or "")
        cut = er.get("cut", len(msg) >= 400)             # older rows had no cut flag
        if ev and msg.lower().startswith(ev.lower() + ":"):
            msg = msg[len(ev) + 1:].lstrip()             # ONTAP repeats the event name in front of its text
        ems_rows_out.append({
            "t": str(er.get("t") or ""),
            "shown": str(er.get("shown") or er.get("t") or ""),
            "cluster": str(er.get("cluster") or ""),
            "node": str(er.get("node") or ""),
            "site": _site_of_name(er.get("cluster"), site_pat),
            "ev": ev,
            "client": str(er.get("client") or ""),
            "texts": int(er.get("texts") or 1),
            "n": int(er.get("n") or 1),
            "sev_label": er_lbl,
            "sev": er_sev,
            "msg": msg,
            "msg_cut": cut,
        })
    ems_counts_raw = db_ems_part.get("counts") if isinstance(db_ems_part.get("counts"), dict) else {}
    ems_errors = list(db_ems_part.get("errors") or ())
    ems_avail = bool(db_ems_part)
    na_ems_out = {
        "available": ems_avail,
        "rows": ems_rows_out,
        "counts": {
            "events": int(ems_counts_raw.get("events", sum(r["n"] for r in ems_rows_out)) or 0),
            "kinds": int(ems_counts_raw.get("kinds", len(ems_rows_out)) or 0),
            "left_out": int(ems_counts_raw.get("left_out", 0) or 0),
            "hours": float(ems_counts_raw.get("hours", nal_opts.get("ems_hours", 24)) or 24),
        },
        "errors": ems_errors,
        "unread_count": len(ems_errors),
        "unread_label": _unread_clusters_label(len(ems_errors)),
        "sev": _source_known_sev(ems_rows_out, ems_errors, ems_avail),
    }

    # NetApp Top-10 Latency/IOPS from DB perf part (only when perf data exists)
    db_perf_part = nal_parts.get("perf") if isinstance(nal_parts.get("perf"), dict) else {}
    perf_rows_out = []
    lat_w_ms = float(nal_opts.get("lat_warn_ms", 15) or 15)
    lat_c_ms = float(nal_opts.get("lat_crit_ms", 25) or 25)
    for pr in (db_perf_part.get("rows") or ()):
        if not isinstance(pr, dict):
            continue
        lat_v = round(float(pr["lat"]), 1) if isinstance(pr.get("lat"), (int, float)) else None
        iops_v = int(round(float(pr["iops"]))) if isinstance(pr.get("iops"), (int, float)) else None
        mbs_v = round(float(pr["mbs"]), 1) if isinstance(pr.get("mbs"), (int, float)) else None
        if lat_v is None:
            psev = st_map_d.get(str(pr.get("st") or ""), "unknown")
            if psev == "ok":
                psev = "unknown"
        else:
            psev = st_map_d.get(str(pr.get("st") or ""), "crit" if lat_v >= lat_c_ms else ("warn" if lat_v >= lat_w_ms else "ok"))
        vol_lbl = str(pr.get("vol") or "") + (("/" + str(pr["lun"])) if pr.get("lun") else "")
        perf_rows_out.append({
            "lun_id": _vol_id(pr.get("cluster") or "", pr.get("svm") or "", pr.get("vol") or "",
                              lun_rel(pr.get("lun"), pr.get("vol"))) if pr.get("lun") else "",
            "volume_id": _vol_id(pr.get("cluster") or "", pr.get("svm") or "", pr.get("vol") or ""),
            "vol": vol_lbl, "svm": str(pr.get("svm") or ""), "cluster": str(pr.get("cluster") or ""),
            "site": _site_of_name(pr.get("cluster"), site_pat),
            "ds": str(pr.get("ds") or "—"), "lat": lat_v, "iops": iops_v, "mbs": mbs_v, "sev": psev,
        })
    perf_errors = list(db_perf_part.get("errors") or ())
    perf_avail = bool(perf_rows_out or perf_errors)
    na_perf_out = {
        "available": perf_avail,
        "rows": perf_rows_out,
        "counts": db_perf_part.get("counts") or {"all": len(perf_rows_out), "sample": ""},
        "lat_warn_ms": lat_w_ms, "lat_crit_ms": lat_c_ms,
        "top_n": int(nal_opts.get("perf_top", 10) or 10),
        "errors": perf_errors,
        "unread_count": len(perf_errors),
        "unread_label": _unread_clusters_label(len(perf_errors)),
        "sev": _source_known_sev(perf_rows_out, perf_errors, perf_avail),
    }

    # One alert source for NetApp: every crit/warn the NetApp tab shows (live AND DB-only) appears in Overview alerts
    for ag in aggrs_out:
        k_ag = _alert_key("ontap", ag["id"], "aggr_capacity")
        st_suf = (" · " + ag["stale_label"]) if ag.get("stale_label") else ""
        if ag["sev"] == "crit":
            pct_s = ("at %.0f%% (CRIT)" % ag["pct"]) if ag["pct"] is not None else "CRITICAL"
            p1_alerts.append({
                "id": k_ag, "key": k_ag, "source": "ontap", "object_id": ag["id"], "condition": "aggr_capacity",
                "pri": "P1", "site": ag["site"], "asset": "%s · %s" % (ag["name"], ag["cluster"]),
                "title": "%s %s" % (ag["name"], pct_s),
                "desc": "ONTAP %s · %s (crit %.0f%%)%s" % (ag["cluster"], ag["cap_text"], ag["crit"], st_suf),
                "age": "Active", "since": now, "stale": bool(ag.get("stale")), "stale_label": ag.get("stale_label", ""),
                "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
            })
        elif ag["sev"] == "warn":
            pct_s = ("at %.0f%%" % ag["pct"]) if ag["pct"] is not None else "WARNING"
            p2_alerts.append({
                "id": k_ag, "key": k_ag, "source": "ontap", "object_id": ag["id"], "condition": "aggr_capacity",
                "pri": "P2", "site": ag["site"], "asset": "%s · %s" % (ag["name"], ag["cluster"]),
                "title": "%s %s" % (ag["name"], pct_s),
                "desc": "ONTAP %s · %s (warn %.0f%%)%s" % (ag["cluster"], ag["cap_text"], ag["warn"], st_suf),
                "age": "Active", "since": now, "stale": bool(ag.get("stale")), "stale_label": ag.get("stale_label", ""),
                "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
            })
        elif ag["sev"] == "ok" and ag["pct"] is not None and not ag.get("stale") and ag["pct"] >= max(70.0, ag["warn"] - 10.0):
            p3_alerts.append({
                "id": k_ag, "key": k_ag, "source": "ontap", "object_id": ag["id"], "condition": "aggr_capacity",
                "pri": "P3", "site": ag["site"], "asset": "%s · %s" % (ag["name"], ag["cluster"]),
                "title": "%s capacity watch" % ag["name"],
                "desc": "%s · %.0f%% used (%s)" % (ag["cluster"], ag["pct"], ag["cap_text"]),
                "age": "Watch", "since": now, "ad_impact": False, "ad_dc": "",
                "target_slide": 1, "item_type": "alert",
            })

    def volume_alert(vol):
        reasons = []
        show_snap = not vol.get("snap_hx", {}).get("quiet")
        if vol.get("state") in VOLUME_DOWN:
            reasons.append(vol["state"].capitalize())
        if show_snap and vol["snap_overflow"]:
            reasons.append("Snapshot overflow")
        elif show_snap and vol["snap_sev"] == "warn":
            reasons.append("Snapshot reserve high")
        if vol["days_sev"] in ("crit", "warn"):
            reasons.append("Runway " + vol["days_text"])
        if vol["lun_sev"] in ("crit", "warn"):
            lun_reason = vol["lun_state"] or vol["lun_sev"]
            if lun_reason in ("online", "state unknown"):
                lun_reason = "capacity " + vol["lun_sev"]
            if db_stale and not vol["stale"] and lun_reason not in LUN_BAD_STATES:
                lun_reason += " (stale)"
            reasons.append("LUN " + lun_reason)
        if vol["pct"] is not None and vol["pct"] >= vol["warn"]:
            reasons.append("at %.0f%%" % vol["pct"])
        if not reasons and vol["sev"] in ("crit", "warn"):
            reasons.append("ONTAP report " + vol["sev"])
        vol["reason"] = " · ".join(reasons)
        # The volume's alert = its own checks + LUN capacity readings (live or DB). A row red only because of an offline LUN
        # has that LUN's P1 already (lun_state) - no second alert for the volume.
        sev = vol["alert_sev"]
        if show_snap and vol["snap_sev"] in ("crit", "warn"):
            # Reserve and capacity have separate identities even when both fire.
            reason = "Snapshot overflow" if vol["snap_overflow"] else "Snapshot reserve high"
            add_volume_alert(vol, vol["snap_sev"], reason, vol["snap_note"], "vol_snapshot")
            sev = without_snap[vol["id"]]
            if not volume_checks[vol["id"]][1]:
                sev = _vol_alert_sev(sev, vol["lun_states"])
        if sev in ("crit", "warn"):
            v_bits = [vol["cap_text"]]
            if show_snap and vol.get("snap_overflow"):
                v_bits.append(vol.get("snap_note") or "snapshot overflow")
            if vol.get("days_sev") in ("crit", "warn") and vol.get("days_text"):
                v_bits.append("runway " + vol["days_text"])
            if vol.get("lun_sev") in ("crit", "warn"):
                v_bits.append("%s %s" % (vol.get("lun_label") or "LUN", vol.get("lun_state") or vol["lun_sev"]))
            add_volume_alert(vol, sev, vol["reason"], " · ".join(v_bits))

    def add_volume_alert(vol, sev, reason, detail, condition="vol_health"):
        is_c = sev == "crit"
        k_vl = _alert_key("ontap", vol["id"], condition)
        st_suf = (" · " + vol["stale_label"]) if vol.get("stale_label") else ""
        (p1_alerts if is_c else p2_alerts).append({
            "id": k_vl, "key": k_vl, "source": "ontap", "object_id": vol["id"], "condition": condition,
            "pri": "P1" if is_c else "P2", "site": vol["site"], "asset": "%s · %s" % (vol["name"], vol["cluster"]),
            "title": "%s %s%s" % (vol["name"], reason, " (CRIT)" if is_c else ""),
            "desc": "%s/%s · %s%s" % (vol["cluster"], vol["svm"], detail, st_suf),
            "age": "Active", "since": now, "stale": bool(vol.get("stale")), "stale_label": vol.get("stale_label", ""),
            "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
        })

    for vol in vols_out:
        volume_alert(vol)

    for nd in na_nodes_out:
        if nd["sev"] in ("crit", "warn"):
            is_c = nd["sev"] == "crit"
            nd_id = _chain_id(nd["cluster"], nd["node"])
            k_nd = _alert_key("ontap", nd_id, "node_health")
            st_suf = (" · " + nd["stale_label"]) if nd.get("stale_label") else ""
            (p1_alerts if is_c else p2_alerts).append({
                "id": k_nd, "key": k_nd, "source": "ontap", "object_id": nd_id, "condition": "node_health",
                "pri": "P1" if is_c else "P2", "site": nd["site"], "asset": "%s · %s" % (nd["node"], nd["cluster"]),
                "title": "%s HA %s" % (nd["node"], nd["state"] if is_c else ("takeover " + nd["takeover"])),
                "desc": "ONTAP %s · state %s · takeover %s%s" % (nd["cluster"], nd["state"], nd["takeover"], st_suf),
                "age": "Active", "since": now, "stale": bool(nd.get("stale")), "stale_label": nd.get("stale_label", ""),
                "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
            })

    for dr in disk_rows_out:
        if dr["sev"] in ("crit", "warn"):
            is_c = dr["sev"] == "crit"
            dk_id = _chain_id(dr["cluster"], dr["node"])
            k_dk = _alert_key("ontap", dk_id, "disk_health")
            st_suf = (" · " + db_stale_lbl) if db_stale_lbl else ""
            (p1_alerts if is_c else p2_alerts).append({
                "id": k_dk, "key": k_dk, "source": "ontap", "object_id": dk_id, "condition": "disk_health",
                "pri": "P1" if is_c else "P2", "site": dr["site"], "asset": "%s · %s" % (dr["node"], dr["cluster"]),
                "title": "%s disks: %d failed, %d spares" % (dr["node"], dr["failed"], dr["spares"]),
                "desc": "ONTAP %s · %s%s" % (dr["cluster"], dr["why"] or "Disk/spare warning", st_suf),
                "age": "Active", "since": now, "stale": db_stale, "stale_label": db_stale_lbl,
                "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
            })

    # Event severity is retained in the EMS panel. Age only changes alert priority.
    window = ems_counts_raw.get("hours") or nal_opts.get("ems_hours")
    ems_cutoff = now - (min(24.0, float(window) / 2) if window else 24.0) * 3600
    for er in ems_rows_out:
        if er["sev"] in ("crit", "warn"):
            is_c = er["sev"] == "crit"
            event_at = _iso_epoch(er["t"])
            old = event_at is not None and event_at < ems_cutoff
            pri = ("P2" if is_c else "P3") if old else ("P1" if is_c else "P2")
            em_id = _chain_id(er["cluster"], er["node"], er["ev"])
            if er["client"]:
                em_id += ":" + _chain_id(er["client"])
            k_em = _alert_key("ontap", em_id, "ems")
            st_suf = (" · Older event" if old else "") + ((" · " + db_stale_lbl) if db_stale_lbl else "")
            {"P1": p1_alerts, "P2": p2_alerts, "P3": p3_alerts}[pri].append({
                "id": k_em, "key": k_em, "source": "ontap", "object_id": em_id, "condition": "ems",
                "pri": pri, "site": er["site"], "asset": "%s · %s" % (er["node"] or er["cluster"], er["cluster"]),
                "title": "EMS %s: %s (%dx)" % (er["sev_label"], er["ev"], er["n"]),
                "desc": "%s · %s%s" % (er["cluster"], _clean(er["msg"], 160) or er["ev"], st_suf),
                "age": er["shown"] or "Active", "since": event_at or now, "not_read": event_at is None,
                "stale": db_stale, "stale_label": db_stale_lbl,
                "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
            })

    for vr in na_versions_out:
        if vr["sev"] == "warn":
            k_vr = _alert_key("ontap", vr["cluster"], "version_drift")
            p2_alerts.append({
                "id": k_vr, "key": k_vr, "source": "ontap", "object_id": vr["cluster"], "condition": "version_drift",
                "pri": "P2", "site": vr["site"], "asset": vr["cluster"],
                "title": "%s ONTAP version drift (%s)" % (vr["cluster"], vr["version"]),
                "desc": vr["note"], "stale": vr["stale"], "age": "Active", "since": now,
                "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
            })

    for pr in perf_rows_out:
        if pr["sev"] in ("crit", "warn"):
            is_c = pr["sev"] == "crit"
            pr_id = pr["lun_id"] or pr["volume_id"]
            k_pr = _alert_key("ontap", pr_id, "perf_latency")
            st_suf = (" · " + db_stale_lbl) if db_stale_lbl else ""
            lat_txt = ("%.1f ms" % pr["lat"]) if pr["lat"] is not None else "high latency"
            (p1_alerts if is_c else p2_alerts).append({
                "id": k_pr, "key": k_pr, "source": "ontap", "object_id": pr_id, "condition": "perf_latency",
                "volume_id": pr["volume_id"], "lun_id": pr["lun_id"],
                "pri": "P1" if is_c else "P2", "site": pr["site"], "asset": "%s · %s" % (pr["vol"], pr["cluster"]),
                "title": "%s latency %s" % (pr["vol"], lat_txt),
                "desc": "%s/%s · %s IOPS%s" % (pr["cluster"], pr["svm"], pr["iops"] if pr["iops"] is not None else "—", st_suf),
                "age": "Active", "since": now, "stale": db_stale, "stale_label": db_stale_lbl,
                "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
            })

    # SolarWinds fleet feed summary
    if isinstance(fleet_snap, dict):
        feed = fleet_snap.get("feed") or {}
        f_at = feed.get("asof")
        f_state = str(feed.get("state") or "never")
        f_age = max(0.0, now - float(f_at)) if isinstance(f_at, (int, float)) else None
        feeds_out.append({
            "key": "sw:fleet", "kind": "solarwinds", "name": "SolarWinds",
            "state": f_state,
            "fresh": _fresh_state(f_age, feed.get("late", late_s), feed.get("stale", stale_s)) if f_state == "ok" else "stale",
            "age_s": round(f_age, 1) if f_age is not None else None,
            "age_text": _fmt_dur(f_age) + " ago" if f_age is not None else "Not read",
            "as_of": _fmt_utc(f_at, zone), "why": str(feed.get("why") or ""),
        })

    fleet_stale = any(f["kind"] == "solarwinds" and f["fresh"] == "stale" for f in feeds_out)
    for alert in p1_alerts + p2_alerts + p3_alerts:
        if alert["source"] == "solarwinds":
            alert["stale"] = fleet_stale

    # Resolve against original severities, before grouping, links, lights or
    # tiles. Keep the unfiltered objects for pins, detail and Expand safety.
    full = {"aggr": aggrs_out, "vol": vols_out, "ds": datastores_out, "copy": sm_out}
    quiet = set()
    for vol in vols_out:
        vol["lun_rows"] = lun_rows[vol["id"]]
        vol["hidden_luns"] = 0

    def cause_model():
        return dict(vcenters=vcenters_out, vmware=dict(clusters=vmware_clusters_out), datastores=datastores_out,
                    netapp=dict(aggregates=aggrs_out, volumes=vols_out, snapmirror=sm_out, nodes=na_nodes_out,
                                disks=na_disks_out, versions=na_versions_out), me=me)

    if hide is not None:
        if any(f["kind"] == "solarwinds" and f["fresh"] == "ok" for f in feeds_out) and fleet_snap.get("nodes") is not None:
            hide.complete.add("sw:fleet")

        objects = {(kind, obj["id"]): obj for kind, rows in full.items() for obj in rows}
        inventory = {key: obj.copy() for key, obj in objects.items()}
        if not ontap_srcs and not db_stale and db_read_at is not None:
            for kind, field in (("vol", "volumes"), ("lun", "volumes"), ("aggr", "aggrs")):
                hide.read_sources.update((kind, row.get("c")) for row in nal_shown.get(field) or () if isinstance(row, dict))
        for v in vols_out:
            # Live rows always carry state. DB rows carry it only for known outages.
            check = inventory["vol", v["id"]]
            raw = v if "state" in v else nal_by_vol.get((v["cluster"], v["svm"], v["name"]), {})
            state = str(raw.get("state") or "").strip().lower()
            if state in getattr(wall_model, "STATE_BAD", LUN_BAD_STATES):
                check["sev"] = "crit"
            elif "state" in v and state != "online":
                check["incomplete"] = True
            if ontap_srcs and ("lun", v["cluster"]) not in hide.read_sources:
                check["incomplete"] = True
            for lun in v["lun_rows"]:
                key = ("lun", lun["id"])
                objects[key] = lun
                inventory[key] = dict(lun, volume_id=v["id"], volume=v["name"], cluster=v["cluster"],
                                      svm=v["svm"], site=v["site"])
        for pr in perf_rows_out:
            key = ("lun", pr["lun_id"]) if pr["lun_id"] else ("vol", pr["volume_id"])
            if key not in inventory:
                key = ("vol", pr["volume_id"])
            if key in inventory and pr["sev"] in ("crit", "warn"):
                inventory[key]["sev"] = _worst_sev(inventory[key]["sev"], pr["sev"])
        page_rows = {("copy", sm["id"]): sm for sm in sm_out}
        for vc in vcenters_out:
            for cluster in vc["clusters"]:
                for h in cluster["hosts"]:
                    page_rows["host", h["id"]] = h
                    extra["host", h["id"]] = dict(id=h["id"], name=h["name"], site=h["site"], vc=h["vc"],
                                                  cluster=h["cluster"], cluster_id=cluster["id"], stale=h["stale"],
                                                  sev="warn" if h["state"] == "warn" else "ok")
        for sm in sm_out:
            extra["copy", sm["id"]] = dict(sm, name=sm["src"] + " → " + sm["dst"])
        for v in vols_out:
            extra["snap", v["id"]] = dict(id=v["id"], name=v["name"], cluster=v["cluster"], svm=v["svm"],
                                          site=v["site"], stale=v["stale"], sev=v["snap_sev"])
        inventory.update({key: obj.copy() for key, obj in extra.items()})
        objects.update(extra)
        hide.objects = objects
        hide.full = dict(datastores=datastores_out, netapp=dict(aggregates=aggrs_out, volumes=vols_out))
        if hide.direct or hide.doc["rules"] or hide.for_write:
            # One original cause is excluded only if every one of its alerts
            # disappears. Volume checks and LUN capacity can each keep an alert alive.
            conditional = {}
            for v in vols_out:
                own, skip_capacity = volume_checks[v["id"]]
                if not skip_capacity and v["alert_sev"] in ("crit", "warn"):
                    owners = [("lun", l["id"]) for l in _lun_capacity(v["lun_rows"])]
                    if v["snap_sev"] in ("crit", "warn"):
                        own = without_snap[v["id"]]
                    if owners:
                        if own in ("crit", "warn"):
                            owners.append(("vol", v["id"]))
                        conditional[v["id"]] = owners
            problem_members(cause_model(), p1_alerts + p2_alerts + p3_alerts, conditional, hide, inventory)
        hide.resolve(inventory)
        if hide.inventory_only:
            return hide.full
        quiet = hide.quiet
        for key, state in hide.states.items():
            objects[key]["hx"] = state
            if key in page_rows:
                page_rows[key]["hx"] = state
            if key[0] == "snap":
                objects["vol", key[1]]["snap_hx"] = state

    if quiet:
        def counted(kind, rows):
            return [r for r in rows if (kind, r["id"]) not in quiet]

        vols_out = counted("vol", vols_out)
        datastores_out = counted("ds", datastores_out)
        blocked = {a["id"]: a for a in full["aggr"] if a["expand_blocked"]}
        for v in full["vol"]:
            ids = v.get("aggr_ids") or [v["aggr_id"]]
            limit = next((blocked[i] for i in ids if i in blocked), None)
            if limit:
                v.update(expand_blocked=True, expand_max_pct=limit["expand_max_pct"])
            rows = v["lun_rows"]
            active = counted("lun", rows)
            snap_quiet = ("snap", v["id"]) in quiet and v["id"] in without_snap
            if snap_quiet:
                volume_checks[v["id"]] = (without_snap[v["id"]], volume_checks[v["id"]][1])
            if len(active) != len(rows) or snap_quiet:
                v["hidden_luns"] = sum(bool(l.get("hx", {}).get("hidden")) for l in rows)
                v["lun_rows"] = [l for l in rows if not l.get("hx", {}).get("hidden")]
                (v["luns"], v["lun_count"], v["lun_label"], v["lun_sev"],
                 v["lun_state"], v["lun_states"]) = _lun_fields(active)
                own, skip_capacity = volume_checks[v["id"]]
                v["sev"] = _worst_sev(own, v["lun_sev"]) if v["lun_sev"] in ("warn", "crit") else own
                v["alert_sev"] = own if skip_capacity else _vol_alert_sev(own, v["lun_states"])
            if any(("ds", did) in quiet for did in v["ds_ids"]):
                v["datastores"] = counted("ds", v["datastores"])
                v["ds_ids"] = [d["id"] for d in v["datastores"]]
                v["ds_names"] = [d["name"] for d in v["datastores"]]
                v["ds_id"] = next(iter(v["ds_ids"]), "")
                v["ds_name"] = ", ".join(v["ds_names"]) or "—"
                v["vm_count"], v["p1_count"] = _dedup_ds_vm_totals([ds_by_id[i] for i in v["ds_ids"]])
        for d in full["ds"]:
            backing = d.get("backed_by") or {}
            lun = lun_rel(backing.get("lun"), backing.get("volume"))
            if lun and ("lun", d["vol_id"] + ":" + _chain_id(lun)) in quiet:
                d.update(backed_by=dict(backing, lun=""), proof="LUN ignored or hidden")
            if ("vol", d["vol_id"]) in quiet:
                d.update(vol_id="", vol_name="—", aggr_id="", aggr_name="", backed_by={"matched": False},
                         proof="Volume ignored or hidden")
            elif ("aggr", d["aggr_id"]) in quiet:
                d.update(aggr_id="", aggr_name="", backed_by=dict(d["backed_by"], aggr=""))
        visible_names = {(d["vc"], d["name"]) for d in datastores_out}
        removed = {(d["vc"], d["name"]) for d in full["ds"]} - visible_names
        for row in all_hosts_flat + orphaned_vms_out:
            row["datastores"] = [dn for dn in row["datastores"] if (row["vc"], dn) not in removed]

        def perf_kept(row):
            ref = ("lun", row["lun_id"]) if row.get("lun_id") else ("vol", row["volume_id"])
            if ref not in inventory:
                ref = ("vol", row["volume_id"])
            return ref not in quiet

        # A host snapshot total can include more than one VM. Rebuild only
        # affected totals from the other VMs, retaining any unidentified ones.
        changed_snapshots = {}
        for hid, (host, members) in snapshot_inputs.items():
            kept = [(ref, vm) for ref, vm in members if ("vm", ref) not in quiet]
            if len(kept) != len(members):
                host["snaps"] = _parse_snapshots({}, [vm for ref, vm in kept], *snap_limits)
                changed_snapshots[hid] = (host, kept)

        def keep(alert):
            cond = alert["condition"]
            if cond == "snapshots" and alert["object_id"] in changed_snapshots:
                return False
            if alert["id"] in hide.protected and cond != "vol_health":
                return True
            if hide.alert_targets.get(alert["id"]) in quiet:
                return False
            if cond in ("vol_health", "vol_snapshot"):
                return False  # rebuilt from the volume's own checks and counted LUNs below
            if cond == "perf_latency":
                return perf_kept(alert)
            kind = {"aggr_capacity": "aggr", "ds_capacity": "ds", "ds_inaccessible": "ds", "lun_state": "lun"}.get(cond)
            return (kind, alert["object_id"]) not in quiet

        for bucket in (p1_alerts, p2_alerts, p3_alerts):
            bucket[:] = [a for a in bucket if keep(a)]
        for host, kept in changed_snapshots.values():
            snapshot_alert(host, kept)
        for vol in full["vol"]:
            if ("vol", vol["id"]) not in quiet:
                volume_alert(vol)
            else:
                # A hidden volume can still be down or have a counted LUN exception.
                down = vol.get("state") in VOLUME_DOWN
                capacity = [] if volume_checks[vol["id"]][1] else _lun_capacity(vol["lun_states"])
                if down or capacity:
                    reasons = [vol["state"].capitalize()] if down else []
                    reasons.extend("LUN %s capacity %s" % (l["name"], l["sev"]) for l in capacity)
                    reason = " · ".join(reasons)
                    sev = "crit" if down else _worst_sev(*(l["sev"] for l in capacity))
                    add_volume_alert(vol, sev, reason, reason)
        perf_rows_out = [r for r in perf_rows_out if perf_kept(r)]
        if len(perf_rows_out) != len(na_perf_out["rows"]):
            na_perf_out.update(rows=perf_rows_out, counts=dict(na_perf_out["counts"], all=len(perf_rows_out)),
                               sev=_source_known_sev(perf_rows_out, perf_errors, perf_avail))

    volumes_by_aggr = {}
    aggrs_by_volume = {}
    stores_by_aggr = {}
    for volume in full["vol"]:
        endpoint = volume["svm"] + ":" + volume["name"]
        volume["mirror_role"] = " / ".join(sorted(mirror_roles.get((volume["cluster"], endpoint), ()))) or None
        if ("vol", volume["id"]) in quiet:
            continue
        aids = volume.get("aggr_ids") or [volume["aggr_id"]]
        aggrs_by_volume[volume["id"]] = aids
        for aid in aids:
            volumes_by_aggr.setdefault(aid, []).append(volume["id"])
    for store in datastores_out:
        if store["vol_id"]:
            for aid in aggrs_by_volume.get(store["vol_id"], [store["aggr_id"]]):
                stores_by_aggr.setdefault(aid, []).append(store)
    for aggregate in full["aggr"]:
        stores = stores_by_aggr.get(aggregate["id"], [])
        aggregate["volume_ids"] = volumes_by_aggr.get(aggregate["id"], [])
        aggregate["mapping_available"] = (mapping_available and not aggregate["stale"]
                                          and (aggregate["cluster"], aggregate["name"]) in seen_aggrs)
        aggregate["ds_count"] = len(stores)
        unread = {(d["vc"], vid) for d in stores for vid in d["unread_vm_ids"]}
        identified = {(d["vc"], v["id"]) for d in stores for v in d["vms"] if v["id"]} | unread
        aggregate["vm_unread_count"] = len(unread)
        aggregate["vm_count"] = max(len(identified), max((d["vm_count"] for d in stores), default=0))
        aggregate["vm_count_partial"] = len(stores) > 1 and any(
            len(d["unread_vm_ids"]) + sum(bool(v["id"]) for v in d["vms"]) < d["vm_count"] for d in stores)

    full["aggr"].sort(key=lambda a: -(a["pct"] if a["pct"] is not None else -1))
    full["vol"].sort(key=lambda v: (0 if v["ds_id"] else 1, -(v["pct"] if v["pct"] is not None else -1), v["name"].lower()))
    if quiet:
        aggrs_out = counted("aggr", full["aggr"])
        vols_out = counted("vol", full["vol"])
    sm_out.sort(key=lambda s: ({"crit": 0, "warn": 1, "unknown": 2, "ok": 3}.get(s["sev"], 4), -(s["lag_min"] if s["lag_min"] is not None else -1)))
    if quiet:
        sm_out = counted("copy", sm_out)
    na_nodes_out.sort(key=lambda n: ({"crit": 0, "warn": 1, "unknown": 2, "ok": 3}.get(n["sev"], 4), n["node"].lower()))
    snap_overflow_cnt = sum(1 for v in vols_out if v.get("snap_overflow") and ("snap", v["id"]) not in quiet)

    # Top "What Breaks" chain summary (hottest matched datastore -> volume -> aggregate)
    hottest_ds = next((d for d in datastores_out if (d.get("backed_by") or {}).get("matched")), datastores_out[0] if datastores_out else None)
    wb_hottest = None
    if hottest_ds:
        b = hottest_ds.get("backed_by") or {}
        wb_hottest = {
            "ds_id": hottest_ds["id"], "ds_name": hottest_ds["name"], "ds_pct": hottest_ds["used_pct"],
            "vol_id": hottest_ds["vol_id"], "vol_name": b.get("volume") or hottest_ds["vol_name"],
            "aggr_id": hottest_ds["aggr_id"], "aggr_name": hottest_ds["aggr_name"],
            "vm_count": hottest_ds["vm_count"], "p1_count": hottest_ds["p1_count"],
            "ad_dcs": hottest_ds["ad_dcs"], "services": hottest_ds["services"],
            "hosts": [_short(hn) for hn in hottest_ds["hosts"]], "sev": hottest_ds["sev"],
        }

    # Deduplicate alerts by stable key (keeping worst severity if the same key appeared twice)
    def _dedup_alerts(a_p1, a_p2, a_p3):
        seen = {}
        for lst in (a_p1, a_p2, a_p3):
            for item in lst:
                k = item.get("key") or item.get("id") or ""
                if not k:
                    continue
                item["key"] = k
                item["id"] = k
                rank = ALERT_SEV_RANK.get(item.get("pri") or "P3", 1)
                prev = seen.get(k)
                if prev is None or rank > prev[0]:
                    seen[k] = (rank, item)
        out1, out2, out3 = [], [], []
        for _rank, item in seen.values():
            pri = item.get("pri") or "P3"
            if pri == "P1":
                out1.append(item)
            elif pri == "P2":
                out2.append(item)
            else:
                out3.append(item)
        return out1, out2, out3

    p1_alerts, p2_alerts, p3_alerts = _dedup_alerts(p1_alerts, p2_alerts, p3_alerts)

    # Keep the raw alerts available for cause details and Ask ACT.
    for _a in p1_alerts + p2_alerts + p3_alerts:
        explicit_onset = _a.pop("onset", None)
        if isinstance(explicit_onset, (int, float)) and math.isfinite(float(explicit_onset)) and float(explicit_onset) > 0:
            _a["since"] = float(explicit_onset)
        pri = str(_a.get("pri") or "P3")
        _a["sev_rank"] = ALERT_SEV_RANK.get(pri, 1)
        _a["sev_word"] = ALERT_SEV_WORD.get(pri, "Info")
        _a["sev_css"] = ALERT_SEV_CSS.get(pri, "info")
        _a.setdefault("asset", _a.get("site") or "")

    all_alerts = p1_alerts + p2_alerts + p3_alerts
    all_alerts.sort(key=lambda a: (-a["sev_rank"], str(a.get("title") or "").lower(), a["key"]))

    # Build Metro Live Tiles (data-driven for both Split (6 tiles) and Grid (4 tiles))
    total_hosts = len(all_hosts_flat)
    down_hosts = [h for h in all_hosts_flat if h["state"] == "down"]
    maint_hosts = [h for h in all_hosts_flat if h["state"] == "maint"]
    online_hosts = [h for h in all_hosts_flat if h["state"] in ("ok", "warn")]
    unmg_hosts = [h for h in all_hosts_flat if h["unmanaged"]]
    unmg_flagged = [h for h in unmg_hosts if h["unmanaged"]["flagged"]]
    peak_host = max((h for h in online_hosts if h["cpu"] is not None), key=lambda h: h["cpu"], default=None)
    worst_snap = max((h for h in all_hosts_flat if not h["maint"] and h["snaps"]["count"] > 0), key=lambda h: (h["snaps"]["oldest_days"], h["snaps"]["size_gb"]), default=None)
    services = _storage_services(datastores_out, vols_out, aggrs_out, all_alerts)
    # Sorted worst first. A retained critical reading cannot mask a fresh warning.
    not_read = 0
    for alert in all_alerts:
        alert["not_read"] = bool(alert.get("not_read") or alert.get("stale") or alert["condition"] == "unreachable")
        if alert["not_read"]:
            not_read += 1
    if hide is not None:
        hide.alert_sources = {a["id"]: _alert_sources(a, netapp_sources) for a in all_alerts}
    causes = None
    worked = set()
    if hide is not None and hide.doc.get("acks"):
        causes = page_causes(cause_model(), all_alerts, hide)
        worked = {aid for c in causes if c.get("ack") for aid in c["alerts"]}
    open_count = len(all_alerts) - len(worked)
    confirmed = {}
    for alert in all_alerts:
        if not alert["not_read"] and alert["pri"] != "P3" and alert["id"] not in worked:
            confirmed.setdefault(alert["chain_id"], alert)
    active_p1 = [a for a in confirmed.values() if a["pri"] == "P1"]
    active_p2 = [a for a in confirmed.values() if a["pri"] == "P2"]
    active_p3 = [a for a in p3_alerts if not a["not_read"] and a["id"] not in worked]
    for items in (vcenters_out, aggrs_out, vols_out, sm_out, na_nodes_out, na_versions_out,
                  disk_rows_out, ems_rows_out, perf_rows_out, all_alerts):
        cluster_sites.update(x["site"] for x in items)
    cluster_sites.update(x["src_site"] for x in sm_out if x["src_site"])
    all_sites = sorted(cluster_sites - {"", "VI", "unknown"})
    places = opts.get("site_places") if isinstance(opts.get("site_places"), dict) else {}
    centers = [{"code": code, "place": places.get(code, "")} for code in all_sites]

    def by_center(items):
        # Inputs are already sorted worst first.
        first = {}
        for item in items:
            first.setdefault(item["site"], item)
        return first.values()

    vc_faces = [{"big": ("%d DAYS" % v["cert_days"]) if v["cert_days"] is not None else v["svc_health"],
                 "sub": v["short"] + " · " + v["cert_note"], "foot": v["svc_health"], "site": v["site"]}
                for v in vcenters_out]
    na_faces = [{"big": "%.0f%%" % a["pct"] if a["pct"] is not None else "—",
                 "sub": a["name"] + " · " + a["cap_text"], "foot": a["cluster"], "site": a["site"]}
                for a in by_center(aggrs_out)]
    na_faces.extend({"big": sm["lag_text"], "sub": "SnapMirror " + sm["dst"],
                     "foot": (sm["src_site"] or "No site") + " → " + (sm["dst_site"] or "No site"),
                     "site": sm["site"]} for sm in by_center(sm_out))
    na_faces.extend({"big": "%.0f%%" % v["pct"] if v["pct"] is not None else "—",
                     "sub": v["name"] + " → " + v["ds_name"], "foot": v["cluster"], "site": v["site"]}
                    for v in by_center(sorted(vols_out, key=lambda x: -(x["pct"] or 0))))
    wb_faces = [{"big": "%.0f%%" % d["used_pct"] if d["used_pct"] is not None else "—",
                 "sub": "%s · %d VMs (%d P1)" % (d["name"], d["vm_count"], d["p1_count"]),
                 "foot": d["vol_name"][:34], "ds_id": d["id"], "site": d["site"]}
                for d in by_center(datastores_out)]
    if not wb_faces:
        wb_faces.append({"big": "0 DS", "sub": "No datastores read yet", "foot": "Awaiting vCenter feed", "ds_id": ""})
    ad_p1 = next((a for a in p1_alerts if a["id"] not in worked and not a["not_read"] and a.get("ad_impact")), None)
    p1_tile_color = "t-red" if active_p1 else ("t-amber" if active_p2 else "t-teal")
    p1_foot = "%d Not read" % not_read if not_read else "All clear"
    if active_p1 or active_p2:
        p1_foot = ("AD impact: " + _short(ad_p1["ad_dc"])) if ad_p1 else "Click to inspect"

    tiles_split = [
        {
            "id": "tile-p1", "color": p1_tile_color, "label": "P1 ALERTS", "slide": 0, "pulse": len(active_p1) > 0,
            "faces": [
                {
                    "big": "%d P1" % len(active_p1),
                    "sub": ("%d host down · %d P2 warn · %d P3" % (len(down_hosts), len(active_p2), len(active_p3))),
                    "foot": p1_foot,
                },
                {
                    "big": active_p1[0]["title"][:16] if active_p1 else "0 OPEN P1",
                    "sub": active_p1[0]["desc"][:48] if active_p1 else "All clear",
                    "foot": "Click to inspect",
                },
            ],
        },
        {
            "id": "tile-vi", "color": "t-blue", "label": "VI FLEET", "slide": 0, "pulse": False,
            "faces": [
                {
                    "big": "%d/%d" % (len(online_hosts), total_hosts),
                    "sub": "ESXi hosts online across %d vCenter(s)" % len(vcenters_out),
                    "foot": "%d planned maint" % len(maint_hosts),
                },
                {
                    "big": ("%.0f%% CPU" % peak_host["cpu"]) if peak_host else "—",
                    "sub": ("Peak host: %s (MEM %s)" % (peak_host["short"], ("%.0f%%" % peak_host["mem"]) if peak_host["mem"] is not None else "—")) if peak_host else "No host telemetry yet",
                    "foot": "%d clusters · %d vCenters" % (sum(len(vc["clusters"]) for vc in vcenters_out), len(vcenters_out)),
                },
            ],
        },
        {
            "id": "tile-vc", "color": "t-amber", "label": "VCENTER HEALTH", "slide": 0, "pulse": False,
            "faces": vc_faces or [{"big": "NOT READ", "sub": "No vCenter configured", "foot": "—"}],
        },
        {
            "id": "tile-na", "color": "t-teal", "label": "NETAPP STORAGE", "slide": 1, "pulse": False,
            "faces": na_faces or [{"big": "—", "sub": na_why or "No aggregates read", "foot": "NetApp capacity"}],
        },
        {
            "id": "tile-wb", "color": "t-slate", "label": "WHAT BREAKS", "slide": 2, "pulse": False,
            "faces": wb_faces,
        },
        {
            "id": "tile-gov", "color": "t-violet", "label": "GOVERNANCE", "slide": 0, "pulse": False,
            "faces": [
                {
                    "big": "%d UNMGD" % len(unmg_hosts),
                    "sub": ("%d flagged >%gh" % (len(unmg_flagged), unmanage_flag_hours)) + ((" (" + unmg_flagged[0]["short"] + ")") if unmg_flagged else " · SolarWinds watch"),
                    "foot": "%d in planned maint" % len(maint_hosts),
                },
                {
                    "big": ("%dd / %.0fG" % (worst_snap["snaps"]["oldest_days"], worst_snap["snaps"]["size_gb"])) if worst_snap else "0 SNAPS",
                    "sub": ("Oldest snapshot on %s (%d snaps)" % (worst_snap["short"], worst_snap["snaps"]["count"])) if worst_snap else "No stale VM snapshots detected",
                    "foot": "Snapshot policy watch",
                },
            ],
        },
    ]

    tiles_grid = [
        {
            "id": "grid-vc", "color": "c-amber", "label": "VCENTER CERTS & SERVICES",
            "faces": tiles_split[2]["faces"],
        },
        {
            "id": "grid-na", "color": "c-teal", "label": "NETAPP CAPACITY & LAG",
            "faces": tiles_split[3]["faces"],
        },
        {
            "id": "grid-wb", "color": "c-slate", "label": 'DATASTORE "WHAT BREAKS"',
            "faces": wb_faces,
        },
        {
            "id": "grid-gov", "color": "c-violet", "label": "GOVERNANCE & SNAPSHOTS",
            "faces": tiles_split[5]["faces"] + [{
                "big": "%d IN MAINT" % len(maint_hosts),
                "sub": "Planned maintenance hosts shown grey (0 alarms)",
                "foot": "Live vMotion only",
            }],
        },
    ]

    model = {
        "model_version": OPS_MODEL_VERSION,
        "now": now,
        "as_of": _fmt_utc(now, zone),
        "zone": zone,
        "enclave": enclave,
        "unmanage_flag_hours": unmanage_flag_hours,
        "feeds": feeds_out,
        "summary": {
            "vcenters": len(vcenters_out),
            "clusters": len(vmware_clusters_out),
            "hosts_total": total_hosts,
            "hosts_online": len(online_hosts),
            "hosts_down": len(down_hosts),
            "hosts_maint": len(maint_hosts),
            "hosts_unmanaged": len(unmg_hosts),
            "hosts_unmanaged_flagged": len(unmg_flagged),
            "build_drift": len(build_drift_hosts),
            "orphaned_vms": len(orphaned_vms_out),
            "host_alarms": len(vmware_host_alarms),
            "snap_overflows": snap_overflow_cnt,
            "ontap_version_drift": sum(1 for v in na_versions_out if v["drift"]),
            "p1": len(active_p1),
            "p2": len(active_p2),
            "p3": len(active_p3),
            "not_read": not_read,
            "p1_total": len(p1_alerts),
            "p2_total": len(p2_alerts),
            "p3_total": len(p3_alerts),
            "alerts_open": open_count,
            "datastores": len(datastores_out),
            "aggregates": len(aggrs_out),
            "volumes": len(vols_out),
        },
        "centers": centers,
        "has_no_site": bool(cluster_sites - set(all_sites)),
        "vcenters": vcenters_out,
        "vmware": {
            "clusters": vmware_clusters_out,
            "host_alarms": vmware_host_alarms,
            "orphaned_vms": orphaned_vms_out,
            "build_baseline": build_baseline,
            "build_majority_count": build_maj_cnt,
            "build_total_with_ver": build_ver_total,
            "build_drift_count": len(build_drift_hosts),
            "ds_warn": ds_warn,
            "ds_crit": ds_crit,
            "limits": {"cpu": [cpu_warn, cpu_crit], "mem": [mem_warn, mem_crit], "lat": [lat_warn, lat_crit]},
            "spark_window": _fmt_window(max((h.get("spark_span_s") or 0.0 for h in all_hosts_flat), default=0.0)) or "current",
        },
        "datastores": datastores_out,
        "netapp": {
            "configured": na_source != "none",
            "source": na_source,
            "why": na_why,
            "aggr_warn": aggr_warn if na_source == "live" else db_aggr_warn,
            "aggr_crit": aggr_crit if na_source == "live" else db_aggr_crit,
            "aggr_max_pct": aggr_max_pct,
            "vol_warn": vol_warn if na_source == "live" else db_vol_warn,
            "vol_crit": vol_crit if na_source == "live" else db_vol_crit,
            "db_as_of": str(nal_run.get("as_of") or "") if isinstance(nal_run, dict) else "",
            "db_age_text": (_fmt_dur(db_age_s) + " ago") if db_age_s is not None else "",
            "db_job": int(nal_run.get("job") or 0) if isinstance(nal_run, dict) else 0,
            "db_old": db_stale,
            "db_stale_why": nal_msg or "",
            "expand_url": str(expand_url or ""),
            "expand_label": "Expand: run NetApp - expand volume",
            "snap_overflow_count": snap_overflow_cnt,
            "aggregates": aggrs_out,
            "volumes": vols_out,
            "snapmirror": sm_out,
            "nodes": na_nodes_out,
            "disks": na_disks_out,
            "ems": na_ems_out,
            "versions": na_versions_out,
            "version_baseline": na_ver_base,
            "version_majority_count": na_ver_maj,
            "version_total": na_ver_tot,
            "version_drift_count": sum(1 for v in na_versions_out if v["drift"]),
            "perf": na_perf_out,
        },
        "what_breaks": {
            "services": services,
            "hottest": wb_hottest,
            "sites": all_sites,
        },
        "alerts": {
            "p1": p1_alerts,
            "p2": p2_alerts,
            "p3": p3_alerts,
            "items": all_alerts,
            "counts": {
                "open": open_count,
                "not_read": not_read,
                "p1": len(active_p1),
                "p2": len(active_p2),
                "p3": len(active_p3),
                "total": len(all_alerts),
            },
        },
        "tiles": {
            "split": tiles_split,
            "grid": tiles_grid,
        },
        "me": me if isinstance(me, dict) else {"can_run": False, "is_admin": False, "can_feedback": False, "templates": {}},
    }
    active_luns = None
    if hide is not None:
        # A LUN can have its own exception even when the parent is hidden.
        active_luns = [obj for key, obj in hide.inventory.items() if key[0] == "lun" and key not in quiet]
        model["hx"] = hide.header()
        model.update(counted_storage(model, active_luns))
    model.update(build_glance(model, active_luns, hide, causes))
    model["tv"] = tv_rows(model["causes"])
    if quiet:
        # Keep ignored measurements in the tables, outside all totals.
        for kind, parent, field in (("aggr", model["netapp"], "aggregates"), ("vol", model["netapp"], "volumes"),
                                    ("ds", model, "datastores"), ("copy", model["netapp"], "snapmirror")):
            parent[field] = [r for r in full[kind] if not r.get("hx", {}).get("hidden")]
    return model


def validate_action_request(body, max_hosts=50):
    """Validate POST /api/ops/action payload -> (cleaned_dict, error_str)."""
    if not isinstance(body, dict):
        return None, "Request body must be a JSON object."
    action = str(body.get("action") or "").strip().lower()
    if action not in VALID_ACTIONS:
        return None, "Action must be one of: %s." % ", ".join(VALID_ACTIONS)
    raw_hosts = body.get("hosts")
    if not isinstance(raw_hosts, list) or not raw_hosts:
        return None, "Select at least one host."
    seen, hosts = set(), []
    for h in raw_hosts:
        hs = str(h or "").strip()
        if not hs or not HOST_NAME_RX.match(hs):
            return None, "Invalid host name: %r." % (hs[:60],)
        low = hs.lower()
        if low not in seen:
            seen.add(low)
            hosts.append(hs)
    if len(hosts) > max_hosts:
        return None, "At most %d hosts per action (%d selected)." % (max_hosts, len(hosts))
    raw_dur = str(body.get("duration") or "").strip().lower()
    if raw_dur == "indef":
        raw_dur = "until"
    if action == "unmanage":
        if raw_dur not in VALID_DURATIONS:
            return None, "Unmanage duration must be 1h, 4h, 8h, or until."
        duration = raw_dur
    else:
        duration = ""
    reason = _clean(body.get("reason") or "", 240)
    if action in ("unmanage", "enter_maintenance") and not reason:
        reason = "Operations %s" % action.replace("_", " ")
    return {
        "hosts": hosts,
        "action": action,
        "duration": duration,
        "reason": reason,
        "dry_run": False,
    }, ""


class OpsFeedback(object):
    """Per-tile / per-alert feedback store (PORTAL_DATA/ops-feedback.jsonl, mode 0600)."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def add(self, cn, item_id, item_type, rating, comment="", item_title="", layout="split", now=None):
        item_id = _clean(item_id, 120)
        item_type = str(item_type or "").strip().lower()
        rating = str(rating or "").strip().lower()
        comment = _clean(comment, FEEDBACK_COMMENT_MAX + 50)
        item_title = _clean(item_title, 160)
        layout = str(layout or "tabbed").strip().lower()
        if layout not in VALID_LAYOUTS:
            layout = "tabbed"
        if not item_id:
            return 400, {"error": "Missing item_id."}
        if item_type not in VALID_ITEM_TYPES:
            return 400, {"error": "Invalid item_type."}
        if rating not in VALID_RATINGS:
            return 400, {"error": "Rating must be useful, wrong, or noisy."}
        if len(comment) > FEEDBACK_COMMENT_MAX:
            return 400, {"error": "Comment must be at most %d characters." % FEEDBACK_COMMENT_MAX}
        ts = int(now if now is not None else time.time())
        fid = hashlib.sha256(("%d|%s|%s|%s" % (ts, cn, item_id, rating)).encode("utf-8")).hexdigest()[:12]
        row = {
            "id": fid,
            "at": ts,
            "user": str(cn or ""),
            "item_id": item_id,
            "item_type": item_type,
            "item_title": item_title or item_id,
            "rating": rating,
            "comment": comment,
            "layout": layout,
        }
        with self.lock:
            rows = self._read_locked()
            rows.append(row)
            rows = rows[-FEEDBACK_KEEP:]
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                for r in rows:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        return 201, {"ok": True, "entry": row}

    def _read_locked(self):
        out = []
        try:
            with open(self.path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(r, dict):
                        out.append(r)
        except OSError:
            pass
        return out

    def rows(self, rating="", item_type=""):
        rating = str(rating or "").strip().lower()
        item_type = str(item_type or "").strip().lower()
        with self.lock:
            rows = self._read_locked()
        if rating in VALID_RATINGS:
            rows = [r for r in rows if r.get("rating") == rating]
        if item_type in VALID_ITEM_TYPES:
            rows = [r for r in rows if r.get("item_type") == item_type]
        return sorted(rows, key=lambda r: -int(r.get("at") or 0))

    def counts(self):
        all_rows = self.rows()
        c = {"useful": 0, "wrong": 0, "noisy": 0, "total": len(all_rows)}
        for r in all_rows:
            rt = r.get("rating")
            if rt in c:
                c[rt] += 1
        return c

    def csv(self, rating="", item_type=""):
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["when (UTC)", "who", "type", "item", "rating", "layout", "comment"])

        def cell(v):
            v = str(v or "")
            return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v

        for r in self.rows(rating=rating, item_type=item_type):
            when_s = datetime.datetime.fromtimestamp(int(r.get("at") or 0), datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            w.writerow([
                when_s,
                cell(r.get("user", "")),
                cell(r.get("item_type", "")),
                cell(r.get("item_title") or r.get("item_id", "")),
                cell(r.get("rating", "")),
                cell(r.get("layout", "")),
                cell(r.get("comment", "")),
            ])
        return buf.getvalue()
