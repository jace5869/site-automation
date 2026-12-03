"""1.150.0 / 1.153.0: Operations VI & NetApp model and per-tile/alert feedback store.

Reads real live feeds from wall_live Collector (vCenters, clusters, hosts, datastores,
VMs, ONTAP aggregates/volumes/LUNs/SnapMirror/nodes/versions), SolarWinds fleet snapshot
(host status, unmanaged windows, service/priority tags, AD DC identification), wall_model
conditions & capacity trend, and NetApp report DB (growth, days-to-full, disks/spares,
perf top-10, Expand). Standard library only.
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
VALID_RATINGS = ("useful", "wrong", "noisy")
VALID_ITEM_TYPES = ("tile", "alert", "host", "datastore", "netapp", "page", "cluster", "volume", "aggregate")
VALID_LAYOUTS = ("split", "grid", "tabbed", "overview", "vmware", "netapp", "whatbreaks")
VALID_ACTIONS = ("unmanage", "remanage", "enter_maintenance", "exit_maintenance")
VALID_DURATIONS = ("1h", "4h", "8h", "until")
HOST_NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")
FEEDBACK_KEEP = 2000
FEEDBACK_COMMENT_MAX = 500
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


def _vol_id(cl, svm, vname, lun=""):
    ln = str(lun or "").rsplit("/", 1)[-1]
    return _slug("%s-%s-%s-%s" % (cl, svm, vname, ln), "vol") if ln else _slug("%s-%s-%s" % (cl, svm, vname), "vol")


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
    expand_meta=None,
    nal_msg="",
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

    # Collect ONTAP live data via ops_match if available
    if ops_match is not None:
        on_vols, on_luns, on_lifs, live_aggr_pct, on_status = ops_match.collect_ontap_from_view(view, now=now, stale_s=stale_s)
        nal_by_vol, nal_by_lun, nal_aggrs, aggr_max_pct = ops_match._build_nal_indexes(nal_shown, default_aggr_max=aggr_crit)
    else:
        on_vols, on_luns, on_lifs, live_aggr_pct, on_status = None, None, None, {}, {"configured": False, "any_ok": False, "unread": [], "fresh_by_cluster": {}, "why_by_cluster": {}}
        nal_by_vol, nal_by_lun, nal_aggrs, aggr_max_pct = {}, {}, {}, aggr_crit

    # Build report-DB fallback lookup for NetApp datastores -> volumes (unambiguous names only)
    nal_ds_map = {}
    nal_ds_dups = set()
    nal_run = (nal_shown.get("run") or {}) if isinstance(nal_shown, dict) else {}
    nal_opts = (nal_run.get("opts") or {}) if isinstance(nal_run, dict) else {}
    nal_parts = (nal_shown.get("parts") or {}) if isinstance(nal_shown, dict) else {}
    if isinstance(nal_shown, dict):
        for rv in nal_shown.get("volumes") or ():
            if isinstance(rv, dict) and rv.get("ds"):
                dsn = str(rv["ds"])
                if dsn in nal_ds_map:
                    nal_ds_dups.add(dsn)
                else:
                    nal_ds_map[dsn] = rv
        for dsn in nal_ds_dups:
            nal_ds_map.pop(dsn, None)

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
        if not site_lbl and wall_model is not None:
            site_lbl = wall_model.site_code_of(vc_name) or ""
        site_lbl = site_lbl.upper() if site_lbl else "VI"

        if not up:
            fail_since = src.get("fail_since") or now
            p1_alerts.append({
                "id": "p1:vc:%s" % vc_id,
                "pri": "P1",
                "site": site_lbl,
                "title": "%s vCenter unreachable" % _short(vc_name),
                "desc": why or "vCenter collector login/connection error",
                "age": _fmt_dur(max(0.0, now - float(fail_since))) or "Now",
                "since": fail_since,
                "ad_impact": False,
                "ad_dc": "",
                "target_slide": 0,
                "item_type": "alert",
            })
        else:
            if cert_state == "crit":
                p1_alerts.append({
                    "id": "p1:cert:%s" % vc_id, "pri": "P1", "site": site_lbl,
                    "title": "%s SSL Cert: %dd left" % (_short(vc_name), cert_days),
                    "desc": "%s · %s" % (vc_name, cert_note),
                    "age": "%dd" % cert_days, "since": now, "ad_impact": False, "ad_dc": "",
                    "target_slide": 0, "item_type": "alert",
                })
            elif cert_state == "warn":
                p2_alerts.append({
                    "id": "p2:cert:%s" % vc_id, "pri": "P2", "site": site_lbl,
                    "title": "%s SSL Cert: %dd left" % (_short(vc_name), cert_days),
                    "desc": "%s · %s" % (vc_name, cert_note),
                    "age": "%dd" % cert_days, "since": now, "ad_impact": False, "ad_dc": "",
                    "target_slide": 0, "item_type": "alert",
                })
            if svc_state == "crit":
                p1_alerts.append({
                    "id": "p1:vcsvc:%s" % vc_id, "pri": "P1", "site": site_lbl,
                    "title": "%s Services Critical (%s)" % (_short(vc_name), svc_health),
                    "desc": "%s · %s" % (vc_name, svc_note),
                    "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
                    "target_slide": 0, "item_type": "alert",
                })
            elif svc_state == "warn":
                p2_alerts.append({
                    "id": "p2:vcsvc:%s" % vc_id, "pri": "P2", "site": site_lbl,
                    "title": "%s Services Degraded (%s)" % (_short(vc_name), svc_health),
                    "desc": "%s · %s" % (vc_name, svc_note),
                    "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
                    "target_slide": 0, "item_type": "alert",
                })

        vc_alarms = []
        for al in (snap.get("vc_alarms") or ()):
            if not isinstance(al, dict):
                continue
            aname = _clean(al.get("name") or "vCenter alarm", 120)
            acol = str(al.get("color") or al.get("sev") or "yellow").lower()
            asev = "crit" if acol in ("red", "crit", "critical") else "warn"
            asince = _iso_epoch(al.get("since")) or now
            aage = str(al.get("age") or _fmt_dur(max(0.0, now - asince)) or "Active")
            vc_alarms.append({"name": aname, "sev": asev, "age": aage})
            target_list = p1_alerts if asev == "crit" else p2_alerts
            target_list.append({
                "id": "%s:vcalarm:%s:%s" % ("p1" if asev == "crit" else "p2", vc_id, _slug(aname)),
                "pri": "P1" if asev == "crit" else "P2",
                "site": site_lbl,
                "title": "%s: %s" % (_short(vc_name), aname),
                "desc": "vCenter triggered alarm on %s" % vc_name,
                "age": aage, "since": asince, "ad_impact": False, "ad_dc": "",
                "target_slide": 0, "item_type": "alert",
            })

        # Index VMs by name and by host
        raw_vms = [v for v in (snap.get("vms") or ()) if isinstance(v, dict) and v.get("name") and not v.get("template") and not v.get("vcls")]
        vm_by_name = {str(v["name"]): v for v in raw_vms}
        vms_by_host = {}
        for v in raw_vms:
            vh = str(v.get("host") or "").strip()
            if vh:
                vms_by_host.setdefault(vh, []).append(v)

        # Match datastores to ONTAP
        raw_dss = [dict(d, vc=vc_name) for d in (snap.get("datastores") or ()) if isinstance(d, dict) and d.get("name")]
        if ops_match is not None and raw_dss:
            ds_backing_map, _ = ops_match.match_all(raw_dss, on_vols, on_luns, on_lifs)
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

            # Enrich VMs on this host
            h_raw_vms = list(vms_by_host.get(hname) or ())
            if not h_raw_vms and h.get("vms"):
                for vn in h.get("vms") or ():
                    if isinstance(vn, str) and vn in vm_by_name:
                        h_raw_vms.append(vm_by_name[vn])
                    elif isinstance(vn, dict) and vn.get("name"):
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

            # Host state: Maintenance is ALWAYS grey planned (never alarm!)
            if maint:
                h_state = "maint"
            elif down:
                h_state = "down"
            elif fresh == "stale" or raw_state != "connected":
                h_state = "unknown"
            elif (
                any(a["sev"] in ("crit", "warn") for a in host_alarms)
                or (cpu_val is not None and cpu_val >= cpu_warn)
                or (mem_val is not None and mem_val >= mem_warn)
                or (lat_val is not None and lat_val >= lat_warn)
                or snaps["sev"] in ("warn", "crit")
                or bool(locked_vms)
            ):
                h_state = "warn"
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
            vm_cnt = len(host_vms_out) if host_vms_out else len(h.get("vms") or ())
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
            }
            all_hosts_flat.append(host_obj)
            clusters_map.setdefault(cl_name, []).append(host_obj)
            for ha in host_alarms:
                vmware_host_alarms.append({
                    "host": hname, "short": hshort, "vc": vc_name, "cluster": cl_name, "site": h_site,
                    "alarm": ha["name"], "sev": ha["sev"], "age": ha["age"],
                })

            # Generate priority alerts for this host
            if maint:
                # Maintenance = grey planned, NEVER P1 or P2 alarm!
                p3_alerts.append({
                    "id": "p3:maint:%s" % hid,
                    "pri": "P3",
                    "site": h_site,
                    "title": "%s planned maintenance" % hshort,
                    "desc": "%s · %s (grey planned, alarms suppressed)" % (cl_name, maint_reason),
                    "age": "Planned", "since": now, "ad_impact": False, "ad_dc": "",
                    "target_slide": 0, "item_type": "alert",
                })
            else:
                if down:
                    p1_alerts.append({
                        "id": "p1:hostdown:%s" % hid,
                        "pri": "P1",
                        "site": h_site,
                        "title": "%s HOST DOWN" % hshort,
                        "desc": "%s/%s · %d VMs impacted%s" % (_short(vc_name), cl_name, vm_cnt, (" (" + down_age + ")") if down_age else ""),
                        "age": down_age or "Active",
                        "since": down_since or now,
                        "ad_impact": bool(host_ad_dcs),
                        "ad_dc": ad_dc_name,
                        "share_host": hid,
                        "target_slide": 0,
                        "item_type": "alert",
                    })
                for lv in locked_vms:
                    p1_alerts.append({
                        "id": "p1:locked:%s:%s" % (hid, _slug(lv["short"])),
                        "pri": "P1",
                        "site": h_site,
                        "title": "%s %s" % (lv["short"], lv["power"].upper()),
                        "desc": "%s on %s · Possible locked-up VM" % (lv["svc"], hshort),
                        "age": "Active",
                        "since": now,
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
                    (p1_alerts if is_p1 else p2_alerts).append({
                        "id": "%s:halarm:%s:%s" % ("p1" if is_p1 else "p2", hid, _slug(ha["name"])),
                        "pri": "P1" if is_p1 else "P2",
                        "site": h_site,
                        "title": "%s: %s" % (hshort, ha["name"]),
                        "desc": "%s/%s · Host alarm" % (_short(vc_name), cl_name),
                        "age": ha["age"], "since": ha.get("since") or now,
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
                    p2_alerts.append({
                        "id": "p2:load:%s" % hid, "pri": "P2", "site": h_site,
                        "title": "%s %s" % (hshort, " / ".join(parts)),
                        "desc": "%s · High host utilization" % cl_name,
                        "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
                        "target_slide": 0, "item_type": "alert",
                    })
                if snaps["count"] > 0:
                    if snaps["sev"] in ("warn", "crit"):
                        p2_alerts.append({
                            "id": "p2:snap:%s" % hid, "pri": "P2", "site": h_site,
                            "title": "%s Snapshots (%dd / %.0f GB)" % (hshort, snaps["oldest_days"], snaps["size_gb"]),
                            "desc": "%d snapshot(s) exceeding policy threshold" % snaps["count"],
                            "age": "%dd" % snaps["oldest_days"], "since": now, "ad_impact": False, "ad_dc": "",
                            "target_slide": 0, "item_type": "alert",
                        })
                    else:
                        p3_alerts.append({
                            "id": "p3:snap:%s" % hid, "pri": "P3", "site": h_site,
                            "title": "%s snapshot watch" % hshort,
                            "desc": "%d snap · %dd / %.0f GB" % (snaps["count"], snaps["oldest_days"], snaps["size_gb"]),
                            "age": "%dd" % snaps["oldest_days"], "since": now, "ad_impact": False, "ad_dc": "",
                            "target_slide": 0, "item_type": "alert",
                        })
                if unmanaged:
                    if unmanaged["flagged"]:
                        p2_alerts.append({
                            "id": "p2:unmg:%s" % hid, "pri": "P2", "site": h_site,
                            "title": "%s Unmanaged >%gh FLAG" % (hshort, unmanage_flag_hours),
                            "desc": "%s · %s" % (unmanaged["left_text"], unmanaged["reason"]),
                            "age": "%.0fh" % unmanaged["elapsed_hrs"], "since": unmanaged["since"] or now,
                            "ad_impact": False, "ad_dc": "", "target_slide": 0, "item_type": "alert",
                        })
                    else:
                        p3_alerts.append({
                            "id": "p3:unmg:%s" % hid, "pri": "P3", "site": h_site,
                            "title": "%s unmanaged (active window)" % hshort,
                            "desc": "%s (%s)" % (unmanaged["left_text"], unmanaged["reason"]),
                            "age": _fmt_dur(unmanaged["elapsed_hrs"] * 3600.0) or "Active", "since": unmanaged["since"] or now,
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
            cl_sev = "unknown" if (fresh == "stale" or not cl_hosts) else (
                "crit" if (cl_down > 0 or raw_ha is False) else (
                    "warn" if (cl_maint > 0 or cl_unk > 0 or any(h["state"] == "warn" for h in cl_hosts)) else "ok"
                )
            )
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
        for d in raw_dss:
            dname = str(d["name"])
            ds_id = "%s:%s" % (vc_id, _slug(dname, "ds"))
            cap = d.get("capacity")
            free = d.get("free")
            used = (cap - free) if (isinstance(cap, (int, float)) and isinstance(free, (int, float)) and cap > 0 and 0 <= free <= cap) else None
            used_pct = round(100.0 * float(used) / float(cap), 1) if (used is not None and cap) else None
            acc = d.get("accessible")
            if fresh == "stale" or used_pct is None:
                dsev = "unknown"
            elif acc is False or used_pct >= ds_crit:
                dsev = "crit"
            elif used_pct >= ds_warn:
                dsev = "warn"
            else:
                dsev = "ok"

            backing = ds_backing_map.get(dname) or {"matched": False, "reason": "Not matched"}
            vol_name = ""
            vol_id = ""
            aggr_name = ""
            aggr_id = ""
            extents_l = [str(x or "").strip().lower() for x in (d.get("vmfs_extents") or ()) if str(x or "").strip()]
            non_netapp_extent = bool(extents_l) and not any(x.startswith("naa.600a0980") for x in extents_l)
            can_db_fallback = (not on_status.get("any_ok")) and (not non_netapp_extent) and (len(set(extents_l)) <= 1)
            if backing.get("matched"):
                cl_b = backing.get("cluster") or ""
                v_b = backing.get("volume") or ""
                aggr_name = str(backing.get("aggr") or "")
                vol_name = ("%s:%s" % (cl_b, v_b)) if cl_b else v_b
                vol_id = _vol_id(cl_b, backing.get("svm") or "", v_b, backing.get("lun") or "")
                if aggr_name:
                    aggr_id = _slug("%s-%s" % (cl_b, aggr_name), "aggr")
            elif can_db_fallback and dname in nal_ds_map:
                rv = nal_ds_map[dname]
                cl_b = str(rv.get("c") or "")
                v_b = str(rv.get("v") or "")
                aggr_name = str(rv.get("aggr") or "")
                vol_name = ("%s:%s" % (cl_b, v_b)) if cl_b else v_b
                vol_id = _vol_id(cl_b, rv.get("svm") or "", v_b, rv.get("lun") or "")
                if aggr_name:
                    aggr_id = _slug("%s-%s" % (cl_b, aggr_name), "aggr")
                backing = {
                    "matched": True, "protocol": "VMFS" if rv.get("lun") else "NFS", "is_san": bool(rv.get("lun")),
                    "cluster": cl_b, "svm": rv.get("svm") or "", "volume": v_b, "lun": rv.get("lun") or "",
                    "aggr": aggr_name, "proof": "Report DB match", "source": "report_db",
                }

            # Expand... state for this datastore (today's esxi page behavior)
            if ops_match is not None:
                if fresh != "ok":
                    ds_stale_why = "vCenter feed stale"
                elif backing.get("matched"):
                    b_cl = backing.get("cluster") or ""
                    ds_stale_why = (on_status.get("why_by_cluster") or {}).get(b_cl) or ""
                else:
                    ds_stale_why = ""
                ds_expand = ops_match._expand_for_match(
                    backing, nal_by_vol, nal_by_lun, nal_aggrs, live_aggr_pct, aggr_max_pct,
                    nal_msg=nal_msg, expand_meta=expand_meta, stale_why=ds_stale_why,
                )
            else:
                ds_expand = {"enabled": False, "href": "", "why": "Expand unavailable"}

            # Days-to-full from live cap_history, else report DB volume match (only when backing matched!)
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

            ds_vms = []
            for vname in (d.get("vm_names") or ()):
                v = vm_by_name.get(vname)
                if not v:
                    continue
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
                "site": ds_site,
                "type": str(d.get("type") or "—"),
                "mount_or_extent": ds_mount,
                "hosts": sorted(str(hn) for hn in (d.get("hosts") or ()) if hn),
                "used_pct": used_pct,
                "used_tb": round(float(used) / TB, 1) if used is not None else None,
                "total_tb": round(float(cap) / TB, 1) if isinstance(cap, (int, float)) and cap > 0 else None,
                "cap_text": ("%s / %s" % (_fmt_tb(used), _fmt_tb(cap))) if used is not None else "Not read",
                "free_text": _fmt_tb(free) if isinstance(free, (int, float)) else "Not read",
                "size_text": _fmt_tb(cap) if isinstance(cap, (int, float)) and cap > 0 else "Not read",
                "days": ds_days,
                "days_text": ds_days_txt,
                "days_sev": ds_days_sev,
                "growth_gb_day": ds_growth,
                "growth_text": ds_growth_txt,
                "warn": ds_warn,
                "crit": ds_crit,
                "accessible": acc,
                "sev": dsev,
                "vol_id": vol_id,
                "vol_name": vol_name or "Unmatched / Local",
                "aggr_id": aggr_id,
                "aggr_name": aggr_name,
                "backed_by": backing,
                "proof": str(backing.get("proof") or backing.get("reason") or ""),
                "expand": ds_expand,
                "services": ds_services,
                "ad_dcs": ds_ad_dcs,
                "vm_count": len(ds_vms) if ds_vms else int(d.get("vms") or 0),
                "p1_count": sum(1 for v in ds_vms if v["pri"] == "P1"),
                "vms": ds_vms,
            }
            datastores_out.append(ds_obj)
            ds_by_id[ds_id] = ds_obj

            if acc is False:
                p1_alerts.append({
                    "id": "p1:dsi:%s" % ds_id, "pri": "P1", "site": ds_site,
                    "title": "%s INACCESSIBLE" % dname,
                    "desc": "%s · %d VMs (%d P1) affected" % (vol_name or vc_name, ds_obj["vm_count"], ds_obj["p1_count"]),
                    "age": "Active", "since": now,
                    "ad_impact": any(v["ad_dc"] for v in ds_vms),
                    "ad_dc": next((v["name"] for v in ds_vms if v["ad_dc"]), ""),
                    "share_ds": ds_id, "target_slide": 2, "item_type": "alert",
                })
            elif dsev == "crit":
                p1_alerts.append({
                    "id": "p1:ds:%s" % ds_id, "pri": "P1", "site": ds_site,
                    "title": "%s at %.0f%% (CRIT)" % (dname, used_pct),
                    "desc": "%s · %d VMs (%d P1) · %s" % (vol_name or vc_name, ds_obj["vm_count"], ds_obj["p1_count"], ds_obj["cap_text"]),
                    "age": "Active", "since": now,
                    "ad_impact": any(v["ad_dc"] for v in ds_vms),
                    "ad_dc": next((v["name"] for v in ds_vms if v["ad_dc"]), ""),
                    "share_ds": ds_id, "target_slide": 2, "item_type": "alert",
                })
            elif dsev == "warn":
                p2_alerts.append({
                    "id": "p2:ds:%s" % ds_id, "pri": "P2", "site": ds_site,
                    "title": "%s at %.0f%%" % (dname, used_pct),
                    "desc": "%s · >%.0f%% warn (%s)" % (vol_name or vc_name, ds_warn, ds_obj["cap_text"]),
                    "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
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
    ds_by_vol_key = {}
    for d in datastores_out:
        b = d.get("backed_by") or {}
        if b.get("matched"):
            b_cl = str(b.get("cluster") or "")
            b_svm = str(b.get("svm") or "")
            b_vol = str(b.get("volume") or "")
            b_lun = str(b.get("lun") or "").rsplit("/", 1)[-1]
            ds_by_vol_key[(b_cl, b_svm, b_vol, b_lun)] = d
            if not b_lun:
                ds_by_vol_key[(b_cl, b_svm, b_vol, "")] = d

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

    def _vol_expand_info(cl, svm, vname, lun_name, aggr_name, live_pct_map, stale_why=""):
        nal_v = nal_by_lun.get((cl, svm, vname, lun_name)) if lun_name else nal_by_vol.get((cl, svm, vname))
        if nal_v is None and not lun_name:
            # Check if a single LUN row exists for this volume in DB
            cand = [rv for (c2, s2, v2, _), rv in nal_by_lun.items() if c2 == cl and s2 == svm and v2 == vname]
            if len(cand) == 1:
                nal_v = cand[0]
        ag_p = live_pct_map.get((cl, aggr_name))
        if ag_p is None:
            nal_ag = nal_aggrs.get((cl, aggr_name))
            if isinstance(nal_ag, dict):
                ag_p = nal_ag.get("pct")
        if stale_why:
            return {"enabled": False, "href": "", "why": stale_why, "k": (nal_v or {}).get("k", ""), "full_text": (nal_v or {}).get("full_text", "")}, nal_v
        if ag_p is not None and float(ag_p) > aggr_max_pct:
            return {
                "enabled": False, "href": "",
                "why": "Aggregate %s at %.1f%% (> %g%% limit)" % (aggr_name, float(ag_p), aggr_max_pct),
                "k": (nal_v or {}).get("k", ""), "full_text": (nal_v or {}).get("full_text", ""),
            }, nal_v
        if isinstance(expand_meta, dict) and not expand_meta.get("on"):
            return {"enabled": False, "href": "", "why": expand_meta.get("why") or "Expand disabled", "k": (nal_v or {}).get("k", ""), "full_text": (nal_v or {}).get("full_text", "")}, nal_v
        if isinstance(nal_v, dict):
            xs = nal_v.get("x") or []
            if xs and isinstance(xs[0], dict) and xs[0].get("href"):
                return {"enabled": True, "href": xs[0]["href"], "why": "", "k": nal_v.get("k") or "", "full_text": nal_v.get("full_text") or ""}, nal_v
            return {"enabled": False, "href": "", "why": nal_v.get("off") or "Not offered for expansion", "k": nal_v.get("k") or "", "full_text": nal_v.get("full_text") or ""}, nal_v
        return {"enabled": False, "href": "", "why": nal_msg or "Volume not in latest NetApp DB run", "k": "", "full_text": ""}, None

    seen_aggrs = set()
    seen_vols = set()
    seen_sm = set()
    seen_nodes = set()
    seen_clusters_ver = set()
    live_snap_by_vol = {}

    if ontap_srcs:
        na_source = "live"
        for src_key, src in ontap_srcs:
            addr = str(src.get("name") or src_key)
            state = str(src.get("state") or "never")
            at = src.get("at")
            age_s = max(0.0, now - float(at)) if isinstance(at, (int, float)) else None
            fresh = _fresh_state(age_s, late_s, stale_s) if state == "ok" else "stale"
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
                p1_alerts.append({
                    "id": "p1:ontap:%s" % _slug(addr), "pri": "P1", "site": cl_site,
                    "title": "ONTAP %s unreachable" % _short(addr),
                    "desc": na_why, "age": "Active", "since": src.get("fail_since") or now,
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

            # Live HA nodes (enriched with DB partner/model/uptime if present)
            for n in live_nodes:
                nname = str(n.get("name") or "")
                seen_nodes.add((cl, nname))
                db_n = db_nodes_by_key.get((cl, nname)) or db_nodes_by_key.get(("", nname)) or {}
                nst = str(n.get("state") or db_n.get("state") or "unknown").strip()
                tk_txt, tk_ok, tk_bad = _takeover_info(n.get("takeover"), db_n.get("takeover"), db_n.get("st"))
                if fresh == "stale":
                    nsev = "unknown"
                elif nst.lower() != "up":
                    nsev = "crit"
                elif tk_bad:
                    nsev = "warn"
                else:
                    nsev = "ok"
                up_s = db_n.get("up_s")
                na_nodes_out.append({
                    "node": nname, "cluster": cl, "site": cl_site or _site_of_name(nname, site_pat, ""),
                    "partner": str(db_n.get("partner") or "—"),
                    "model": str(db_n.get("model") or ""),
                    "state": nst.capitalize() if nst else "Unknown",
                    "takeover": tk_txt, "takeover_ok": tk_ok,
                    "up_days": int(round(float(up_s) / 86400.0)) if isinstance(up_s, (int, float)) else None,
                    "sev": nsev,
                })

            for a in (snap.get("aggrs") or ()):
                if not isinstance(a, dict) or a.get("is_root") is True:
                    continue
                aname = str(a.get("name") or "")
                seen_aggrs.add((cl, aname))
                sz, used = a.get("size"), a.get("used")
                free_b = (sz - used) if (isinstance(sz, (int, float)) and isinstance(used, (int, float)) and sz > 0 and 0 <= used <= sz) else None
                pct = round(100.0 * float(used) / float(sz), 1) if (isinstance(sz, (int, float)) and sz > 0 and isinstance(used, (int, float)) and 0 <= used <= sz) else None
                asev = "unknown" if (fresh == "stale" or pct is None) else ("crit" if pct >= aggr_crit else ("warn" if pct >= aggr_warn else "ok"))
                db_ag = nal_aggrs.get((cl, aname)) or {}
                ag_g = db_ag.get("g")
                ag_days = db_ag.get("full")
                ag_d97 = db_ag.get("d97")
                ag_days_txt = _fmt_days(ag_days) if ag_days is not None else (db_ag.get("rate_why") or "—")
                ag_site = str(db_ag.get("site") or "") or cl_site or _site_of_name(aname, site_pat, "")
                aggrs_out.append({
                    "id": _slug("%s-%s" % (cl, aname), "aggr"),
                    "name": aname, "node": str(a.get("node") or cl), "cluster": cl, "site": ag_site,
                    "pct": pct, "cap_text": ("%s / %s" % (_fmt_tb(used), _fmt_tb(sz))) if pct is not None else "Not read",
                    "free_text": _fmt_tb(free_b) if free_b is not None else "Not read",
                    "size_text": _fmt_tb(sz) if isinstance(sz, (int, float)) and sz > 0 else "Not read",
                    "growth_gb_day": round(float(ag_g), 1) if isinstance(ag_g, (int, float)) else None,
                    "growth_text": _fmt_growth(ag_g),
                    "days": round(float(ag_days), 1) if isinstance(ag_days, (int, float)) else None,
                    "d97": round(float(ag_d97), 1) if isinstance(ag_d97, (int, float)) else None,
                    "days_text": ag_days_txt,
                    "expand_blocked": bool(pct is not None and pct > aggr_max_pct),
                    "warn": aggr_warn, "crit": aggr_crit, "expand_max_pct": aggr_max_pct, "sev": asev,
                })
                if asev == "crit":
                    p1_alerts.append({
                        "id": "p1:aggr:%s:%s" % (_slug(cl), _slug(aname)), "pri": "P1", "site": ag_site,
                        "title": "%s at %.0f%% (CRIT)" % (aname, pct),
                        "desc": "ONTAP %s · %s (crit %.0f%%)" % (cl, _fmt_tb(used) + " / " + _fmt_tb(sz), aggr_crit),
                        "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
                        "target_slide": 1, "item_type": "alert",
                    })
                elif asev == "warn":
                    p2_alerts.append({
                        "id": "p2:aggr:%s:%s" % (_slug(cl), _slug(aname)), "pri": "P2", "site": ag_site,
                        "title": "%s at %.0f%%" % (aname, pct),
                        "desc": "ONTAP %s · %s (warn %.0f%%)" % (cl, _fmt_tb(used) + " / " + _fmt_tb(sz), aggr_warn),
                        "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
                        "target_slide": 1, "item_type": "alert",
                    })
                elif pct is not None and pct >= max(70.0, aggr_warn - 10.0):
                    p3_alerts.append({
                        "id": "p3:aggr:%s:%s" % (_slug(cl), _slug(aname)), "pri": "P3", "site": ag_site,
                        "title": "%s capacity watch" % aname,
                        "desc": "%s · %.0f%% used (%s)" % (cl, pct, _fmt_tb(used) + " / " + _fmt_tb(sz)),
                        "age": "Watch", "since": now, "ad_impact": False, "ad_dc": "",
                        "target_slide": 1, "item_type": "alert",
                    })

            luns_by_vol = {}
            for l_item in (snap.get("luns") or ()):
                if isinstance(l_item, dict) and l_item.get("volume"):
                    luns_by_vol.setdefault((str(l_item.get("svm") or ""), str(l_item["volume"])), []).append(l_item)

            for v in (snap.get("volumes") or ()):
                if not isinstance(v, dict) or v.get("is_svm_root") is True or v.get("is_node_root") is True:
                    continue
                vname = str(v.get("name") or "")
                svm = str(v.get("svm") or "")
                ag_n = str(v.get("aggr") or "")
                sz, used = v.get("size"), v.get("used")
                snap_pct, snap_overflow, snap_note, snap_sev = _snap_reserve_info(v.get("snap_reserve"), v.get("snap_used"))
                live_snap_by_vol[(cl, svm, vname)] = (v.get("snap_reserve"), v.get("snap_used"), snap_pct, snap_overflow, snap_note, snap_sev)
                v_luns = luns_by_vol.get((svm, vname)) or []
                db_luns_for_vol = [rv for (c2, s2, v2, _), rv in nal_by_lun.items() if c2 == cl and s2 == svm and v2 == vname]
                # If live volume has multiple LUNs, emit one row per LUN; if live has no LUNs list but DB has multiple LUNs,
                # leave DB LUN rows un-suppressed so each LUN keeps its own runway and Expand choice.
                if len(v_luns) >= 1:
                    lun_entries = [(str(li.get("name") or "").rsplit("/", 1)[-1], li) for li in v_luns]
                elif len(db_luns_for_vol) > 1:
                    seen_vols.add((cl, svm, vname, ""))
                    continue
                else:
                    lun_entries = [("", None)]

                multi_lun = len(lun_entries) > 1
                for lun_name, l_item in lun_entries:
                    seen_vols.add((cl, svm, vname, lun_name))
                    row_sz = l_item.get("size") if (l_item and isinstance(l_item.get("size"), (int, float)) and l_item["size"] > 0) else sz
                    row_used = l_item.get("used") if (l_item and isinstance(l_item.get("used"), (int, float)) and l_item["used"] >= 0) else used
                    free_b = max(0, row_sz - row_used) if (isinstance(row_sz, (int, float)) and isinstance(row_used, (int, float)) and row_sz > 0) else None
                    pct = round(100.0 * float(row_used) / float(row_sz), 1) if (isinstance(row_sz, (int, float)) and row_sz > 0 and isinstance(row_used, (int, float)) and row_used >= 0) else None
                    vsev = "unknown" if (fresh == "stale" or pct is None) else ("crit" if (pct >= vol_crit or snap_overflow) else ("warn" if (pct >= vol_warn or snap_sev == "warn") else "ok"))
                    if str(v.get("state") or "") in ("offline", "restricted", "error"):
                        vsev = "crit"
                    if l_item and str(l_item.get("state") or "") in ("offline", "error"):
                        vsev = "crit"
                    linked_ds = ds_by_vol_key.get((cl, svm, vname, lun_name)) or (ds_by_vol_key.get((cl, svm, vname, "")) if not multi_lun else None)
                    exp_info, db_v = _vol_expand_info(cl, svm, vname, lun_name, ag_n, live_aggr_pct, stale_why=("ONTAP feed stale" if fresh != "ok" else ""))
                    if not lun_name and isinstance(db_v, dict) and db_v.get("lun"):
                        seen_vols.add((cl, svm, vname, str(db_v["lun"]).rsplit("/", 1)[-1]))
                    vid = _vol_id(cl, svm, vname, lun_name)
                    v_samples = _cap_samples(cap_hist, ("vol", src_key, svm, vname), ("vol", addr, svm, vname), ("vol", cl, svm, vname)) if not multi_lun else []
                    v_days, v_days_txt, v_days_sev, v_g, v_g_txt = _calc_runway(
                        v_samples, row_sz, free_b, max_days=cap_trend_days, anchor=at,
                        db_days=(db_v or {}).get("days"),
                        db_growth=(db_v or {}).get("g"),
                        db_rate_why=(db_v or {}).get("rate_why") or "",
                        days_warn=db_days_warn, days_crit=db_days_crit,
                    )
                    proto = "VMFS LUN" if (lun_name or v_luns or (linked_ds and (linked_ds.get("backed_by") or {}).get("is_san"))) else ("NFS" if (v.get("junction") or linked_ds) else "Volume")
                    v_site = str((db_v or {}).get("site") or "") or cl_site or _site_of_name(svm or vname, site_pat, "")
                    disp_name = ("%s/%s" % (vname, lun_name)) if (multi_lun and lun_name) else vname
                    vols_out.append({
                        "id": vid, "name": disp_name, "svm": svm, "node": cl, "cluster": cl, "site": v_site,
                        "aggr": ag_n, "aggr_id": _slug("%s-%s" % (cl, ag_n), "aggr") if ag_n else "",
                        "proto": proto, "lun": lun_name,
                        "pct": pct, "cap_text": ("%s / %s" % (_fmt_tb(row_used), _fmt_tb(row_sz))) if pct is not None else "Not read",
                        "free_text": _fmt_tb(free_b) if free_b is not None else "Not read",
                        "size_text": _fmt_tb(row_sz) if isinstance(row_sz, (int, float)) and row_sz > 0 else "Not read",
                        "growth_gb_day": v_g, "growth_text": v_g_txt,
                        "days": v_days, "days_text": v_days_txt, "days_sev": v_days_sev,
                        "warn": vol_warn, "crit": vol_crit,
                        "snap_reserve": v.get("snap_reserve"), "snap_used": v.get("snap_used"),
                        "snap_pct": snap_pct, "snap_overflow": snap_overflow, "snap_note": snap_note, "snap_sev": snap_sev,
                        "expand": exp_info,
                        "ds_id": linked_ds["id"] if linked_ds else "",
                        "ds_name": linked_ds["name"] if linked_ds else (str((db_v or {}).get("ds") or "—")),
                        "vm_count": linked_ds["vm_count"] if linked_ds else 0,
                        "p1_count": linked_ds["p1_count"] if linked_ds else 0,
                        "sev": vsev,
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
                if st_l == "broken_off":
                    sm_sev, sm_health = "crit", "Broken off"
                elif healthy is False:
                    sm_sev, sm_health = "crit", "Unhealthy"
                elif isinstance(lag_s, (int, float)) and lag_s > sm_crit_h * 3600.0:
                    sm_sev, sm_health = "crit", "Lagging (crit)"
                elif isinstance(lag_s, (int, float)) and lag_s > sm_warn_h * 3600.0:
                    sm_sev, sm_health = "warn", "Lagging"
                elif st_l in ("paused", "quiesced", "uninitialized", "out_of_sync"):
                    sm_sev, sm_health = "warn", st_l.replace("_", " ").capitalize()
                elif fresh == "stale" or healthy is not True:
                    sm_sev, sm_health = "unknown", "Not read"
                else:
                    sm_sev, sm_health = "ok", "Healthy"
                lag_txt = _fmt_dur(lag_s) if isinstance(lag_s, (int, float)) else "Unknown"
                sm_obj = {
                    "id": _slug("sm-%s-%s" % (cl, dst_p), "sm"),
                    "src": src_p, "dst": dst_p, "cluster": cl, "site": cl_site,
                    "lag_text": lag_txt, "lag_min": lag_min,
                    "limit_min": int(round(sm_warn_h * 60.0)),
                    "limit_text": "%gh" % sm_warn_h,
                    "state": st_s, "healthy": healthy, "health_label": sm_health, "sev": sm_sev,
                    "why": str(sm.get("why") or ""),
                }
                sm_out.append(sm_obj)
                if sm_sev in ("crit", "warn"):
                    is_p1 = sm_sev == "crit"
                    (p1_alerts if is_p1 else p2_alerts).append({
                        "id": "%s:sm:%s" % ("p1" if is_p1 else "p2", sm_obj["id"]),
                        "pri": "P1" if is_p1 else "P2", "site": cl_site,
                        "title": "SnapMirror %s %s (%s)" % (sm_health, lag_txt, dst_p.split(":")[-1] if ":" in dst_p else dst_p),
                        "desc": "%s → %s · %s" % (src_p, dst_p, sm_obj["why"] or st_s),
                        "age": lag_txt, "since": now, "ad_impact": False, "ad_dc": "",
                        "target_slide": 1, "item_type": "alert",
                    })

    # Merge any NetApp DB aggregates, volumes, SnapMirror, HA nodes, cluster versions not covered by live ONTAP
    st_map_rep = {"critical": "crit", "warning": "warn", "ok": "ok", "unknown": "unknown"}
    if isinstance(nal_shown, dict) and (nal_shown.get("aggrs") or nal_shown.get("volumes") or nal_parts):
        if na_source == "none":
            na_source = "report_db"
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
                "id": _slug("%s-%s" % (cl, aname), "aggr"),
                "name": aname, "node": str(a.get("node") or cl), "cluster": cl,
                "site": str(a.get("site") or "") or _site_of_name(cl, site_pat, ""),
                "pct": pct, "cap_text": ("%s free" % _fmt_tb(a.get("free"))) if isinstance(a.get("free"), (int, float)) else "Report DB",
                "free_text": _fmt_tb(a.get("free")) if isinstance(a.get("free"), (int, float)) else "Not read",
                "size_text": _fmt_tb(a.get("size")) if isinstance(a.get("size"), (int, float)) else "Not read",
                "growth_gb_day": round(float(a["g"]), 1) if isinstance(a.get("g"), (int, float)) else None,
                "growth_text": _fmt_growth(a.get("g")),
                "days": round(float(a["full"]), 1) if isinstance(a.get("full"), (int, float)) else None,
                "d97": round(float(a["d97"]), 1) if isinstance(a.get("d97"), (int, float)) else None,
                "days_text": _fmt_days(a.get("full")) if a.get("full") is not None else (a.get("rate_why") or "—"),
                "expand_blocked": bool(pct is not None and pct > aggr_max_pct),
                "warn": db_aggr_warn, "crit": db_aggr_crit, "expand_max_pct": aggr_max_pct, "sev": asev,
            })
        for v in (nal_shown.get("volumes") or ()):
            if not isinstance(v, dict):
                continue
            cl = str(v.get("c") or "")
            svm = str(v.get("svm") or "")
            vname = str(v.get("v") or "")
            lun_name = str(v.get("lun") or "").rsplit("/", 1)[-1]
            if (cl, svm, vname, lun_name) in seen_vols:
                continue
            seen_vols.add((cl, svm, vname, lun_name))
            pct = v.get("pct")
            days_v = round(float(v["days"]), 1) if isinstance(v.get("days"), (int, float)) else None
            d_sev = "crit" if (days_v is not None and days_v <= db_days_crit) else ("warn" if (days_v is not None and days_v <= db_days_warn) else "ok")
            pct_sev = "unknown" if pct is None else ("crit" if pct >= db_vol_crit else ("warn" if pct >= db_vol_warn else "ok"))
            rep_sev = st_map_rep.get(str(v.get("st") or "").lower(), "")
            if pct is None and rep_sev in ("", "unknown") and d_sev == "ok":
                vsev = "unknown"
            else:
                vsev = _worst_sev(pct_sev, d_sev, rep_sev) if rep_sev else _worst_sev(pct_sev, d_sev)
            linked_ds = ds_by_vol_key.get((cl, svm, vname, lun_name))
            if linked_ds is None and not lun_name:
                linked_ds = ds_by_vol_key.get((cl, svm, vname, ""))
            if linked_ds is None and v.get("ds"):
                ds_cands = [d for d in datastores_out if d["name"] == v.get("ds")]
                if len(ds_cands) == 1:
                    linked_ds = ds_cands[0]
            ag_n = str(v.get("aggr") or "")
            xs = v.get("x") or []
            exp_info = (
                {"enabled": True, "href": xs[0]["href"], "why": "", "k": v.get("k") or "", "full_text": v.get("full_text") or ""}
                if (xs and isinstance(xs[0], dict) and xs[0].get("href"))
                else {"enabled": False, "href": "", "why": v.get("off") or "Not offered for expansion", "k": v.get("k") or "", "full_text": v.get("full_text") or ""}
            )
            lsnap = live_snap_by_vol.get((cl, svm, vname))
            if lsnap:
                s_res, s_used, s_pct, s_ov, s_note, s_sev = lsnap
                if s_ov:
                    vsev = "crit"
                elif s_sev == "warn" and vsev == "ok":
                    vsev = "warn"
            else:
                s_res, s_used, s_pct, s_ov, s_note, s_sev = None, None, None, False, "Not read (DB only)", "unknown"
            vols_out.append({
                "id": _vol_id(cl, svm, vname, lun_name),
                "name": str(v.get("name") or (("%s/%s" % (vname, lun_name)) if lun_name else vname)),
                "svm": svm, "node": cl, "cluster": cl,
                "site": str(v.get("site") or "") or _site_of_name(cl or svm, site_pat, ""),
                "aggr": ag_n, "aggr_id": _slug("%s-%s" % (cl, ag_n), "aggr") if ag_n else "",
                "proto": "VMFS LUN" if lun_name else ("NFS" if (v.get("ds") or linked_ds) else "Volume"),
                "lun": lun_name,
                "pct": pct, "cap_text": ("%s / %s" % (_fmt_tb(v.get("used")), _fmt_tb(v.get("size")))) if isinstance(v.get("size"), (int, float)) else "Report DB",
                "free_text": _fmt_tb(v.get("free")) if isinstance(v.get("free"), (int, float)) else "Not read",
                "size_text": _fmt_tb(v.get("size")) if isinstance(v.get("size"), (int, float)) else "Not read",
                "growth_gb_day": round(float(v["g"]), 1) if isinstance(v.get("g"), (int, float)) else None,
                "growth_text": _fmt_growth(v.get("g")),
                "days": days_v,
                "days_text": _fmt_days(v.get("days")) if v.get("days") is not None else (v.get("rate_why") or "—"),
                "days_sev": d_sev,
                "warn": db_vol_warn, "crit": db_vol_crit,
                "snap_reserve": s_res, "snap_used": s_used, "snap_pct": s_pct, "snap_overflow": s_ov, "snap_note": s_note, "snap_sev": s_sev,
                "expand": exp_info,
                "ds_id": linked_ds["id"] if linked_ds else "", "ds_name": linked_ds["name"] if linked_ds else (str(v.get("ds") or "—")),
                "vm_count": linked_ds["vm_count"] if linked_ds else 0,
                "p1_count": linked_ds["p1_count"] if linked_ds else 0,
                "sev": vsev,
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
                sm_site = str(s.get("site") or "") or _site_of_name(sm_cl, site_pat, "")
                lag_txt = _fmt_dur(lag_s) if isinstance(lag_s, (int, float)) else "Unknown"
                sm_obj = {
                    "id": _slug("sm-db-%s-%s" % (sm_cl, sm_dst), "sm"),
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
                }
                sm_out.append(sm_obj)
                if sm_sev in ("crit", "warn"):
                    is_p1 = sm_sev == "crit"
                    (p1_alerts if is_p1 else p2_alerts).append({
                        "id": "%s:sm:%s" % ("p1" if is_p1 else "p2", sm_obj["id"]),
                        "pri": "P1" if is_p1 else "P2", "site": sm_site,
                        "title": "SnapMirror %s %s (%s)" % (sm_word, lag_txt, sm_dst.split(":")[-1] if ":" in sm_dst else sm_dst),
                        "desc": "%s → %s · %s" % (sm_obj["src"], sm_dst, sm_obj["why"] or sm_st_s),
                        "age": lag_txt, "since": now, "ad_impact": False, "ad_dc": "",
                        "target_slide": 1, "item_type": "alert",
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
                "sev": n_sev,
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
    na_disks_out = {
        "available": bool(disk_rows_out),
        "rows": disk_rows_out,
        "counts": db_disks_part.get("counts") or {"failed": sum(d["failed"] for d in disk_rows_out), "spares": sum(d["spares"] for d in disk_rows_out), "nodes": len(disk_rows_out)},
        "min_spares": int(nal_opts.get("min_spares", 2) or 2),
        "errors": list(db_disks_part.get("errors") or ()),
    }

    # NetApp EMS events from DB part (emergency / alert / error)
    db_ems_part = nal_parts.get("ems") if isinstance(nal_parts.get("ems"), dict) else {}
    ems_rows_out = []
    for er in (db_ems_part.get("rows") or ()):
        if not isinstance(er, dict):
            continue
        ems_rows_out.append({
            "t": str(er.get("t") or ""),
            "shown": str(er.get("shown") or er.get("t") or ""),
            "cluster": str(er.get("cluster") or ""),
            "node": str(er.get("node") or ""),
            "site": str(er.get("site") or "") or _site_of_name(er.get("cluster") or er.get("node"), site_pat, ""),
            "ev": str(er.get("ev") or ""),
            "n": int(er.get("n") or 1),
            "sev_label": str(er.get("sev") or "Error"),
            "sev": st_map_d.get(str(er.get("st") or ""), "warn"),
            "msg": str(er.get("msg") or ""),
        })
    ems_counts_raw = db_ems_part.get("counts") if isinstance(db_ems_part.get("counts"), dict) else {}
    na_ems_out = {
        "available": bool(db_ems_part),
        "rows": ems_rows_out,
        "counts": {
            "events": int(ems_counts_raw.get("events", sum(r["n"] for r in ems_rows_out)) or 0),
            "kinds": int(ems_counts_raw.get("kinds", len(ems_rows_out)) or 0),
            "left_out": int(ems_counts_raw.get("left_out", 0) or 0),
            "hours": float(ems_counts_raw.get("hours", nal_opts.get("ems_hours", 24)) or 24),
        },
        "errors": list(db_ems_part.get("errors") or ()),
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
    na_perf_out = {
        "available": bool(perf_rows_out),
        "rows": perf_rows_out,
        "counts": db_perf_part.get("counts") or {"all": len(perf_rows_out), "sample": ""},
        "lat_warn_ms": lat_w_ms, "lat_crit_ms": lat_c_ms,
        "top_n": int(nal_opts.get("perf_top", 10) or 10),
        "errors": list(db_perf_part.get("errors") or ()),
    }

    aggrs_out.sort(key=lambda a: -(a["pct"] if a["pct"] is not None else -1))
    vols_out.sort(key=lambda v: (0 if v["ds_id"] else 1, -(v["pct"] if v["pct"] is not None else -1), v["name"].lower()))
    sm_out.sort(key=lambda s: ({"crit": 0, "warn": 1, "unknown": 2, "ok": 3}.get(s["sev"], 4), -(s["lag_min"] if s["lag_min"] is not None else -1)))
    na_nodes_out.sort(key=lambda n: ({"crit": 0, "warn": 1, "unknown": 2, "ok": 3}.get(n["sev"], 4), n["node"].lower()))
    snap_overflow_cnt = sum(1 for v in vols_out if v.get("snap_overflow"))

    # Collect distinct sites across VI & NetApp for the site filter bar
    all_sites = sorted({
        s for s in (
            [h["site"] for h in all_hosts_flat]
            + [d["site"] for d in datastores_out]
            + [a["site"] for a in aggrs_out]
            + [v["site"] for v in vols_out]
        )
        if s and s != "VI"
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
            "hosts": [_short(hn) for hn in hottest_ds["hosts"]],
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
    ad_p1 = next((a for a in p1_alerts if a.get("ad_impact")), None)

    tiles_split = [
        {
            "id": "tile-p1", "color": "t-red", "label": "P1 ALERTS", "slide": 0, "pulse": len(p1_alerts) > 0,
            "faces": [
                {
                    "big": "%d P1" % len(p1_alerts),
                    "sub": ("%d host down · %d P2 warn · %d P3" % (len(down_hosts), len(p2_alerts), len(p3_alerts))),
                    "foot": ("AD impact: " + _short(ad_p1["ad_dc"])) if ad_p1 else ("All clear" if not p1_alerts else "Click to inspect"),
                },
                {
                    "big": _short(down_hosts[0]["name"]) if down_hosts else (p1_alerts[0]["title"][:16] if p1_alerts else "0 DOWN"),
                    "sub": ("%s · %d VMs · %s" % (down_hosts[0]["down_age"] or "DOWN", down_hosts[0]["vm_count"], down_hosts[0]["cluster"])) if down_hosts else (p1_alerts[0]["desc"][:48] if p1_alerts else "No critical VI/NetApp alerts"),
                    "foot": "Click to view VI",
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
                    "foot": "Click: Share to Teams",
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
            "p1": len(p1_alerts),
            "p2": len(p2_alerts),
            "p3": len(p3_alerts),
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
            "expand": expand_meta or (nal_shown.get("expand") if isinstance(nal_shown, dict) else {}) or {},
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
        reason = "ANCC Operations %s" % action.replace("_", " ")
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
