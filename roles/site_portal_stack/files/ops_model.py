"""1.150.0 / 1.153.0 / 1.157.0: Operations VI & NetApp model, alert acknowledge/snooze store, and feedback store.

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
import stat
import tempfile
import threading
import time
from urllib.parse import quote

try:
    import ops_match
except ImportError:
    ops_match = None

try:
    import wall_model
except ImportError:
    wall_model = None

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
ALERT_ACTIONS = ("ack", "snooze", "undo")
ALERT_SEV_RANK = {"P3": 1, "P2": 2, "P1": 3}
ALERT_SEV_WORD = {"P3": "Info", "P2": "Warning", "P1": "Critical"}
ALERT_SEV_CSS = {"P3": "info", "P2": "warn", "P1": "crit"}
ALERT_NOTE_MAX = 300
ALERT_BULK_MAX = 100
ALERT_STATE_MAX_BYTES = 1024 * 1024
OPS_MODEL_VERSION = 1
ALERT_STATE_UNREADABLE_BANNER = "acknowledge/snooze state not readable"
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


def _fmt_hm(ts, zone="UTC"):
    if not ts or not isinstance(ts, (int, float)):
        return ""
    try:
        dt = datetime.datetime.fromtimestamp(float(ts), datetime.timezone.utc)
        if zone and zone != "UTC":
            try:
                from zoneinfo import ZoneInfo
                dt = dt.astimezone(ZoneInfo(zone))
                return dt.strftime("%H:%M")
            except Exception:  # pylint: disable=broad-except
                pass
        return dt.strftime("%H:%M")
    except (OSError, ValueError, OverflowError):
        return ""


def _short_actor(cn):
    s = _clean(cn, 120)
    if not s:
        return "operator"
    if s.upper().startswith("CN="):
        s = s[3:].split(",", 1)[0].strip()
    return s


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


def _dedup_ds_vm_totals(ds_list):
    """Deduplicate affected VMs and P1 counts across a list of matched datastores."""
    uniq = {}
    max_vms = 0
    max_p1 = 0
    for d in ds_list or ():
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
    svc_from = (opts or {}).get("service_from", "group:svc_*")
    pri_map = (opts or {}).get("service_priority") or {}
    svc_names = (opts or {}).get("service_names") or {}
    for n in nodes:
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
        svc_name = ""
        svc_pri = 3
        if wall_model is not None and hasattr(wall_model, "resolve_node_service_site"):
            try:
                res = wall_model.resolve_node_service_site(
                    n,
                    service_from=svc_from,
                    site_from=(opts or {}).get("site_from", "group:loc_*"),
                    pri_map=pri_map,
                    service_names=svc_names,
                )
                if isinstance(res, dict):
                    s = str(res.get("service") or "").strip()
                    if s and s.lower() not in ("unassigned", "service unknown"):
                        svc_name = s
                    p = res.get("priority")
                    if p in (1, 2, 3):
                        svc_pri = int(p)
            except Exception:  # pylint: disable=broad-except
                pass
        if not svc_name:
            for g in groups:
                gs = str(g or "").strip()
                if gs.lower().startswith("svc_"):
                    svc_name = gs[4:].replace("_", " ").strip()
                    break
        is_dc = False
        low_cap = _short(cap or dns).lower()
        if any("directory" in str(g or "").lower() or "active directory" in str(g or "").lower() for g in groups):
            is_dc = True
        if "active directory" in svc_name.lower() or "directory" in svc_name.lower():
            is_dc = True
        if re.match(r"^(?:[a-z]{2}[a-z0-9]{4})?(?:adir)?dc\d+$", low_cap):
            is_dc = True
        if is_dc:
            svc_pri = 1
            if not svc_name:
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
                cnt += int(vs.get("count") or 0)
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


def _vc_svc_info(snap, up, why):
    if not up:
        return "Unreachable", "crit", why or "vCenter not answering"
    sh = snap.get("svc_health")
    if sh is None and isinstance(snap.get("vcenter_health"), dict):
        sh = snap["vcenter_health"].get("svc_health")
    if isinstance(sh, dict):
        ok_n = int(sh.get("healthy") or 0)
        tot = int(sh.get("total") or 0)
        note = str(sh.get("note") or "").strip()
        if tot > 0:
            if ok_n < tot:
                sev = "crit" if ok_n <= max(0, tot - 2) or sh.get("critical") else "warn"
                return "%d/%d Degraded" % (ok_n, tot), sev, note or "%d service(s) unhealthy" % (tot - ok_n)
            return "%d/%d Healthy" % (ok_n, tot), "ok", note or "All vCenter services running"
    elif isinstance(sh, str) and sh.strip():
        low = sh.lower()
        sev = "crit" if ("down" in low or "crit" in low or "fail" in low) else ("warn" if "degrad" in low or "warn" in low else "ok")
        return sh.strip(), sev, str(snap.get("svc_note") or sh).strip()
    return "Connected", "ok", "vCenter API answering (service summary not reported)"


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
    days_warn=30.0, days_crit=14.0,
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
        d_num, d_txt, d_sev = wall_model.days_to_full(samples, size, free, max_days=max_days, anchor=anchor)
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


def _chain_id(*parts):
    return ":".join(quote(str(part), safe="") for part in parts)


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
            return 100.0, True, "Overflow (+%s, no reserve)" % _fmt_tb(su), "crit"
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
    s = str(name or "").strip()
    if s and site_pattern:
        try:
            m = re.search(site_pattern, s)
            if m and m.groups() and m.group(1):
                return m.group(1).upper()
        except re.error:
            pass
    if s and wall_model is not None and hasattr(wall_model, "site_code_of"):
        sc = wall_model.site_code_of(s)
        if sc:
            return sc.upper()
    return fallback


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
    alert_store=None,
    alert_states=None,
    alert_history=None,
    reconcile_alerts=True,
):
    """Build the unified Operations VI & NetApp model (Overview, VMware, NetApp, What breaks)."""
    now = float(now if now is not None else time.time())
    opts = opts if isinstance(opts, dict) else {}
    late_s = int(opts.get("late", 180))
    stale_s = int(opts.get("stale", 600))
    ds_warn = float(opts.get("ds_warn", 85))
    ds_crit = float(opts.get("ds_crit", 95))
    aggr_warn = float(opts.get("aggr_warn", 85))
    aggr_crit = float(opts.get("aggr_crit", 97))
    cap_trend_days = int(opts.get("cap_trend_days", 7))
    site_pat = str(opts.get("site_pattern") or "")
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

    vc_srcs = sorted(
        [(k, s) for k, s in sources.items() if isinstance(s, dict) and s.get("kind") == "vcenter"],
        key=lambda x: str(x[1].get("name") or x[0]),
    )

    for src_key, src in vc_srcs:
        vc_name = str(src.get("name") or src_key)
        vc_id = quote(vc_name.casefold(), safe="")
        state = str(src.get("state") or "never")
        at = src.get("at")
        age_s = max(0.0, now - float(at)) if isinstance(at, (int, float)) else None
        fresh = _fresh_state(age_s, late_s, stale_s) if state == "ok" else "stale"
        vc_stale_lbl = ("stale, last read %s" % _fmt_utc(at, zone)) if fresh == "stale" else ""
        why = str(src.get("why") or "").strip()
        feeds_out.append({
            "key": src_key, "kind": "vcenter", "name": "vCenter " + vc_name,
            "state": state, "fresh": fresh, "age_s": round(age_s, 1) if age_s is not None else None,
            "age_text": _fmt_dur(age_s) + " ago" if age_s is not None else "Not read",
            "as_of": _fmt_utc(at, zone), "why": why,
        })
        snap = src.get("snap") if isinstance(src.get("snap"), dict) else {}
        up = state == "ok" and bool(snap)
        cert_days, cert_state, cert_note = _vc_cert_info(snap, cert_warn, cert_crit)
        svc_health, svc_state, svc_note = _vc_svc_info(snap, up, why)
        site_lbl = str(snap.get("site") or "").strip()
        if not up and not site_lbl and site_pat and wall_model:
            site_lbl = wall_model.site_of(wall_model.site_rule(site_pat), vc_name) or "unknown"
        else:
            site_lbl = site_lbl.upper() or _site_of_name(vc_name, site_pat, "VI" if up else "unknown")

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
            vc_alarms.append({"name": aname, "sev": asev, "age": aage})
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
        cl_meta = {}
        for c_item in (snap.get("clusters") or ()):
            if isinstance(c_item, dict) and c_item.get("name"):
                cl_meta[str(c_item["name"])] = c_item

        # Build host rows grouped by cluster
        clusters_map = {}
        for h in (snap.get("hosts") or ()):
            if not isinstance(h, dict) or not h.get("name"):
                continue
            hname = str(h["name"])
            hshort = _short(hname)
            hid = "%s:%s" % (vc_id, quote(hname.casefold(), safe=""))
            cl_name = str(h.get("cluster") or "(standalone)")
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
                pri_lbl = str(v.get("pri") or ("P1" if is_dc else _pri_label(vsw["pri"] if vsw else 3)))
                locked, pow_lbl = _vm_locked_info(v, host_down=down)
                if is_dc:
                    host_ad_dcs.append(vname)
                vm_rec = {
                    "id": str(v.get("id") or ""),
                    "name": vname,
                    "short": vshort,
                    "svc": svc_lbl,
                    "pri": pri_lbl,
                    "power": pow_lbl,
                    "locked": locked,
                    "ad_dc": is_dc,
                    "host": hshort,
                }
                host_vms_out.append(vm_rec)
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

            snaps = _parse_snapshots(h, h_raw_vms, snap_warn_d, snap_crit_d, snap_warn_gb, snap_crit_gb)

            # Significant host alarms (suppressed when in planned maintenance!)
            host_alarms = []
            if not maint:
                for trg in (h.get("triggered") or ()):
                    if isinstance(trg, (list, tuple)) and len(trg) >= 2:
                        aname = _clean(trg[0] or "Host alarm", 120)
                        acol = str(trg[1] or "").lower()
                        asev = "crit" if acol == "red" else ("warn" if acol == "yellow" else "info")
                        if asev in ("crit", "warn"):
                            t_since = _iso_epoch(trg[2]) if len(trg) >= 3 and trg[2] else None
                            if t_since is None:
                                for c in conds_by_host.get(hname, ()):
                                    if c.get("kind") != "maint" and isinstance(c.get("start"), (int, float)):
                                        ct = str(c.get("t") or "").lower()
                                        if aname.lower() in ct or ct in aname.lower():
                                            t_since = float(c["start"])
                                            break
                            a_age = _fmt_dur(max(0.0, now - t_since)) if t_since is not None else "Active"
                            host_alarms.append({"name": aname, "sev": asev, "age": a_age, "since": t_since})
                for c in conds_by_host.get(hname, ()):
                    if c.get("kind") == "maint":
                        continue
                    t_str = _clean(c.get("t") or c.get("kind") or "Host condition", 120)
                    csev = "crit" if c.get("sev") == "crit" else "warn"
                    if not any(t_str.lower() in a["name"].lower() for a in host_alarms):
                        c_start = c.get("start")
                        c_age = _fmt_dur(max(0.0, now - float(c_start))) if isinstance(c_start, (int, float)) else "Active"
                        host_alarms.append({"name": t_str, "sev": csev, "age": c_age, "since": float(c_start) if isinstance(c_start, (int, float)) else None})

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
            h_site = _site_of_name(hname, site_pat, site_lbl)
            host_obj = {
                "id": hid,
                "name": hname,
                "short": hshort,
                "vc": vc_name,
                "vc_id": vc_id,
                "cluster": cl_name,
                "site": h_site,
                "ip": ip_str,
                "version": h_ver,
                "build": h_ver,
                "build_drift": False,
                "raw_state": raw_state,
                "state": h_state,
                "maint": maint,
                "maint_reason": maint_reason,
                "down_since": down_since,
                "down_age": down_age,
                "cpu": cpu_val,
                "mem": mem_val,
                "lat": lat_val,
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
            clusters_map.setdefault(cl_name, []).append(host_obj)
            for ha in host_alarms:
                vmware_host_alarms.append({
                    "host": hname, "short": hshort, "vc": vc_name, "cluster": cl_name, "site": h_site,
                    "alarm": ha["name"], "sev": ha["sev"], "age": ha["age"],
                })

            # Generate priority alerts for this host (stable key = source|object_id|condition)
            if maint:
                # Maintenance = grey planned, NEVER P1 or P2 alarm!
                k_m = _alert_key("vcenter", hid, "maint")
                p3_alerts.append({
                    "id": k_m, "key": k_m, "source": "vcenter", "object_id": hid, "condition": "maint",
                    "pri": "P3", "site": h_site, "asset": hname,
                    "title": "%s planned maintenance" % hshort,
                    "desc": "%s · %s (grey planned, alarms suppressed)" % (cl_name, maint_reason),
                    "age": "Planned", "since": now, "ad_impact": False, "ad_dc": "",
                    "target_slide": 0, "item_type": "alert",
                })
            else:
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
                    p1_alerts.append({
                        "id": k_lv, "key": k_lv, "source": "vcenter", "object_id": lv_obj, "condition": "vm_locked",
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
                if snaps["count"] > 0:
                    k_sn = _alert_key("vcenter", hid, "snapshots")
                    if snaps["sev"] in ("warn", "crit"):
                        p2_alerts.append({
                            "id": k_sn, "key": k_sn, "source": "vcenter", "object_id": hid, "condition": "snapshots",
                            "pri": "P2", "site": h_site, "asset": hname,
                            "title": "%s Snapshots (%dd / %.0f GB)" % (hshort, snaps["oldest_days"], snaps["size_gb"]),
                            "desc": "%d snapshot(s) exceeding policy threshold%s" % (snaps["count"], (" · " + vc_stale_lbl) if vc_stale_lbl else ""),
                            "age": "%dd" % snaps["oldest_days"], "since": now, "ad_impact": False, "ad_dc": "",
                            "stale": fresh == "stale", "stale_label": vc_stale_lbl,
                            "target_slide": 0, "item_type": "alert",
                        })
                    else:
                        p3_alerts.append({
                            "id": k_sn, "key": k_sn, "source": "vcenter", "object_id": hid, "condition": "snapshots",
                            "pri": "P3", "site": h_site, "asset": hname,
                            "title": "%s snapshot watch" % hshort,
                            "desc": "%d snap · %dd / %.0f GB" % (snaps["count"], snaps["oldest_days"], snaps["size_gb"]),
                            "age": "%dd" % snaps["oldest_days"], "since": now, "ad_impact": False, "ad_dc": "",
                            "target_slide": 0, "item_type": "alert",
                        })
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
        cl_seen = set()
        for cl_name in sorted(set(clusters_map.keys()) | set(cl_meta.keys())):
            if not cl_name:
                continue
            cl_seen.add(cl_name)
            cl_hosts = sorted(clusters_map.get(cl_name, []), key=lambda x: x["name"].lower())
            cm = cl_meta.get(cl_name) or {}
            is_vsan = bool(cm.get("vsan")) or any("vsan" in str(d.get("type") or "").lower() for d in raw_dss if any(h["name"] in (d.get("hosts") or ()) for h in cl_hosts))
            raw_ha = cm.get("ha") if "ha" in cm else None
            ha_label = "Enabled" if raw_ha is True else ("Disabled" if raw_ha is False else "Not read")
            cl_id = "%s:%s" % (vc_id, _slug(cl_name, "cl"))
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
            raw_cl_sev = "unknown" if not cl_hosts else (
                "crit" if (cl_down > 0 or raw_ha is False) else (
                    "warn" if (cl_maint > 0 or cl_unk > 0 or any(h["state"] == "warn" for h in cl_hosts)) else "ok"
                )
            )
            cl_sev = _stale_sev(raw_cl_sev, fresh == "stale")
            cl_site = _site_of_name(cl_name, site_pat, site_lbl)
            vmware_clusters_out.append({
                "id": cl_id,
                "name": cl_name,
                "vc": vc_name,
                "site": cl_site,
                "vsan": is_vsan,
                "ha": raw_ha,
                "ha_label": ha_label,
                "hosts_total": len(cl_hosts) or len(cm.get("hosts") or ()),
                "hosts_online": cl_online,
                "hosts_down": cl_down,
                "hosts_maint": cl_maint,
                "hosts_unknown": cl_unk,
                "cpu_avg": round(sum(cpus) / len(cpus), 1) if cpus else None,
                "mem_avg": round(sum(mems) / len(mems), 1) if mems else None,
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
                    "name": vname,
                    "short": _short(vname),
                    "conn": vconn,
                    "conn_label": "Orphaned" if vconn == "orphaned" else "Inaccessible",
                    "power": str(v.get("power") or "unknown"),
                    "host": _short(vh) if vh else "—",
                    "cluster": host_cl_by_name.get(vh, "—"),
                    "vc": vc_name,
                    "site": _site_of_name(vname, site_pat, site_lbl),
                    "datastores": sorted(set(vm_dss.get(vname, []))),
                    "sev": "crit",
                })

        vcenters_out.append({
            "id": vc_id,
            "name": vc_name,
            "short": _short(vc_name),
            "site": site_lbl,
            "up": up,
            "state": state,
            "fresh": fresh,
            "why": why,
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
        stale_ontap_whys = [w for w in (on_status.get("why_by_cluster") or {}).values() if w and "stale" in w.lower()]
        for d in raw_dss:
            dname = str(d["name"])
            ds_dc = str(d.get("datacenter") or d.get("dc") or "")
            ds_id = (
                "%s:%s:%s" % (vc_id, quote(ds_dc, safe=""), quote(dname, safe=""))
                if ds_dc else ("%s:%s" % (vc_id, quote(dname, safe="")))
            )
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
            if raw_vm_ids:
                non_excl_ids = [i for i in raw_vm_ids if i not in excluded_vm_ids]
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
                h_down = any(h["vc"] == vc_name and h["short"] == vh and h["state"] == "down" for h in all_hosts_flat)
                locked, pow_lbl = _vm_locked_info(v, host_down=h_down)
                sizing_parts = []
                if v.get("vcpu") is not None:
                    sizing_parts.append("%s vCPU" % v["vcpu"])
                if v.get("mem_mb") is not None:
                    sizing_parts.append("%s GB" % max(1, int(round(float(v["mem_mb"]) / 1024.0))))
                ha_str = "HA failover" if v.get("failover") else ("HA protected" if v.get("das_protected") else "Unprotected")
                ds_vms.append({
                    "id": v.get("id"),
                    "name": vname,
                    "short": vshort,
                    "svc": str(v.get("svc") or (vsw["service"] if vsw and vsw.get("service") else "") or ("Active Directory" if is_dc else "VMware Workload")),
                    "pri": str(v.get("pri") or ("P1" if is_dc else _pri_label(vsw["pri"] if vsw else 3))),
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
                lbl = "%s (%s)" % (v_it["svc"], v_it["pri"])
                if lbl not in ds_services:
                    ds_services.append(lbl)
            ds_ad_dcs = [v_it["name"] for v_it in ds_vms if v_it["ad_dc"]]
            ds_site = _site_of_name(dname, site_pat, site_lbl)
            ds_obj = {
                "id": ds_id,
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
    db_stale = db_old or bool(nal_msg)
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

    def _lun_summary(live_luns, db_luns, stale=False):
        lun_map = {}
        for li in (live_luns or ()):
            if not isinstance(li, dict) or not li.get("name"):
                continue
            lname = str(li["name"]).rsplit("/", 1)[-1]
            st_raw = str(li.get("state") or "").strip().lower()
            cst_raw = str(li.get("container_state") or "").strip().lower()
            if st_raw in LUN_BAD_STATES:
                lsev, lstate = "crit", st_raw
            elif cst_raw in LUN_BAD_STATES:
                lsev, lstate = "crit", cst_raw
            elif stale:
                lsev, lstate = "unknown", st_raw or "state unknown"
            elif st_raw == "online":
                lsev, lstate = "ok", "online"
            else:
                lsev, lstate = "unknown", st_raw or "state unknown"
            lun_map[lname] = {"state": lstate, "sev": lsev, "live": True}
        for lname, db_r in (db_luns or ()):
            if lname in lun_map:
                continue
            db_st = str((db_r or {}).get("state") or "").strip().lower()
            rep_sev = st_map_rep.get(str((db_r or {}).get("st") or "").lower(), "")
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
            lun_map[lname] = {"state": lstate, "sev": lsev, "live": False}
        names = sorted(lun_map.keys())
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

    seen_aggrs = set()
    seen_vols = set()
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

    if ontap_srcs:
        na_source = "live"
        for src_key, src in ontap_srcs:
            addr = str(src.get("name") or src_key)
            state = str(src.get("state") or "never")
            at = src.get("at")
            age_s = max(0.0, now - float(at)) if isinstance(at, (int, float)) else None
            fresh = _fresh_state(age_s, late_s, stale_s) if state == "ok" else "stale"
            na_stale_lbl = ("stale, last read %s" % _fmt_utc(at, zone)) if fresh == "stale" else ""
            why = str(src.get("why") or "").strip()
            feeds_out.append({
                "key": src_key, "kind": "ontap", "name": "ONTAP " + addr,
                "state": state, "fresh": fresh, "age_s": round(age_s, 1) if age_s is not None else None,
                "age_text": _fmt_dur(age_s) + " ago" if age_s is not None else "Not read",
                "as_of": _fmt_utc(at, zone), "why": why,
            })
            snap = src.get("snap") if isinstance(src.get("snap"), dict) else {}
            cl = str(snap.get("cluster") or addr)
            cl_site = _site_of_name(cl, site_pat, "")
            if state != "ok" or not snap:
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
                continue

            # Cluster ONTAP version
            cl_ver = str(snap.get("version") or "").strip()
            live_nodes = [n for n in (snap.get("nodes") or ()) if isinstance(n, dict) and n.get("name")]
            if cl_ver:
                seen_clusters_ver.add(cl)
                na_versions_raw.append({
                    "cluster": cl, "site": cl_site,
                    "nodes": ", ".join(str(n["name"]) for n in live_nodes) or cl,
                    "version": cl_ver,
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
                    "node": nname, "cluster": cl, "site": cl_site or _site_of_name(nname, site_pat, ""),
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
                raw_asev = "unknown" if pct is None else ("crit" if pct >= aggr_crit else ("warn" if pct >= aggr_warn else "ok"))
                asev = _stale_sev(raw_asev, fresh == "stale")
                db_ag = nal_aggrs.get((cl, aname)) or {}
                ag_g = db_ag.get("g")
                ag_days = db_ag.get("full")
                ag_d97 = db_ag.get("d97")
                ag_days_txt = _fmt_days(ag_days) if ag_days is not None else (db_ag.get("rate_why") or "—")
                ag_site = str(db_ag.get("site") or "") or cl_site or _site_of_name(aname, site_pat, "")
                ag_id = _chain_id(cl, aname)
                aggrs_out.append({
                    "id": ag_id,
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
                l_name = str(l_item.get("name") or l_item.get("path") or "").rsplit("/", 1)[-1]
                if l_vol:
                    luns_by_vol.setdefault((l_svm, l_vol), []).append(l_item)
                if l_name:
                    seen_luns.add((cl, l_svm, l_vol, l_name))
                # Offline/bad LUN P1 alert comes directly from the LUN list, independent of volume inventory
                st_raw = str(l_item.get("state") or "").strip().lower()
                cst_raw = str(l_item.get("container_state") or "").strip().lower()
                bad_st = st_raw if st_raw in LUN_BAD_STATES else (cst_raw if cst_raw in LUN_BAD_STATES else "")
                if bad_st:
                    l_site = cl_site or _site_of_name(l_svm or l_vol or l_name, site_pat, "")
                    l_obj = _vol_id(cl, l_svm, l_vol or l_name, l_name)
                    k_lun = _alert_key("ontap", l_obj, "lun_state")
                    p1_alerts.append({
                        "id": k_lun, "key": k_lun, "source": "ontap", "object_id": l_obj, "condition": "lun_state",
                        "pri": "P1", "site": l_site, "asset": "%s · %s" % (l_vol or l_name, cl),
                        "title": "%s LUN %s" % (l_vol or l_name, bad_st.upper()),
                        "desc": "%s/%s · LUN %s (%s)%s" % (cl, l_svm, l_name or l_vol, bad_st, (" · " + na_stale_lbl) if na_stale_lbl else ""),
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
                live_luns_for_vol = luns_by_vol.get((svm, vname), ())
                lun_names, lun_count, lun_label, lun_sev, lun_state, lun_states = _lun_summary(
                    live_luns_for_vol, db_lun_rows.get(key), stale=(fresh == "stale"),
                )
                free_b = max(0, sz - used) if (isinstance(sz, (int, float)) and isinstance(used, (int, float)) and sz > 0) else None
                pct = round(100.0 * float(used) / float(sz), 1) if (isinstance(sz, (int, float)) and sz > 0 and isinstance(used, (int, float)) and used >= 0) else None
                raw_cap_sev = "unknown" if pct is None else ("crit" if pct >= vol_crit else ("warn" if pct >= vol_warn else "ok"))
                cap_sev = _stale_sev(raw_cap_sev, fresh == "stale")
                vol_own_sev = cap_sev
                if snap_overflow:
                    vol_own_sev = _worst_sev(vol_own_sev, "crit")
                elif snap_sev == "warn":
                    vol_own_sev = _worst_sev(vol_own_sev, "warn")
                if str(v.get("state") or "").lower() in ("offline", "restricted", "error"):
                    vol_own_sev = "crit"
                linked_dss = ds_by_vol_key.get(key) or []
                linked_ds = linked_dss[0] if linked_dss else None
                v_vms, v_p1 = _dedup_ds_vm_totals(linked_dss)
                db_v = nal_by_vol.get(key) or {}
                vid = _vol_id(cl, svm, vname)
                v_samples = _cap_samples(cap_hist, ("vol", src_key, svm, vname), ("vol", addr, svm, vname), ("vol", cl, svm, vname))
                v_days, v_days_txt, v_days_sev, v_g, v_g_txt = _calc_runway(
                    v_samples, sz, free_b, max_days=cap_trend_days, anchor=at,
                    db_days=db_v.get("days") if db_v.get("src") != "datastore used" else None,
                    db_growth=db_v.get("g") if db_v.get("src") != "datastore used" else None,
                    db_rate_why=db_v.get("rate_why") or "",
                    days_warn=db_days_warn, days_crit=db_days_crit,
                )
                if v_days_sev in ("crit", "warn"):
                    vol_own_sev = _worst_sev(vol_own_sev, v_days_sev)
                vsev = _worst_sev(vol_own_sev, lun_sev) if lun_sev in ("crit", "warn") else vol_own_sev
                proto = "VMFS LUN" if (lun_names or any((ld.get("backed_by") or {}).get("is_san") for ld in linked_dss)) else ("NFS" if (v.get("junction") or linked_dss) else "Volume")
                v_site = str(db_v.get("site") or "") or cl_site or _site_of_name(svm or vname, site_pat, "")
                vols_out.append({
                    "id": vid, "name": vname, "svm": svm, "node": cl, "cluster": cl, "site": v_site,
                    "aggr": ag_n, "aggr_id": _chain_id(cl, ag_n) if ag_n else "",
                    "proto": proto,
                    "luns": lun_names, "lun_count": lun_count, "lun_label": lun_label,
                    "lun_sev": lun_sev, "lun_state": lun_state, "lun_states": lun_states,
                    "pct": pct, "cap_text": ("%s / %s" % (_fmt_tb(used), _fmt_tb(sz))) if pct is not None else "Unknown",
                    "free_text": _fmt_tb(free_b) if free_b is not None else "Unknown",
                    "size_text": _fmt_tb(sz) if isinstance(sz, (int, float)) and sz > 0 else "Unknown",
                    "growth_gb_day": v_g, "growth_text": v_g_txt,
                    "days": v_days, "days_text": v_days_txt, "days_sev": v_days_sev,
                    "warn": vol_warn, "crit": vol_crit,
                    "snap_reserve": v.get("snap_reserve"), "snap_used": v.get("snap_used"),
                    "snap_pct": snap_pct, "snap_overflow": snap_overflow, "snap_note": snap_note, "snap_sev": snap_sev,
                    "datastores": [{"id": ld["id"], "name": ld["name"], "vc": ld["vc"], "sev": ld["sev"], "used_pct": ld["used_pct"]} for ld in linked_dss],
                    "ds_ids": [ld["id"] for ld in linked_dss],
                    "ds_names": [ld["name"] for ld in linked_dss],
                    "ds_id": linked_ds["id"] if linked_ds else "",
                    "ds_name": ", ".join(ld["name"] for ld in linked_dss) if linked_dss else "—",
                    "vm_count": v_vms,
                    "p1_count": v_p1,
                    "sev": vsev, "_vol_own_sev": vol_own_sev,
                    "stale": fresh == "stale", "stale_label": na_stale_lbl,
                })

            for sm in (snap.get("snapmirror") or ()):
                if not isinstance(sm, dict):
                    continue
                src_p = str(sm.get("src") or "")
                dst_p = str(sm.get("dst") or "")
                seen_sm.add((cl.lower(), dst_p.lower()))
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
                sm_id = _slug("sm-%s-%s" % (cl, dst_p), "sm")
                sm_obj = {
                    "id": sm_id,
                    "src": src_p, "dst": dst_p, "cluster": cl, "site": cl_site,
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
                    sm_full_obj = "%s|%s" % (cl.casefold(), dst_p)
                    k_sm = _alert_key("ontap", sm_full_obj, "snapmirror")
                    (p1_alerts if is_p1 else p2_alerts).append({
                        "id": k_sm, "key": k_sm, "source": "ontap", "object_id": sm_full_obj, "condition": "snapmirror",
                        "pri": "P1" if is_p1 else "P2", "site": cl_site, "asset": dst_p or cl,
                        "title": "SnapMirror %s %s (%s)" % (sm_health, lag_txt, dst_p.split(":")[-1] if ":" in dst_p else dst_p),
                        "desc": "%s → %s · %s%s" % (src_p, dst_p, sm_obj["why"] or st_s, (" · " + na_stale_lbl) if na_stale_lbl else ""),
                        "age": lag_txt, "since": now,
                        "stale": fresh == "stale", "stale_label": na_stale_lbl,
                        "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
                    })

    # Merge any NetApp DB aggregates, volumes, LUNs, SnapMirror, HA nodes, cluster versions not covered by live ONTAP
    if isinstance(nal_shown, dict) and (nal_shown.get("aggrs") or nal_shown.get("volumes") or nal_parts):
        if na_source == "none":
            na_source = "report_db"
        for (l_cl, l_svm, l_vol, l_name), db_lr in nal_by_lun.items():
            if (l_cl, l_svm, l_vol, l_name) in seen_luns:
                continue
            db_lst = str((db_lr or {}).get("state") or "").strip().lower()
            if db_lst in LUN_BAD_STATES:
                seen_luns.add((l_cl, l_svm, l_vol, l_name))
                l_site = str((db_lr or {}).get("site") or "") or _site_of_name(l_cl or l_svm, site_pat, "")
                l_obj = _vol_id(l_cl, l_svm, l_vol or l_name, l_name)
                k_lun = _alert_key("ontap", l_obj, "lun_state")
                p1_alerts.append({
                    "id": k_lun, "key": k_lun, "source": "ontap", "object_id": l_obj, "condition": "lun_state",
                    "pri": "P1", "site": l_site, "asset": "%s · %s" % (l_vol or l_name, l_cl),
                    "title": "%s LUN %s" % (l_vol or l_name, db_lst.upper()),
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
                "id": _chain_id(cl, aname),
                "name": aname, "node": str(a.get("node") or cl), "cluster": cl,
                "site": str(a.get("site") or "") or _site_of_name(cl, site_pat, ""),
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
            lun_names, lun_count, lun_label, lun_sev, lun_state, lun_states = _lun_summary((), db_lun_rows.get(key), stale=False)
            own_sevs = [pct_sev]
            if d_sev in ("crit", "warn"):
                own_sevs.append(d_sev)
            if rep_sev in ("crit", "warn"):
                own_sevs.append(rep_sev)
            elif rep_sev == "unknown" and pct is None:
                own_sevs.append("unknown")
            vol_own_sev = _worst_sev(*own_sevs)
            vsev = _worst_sev(vol_own_sev, lun_sev) if lun_sev in ("crit", "warn") else vol_own_sev
            linked_dss = ds_by_vol_key.get(key) or []
            linked_ds = linked_dss[0] if linked_dss else None
            v_vms, v_p1 = _dedup_ds_vm_totals(linked_dss)
            ag_n = str(v.get("aggr") or "")
            has_cap = isinstance(v.get("size"), (int, float)) and v.get("size") > 0 and isinstance(v.get("used"), (int, float))
            vols_out.append({
                "id": _vol_id(cl, svm, vname), "name": vname,
                "svm": svm, "node": cl, "cluster": cl,
                "site": str(v.get("site") or "") or _site_of_name(cl or svm, site_pat, ""),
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
                "sev": vsev, "_vol_own_sev": vol_own_sev,
                "stale": db_stale, "stale_label": db_stale_lbl,
            })
        if isinstance(nal_parts.get("snapmirror"), dict):
            for s in (nal_parts["snapmirror"].get("rows") or ()):
                if not isinstance(s, dict):
                    continue
                sm_cl = str(s.get("dc") or "")
                sm_dst = str(s.get("dst") or "")
                if (sm_cl.lower(), sm_dst.lower()) in seen_sm:
                    continue
                seen_sm.add((sm_cl.lower(), sm_dst.lower()))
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
                sm_site = str(s.get("site") or "") or _site_of_name(sm_cl, site_pat, "")
                lag_txt = _fmt_dur(lag_s) if isinstance(lag_s, (int, float)) else "Unknown"
                sm_id = _slug("sm-%s-%s" % (sm_cl, sm_dst), "sm")
                sm_obj = {
                    "id": sm_id,
                    "src": str(s.get("src") or ""), "dst": sm_dst,
                    "cluster": sm_cl, "site": sm_site,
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
                "node": nname, "cluster": cl, "site": str(nr.get("site") or "") or _site_of_name(cl or nname, site_pat, ""),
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
                    "cluster": cl, "site": str(cr.get("site") or "") or _site_of_name(cl, site_pat, ""),
                    "nodes": ", ".join(n["node"] for n in na_nodes_out if n["cluster"] == cl) or cl,
                    "version": ver_s,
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
            "version": vr["version"], "drift": drift,
            "sev": "warn" if drift else "ok",
            "note": "Differs from majority (%s)" % na_ver_base if drift else "Fleet baseline",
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
            "site": str(dr.get("site") or "") or _site_of_name(dr.get("cluster") or dr.get("node"), site_pat, ""),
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
        ems_rows_out.append({
            "t": str(er.get("t") or ""),
            "shown": str(er.get("shown") or er.get("t") or ""),
            "cluster": str(er.get("cluster") or ""),
            "node": str(er.get("node") or ""),
            "site": str(er.get("site") or "") or _site_of_name(er.get("cluster") or er.get("node"), site_pat, ""),
            "ev": str(er.get("ev") or ""),
            "n": int(er.get("n") or 1),
            "sev_label": er_lbl,
            "sev": er_sev,
            "msg": str(er.get("msg") or ""),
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
            "vol": vol_lbl, "svm": str(pr.get("svm") or ""), "cluster": str(pr.get("cluster") or ""),
            "site": str(pr.get("site") or "") or _site_of_name(pr.get("cluster") or pr.get("svm"), site_pat, ""),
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

    aggrs_out.sort(key=lambda a: -(a["pct"] if a["pct"] is not None else -1))
    vols_out.sort(key=lambda v: (0 if v["ds_id"] else 1, -(v["pct"] if v["pct"] is not None else -1), v["name"].lower()))
    sm_out.sort(key=lambda s: ({"crit": 0, "warn": 1, "unknown": 2, "ok": 3}.get(s["sev"], 4), -(s["lag_min"] if s["lag_min"] is not None else -1)))
    na_nodes_out.sort(key=lambda n: ({"crit": 0, "warn": 1, "unknown": 2, "ok": 3}.get(n["sev"], 4), n["node"].lower()))
    snap_overflow_cnt = sum(1 for v in vols_out if v.get("snap_overflow"))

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

    for vol in vols_out:
        v_own = vol.pop("_vol_own_sev", vol.get("sev"))
        v_emit_sev = v_own if v_own in ("crit", "warn") else (vol["sev"] if (vol["sev"] == "warn" and vol.get("lun_sev") == "warn") else "")
        if v_emit_sev in ("crit", "warn"):
            is_c = v_emit_sev == "crit"
            k_vl = _alert_key("ontap", vol["id"], "vol_health")
            st_suf = (" · " + vol["stale_label"]) if vol.get("stale_label") else ""
            v_pct_s = ("at %.0f%%" % vol["pct"]) if vol["pct"] is not None else ("overflow" if vol.get("snap_overflow") else "critical" if is_c else "warning")
            v_bits = [vol["cap_text"]]
            if vol.get("snap_overflow"):
                v_bits.append(vol.get("snap_note") or "snapshot overflow")
            if vol.get("days_sev") in ("crit", "warn") and vol.get("days_text"):
                v_bits.append("runway " + vol["days_text"])
            (p1_alerts if is_c else p2_alerts).append({
                "id": k_vl, "key": k_vl, "source": "ontap", "object_id": vol["id"], "condition": "vol_health",
                "pri": "P1" if is_c else "P2", "site": vol["site"], "asset": "%s · %s" % (vol["name"], vol["cluster"]),
                "title": "%s %s%s" % (vol["name"], v_pct_s, " (CRIT)" if is_c else ""),
                "desc": "%s/%s · %s%s" % (vol["cluster"], vol["svm"], " · ".join(v_bits), st_suf),
                "age": "Active", "since": now, "stale": bool(vol.get("stale")), "stale_label": vol.get("stale_label", ""),
                "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
            })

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

    for er in ems_rows_out:
        if er["sev"] in ("crit", "warn"):
            is_c = er["sev"] == "crit"
            em_id = _chain_id(er["cluster"], er["node"], er["ev"])
            k_em = _alert_key("ontap", em_id, "ems")
            st_suf = (" · " + db_stale_lbl) if db_stale_lbl else ""
            (p1_alerts if is_c else p2_alerts).append({
                "id": k_em, "key": k_em, "source": "ontap", "object_id": em_id, "condition": "ems",
                "pri": "P1" if is_c else "P2", "site": er["site"], "asset": "%s · %s" % (er["node"] or er["cluster"], er["cluster"]),
                "title": "EMS %s: %s (%dx)" % (er["sev_label"], er["ev"], er["n"]),
                "desc": "%s · %s%s" % (er["cluster"], _clean(er["msg"], 160) or er["ev"], st_suf),
                "age": er["shown"] or "Active", "since": _iso_epoch(er.get("t")) or now,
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
                "desc": vr["note"], "age": "Active", "since": now,
                "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
            })

    for pr in perf_rows_out:
        if pr["sev"] in ("crit", "warn"):
            is_c = pr["sev"] == "crit"
            pr_id = _chain_id(pr["cluster"], pr["svm"], pr["vol"])
            k_pr = _alert_key("ontap", pr_id, "perf_latency")
            st_suf = (" · " + db_stale_lbl) if db_stale_lbl else ""
            lat_txt = ("%.1f ms" % pr["lat"]) if pr["lat"] is not None else "high latency"
            (p1_alerts if is_c else p2_alerts).append({
                "id": k_pr, "key": k_pr, "source": "ontap", "object_id": pr_id, "condition": "perf_latency",
                "pri": "P1" if is_c else "P2", "site": pr["site"], "asset": "%s · %s" % (pr["vol"], pr["cluster"]),
                "title": "%s latency %s" % (pr["vol"], lat_txt),
                "desc": "%s/%s · %s IOPS%s" % (pr["cluster"], pr["svm"], pr["iops"] if pr["iops"] is not None else "—", st_suf),
                "age": "Active", "since": now, "stale": db_stale, "stale_label": db_stale_lbl,
                "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
            })

    # Collect distinct sites across VI & NetApp for the site filter bar
    all_sites = sorted({
        s for s in (
            [h["site"] for h in all_hosts_flat]
            + [d["site"] for d in datastores_out]
            + [a["site"] for a in aggrs_out]
            + [v["site"] for v in vols_out]
        )
        if s and s not in ("VI", "unknown")
    })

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

    # Bind each active alert to its instance onset time (first_seen) and reconcile persisted Ack/Snooze state
    active_by_key = {}
    for _a in p1_alerts + p2_alerts + p3_alerts:
        explicit_onset = _a.pop("onset", None)
        if isinstance(explicit_onset, (int, float)) and math.isfinite(float(explicit_onset)) and float(explicit_onset) > 0:
            fs = float(explicit_onset)
        elif alert_store is not None:
            fs = alert_store.track_first_seen(_a["key"], now)
        else:
            fs = float(_a.get("since") or now)
        _a["first_seen"] = fs
        if explicit_onset is None:
            _a["since"] = fs
        active_by_key[_a["key"]] = _a

    raw_states = alert_states if isinstance(alert_states, dict) else {}
    raw_history = alert_history if isinstance(alert_history, dict) else {}
    alert_state_unreadable = False
    reopened_now = {}
    if alert_store is not None and alert_states is None:
        raw_states, store_hist = alert_store.snapshot(now=now)
        alert_state_unreadable = bool(alert_store.unreadable)
        if alert_state_unreadable:
            raw_states = {}
        elif reconcile_alerts:
            build_succeeded = any(f.get("state") == "ok" for f in feeds_out) or (
                isinstance(nal_shown, dict) and not nal_msg
                and bool(nal_shown.get("aggrs") or nal_shown.get("volumes") or nal_parts)
            )
            raw_states, store_hist, reopened_now = alert_store.reconcile(
                active_by_key, now=now, drop_absent=build_succeeded,
            )
            alert_state_unreadable = bool(alert_store.unreadable)
            if alert_state_unreadable:
                raw_states = {}
        if alert_history is None:
            raw_history = store_hist

    def _enrich_alert(a):
        pri = str(a.get("pri") or "P3")
        cur_rank = ALERT_SEV_RANK.get(pri, 1)
        a["sev_rank"] = cur_rank
        a["sev_word"] = ALERT_SEV_WORD.get(pri, "Info")
        a["sev_css"] = ALERT_SEV_CSS.get(pri, "info")
        a.setdefault("asset", a.get("site") or "")
        key = a["key"]
        cur_fs = float(a.get("first_seen") or a.get("since") or now)
        rec = raw_states.get(key) if (isinstance(raw_states, dict) and not alert_state_unreadable) else None
        hist_rows = list(raw_history.get(key) or ()) if isinstance(raw_history, dict) else []

        state = "open"
        handled = False
        reopened = False
        reopen_reason = ""
        ack_info = None
        snooze_info = None
        expired_at = None

        if key in reopened_now:
            state = "reopened"
            handled = False
            reopened = True
            reopen_reason = reopened_now[key]["reason"]
        elif isinstance(rec, dict) and rec.get("action") in ("ack", "snooze"):
            rec_fs = rec.get("first_seen")
            same_instance = (
                isinstance(rec_fs, (int, float))
                and math.isfinite(float(rec_fs))
                and abs(float(rec_fs) - cur_fs) <= 1.0
            )
            if same_instance:
                rec_act = rec["action"]
                rec_who = str(rec.get("who") or "")
                rec_who_short = _short_actor(rec_who)
                rec_at = float(rec.get("at") or 0)
                rec_note = str(rec.get("note") or "")
                saved_sev = str(rec.get("sev") or "")
                saved_rank = int(rec.get("sev_rank") or ALERT_SEV_RANK.get(saved_sev, 0))
                rec_until = rec.get("until")
                is_expired = (
                    rec_act == "snooze"
                    and isinstance(rec_until, (int, float))
                    and float(rec_until) <= now
                )
                if is_expired:
                    expired_at = float(rec_until)
                    state = "open"
                    handled = False
                elif saved_rank > 0 and cur_rank > saved_rank:
                    state = "reopened"
                    handled = False
                    reopened = True
                    reopen_reason = "reopened: worse (%s -> %s)" % (saved_sev or "lower", pri)
                elif rec_act == "snooze" and isinstance(rec_until, (int, float)) and float(rec_until) > now:
                    rem_s = max(0, int(round(float(rec_until) - now)))
                    state = "snoozed"
                    handled = True
                    snooze_info = {
                        "who": rec_who,
                        "who_short": rec_who_short,
                        "at": rec_at,
                        "at_text": _fmt_utc(rec_at, zone),
                        "at_hm": _fmt_hm(rec_at, zone),
                        "until": float(rec_until),
                        "until_text": _fmt_utc(rec_until, zone),
                        "until_hm": _fmt_hm(rec_until, zone),
                        "remaining_s": rem_s,
                        "countdown": _fmt_dur(rem_s) or "<1m",
                        "note": rec_note,
                        "sev": saved_sev,
                    }
                elif rec_act == "ack":
                    state = "ack"
                    handled = True
                    ack_info = {
                        "who": rec_who,
                        "who_short": rec_who_short,
                        "at": rec_at,
                        "at_text": _fmt_utc(rec_at, zone),
                        "at_hm": _fmt_hm(rec_at, zone),
                        "note": rec_note,
                        "sev": saved_sev,
                    }

        timeline = []
        for hr in hist_rows:
            if not isinstance(hr, dict):
                continue
            hts = float(hr.get("at") or 0)
            hact = str(hr.get("action") or "")
            hwho = _short_actor(hr.get("who") or "")
            hnote = str(hr.get("note") or "")
            if hact == "ack":
                htitle = "Acknowledged by %s" % hwho
                hdet = hnote or ("Severity %s" % (hr.get("sev") or pri))
            elif hact == "snooze":
                hmins = hr.get("minutes")
                hdur = _fmt_dur(float(hmins) * 60.0) if isinstance(hmins, (int, float)) and hmins > 0 else ""
                htitle = "Snoozed %sby %s" % ((hdur + " ") if hdur else "", hwho)
                huntil = hr.get("until")
                uhm = _fmt_hm(huntil, zone) if isinstance(huntil, (int, float)) else ""
                hdet = (("Until %s" % uhm) if uhm else "Snoozed") + ((" — " + hnote) if hnote else "")
            elif hact == "undo":
                htitle = "Undone by %s" % hwho
                hdet = hnote or "Returned to open list"
            elif hact == "reopened":
                htitle = "Re-opened: worse"
                hdet = hnote or str(hr.get("reason") or "reopened: worse")
            else:
                continue
            timeline.append({
                "at": hts, "ord": 4 if hact == "reopened" else 2,
                "time_hm": _fmt_hm(hts, zone), "time_text": _fmt_utc(hts, zone),
                "kind": hact, "title": htitle, "detail": hdet, "who": hwho, "note": hnote,
            })

        if reopened and not any(e["kind"] == "reopened" and abs(e["at"] - now) < 2.0 for e in timeline):
            prev_src = reopened_now.get(key) or (rec if isinstance(rec, dict) else {})
            prev_word = "acknowledged" if prev_src.get("prev_action", prev_src.get("action")) == "ack" else "snoozed"
            timeline.append({
                "at": now, "ord": 4,
                "time_hm": _fmt_hm(now, zone), "time_text": _fmt_utc(now, zone),
                "kind": "reopened",
                "title": "Re-opened: worse",
                "detail": "%s (was %s by %s)" % (reopen_reason, prev_word, _short_actor(prev_src.get("prev_who", prev_src.get("who")) or "")),
                "who": "system", "note": reopen_reason,
            })
        elif expired_at is not None:
            timeline.append({
                "at": expired_at, "ord": 3,
                "time_hm": _fmt_hm(expired_at, zone), "time_text": _fmt_utc(expired_at, zone),
                "kind": "expired",
                "title": "Snooze expired",
                "detail": "Returned to open list",
                "who": "system", "note": "",
            })

        since_ts = float(a.get("since") or now)
        timeline.append({
            "at": since_ts, "ord": 1,
            "time_hm": _fmt_hm(since_ts, zone), "time_text": _fmt_utc(since_ts, zone),
            "kind": "detected",
            "title": "Alert active (%s)" % pri,
            "detail": str(a.get("desc") or a.get("title") or ""),
            "who": "system", "note": "",
        })
        timeline.sort(key=lambda e: (-e["at"], -e["ord"]))
        clean_hist = [{k2: v2 for k2, v2 in e.items() if k2 != "ord"} for e in timeline[:25]]

        a["state"] = state
        a["handled"] = handled
        a["reopened"] = reopened
        a["reopen_reason"] = reopen_reason
        a["ack"] = ack_info
        a["snooze"] = snooze_info
        if state == "ack" and ack_info:
            a["state_label"] = "Acknowledged by %s" % ack_info["who_short"]
        elif state == "snoozed" and snooze_info:
            a["state_label"] = "Snoozed · %s left" % snooze_info["countdown"]
        elif state == "reopened":
            a["state_label"] = "Re-opened"
        else:
            a["state_label"] = "Open"
        a["history"] = clean_hist

    for _a in p1_alerts:
        _enrich_alert(_a)
    for _a in p2_alerts:
        _enrich_alert(_a)
    for _a in p3_alerts:
        _enrich_alert(_a)

    active_p1 = [a for a in p1_alerts if not a["handled"]]
    active_p2 = [a for a in p2_alerts if not a["handled"]]
    active_p3 = [a for a in p3_alerts if not a["handled"]]
    all_alerts = p1_alerts + p2_alerts + p3_alerts
    _state_order = {"reopened": 0, "open": 1, "ack": 2, "snoozed": 3}
    all_alerts.sort(key=lambda a: (
        _state_order.get(a["state"], 4),
        -a["sev_rank"],
        str(a.get("title") or "").lower(),
        a["key"],
    ))
    acked_cnt = sum(1 for a in all_alerts if a["state"] == "ack")
    snoozed_cnt = sum(1 for a in all_alerts if a["state"] == "snoozed")
    reopened_cnt = sum(1 for a in all_alerts if a["state"] == "reopened")

    # Build Metro Live Tiles (data-driven for both Split (6 tiles) and Grid (4 tiles))
    total_hosts = len(all_hosts_flat)
    down_hosts = [h for h in all_hosts_flat if h["state"] == "down"]
    maint_hosts = [h for h in all_hosts_flat if h["state"] == "maint"]
    online_hosts = [h for h in all_hosts_flat if h["state"] in ("ok", "warn")]
    unmg_hosts = [h for h in all_hosts_flat if h["unmanaged"]]
    unmg_flagged = [h for h in unmg_hosts if h["unmanaged"]["flagged"]]
    peak_host = max((h for h in online_hosts if h["cpu"] is not None), key=lambda h: h["cpu"], default=None)
    worst_snap = max((h for h in all_hosts_flat if not h["maint"] and h["snaps"]["count"] > 0), key=lambda h: (h["snaps"]["oldest_days"], h["snaps"]["size_gb"]), default=None)
    top_aggr = aggrs_out[0] if aggrs_out else None
    top_sm = sm_out[0] if sm_out else None
    top_ds = datastores_out[0] if datastores_out else None
    vc0 = vcenters_out[0] if vcenters_out else None
    vc1 = vcenters_out[1] if len(vcenters_out) > 1 else None
    ad_p1 = next((a for a in active_p1 if a.get("ad_impact")), None)
    p1_tile_color = "t-red" if active_p1 else ("t-amber" if active_p2 else "t-teal")
    handled_note = []
    if acked_cnt:
        handled_note.append("%d ack" % acked_cnt)
    if snoozed_cnt:
        handled_note.append("%d snoozed" % snoozed_cnt)
    p1_foot = (
        ("AD impact: " + _short(ad_p1["ad_dc"])) if ad_p1
        else ("Click to inspect" if active_p1 else (" · ".join(handled_note) if handled_note else "All clear"))
    )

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
                    "sub": active_p1[0]["desc"][:48] if active_p1 else ("All clear" if not handled_note else ("Handled: " + ", ".join(handled_note))),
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
            "faces": [
                {
                    "big": ("%d DAYS" % vc0["cert_days"]) if (vc0 and vc0["cert_days"] is not None) else (vc0["svc_health"] if vc0 else "NOT READ"),
                    "sub": ("%s · %s" % (vc0["short"], vc0["cert_note"])) if vc0 else "No vCenter configured",
                    "foot": (vc0["svc_health"] if vc0 else "—"),
                },
                {
                    "big": (vc1["svc_health"] if vc1 else (vc0["svc_health"] if vc0 else "—")),
                    "sub": ("%s · %s" % (vc1["short"], vc1["svc_note"])) if vc1 else (vc0["svc_note"] if vc0 else "Single vCenter"),
                    "foot": ("Cert: %dd left" % vc1["cert_days"]) if (vc1 and vc1["cert_days"] is not None) else ("%d vCenter(s) up" % sum(1 for v in vcenters_out if v["up"])),
                },
            ],
        },
        {
            "id": "tile-na", "color": "t-teal", "label": "NETAPP STORAGE", "slide": 1, "pulse": False,
            "faces": [
                {
                    "big": ("%.0f%%" % top_aggr["pct"]) if (top_aggr and top_aggr["pct"] is not None) else ("NONE" if na_source == "none" else "—"),
                    "sub": ("%s (%s)" % (top_aggr["name"], top_aggr["cap_text"])) if top_aggr else (na_why or "No aggregates read"),
                    "foot": ("%s · crit %.0f%%" % (top_aggr["cluster"], aggr_crit)) if top_aggr else "NetApp capacity",
                },
                {
                    "big": top_sm["lag_text"] if top_sm else ("%d VOLS" % len(vols_out)),
                    "sub": ("SnapMirror %s" % (top_sm["dst"].split(":")[-1] if ":" in top_sm["dst"] else top_sm["dst"])) if top_sm else "No SnapMirror relationships",
                    "foot": ("RPO limit: %dm" % top_sm["limit_min"]) if top_sm else ("Source: " + na_source),
                },
            ],
        },
        {
            "id": "tile-wb", "color": "t-slate", "label": "WHAT BREAKS", "slide": 2, "pulse": False,
            "faces": [
                {
                    "big": ("%.0f%%" % top_ds["used_pct"]) if (top_ds and top_ds["used_pct"] is not None) else ("%d DS" % len(datastores_out)),
                    "sub": ("%s · %d VMs (%d P1)" % (top_ds["name"], top_ds["vm_count"], top_ds["p1_count"])) if top_ds else "No datastores read",
                    "foot": (top_ds["vol_name"][:32] if top_ds else "Click to trace"),
                    "ds_id": top_ds["id"] if top_ds else "",
                },
                {
                    "big": ("%.0f%%" % datastores_out[1]["used_pct"]) if (len(datastores_out) > 1 and datastores_out[1]["used_pct"] is not None) else ("%d VMs" % sum(d["vm_count"] for d in datastores_out)),
                    "sub": ("%s · %d VMs (%d P1)" % (datastores_out[1]["name"], datastores_out[1]["vm_count"], datastores_out[1]["p1_count"])) if len(datastores_out) > 1 else "Datastore VM blast radius",
                    "foot": "Click to trace chain",
                    "ds_id": datastores_out[1]["id"] if len(datastores_out) > 1 else (top_ds["id"] if top_ds else ""),
                },
            ],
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

    wb_faces = []
    for ds_item in datastores_out[:3]:
        pct_s = ("%.0f%%" % ds_item["used_pct"]) if ds_item["used_pct"] is not None else "—"
        wb_faces.append({
            "big": "%s · %s" % (ds_item["name"][:14], pct_s),
            "sub": "%d VMs affected (%d P1)" % (ds_item["vm_count"], ds_item["p1_count"]),
            "foot": ds_item["vol_name"][:34],
            "ds_id": ds_item["id"],
        })
    if not wb_faces:
        wb_faces.append({"big": "0 DS", "sub": "No datastores read yet", "foot": "Awaiting vCenter feed", "ds_id": ""})

    tiles_grid = [
        {
            "id": "grid-vc", "color": "c-amber", "label": "VCENTER CERTS & SERVICES",
            "faces": tiles_split[2]["faces"],
        },
        {
            "id": "grid-na", "color": "c-teal", "label": "NETAPP CAPACITY & LAG",
            "faces": tiles_split[3]["faces"] + ([{
                "big": ("%.0f%%" % vols_out[0]["pct"]) if (vols_out and vols_out[0]["pct"] is not None) else ("%d VOLS" % len(vols_out)),
                "sub": ("%s → %s" % (vols_out[0]["name"], vols_out[0]["ds_name"])) if vols_out else "Volume lineage",
                "foot": ("%d VMs in blast radius" % vols_out[0]["vm_count"]) if vols_out else "NetApp lineage",
            }] if vols_out else []),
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

    return {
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
            "p1_total": len(p1_alerts),
            "p2_total": len(p2_alerts),
            "p3_total": len(p3_alerts),
            "alerts_open": len(active_p1) + len(active_p2) + len(active_p3),
            "alerts_acked": acked_cnt,
            "alerts_snoozed": snoozed_cnt,
            "alerts_reopened": reopened_cnt,
            "datastores": len(datastores_out),
            "aggregates": len(aggrs_out),
            "volumes": len(vols_out),
        },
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
            "hottest": wb_hottest,
            "sites": all_sites,
        },
        "alerts": {
            "p1": p1_alerts,
            "p2": p2_alerts,
            "p3": p3_alerts,
            "items": all_alerts,
            "state_unreadable": alert_state_unreadable,
            "state_banner": ALERT_STATE_UNREADABLE_BANNER if alert_state_unreadable else "",
            "counts": {
                "open": len(active_p1) + len(active_p2) + len(active_p3),
                "p1": len(active_p1),
                "p2": len(active_p2),
                "p3": len(active_p3),
                "acked": acked_cnt,
                "snoozed": snoozed_cnt,
                "reopened": reopened_cnt,
                "total": len(all_alerts),
            },
        },
        "tiles": {
            "split": tiles_split,
            "grid": tiles_grid,
        },
        "me": me if isinstance(me, dict) else {"can_run": False, "is_admin": False, "can_feedback": False, "templates": {}},
    }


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


class AlertStateSaveError(OSError):
    """Raised when saving ops-alert-state.json or ops-alert-audit.jsonl fails."""


class AlertStateUnreadableError(AlertStateSaveError):
    """Raised when ops-alert-state.json exists but cannot be read or validated."""


class AlertChangedError(ValueError):
    """Raised when a target alert is absent from the live model or its severity differs from what the client saw."""


class AlertRateLimiter(object):
    """Per-user and global sliding-window rate limiter for alert acknowledge/snooze/undo POSTs."""

    def __init__(self, max_per_user=20, max_global=60, window_s=60.0, now_fn=None):
        self.max_per_user = max(1, int(max_per_user))
        self.max_global = max(1, int(max_global))
        self.window_s = max(1.0, float(window_s))
        self.now_fn = now_fn or time.monotonic
        self.lock = threading.Lock()
        self.by_user = collections.defaultdict(collections.deque)
        self.all_calls = collections.deque()

    def allow(self, actor_cn):
        now = float(self.now_fn())
        cutoff = now - self.window_s
        key = str(actor_cn or "").casefold()
        with self.lock:
            while self.all_calls and self.all_calls[0] <= cutoff:
                self.all_calls.popleft()
            uq = self.by_user[key]
            while uq and uq[0] <= cutoff:
                uq.popleft()
            if len(uq) >= self.max_per_user:
                retry = max(1, int(self.window_s - (now - uq[0])) + 1)
                return False, retry
            if len(self.all_calls) >= self.max_global:
                retry = max(1, int(self.window_s - (now - self.all_calls[0])) + 1)
                return False, retry
            uq.append(now)
            self.all_calls.append(now)
            return True, 0


def _iso_utc_ts(ts=None):
    val = time.time() if ts is None else float(ts)
    return datetime.datetime.fromtimestamp(val, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _valid_alert_key(raw):
    s = _clean(raw, 240)
    if not s or s.count("|") < 2:
        return ""
    parts = s.split("|", 2)
    if not all(p.strip() for p in parts):
        return ""
    return s


class OpsAlertAuditLog(object):
    """Append-only JSONL audit log for VI & NetApp alert actions (PORTAL_DATA/ops-alert-audit.jsonl).
    Used for operator audit trail and drawer history; never used to decide current ack/snooze state."""

    def __init__(self, path, portal_log=None):
        self.path = path
        self.portal_log = portal_log
        self.lock = threading.RLock()
        self._stamp = object()
        self._by_key = {}

    def append_many(self, records):
        entries = []
        chunks = []
        for rec in records:
            entry = dict(rec)
            entry.setdefault("id", os.urandom(8).hex())
            ts = float(entry.get("at") or time.time())
            entry["at"] = ts
            entry.setdefault("at_iso", _iso_utc_ts(ts))
            entries.append(entry)
            chunks.append((json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        if not chunks:
            return []
        blob = b"".join(chunks)
        with self.lock:
            parent = os.path.dirname(self.path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                view = memoryview(blob)
                written = 0
                while written < len(view):
                    n = os.write(fd, view[written:])
                    if n <= 0:
                        raise OSError("Short write to ops-alert-audit.jsonl")
                    written += n
                os.fsync(fd)
            finally:
                os.close(fd)
            self._stamp = object()
        if self.portal_log is not None:
            for entry in entries:
                try:
                    self.portal_log.add({
                        "event": "ops_alert_" + str(entry.get("action") or "action"),
                        "user": entry.get("who", ""),
                        "key": entry.get("key", ""),
                        "sev": entry.get("sev", ""),
                        "minutes": entry.get("minutes"),
                        "note": entry.get("note", ""),
                    })
                except Exception:  # pylint: disable=broad-except
                    pass
        return entries

    def read_raw(self):
        with self.lock:
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    rows = []
                    for raw in fh:
                        raw = raw.strip()
                        if not raw:
                            continue
                        try:
                            rec = json.loads(raw)
                        except ValueError:
                            continue
                        if isinstance(rec, dict) and rec.get("key"):
                            rows.append(rec)
                    return rows
            except OSError:
                return []

    def history_by_key(self, per_key_limit=25):
        with self.lock:
            try:
                st = os.lstat(self.path)
                if not stat.S_ISREG(st.st_mode):
                    return {}
                stamp = (st.st_ino, st.st_ctime_ns, st.st_size)
                if stamp == self._stamp:
                    return {k: list(v) for k, v in self._by_key.items()}
            except FileNotFoundError:
                self._stamp = None
                self._by_key = {}
                return {}
            except OSError:
                return {}
            by_k = collections.defaultdict(list)
            for rec in self.read_raw():
                k = str(rec.get("key") or "")
                if k:
                    by_k[k].append(rec)
            trimmed = {k: v[-per_key_limit:] for k, v in by_k.items()}
            self._by_key = trimmed
            self._stamp = stamp
            return {k: list(v) for k, v in trimmed.items()}


class OpsAlertStore(object):
    """Durable store for VI & NetApp alert Acknowledge and Snooze state.
    PORTAL_DATA/ops-alert-state.json is the single source of truth; startup never writes it.
    Saves atomically (temp -> fsync -> rename -> dir fsync), prunes expired snoozes on save,
    and reloads from disk on any save error."""

    def __init__(self, folder, portal_log=None, now_fn=None, max_snooze_days=7, max_bytes=ALERT_STATE_MAX_BYTES):
        self.folder = folder
        self.path = os.path.join(folder, "ops-alert-state.json")
        self.max_snooze_days = max(1, min(7, int(max_snooze_days)))
        self.max_bytes = max(4096, int(max_bytes))
        self.lock = threading.RLock()
        self.now_fn = now_fn or time.time
        self.audit = OpsAlertAuditLog(os.path.join(folder, "ops-alert-audit.jsonl"), portal_log=portal_log)
        self.stamp = object()
        self.state = self._empty_state()
        self.unreadable = False
        self.unreadable_error = ""
        self.seen_first_seen = {}
        try:
            self.reload()
        except (OSError, ValueError):
            pass

    @staticmethod
    def _empty_state():
        return {"schema_version": 1, "saves": 0, "alerts": {}}

    def _validate_state(self, doc):
        if not isinstance(doc, dict) or doc.get("schema_version") != 1:
            raise ValueError("Invalid ops-alert-state.json schema.")
        raw_alerts = doc.get("alerts")
        if not isinstance(raw_alerts, dict):
            raise ValueError("Invalid alerts map in ops-alert-state.json.")
        clean = {}
        for k, v in raw_alerts.items():
            key = _valid_alert_key(k)
            if not key or not isinstance(v, dict):
                continue
            act = str(v.get("action") or "").strip().lower()
            if act not in ("ack", "snooze"):
                continue
            sev = str(v.get("sev") or "P2").upper()
            if sev not in ALERT_SEV_RANK:
                sev = "P2"
            until = v.get("until")
            if act == "snooze":
                if not isinstance(until, (int, float)) or not math.isfinite(float(until)):
                    continue
                until = float(until)
            else:
                until = None
            at_val = float(v.get("at") or 0)
            fs_raw = v.get("first_seen")
            fs_val = float(fs_raw) if (isinstance(fs_raw, (int, float)) and not isinstance(fs_raw, bool) and math.isfinite(float(fs_raw)) and float(fs_raw) > 0) else None
            clean[key] = {
                "key": key,
                "action": act,
                "who": _clean(v.get("who") or "", 160),
                "at": at_val,
                "at_iso": _clean(v.get("at_iso") or (_iso_utc_ts(at_val) if at_val > 0 else ""), 40),
                "first_seen": fs_val,
                "note": _clean(v.get("note") or "", ALERT_NOTE_MAX),
                "sev": sev,
                "sev_rank": ALERT_SEV_RANK[sev],
                "until": until,
                "until_iso": _clean(v.get("until_iso") or (_iso_utc_ts(until) if until else ""), 40),
                "minutes": int(v["minutes"]) if isinstance(v.get("minutes"), (int, float)) and v["minutes"] > 0 else None,
                "title": _clean(v.get("title") or "", 160),
            }
        return {
            "schema_version": 1,
            "saves": int(doc.get("saves") or 0),
            "alerts": clean,
        }

    def _reload_locked(self):
        try:
            st = os.lstat(self.path)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("ops-alert-state.json is not a regular file")
            stamp = (st.st_ino, st.st_ctime_ns, st.st_size)
            if stamp == self.stamp and not self.unreadable:
                return
            with open(self.path, "rb") as fh:
                raw = fh.read()
            self.state = self._validate_state(json.loads(raw.decode("utf-8")))
            self.stamp = stamp
            self.unreadable = False
            self.unreadable_error = ""
        except FileNotFoundError:
            self.stamp = None
            self.state = self._empty_state()
            self.unreadable = False
            self.unreadable_error = ""
        except (OSError, ValueError) as exc:
            # Store unreadable/corrupt: clear cache so NOTHING is suppressed
            self.stamp = object()
            self.state = self._empty_state()
            self.unreadable = True
            self.unreadable_error = str(exc)
            raise AlertStateUnreadableError("%s (%s)" % (ALERT_STATE_UNREADABLE_BANNER, exc)) from exc

    def reload(self):
        """Force a read-only reload of ops-alert-state.json from disk (never writes)."""
        with self.lock:
            self.stamp = object()
            self._reload_locked()
            return dict(self.state["alerts"])

    def track_first_seen(self, key, now):
        """Return stable onset timestamp (first_seen) for an active alert without an explicit source onset."""
        with self.lock:
            if key in self.seen_first_seen:
                return self.seen_first_seen[key]
            if not self.unreadable:
                rec = self.state["alerts"].get(key)
                if isinstance(rec, dict) and isinstance(rec.get("first_seen"), (int, float)) and float(rec["first_seen"]) > 0:
                    fs = float(rec["first_seen"])
                    self.seen_first_seen[key] = fs
                    return fs
            fs = float(now)
            self.seen_first_seen[key] = fs
            return fs

    def snapshot(self, now=None):
        """Read current alert state map and per-key audit history without writing to disk.
        If the store file is unreadable or corrupt, clears cache and suppresses NOTHING."""
        with self.lock:
            try:
                self._reload_locked()
            except (OSError, ValueError):
                return {}, self.audit.history_by_key()
            states = {k: dict(v) for k, v in self.state["alerts"].items()}
        return states, self.audit.history_by_key()

    def reconcile(self, active_by_key, now=None, drop_absent=True):
        """Drop entries absent from a successful build or from a prior outage instance,
        and permanently delete worsened entries (writing 'reopened: worse' audit line BEFORE rename)."""
        cur = float(self.now_fn() if now is None else now)
        reopened_now = {}
        with self.lock:
            try:
                self._reload_locked()
            except (OSError, ValueError):
                return {}, self.audit.history_by_key(), {}

            new_alerts = {}
            audit_rows = []
            changed = False
            at_iso = _iso_utc_ts(cur)

            for ek, ev in self.state["alerts"].items():
                if ek not in active_by_key:
                    if drop_absent:
                        changed = True
                        self.seen_first_seen.pop(ek, None)
                        continue
                    new_alerts[ek] = dict(ev)
                    continue

                cur_a = active_by_key[ek]
                cur_fs = float(cur_a.get("first_seen") or cur)
                ev_fs = ev.get("first_seen")
                if not isinstance(ev_fs, (int, float)) or not math.isfinite(float(ev_fs)) or abs(float(ev_fs) - cur_fs) > 1.0:
                    changed = True
                    continue

                is_expired = (
                    ev.get("action") == "snooze"
                    and isinstance(ev.get("until"), (int, float))
                    and float(ev["until"]) <= cur
                )
                if is_expired:
                    new_alerts[ek] = dict(ev)
                    continue

                cur_pri = str(cur_a.get("pri") or "P3")
                cur_rank = ALERT_SEV_RANK.get(cur_pri, 1)
                saved_sev = str(ev.get("sev") or "")
                saved_rank = int(ev.get("sev_rank") or ALERT_SEV_RANK.get(saved_sev, 0))
                if saved_rank > 0 and cur_rank > saved_rank:
                    changed = True
                    reopen_note = "reopened: worse (%s -> %s)" % (saved_sev or "lower", cur_pri)
                    reopened_now[ek] = {
                        "prev_action": ev.get("action", ""),
                        "prev_who": ev.get("who", ""),
                        "prev_sev": saved_sev,
                        "sev": cur_pri,
                        "reason": reopen_note,
                    }
                    audit_rows.append({
                        "action": "reopened",
                        "reason": "reopened: worse",
                        "key": ek,
                        "who": "system",
                        "at": cur,
                        "at_iso": at_iso,
                        "sev": cur_pri,
                        "prev_sev": saved_sev,
                        "prev_action": ev.get("action", ""),
                        "prev_who": ev.get("who", ""),
                        "first_seen": cur_fs,
                        "note": reopen_note,
                        "title": _clean(cur_a.get("title") or ev.get("title") or "", 160),
                    })
                    continue

                new_alerts[ek] = dict(ev)

            if drop_absent:
                for sk in list(self.seen_first_seen.keys()):
                    if sk not in active_by_key:
                        self.seen_first_seen.pop(sk, None)

            if changed:
                new_state = {
                    "schema_version": 1,
                    "saves": int(self.state.get("saves") or 0) + 1,
                    "alerts": new_alerts,
                }
                try:
                    if audit_rows:
                        self.audit.append_many(audit_rows)
                    self._write_state(new_state)
                except (AlertStateSaveError, OSError):
                    return {k: dict(v) for k, v in new_alerts.items()}, self.audit.history_by_key(), reopened_now

            states = {k: dict(v) for k, v in self.state["alerts"].items()}
        return states, self.audit.history_by_key(), reopened_now

    def _write_state(self, new_state):
        raw = json.dumps(new_state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > self.max_bytes:
            raise ValueError("Alert state store exceeds %d-byte limit." % self.max_bytes)
        os.makedirs(self.folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=".ops-alert-state-")
        try:
            with os.fdopen(fd, "wb") as fh:
                os.fchmod(fh.fileno(), 0o600)
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
            dfd = os.open(self.folder, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
            st = os.lstat(self.path)
        except OSError as exc:
            try:
                self.stamp = object()
                self._reload_locked()
            except Exception:  # pylint: disable=broad-except
                pass
            raise AlertStateSaveError("Not saved - check again (%s)" % exc) from exc
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        self.stamp = (st.st_ino, st.st_ctime_ns, st.st_size)
        self.state = new_state
        self.unreadable = False
        self.unreadable_error = ""

    def apply(self, actor_cn, action, items, minutes=None, note="", live_severities=None, now=None):
        """Apply ack / snooze / undo strictly against LIVE model alerts (matching key + severity),
        writing audit BEFORE renaming state (audit failure = nothing saved)."""
        act = str(action or "").strip().lower()
        if act not in ALERT_ACTIONS:
            raise ValueError("Action must be ack, snooze, or undo.")
        actor = _clean(actor_cn, 160)
        if not actor:
            raise ValueError("Missing authenticated user.")
        if not isinstance(items, list) or not items:
            raise ValueError("Select at least one alert.")
        if len(items) > ALERT_BULK_MAX:
            raise ValueError("At most %d alerts per request." % ALERT_BULK_MAX)

        clean_note = _clean(note, ALERT_NOTE_MAX)
        cur = float(self.now_fn() if now is None else now)
        max_mins = self.max_snooze_days * 1440
        snooze_mins = None
        until_ts = None
        if act == "snooze":
            if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not math.isfinite(float(minutes)):
                raise ValueError("Snooze duration must be a number of minutes (1 to %d)." % max_mins)
            snooze_mins = int(round(float(minutes)))
            if snooze_mins < 1 or snooze_mins > max_mins:
                raise ValueError("Snooze duration must be between 1 minute and %d days (%d minutes)." % (self.max_snooze_days, max_mins))
            until_ts = cur + float(snooze_mins) * 60.0

        targets = []
        seen_keys = set()
        for raw in items:
            if isinstance(raw, str):
                k = _valid_alert_key(raw)
                req_sev, req_title = "", ""
            elif isinstance(raw, dict):
                k = _valid_alert_key(raw.get("key") or raw.get("id"))
                req_sev = str(raw.get("sev") or raw.get("pri") or "").strip().upper()
                req_title = _clean(raw.get("title") or "", 160)
            else:
                k, req_sev, req_title = "", "", ""
            if not k:
                raise ValueError("Invalid alert key.")
            if k not in seen_keys:
                seen_keys.add(k)
                targets.append((k, req_sev, req_title))

        live_map = live_severities if isinstance(live_severities, dict) else {}

        with self.lock:
            self._reload_locked()
            new_alerts = {}
            pruned = 0
            for ek, ev in self.state["alerts"].items():
                if (
                    ev.get("action") == "snooze"
                    and isinstance(ev.get("until"), (int, float))
                    and float(ev["until"]) <= cur
                ):
                    pruned += 1
                    continue
                new_alerts[ek] = dict(ev)

            audit_rows = []
            at_iso = _iso_utc_ts(cur)
            until_iso = _iso_utc_ts(until_ts) if until_ts is not None else ""
            is_bulk = len(targets) > 1

            for k, req_sev, req_title in targets:
                if k not in live_map:
                    raise AlertChangedError("alert changed - reload")
                live_entry = live_map[k]
                live_fs = None
                if isinstance(live_entry, dict):
                    sev = str(live_entry.get("pri") or live_entry.get("sev") or "").strip().upper()
                    title = _clean(live_entry.get("title") or req_title, 160) or req_title
                    fs_c = live_entry.get("first_seen")
                    if isinstance(fs_c, (int, float)) and math.isfinite(float(fs_c)) and float(fs_c) > 0:
                        live_fs = float(fs_c)
                elif isinstance(live_entry, (tuple, list)) and len(live_entry) >= 1:
                    sev = str(live_entry[0] or "").strip().upper()
                    title = _clean(live_entry[1] if len(live_entry) > 1 else req_title, 160) or req_title
                    if len(live_entry) > 2 and isinstance(live_entry[2], (int, float)) and math.isfinite(float(live_entry[2])) and float(live_entry[2]) > 0:
                        live_fs = float(live_entry[2])
                elif isinstance(live_entry, str) and live_entry:
                    sev = live_entry.strip().upper()
                    title = req_title
                else:
                    raise AlertChangedError("alert changed - reload")
                if sev not in ALERT_SEV_RANK:
                    raise AlertChangedError("alert changed - reload")
                if req_sev != sev:
                    raise AlertChangedError("alert changed - reload")
                if live_fs is None:
                    live_fs = self.seen_first_seen.get(k, cur)
                self.seen_first_seen[k] = live_fs

                prev = new_alerts.get(k)
                if act == "undo":
                    new_alerts.pop(k, None)
                    audit_rows.append({
                        "action": "undo",
                        "key": k,
                        "who": actor,
                        "at": cur,
                        "at_iso": at_iso,
                        "sev": sev,
                        "first_seen": live_fs,
                        "note": clean_note,
                        "prev_action": prev.get("action", "") if isinstance(prev, dict) else "",
                        "title": title or (prev.get("title", "") if isinstance(prev, dict) else ""),
                        "bulk": is_bulk,
                    })
                else:
                    new_alerts[k] = {
                        "key": k,
                        "action": act,
                        "who": actor,
                        "at": cur,
                        "at_iso": at_iso,
                        "first_seen": live_fs,
                        "note": clean_note,
                        "sev": sev,
                        "sev_rank": ALERT_SEV_RANK[sev],
                        "until": until_ts,
                        "until_iso": until_iso,
                        "minutes": snooze_mins,
                        "title": title,
                    }
                    audit_rows.append({
                        "action": act,
                        "key": k,
                        "who": actor,
                        "at": cur,
                        "at_iso": at_iso,
                        "sev": sev,
                        "first_seen": live_fs,
                        "note": clean_note,
                        "minutes": snooze_mins,
                        "until": until_ts,
                        "until_iso": until_iso,
                        "title": title,
                        "bulk": is_bulk,
                    })

            new_state = {
                "schema_version": 1,
                "saves": int(self.state.get("saves") or 0) + 1,
                "alerts": new_alerts,
            }
            raw_check = json.dumps(new_state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(raw_check) > self.max_bytes:
                raise ValueError("Alert state store exceeds %d-byte limit." % self.max_bytes)
            # Audit line MUST be written and fsynced BEFORE state rename; audit failure = not saved
            try:
                saved_audit = self.audit.append_many(audit_rows)
            except OSError as exc:
                raise AlertStateSaveError("Not saved - check again (%s)" % exc) from exc
            self._write_state(new_state)

        return {
            "ok": True,
            "action": act,
            "count": len(targets),
            "keys": [t[0] for t in targets],
            "pruned": pruned,
            "entries": saved_audit,
        }
