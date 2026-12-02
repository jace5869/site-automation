"""1.150.0: ANCC Operations (VI + NetApp) model and per-tile/alert feedback store.

Reads real live feeds from wall_live Collector (vCenters, clusters, hosts, datastores,
VMs, ONTAP aggregates/volumes/LUNs/SnapMirror), SolarWinds fleet snapshot (host status,
unmanaged windows, service/priority tags, AD DC identification), wall_model conditions,
and NetApp report DB fallback. Standard library only.
"""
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
VALID_ITEM_TYPES = ("tile", "alert", "host", "datastore", "netapp", "page")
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


def _sample_24h(samples, now, points=12):
    """Downsample (ts, val) history over the last 24h into <= points numeric values."""
    if not samples:
        return []
    cutoff = float(now) - 86400.0
    valid = []
    for item in samples:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            t, v = item[0], item[1]
            if isinstance(t, (int, float)) and isinstance(v, (int, float)) and math.isfinite(v) and t >= cutoff:
                valid.append((float(t), round(float(v), 1)))
        elif isinstance(item, (int, float)) and math.isfinite(item):
            valid.append((float(now), round(float(item), 1)))
    if not valid:
        return []
    valid.sort(key=lambda x: x[0])
    vals = [v for _, v in valid]
    if len(vals) <= points:
        return vals
    step = float(len(vals) - 1) / float(points - 1)
    return [vals[int(round(i * step))] for i in range(points)]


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
            # wall_fleet.ROW: the compact row holds status and identity, node_meta holds the Orion window.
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
            n = dict(meta, caption=n[1], ip=n[2], status={"d": "down", "m": "unmanaged"}.get(n[3], n[3]),
                     since=n[6], groups=groups)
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
):
    """Build the unified ANCC Operations (VI + NetApp) model shared by Split and Grid layouts."""
    now = float(now if now is not None else time.time())
    opts = opts if isinstance(opts, dict) else {}
    late_s = int(opts.get("late", 180))
    stale_s = int(opts.get("stale", 600))
    ds_warn = float(opts.get("ds_warn", 85))
    ds_crit = float(opts.get("ds_crit", 95))
    aggr_warn = float(opts.get("aggr_warn", 85))
    aggr_crit = float(opts.get("aggr_crit", 97))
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

    sw_by_key, fleet_dcs = _build_fleet_lookup(fleet_snap, opts)
    dc_names = set(fleet_dcs)
    for d in (ad_dcs or ()):
        ds = str(d or "").strip().lower()
        if ds:
            dc_names.add(ds)
            dc_names.add(_short(ds))

    # Collect ONTAP live data via ops_match if available
    if ops_match is not None:
        on_vols, on_luns, on_lifs, live_aggr_pct, on_status = ops_match.collect_ontap_from_view(view)
    else:
        on_vols, on_luns, on_lifs, live_aggr_pct, on_status = None, None, None, {}, {"configured": False, "any_ok": False, "unread": []}

    # Build report-DB fallback lookup for NetApp datastores -> volumes
    nal_ds_map = {}
    if isinstance(nal_shown, dict):
        for rv in nal_shown.get("volumes") or ():
            if isinstance(rv, dict) and rv.get("ds"):
                nal_ds_map[str(rv["ds"])] = rv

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
                    "id": "p1:cert:%s" % vc_id, "pri": "P1",
                    "title": "%s SSL Cert: %dd left" % (_short(vc_name), cert_days),
                    "desc": "%s · %s" % (vc_name, cert_note),
                    "age": "%dd" % cert_days, "since": now, "ad_impact": False, "ad_dc": "",
                    "target_slide": 0, "item_type": "alert",
                })
            elif cert_state == "warn":
                p2_alerts.append({
                    "id": "p2:cert:%s" % vc_id, "pri": "P2",
                    "title": "%s SSL Cert: %dd left" % (_short(vc_name), cert_days),
                    "desc": "%s · %s" % (vc_name, cert_note),
                    "age": "%dd" % cert_days, "since": now, "ad_impact": False, "ad_dc": "",
                    "target_slide": 0, "item_type": "alert",
                })
            if svc_state == "crit":
                p1_alerts.append({
                    "id": "p1:vcsvc:%s" % vc_id, "pri": "P1",
                    "title": "%s Services Critical (%s)" % (_short(vc_name), svc_health),
                    "desc": "%s · %s" % (vc_name, svc_note),
                    "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
                    "target_slide": 0, "item_type": "alert",
                })
            elif svc_state == "warn":
                p2_alerts.append({
                    "id": "p2:vcsvc:%s" % vc_id, "pri": "P2",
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
                cl_meta[str(c_item.get("datacenter") or ""), str(c_item["name"])] = c_item

        # Build host rows grouped by cluster
        clusters_map = {}
        for h in (snap.get("hosts") or ()):
            if not isinstance(h, dict) or not h.get("name"):
                continue
            hname = str(h["name"])
            hshort = _short(hname)
            hid = "%s:%s" % (vc_id, quote(hname.casefold(), safe=""))
            cl_name = str(h.get("cluster") or "(standalone)")
            dc_name = str(h.get("datacenter") or "")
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
                sw_status = "Down" if st_str in ("down", "2") else "Managed"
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
            cpu_24h = _sample_24h(cpu_hist, now, 12)
            mem_24h = _sample_24h(mem_hist, now, 12)
            if not cpu_24h and cpu_val is not None:
                cpu_24h = [cpu_val, cpu_val]
            if not mem_24h and mem_val is not None:
                mem_24h = [mem_val, mem_val]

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
                            host_alarms.append({"name": aname, "sev": asev, "age": _fmt_dur(age_s) or "Active"})
                for c in conds_by_host.get(hname, ()):
                    if c.get("kind") == "maint":
                        continue
                    t_str = _clean(c.get("t") or c.get("kind") or "Host condition", 120)
                    csev = "crit" if c.get("sev") == "crit" else "warn"
                    if not any(t_str.lower() in a["name"].lower() for a in host_alarms):
                        c_start = c.get("start")
                        c_age = _fmt_dur(max(0.0, now - float(c_start))) if isinstance(c_start, (int, float)) else "Active"
                        host_alarms.append({"name": t_str, "sev": csev, "age": c_age})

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
            host_obj = {
                "id": hid,
                "name": hname,
                "short": hshort,
                "vc": vc_name,
                "vc_id": vc_id,
                "cluster": cl_name,
                "site": site_lbl,
                "ip": ip_str,
                "version": str(h.get("version") or "ESXi"),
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
                "vm_count": vm_cnt,
                "vms": host_vms_out[:40],
                "snaps": snaps,
                "unmanaged": unmanaged,
                "sw_status": sw_status,
                "alarms": host_alarms,
                "ad_impact": ad_impact,
                "ad_dc": ad_dc_name,
            }
            all_hosts_flat.append(host_obj)
            clusters_map.setdefault((dc_name, cl_name), []).append(host_obj)

            # Generate priority alerts for this host
            if maint:
                # Maintenance = grey planned, NEVER P1 or P2 alarm!
                p3_alerts.append({
                    "id": "p3:maint:%s" % hid,
                    "pri": "P3",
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
                        "title": "%s: %s" % (hshort, ha["name"]),
                        "desc": "%s/%s · Host alarm" % (_short(vc_name), cl_name),
                        "age": ha["age"], "since": now,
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
                        "id": "p2:load:%s" % hid, "pri": "P2",
                        "title": "%s %s" % (hshort, " / ".join(parts)),
                        "desc": "%s · High host utilization" % cl_name,
                        "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
                        "target_slide": 0, "item_type": "alert",
                    })
                if snaps["count"] > 0:
                    if snaps["sev"] in ("warn", "crit"):
                        p2_alerts.append({
                            "id": "p2:snap:%s" % hid, "pri": "P2",
                            "title": "%s Snapshots (%dd / %.0f GB)" % (hshort, snaps["oldest_days"], snaps["size_gb"]),
                            "desc": "%d snapshot(s) exceeding policy threshold" % snaps["count"],
                            "age": "%dd" % snaps["oldest_days"], "since": now, "ad_impact": False, "ad_dc": "",
                            "target_slide": 0, "item_type": "alert",
                        })
                    else:
                        p3_alerts.append({
                            "id": "p3:snap:%s" % hid, "pri": "P3",
                            "title": "%s snapshot watch" % hshort,
                            "desc": "%d snap · %dd / %.0f GB" % (snaps["count"], snaps["oldest_days"], snaps["size_gb"]),
                            "age": "%dd" % snaps["oldest_days"], "since": now, "ad_impact": False, "ad_dc": "",
                            "target_slide": 0, "item_type": "alert",
                        })
                if unmanaged:
                    if unmanaged["flagged"]:
                        p2_alerts.append({
                            "id": "p2:unmg:%s" % hid, "pri": "P2",
                            "title": "%s Unmanaged >%gh FLAG" % (hshort, unmanage_flag_hours),
                            "desc": "%s · %s" % (unmanaged["left_text"], unmanaged["reason"]),
                            "age": "%.0fh" % unmanaged["elapsed_hrs"], "since": unmanaged["since"] or now,
                            "ad_impact": False, "ad_dc": "", "target_slide": 0, "item_type": "alert",
                        })
                    else:
                        p3_alerts.append({
                            "id": "p3:unmg:%s" % hid, "pri": "P3",
                            "title": "%s unmanaged (active window)" % hshort,
                            "desc": "%s (%s)" % (unmanaged["left_text"], unmanaged["reason"]),
                            "age": _fmt_dur(unmanaged["elapsed_hrs"] * 3600.0) or "Active", "since": unmanaged["since"] or now,
                            "ad_impact": False, "ad_dc": "", "target_slide": 0, "item_type": "alert",
                        })

        clusters_out = []
        for dc_name, cl_name in sorted(clusters_map):
            cl_hosts = sorted(clusters_map[dc_name, cl_name], key=lambda x: x["name"].lower())
            cm = cl_meta.get((dc_name, cl_name)) or {}
            is_vsan = bool(cm.get("vsan")) or any("vsan" in str(d.get("type") or "").lower() for d in raw_dss if any(h["name"] in (d.get("hosts") or ()) for h in cl_hosts))
            clusters_out.append({
                "id": "%s:%s:%s" % (vc_id, quote(dc_name, safe=""), quote(cl_name, safe="")),
                "name": cl_name,
                "datacenter": dc_name,
                "vc": vc_name,
                "vc_id": vc_id,
                "vsan": is_vsan,
                "ha": bool(cm.get("ha", True)),
                "hosts": cl_hosts,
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
            if backing.get("matched"):
                cl_b = backing.get("cluster") or ""
                v_b = backing.get("volume") or ""
                vol_name = ("%s:%s" % (cl_b, v_b)) if cl_b else v_b
                vol_id = _slug("%s-%s-%s" % (cl_b, backing.get("svm") or "", v_b), "vol")
            elif dname in nal_ds_map:
                rv = nal_ds_map[dname]
                cl_b = str(rv.get("c") or "")
                v_b = str(rv.get("v") or "")
                vol_name = ("%s:%s" % (cl_b, v_b)) if cl_b else v_b
                vol_id = _slug("%s-%s-%s" % (cl_b, rv.get("svm") or "", v_b), "vol")
                backing = {"matched": True, "cluster": cl_b, "svm": rv.get("svm") or "", "volume": v_b, "aggr": rv.get("aggr") or "", "source": "report_db"}

            ds_vms = []
            for vname in (d.get("vm_names") or ()):
                v = vm_by_name.get(vname)
                if not v:
                    continue
                vshort = _short(vname)
                vsw = sw_by_key.get(vname.lower()) or sw_by_key.get(vshort.lower())
                is_dc = vname.lower() in dc_names or vshort.lower() in dc_names or bool(vsw and vsw.get("is_dc"))
                vh = _short(v.get("host") or "")
                h_down = any(h["short"] == vh and h["state"] == "down" for h in all_hosts_flat)
                locked, pow_lbl = _vm_locked_info(v, host_down=h_down)
                ds_vms.append({
                    "name": vname,
                    "short": vshort,
                    "svc": str(v.get("svc") or (vsw["service"] if vsw and vsw.get("service") else "") or ("Active Directory" if is_dc else "VMware Workload")),
                    "pri": str(v.get("pri") or ("P1" if is_dc else _pri_label(vsw["pri"] if vsw else 3))),
                    "power": pow_lbl,
                    "locked": locked,
                    "host": vh or "—",
                    "ad_dc": is_dc,
                })
            ds_vms.sort(key=lambda x: ({"P1": 0, "P2": 1, "P3": 2}.get(x["pri"], 3), x["name"].lower()))

            ds_obj = {
                "id": ds_id,
                "name": dname,
                "vc": vc_name,
                "vc_id": vc_id,
                "type": str(d.get("type") or "—"),
                "used_pct": used_pct,
                "used_tb": round(float(used) / TB, 1) if used is not None else None,
                "total_tb": round(float(cap) / TB, 1) if isinstance(cap, (int, float)) and cap > 0 else None,
                "cap_text": ("%s / %s" % (_fmt_tb(used), _fmt_tb(cap))) if used is not None else "Not read",
                "free_text": _fmt_tb(free) if isinstance(free, (int, float)) else "Not read",
                "warn": ds_warn,
                "crit": ds_crit,
                "accessible": acc,
                "sev": dsev,
                "vol_id": vol_id,
                "vol_name": vol_name or "Unmatched / Local",
                "backed_by": backing,
                "vm_count": len(ds_vms) if ds_vms else int(d.get("vms") or 0),
                "p1_count": sum(1 for v in ds_vms if v["pri"] == "P1"),
                "vms": ds_vms,
            }
            datastores_out.append(ds_obj)
            ds_by_id[ds_id] = ds_obj

            if acc is False:
                p1_alerts.append({
                    "id": "p1:dsi:%s" % ds_id, "pri": "P1",
                    "title": "%s INACCESSIBLE" % dname,
                    "desc": "%s · %d VMs (%d P1) affected" % (vol_name or vc_name, ds_obj["vm_count"], ds_obj["p1_count"]),
                    "age": "Active", "since": now,
                    "ad_impact": any(v["ad_dc"] for v in ds_vms),
                    "ad_dc": next((v["name"] for v in ds_vms if v["ad_dc"]), ""),
                    "share_ds": ds_id, "target_slide": 2, "item_type": "alert",
                })
            elif dsev == "crit":
                p1_alerts.append({
                    "id": "p1:ds:%s" % ds_id, "pri": "P1",
                    "title": "%s at %.0f%% (CRIT)" % (dname, used_pct),
                    "desc": "%s · %d VMs (%d P1) · %s" % (vol_name or vc_name, ds_obj["vm_count"], ds_obj["p1_count"], ds_obj["cap_text"]),
                    "age": "Active", "since": now,
                    "ad_impact": any(v["ad_dc"] for v in ds_vms),
                    "ad_dc": next((v["name"] for v in ds_vms if v["ad_dc"]), ""),
                    "share_ds": ds_id, "target_slide": 2, "item_type": "alert",
                })
            elif dsev == "warn":
                p2_alerts.append({
                    "id": "p2:ds:%s" % ds_id, "pri": "P2",
                    "title": "%s at %.0f%%" % (dname, used_pct),
                    "desc": "%s · >%.0f%% warn (%s)" % (vol_name or vc_name, ds_warn, ds_obj["cap_text"]),
                    "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
                    "share_ds": ds_id, "target_slide": 2, "item_type": "alert",
                })

    datastores_out.sort(key=lambda d: ({"crit": 0, "warn": 1, "unknown": 2, "ok": 3}.get(d["sev"], 4), -(d["used_pct"] if d["used_pct"] is not None else -1), d["name"].lower()))

    # NetApp Aggregates, Volumes, SnapMirror (live ONTAP preferred, report DB fallback)
    aggrs_out, vols_out, sm_out = [], [], []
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
            ds_by_vol_key[(str(b.get("cluster") or ""), str(b.get("svm") or ""), str(b.get("volume") or ""))] = d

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
            if state != "ok" or not snap:
                na_why = why or "ONTAP %s not read" % addr
                p1_alerts.append({
                    "id": "p1:ontap:%s" % _slug(addr), "pri": "P1",
                    "title": "ONTAP %s unreachable" % _short(addr),
                    "desc": na_why, "age": "Active", "since": src.get("fail_since") or now,
                    "ad_impact": False, "ad_dc": "", "target_slide": 1, "item_type": "alert",
                })
                continue
            for a in (snap.get("aggrs") or ()):
                if not isinstance(a, dict) or a.get("is_root") is True:
                    continue
                aname = str(a.get("name") or "")
                sz, used = a.get("size"), a.get("used")
                pct = round(100.0 * float(used) / float(sz), 1) if (isinstance(sz, (int, float)) and sz > 0 and isinstance(used, (int, float)) and 0 <= used <= sz) else None
                asev = "unknown" if (fresh == "stale" or pct is None) else ("crit" if pct >= aggr_crit else ("warn" if pct >= aggr_warn else "ok"))
                aggrs_out.append({
                    "id": _slug("%s-%s" % (cl, aname), "aggr"),
                    "name": aname, "node": str(a.get("node") or cl), "cluster": cl,
                    "pct": pct, "cap_text": ("%s / %s" % (_fmt_tb(used), _fmt_tb(sz))) if pct is not None else "Not read",
                    "warn": aggr_warn, "crit": aggr_crit, "sev": asev,
                })
                if asev == "crit":
                    p1_alerts.append({
                        "id": "p1:aggr:%s:%s" % (_slug(cl), _slug(aname)), "pri": "P1",
                        "title": "%s at %.0f%% (CRIT)" % (aname, pct),
                        "desc": "ONTAP %s · %s (crit %.0f%%)" % (cl, _fmt_tb(used) + " / " + _fmt_tb(sz), aggr_crit),
                        "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
                        "target_slide": 1, "item_type": "alert",
                    })
                elif asev == "warn":
                    p2_alerts.append({
                        "id": "p2:aggr:%s:%s" % (_slug(cl), _slug(aname)), "pri": "P2",
                        "title": "%s at %.0f%%" % (aname, pct),
                        "desc": "ONTAP %s · %s (warn %.0f%%)" % (cl, _fmt_tb(used) + " / " + _fmt_tb(sz), aggr_warn),
                        "age": "Active", "since": now, "ad_impact": False, "ad_dc": "",
                        "target_slide": 1, "item_type": "alert",
                    })
                elif pct is not None and pct >= max(70.0, aggr_warn - 10.0):
                    p3_alerts.append({
                        "id": "p3:aggr:%s:%s" % (_slug(cl), _slug(aname)), "pri": "P3",
                        "title": "%s capacity watch" % aname,
                        "desc": "%s · %.0f%% used (%s)" % (cl, pct, _fmt_tb(used) + " / " + _fmt_tb(sz)),
                        "age": "Watch", "since": now, "ad_impact": False, "ad_dc": "",
                        "target_slide": 1, "item_type": "alert",
                    })

            for v in (snap.get("volumes") or ()):
                if not isinstance(v, dict) or v.get("is_svm_root") is True or v.get("is_node_root") is True:
                    continue
                vname = str(v.get("name") or "")
                svm = str(v.get("svm") or "")
                sz, used = v.get("size"), v.get("used")
                pct = round(100.0 * float(used) / float(sz), 1) if (isinstance(sz, (int, float)) and sz > 0 and isinstance(used, (int, float)) and 0 <= used <= sz) else None
                vsev = "unknown" if (fresh == "stale" or pct is None) else ("crit" if pct >= ds_crit else ("warn" if pct >= ds_warn else "ok"))
                if str(v.get("state") or "") in ("offline", "restricted", "error"):
                    vsev = "crit"
                linked_ds = ds_by_vol_key.get((cl, svm, vname))
                vid = _slug("%s-%s-%s" % (cl, svm, vname), "vol")
                vols_out.append({
                    "id": vid, "name": vname, "svm": svm, "node": cl, "cluster": cl,
                    "aggr": str(v.get("aggr") or ""),
                    "pct": pct, "cap_text": ("%s / %s" % (_fmt_tb(used), _fmt_tb(sz))) if pct is not None else "Not read",
                    "ds_id": linked_ds["id"] if linked_ds else "",
                    "ds_name": linked_ds["name"] if linked_ds else "—",
                    "vm_count": linked_ds["vm_count"] if linked_ds else 0,
                    "p1_count": linked_ds["p1_count"] if linked_ds else 0,
                    "sev": vsev,
                })

            for sm in (snap.get("snapmirror") or ()):
                if not isinstance(sm, dict):
                    continue
                src_p = str(sm.get("src") or "")
                dst_p = str(sm.get("dst") or "")
                lag_s = sm.get("lag_s")
                lag_min = round(float(lag_s) / 60.0, 1) if isinstance(lag_s, (int, float)) and lag_s >= 0 else None
                healthy = sm.get("healthy")
                st_s = str(sm.get("state") or "Unknown")
                if healthy is False or st_s.lower().replace("-", "_") == "broken_off":
                    sm_sev = "crit"
                elif lag_s is not None and lag_s > sm_crit_h * 3600.0:
                    sm_sev = "crit"
                elif lag_s is not None and lag_s > sm_warn_h * 3600.0:
                    sm_sev = "warn"
                elif fresh == "stale":
                    sm_sev = "unknown"
                else:
                    sm_sev = "ok"
                lag_txt = _fmt_dur(lag_s) if isinstance(lag_s, (int, float)) else "Unknown"
                sm_obj = {
                    "id": _slug("sm-%s-%s" % (cl, dst_p), "sm"),
                    "src": src_p, "dst": dst_p, "cluster": cl,
                    "lag_text": lag_txt, "lag_min": lag_min,
                    "limit_min": int(round(sm_warn_h * 60.0)),
                    "state": st_s, "healthy": healthy, "sev": sm_sev,
                    "why": str(sm.get("why") or ""),
                }
                sm_out.append(sm_obj)
                if sm_sev in ("crit", "warn"):
                    is_p1 = sm_sev == "crit"
                    (p1_alerts if is_p1 else p2_alerts).append({
                        "id": "%s:sm:%s" % ("p1" if is_p1 else "p2", sm_obj["id"]),
                        "pri": "P1" if is_p1 else "P2",
                        "title": "SnapMirror Lag %s (%s)" % (lag_txt, dst_p.split(":")[-1] if ":" in dst_p else dst_p),
                        "desc": "%s → %s · %s" % (src_p, dst_p, sm_obj["why"] or st_s),
                        "age": lag_txt, "since": now, "ad_impact": False, "ad_dc": "",
                        "target_slide": 1, "item_type": "alert",
                    })
    elif isinstance(nal_shown, dict) and (nal_shown.get("aggrs") or nal_shown.get("volumes")):
        na_source = "report_db"
        for a in (nal_shown.get("aggrs") or ()):
            if not isinstance(a, dict):
                continue
            pct = a.get("pct")
            asev = "unknown" if pct is None else ("crit" if pct >= aggr_crit else ("warn" if pct >= aggr_warn else "ok"))
            aggrs_out.append({
                "id": _slug("db-%s-%s" % (a.get("c") or "", a.get("a") or ""), "aggr"),
                "name": str(a.get("a") or ""), "node": str(a.get("c") or ""), "cluster": str(a.get("c") or ""),
                "pct": pct, "cap_text": str(a.get("free") or "Report DB"),
                "warn": aggr_warn, "crit": aggr_crit, "sev": asev,
            })
        for v in (nal_shown.get("volumes") or ()):
            if not isinstance(v, dict):
                continue
            pct = v.get("pct")
            vsev = "unknown" if pct is None else ("crit" if pct >= ds_crit else ("warn" if pct >= ds_warn else "ok"))
            cl = str(v.get("c") or "")
            svm = str(v.get("svm") or "")
            vname = str(v.get("v") or "")
            linked_ds = ds_by_vol_key.get((cl, svm, vname)) or next((d for d in datastores_out if d["name"] == v.get("ds")), None)
            vols_out.append({
                "id": _slug("db-%s-%s-%s" % (cl, svm, vname), "vol"),
                "name": vname, "svm": svm, "node": cl, "cluster": cl, "aggr": str(v.get("aggr") or ""),
                "pct": pct, "cap_text": str(v.get("size") or "Report DB"),
                "ds_id": linked_ds["id"] if linked_ds else "", "ds_name": linked_ds["name"] if linked_ds else (str(v.get("ds") or "—")),
                "vm_count": linked_ds["vm_count"] if linked_ds else 0,
                "p1_count": linked_ds["p1_count"] if linked_ds else 0,
                "sev": vsev,
            })
    else:
        na_why = "NetApp ONTAP live feed and report DB not configured."

    aggrs_out.sort(key=lambda a: -(a["pct"] if a["pct"] is not None else -1))
    vols_out.sort(key=lambda v: (0 if v["ds_id"] else 1, -(v["pct"] if v["pct"] is not None else -1), v["name"].lower()))
    sm_out.sort(key=lambda s: ({"crit": 0, "warn": 1, "unknown": 2, "ok": 3}.get(s["sev"], 4), -(s["lag_min"] if s["lag_min"] is not None else -1)))

    # SolarWinds fleet feed summary
    if isinstance(fleet_snap, dict):
        f_at = fleet_snap.get("at")
        f_age = max(0.0, now - float(f_at)) if isinstance(f_at, (int, float)) else None
        feeds_out.append({
            "key": "sw:fleet", "kind": "solarwinds", "name": "SolarWinds",
            "state": "ok" if f_at else "never",
            "fresh": _fresh_state(f_age, late_s, stale_s) if f_at else "stale",
            "age_s": round(f_age, 1) if f_age is not None else None,
            "age_text": _fmt_dur(f_age) + " ago" if f_age is not None else "Not read",
            "as_of": _fmt_utc(f_at, zone), "why": str(fleet_snap.get("why") or ""),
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
            "hosts_total": total_hosts,
            "hosts_online": len(online_hosts),
            "hosts_down": len(down_hosts),
            "hosts_maint": len(maint_hosts),
            "hosts_unmanaged": len(unmg_hosts),
            "hosts_unmanaged_flagged": len(unmg_flagged),
            "p1": len(p1_alerts),
            "p2": len(p2_alerts),
            "p3": len(p3_alerts),
            "datastores": len(datastores_out),
        },
        "vcenters": vcenters_out,
        "datastores": datastores_out,
        "netapp": {
            "configured": na_source != "none",
            "source": na_source,
            "why": na_why,
            "aggregates": aggrs_out,
            "volumes": vols_out,
            "snapmirror": sm_out,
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
        layout = str(layout or "split").strip().lower()
        if layout not in ("split", "grid"):
            layout = "split"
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
