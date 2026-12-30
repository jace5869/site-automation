# -*- coding: utf-8 -*-
"""Live portal reader for the VI & NetApp Right-sizing tab (/api/ops/rightsize).

Reads per-VM answers from the report database table vm_rightsize_result on every call
(no static snapshot), enriches with live center/cluster/service info from the ops model,
and applies portal_wall_exclude plus Hide / Ignore / never-hide (show exception) choices.
"""
from __future__ import absolute_import, division, print_function

import datetime as dt
import os
import time
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

try:
    import site_vm_rightsize_db as rs_db
    if not hasattr(rs_db, "STALE_HOURS"):
        raise ImportError("shadowed by library module")
except ImportError:
    import importlib.util as _ilu
    _MOD_FILE = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "vmware_vm", "module_utils", "site_vm_rightsize_db.py"))
    if os.path.isfile(_MOD_FILE):
        _sp = _ilu.spec_from_file_location("_site_vm_rightsize_db_util", _MOD_FILE)
        rs_db = _ilu.module_from_spec(_sp)
        _sp.loader.exec_module(rs_db)
    else:
        raise

try:
    import wall_model
except ImportError:
    wall_model = None

EMPTY_MESSAGE = 'No right-sizing results yet. Run "VM - right-sizing report" with a Report database credential.'
UNCONFIGURED_MESSAGE = 'Report database is not configured. Configure portal_report_db and run "VM - right-sizing report".'
ERROR_MESSAGE = "Could not read right-sizing results from the report database."


def _tz(name):
    if name:
        try:
            return ZoneInfo(str(name))
        except Exception:
            pass
    return dt.timezone.utc


def _fmt_age(seconds):
    sec = max(0, int(round(seconds)))
    if sec < 60:
        return "just now"
    mins = sec // 60
    if mins < 60:
        return "%d min ago" % mins
    hrs = mins // 60
    rem_m = mins % 60
    if hrs < 48:
        return ("%d h %d min ago" % (hrs, rem_m)) if rem_m and hrs < 6 else ("%d h ago" % hrs)
    days = hrs // 24
    rem_h = hrs % 24
    return ("%d d %d h ago" % (days, rem_h)) if rem_h else ("%d d ago" % days)


def _fmt_run_time(ts_utc, zone_name):
    tz = _tz(zone_name)
    local = ts_utc.replace(tzinfo=dt.timezone.utc).astimezone(tz)
    return local.strftime("%a %d %b %H:%M %Z").strip()


def _live_index(live_doc):
    """Build lightweight lookups for center, cluster load, service, priority, host_id, and vm_ref."""
    clusters = {}
    vms_by_moref = {}
    if not isinstance(live_doc, dict):
        return clusters, vms_by_moref

    vm_meta = live_doc.get("vmware") or {}
    for cl in (vm_meta.get("clusters") or ()):
        if not isinstance(cl, dict):
            continue
        cname = str(cl.get("name") or "")
        vc = str(cl.get("vc") or "")
        info = {
            "site": str(cl.get("site") or ""),
            "cpu_avg": cl.get("cpu_avg"),
            "mem_avg": cl.get("mem_avg"),
            "vc": vc,
            "name": cname,
        }
        if cname:
            clusters[(vc.lower(), cname.lower())] = info

    for vc_obj in (live_doc.get("vcenters") or ()):
        if not isinstance(vc_obj, dict):
            continue
        vc_id = str(vc_obj.get("id") or "")
        vc_name = str(vc_obj.get("name") or "")
        vc_short = str(vc_obj.get("short") or vc_name.split(".")[0])
        vc_site = str(vc_obj.get("site") or "")
        for cl in (vc_obj.get("clusters") or ()):
            if not isinstance(cl, dict):
                continue
            cl_name = str(cl.get("name") or "")
            cl_key = (vc_name.lower(), cl_name.lower())
            cl_info = clusters.get(cl_key)
            if cl_info is None and cl_name:
                cl_info = {"site": vc_site, "cpu_avg": None, "mem_avg": None, "vc": vc_name, "name": cl_name}
                clusters[cl_key] = cl_info
            for h in (cl.get("hosts") or ()):
                if not isinstance(h, dict):
                    continue
                hid = str(h.get("id") or "")
                hname = str(h.get("name") or "")
                hshort = str(h.get("short") or hname.split(".")[0])
                hsite = str(h.get("site") or (cl_info["site"] if cl_info else vc_site))
                for v in (h.get("vms") or ()):
                    if not isinstance(v, dict):
                        continue
                    vid = str(v.get("id") or "")
                    vm_ref = (vc_id + ":" + quote(vid, safe="")) if (vc_id and vid) else ""
                    meta = {
                        "site": hsite,
                        "svc": str(v.get("svc") or ""),
                        "pri": str(v.get("pri") or ""),
                        "host_id": hid,
                        "host_short": hshort,
                        "vm_ref": vm_ref,
                        "vc_short": vc_short,
                        "power": str(v.get("power") or ""),
                    }
                    if vc_name and vid:
                        vms_by_moref[(vc_name.lower(), vid)] = meta
    return clusters, vms_by_moref


def _canonical_vm_ref(ref):
    # Only the last colon separates the VM id from a vCenter that may include a port.
    vc, sep, vm = ref.rpartition(":")
    return unquote(vc).casefold() + sep + vm


def _resolve_hide(rec, vm_ref, hide_choices, today):
    """Return ('', ''), ('hide', reason), ('ignore', reason), or ('show', reason) respecting exceptions."""
    if not isinstance(hide_choices, dict):
        return "", ""
    entries = hide_choices.get("entries") or ()
    rules = hide_choices.get("rules") or ()
    if not entries and not rules:
        return "", ""

    def active(item):
        until = str(item.get("until") or "").strip()
        return not until or until >= today

    name = str(rec.get("name") or "")
    vcenter = str(rec.get("vcenter") or "")
    vc_uuid = str(rec.get("vc_uuid") or "")
    vm_key = str(rec.get("vm_key") or "")
    vm_uuid = str(rec.get("vm_uuid") or "")
    vm_moref = str(rec.get("vm_moref") or "")

    refs = {_canonical_vm_ref(vm_ref)} if vm_ref else set()
    if vcenter and vm_moref:
        refs.add(_canonical_vm_ref(vcenter + ":" + quote(vm_moref, safe="")))
    if vc_uuid:
        for key in (vm_uuid, vm_moref, vm_key):
            if key and not key.startswith("name:"):
                refs.add(_canonical_vm_ref(vc_uuid + ":" + key))

    # 1. Direct entry wins (including mode="show" never-hide exception over a rule).
    for e in entries:
        if not isinstance(e, dict) or e.get("kind") != "vm" or not active(e):
            continue
        eref = str(e.get("ref") or "")
        if eref and _canonical_vm_ref(eref) in refs:
            return str(e.get("mode") or ""), str(e.get("reason") or "")

    # 2. Prefix rules matching VM names.
    for r in rules:
        if not isinstance(r, dict) or not active(r):
            continue
        if r.get("scope") == "prefix" and r.get("what") == "vm":
            prefix = str(r.get("value") or "")
            if prefix and name.startswith(prefix):
                return str(r.get("mode") or ""), str(r.get("reason") or "")

    return "", ""


def _matches_exclude(name, patterns):
    if not patterns:
        return False
    if wall_model is not None:
        return wall_model.matches(name, patterns)
    import fnmatch
    low = str(name or "").lower()
    return any(fnmatch.fnmatchcase(low, str(p).strip().lower()) for p in patterns if str(p).strip())


def _safe_id(rec):
    raw = "%s:%s" % (rec.get("vc_uuid") or "", rec.get("vm_key") or rec.get("name") or "")
    return raw.strip(":")


def _format_row(rec, cl_info, vm_info, ignored=False):
    detail = rec.get("detail") or {}
    rules = detail.get("rules") or {}
    vc = str(rec.get("vcenter") or "")
    vc_short = vc.split(".")[0]
    cl_name = str(rec.get("cluster") or "")
    vname = str(rec.get("name") or "")
    moref = str(rec.get("vm_moref") or "")

    site = str(vm_info.get("site") or cl_info.get("site") or "")
    src_key = str(rec.get("history_source") or "none")
    coll_d = int(rec.get("collector_days") or 0)
    aria_d = int(rec.get("aria_days") or 0)
    days_used = float(rec.get("days_used") or 0.0)
    aria_left = int(rec.get("aria_left_out") or 0)
    src_short, src_detail = rs_db.source_words(src_key, coll_d, aria_d, days_used, aria_left, min_days=rules.get("min_days"))

    cpu_now = int(rec.get("cpus_now") or 0)
    cpu_sug = int(rec.get("cpus_suggested") or cpu_now)
    mem_now = float(rec.get("mem_gb_now") or 0.0)
    mem_sug = float(rec.get("mem_gb_suggested") or mem_now)
    if mem_now == int(mem_now):
        mem_now = int(mem_now)
    if mem_sug == int(mem_sug):
        mem_sug = int(mem_sug)
    cpu_chg = str(detail.get("cpu_change") or ("down" if cpu_sug < cpu_now else ("up" if cpu_sug > cpu_now else "")))
    mem_chg = str(detail.get("mem_change") or ("down" if mem_sug < mem_now else ("up" if mem_sug > mem_now else "")))

    return {
        "id": _safe_id(rec),
        "vc_uuid": str(rec.get("vc_uuid") or ""),
        "vm_key": str(rec.get("vm_key") or ""),
        "vm_uuid": str(rec.get("vm_uuid") or ""),
        "vm_moref": moref,
        "name": vname,
        "vcenter": vc,
        "vc_short": vm_info.get("vc_short") or vc_short,
        "datacenter": str(rec.get("datacenter") or ""),
        "cluster": cl_name,
        "site": site,
        "host": str(rec.get("esxi_host") or ""),
        "host_short": vm_info.get("host_short") or str(rec.get("esxi_host") or "").split(".")[0],
        "host_id": str(vm_info.get("host_id") or ""),
        "svc": str(vm_info.get("svc") or ""),
        "pri": str(vm_info.get("pri") or ""),
        "os": str(rec.get("guest_os") or ""),
        "windows": bool(rec.get("windows")),
        "verdict": str(rec.get("verdict") or "About right"),
        "lane": str(rec.get("next_step") or "none"),
        "lane_reason": detail.get("lane_reason") or "",
        "rules": rules,
        "confidence": str(rec.get("confidence") or ""),
        "cpu": {"now": cpu_now, "sug": cpu_sug, "change": cpu_chg, "held": rec.get("cpus_held")},
        "mem": {"now": mem_now, "sug": mem_sug, "change": mem_chg, "held": rec.get("mem_gb_held")},
        "freed_vcpus": int(rec.get("freed_vcpus") or 0),
        "freed_gb": float(rec.get("freed_gb") or 0.0),
        "cpu_p95": rec.get("cpu_p95"),
        "cpu_peak": rec.get("cpu_peak"),
        "ready_p95": rec.get("ready_p95"),
        "mem_p95": rec.get("mem_p95"),
        "consumed_gb_p95": rec.get("consumed_gb_p95"),
        "balloon_mb_max": rec.get("balloon_mb_max"),
        "swapped_mb_max": rec.get("swapped_mb_max"),
        "cpu_busy_days": rec.get("cpu_busy_days"),
        "mem_busy_days": rec.get("mem_busy_days"),
        "taken_back": bool(rec.get("taken_back")),
        "check_guest": bool(rec.get("check_guest")),
        "limited": bool(rec.get("limited")),
        "watch": [w for w in str(rec.get("watch_flags") or "").split(",") if w],
        "cpu_limit_mhz": rec.get("cpu_limit_mhz"),
        "cpu_hot_add": bool(rec.get("cpu_hot_add")),
        "mem_hot_add": bool(rec.get("mem_hot_add")),
        "source": src_key,
        "source_label": src_short,
        "source_detail": src_detail,
        "days_used": days_used,
        "collector_days": coll_d,
        "aria_days": aria_d,
        "aria_left_out": aria_left,
        "window_days": int(rec.get("window_days") or 60),
        "history_since": str(rec.get("history_since") or ""),
        "reason": str(rec.get("reason") or ""),
        "why": list(detail.get("why") or ()),
        "notes": list(detail.get("notes") or ()),
        "doubts": list(detail.get("doubts") or ()),
        "ignored": bool(ignored),
        "run_at": rec["run_at"].strftime("%Y-%m-%dT%H:%M:%SZ") if rec.get("run_at") else "",
    }


def _totals(vms):
    counts = {k: 0 for k in rs_db.LANES}
    counts.update(
        checked=0, ignored=0, vcpu_back=0, gb_back=0.0,
        vcpu_add=0, gb_add=0.0, vcpu_held=0, gb_held=0.0,
        to_act=0,
    )
    for v in vms:
        if v.get("ignored"):
            counts["ignored"] += 1
            continue
        lane = v["lane"] if v["lane"] in rs_db.LANES else "none"
        counts[lane] += 1
        counts["checked"] += 1
        if lane in ("back", "add", "check"):
            counts["to_act"] += 1
        if v["cpu"]["change"] == "down":
            counts["vcpu_back"] += max(0, v["cpu"]["now"] - v["cpu"]["sug"])
        elif v["cpu"]["change"] == "up":
            counts["vcpu_add"] += max(0, v["cpu"]["sug"] - v["cpu"]["now"])
        if v["mem"]["change"] == "down":
            counts["gb_back"] += max(0.0, float(v["mem"]["now"]) - float(v["mem"]["sug"]))
        elif v["mem"]["change"] == "up":
            counts["gb_add"] += max(0.0, float(v["mem"]["sug"]) - float(v["mem"]["now"]))
        if lane == "held":
            if v["cpu"].get("held") is not None:
                counts["vcpu_held"] += max(0, v["cpu"]["now"] - int(v["cpu"]["held"]))
            if v["mem"].get("held") is not None:
                counts["gb_held"] += max(0.0, float(v["mem"]["now"]) - float(v["mem"]["held"]))
    counts["gb_back"] = round(counts["gb_back"], 1)
    counts["gb_add"] = round(counts["gb_add"], 1)
    counts["gb_held"] = round(counts["gb_held"], 1)
    return counts


class RightsizeReader:
    """Reads vm_rightsize_result live from the report DB on every request."""

    def __init__(self, connect=None, zone="Europe/Berlin", stale_hours=rs_db.STALE_HOURS, log=None):
        self.connect = connect
        self.zone = zone or "Europe/Berlin"
        self.stale_hours = float(stale_hours or rs_db.STALE_HOURS)
        self.log = log

    def _base(self, state, message="", now=None):
        return {
            "state": state,
            "message": message,
            "report_job": "VM - right-sizing report",
            "zone": self.zone,
            "stale_hours": self.stale_hours,
            "stale": False,
            "run_at": "",
            "run_text": "",
            "age_s": None,
            "age_text": "",
            "hidden_count": 0,
            "ignored_count": 0,
            "excluded_count": 0,
            "total": 0, "shown": 0,
            "counts": _totals([]),
            "clusters": [],
            "vms": [],
            "now": now if now is not None else time.time(),
        }

    def read(self, now=None, hide_choices=None, live_doc=None, exclude_vms=None, allowed_vcs=None):
        now_ts = time.time() if now is None else float(now)
        if self.connect is None:
            return self._base("unconfigured", UNCONFIGURED_MESSAGE, now=now_ts)
        conn = None
        try:
            conn = self.connect()
            res = rs_db.read_results(conn, allowed_vcs)
        except Exception as exc:  # noqa: BLE001 - safe message only, never expose DB creds
            if self.log is not None:
                try:
                    self.log.add({"event": "ops_rightsize", "ok": False, "why": str(exc)[:240]})
                except Exception:
                    pass
            return self._base("error", ERROR_MESSAGE, now=now_ts)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

        if not res.get("present") or not res.get("rows"):
            return self._base("empty", EMPTY_MESSAGE, now=now_ts)

        today = dt.datetime.fromtimestamp(now_ts, _tz(self.zone)).date().isoformat()
        live_cl, live_vm_moref = _live_index(live_doc)
        limits = ((live_doc or {}).get("vmware") or {}).get("limits") or {}
        cpu_limit = (limits.get("cpu") or [None])[0]
        rows = res["rows"]
        vms_out = []
        hidden_count = ignored_count = excluded_count = 0
        cl_map = {}

        for rec in rows:
            name = str(rec.get("name") or "")
            if _matches_exclude(name, exclude_vms):
                excluded_count += 1
                continue
            vc = str(rec.get("vcenter") or "")
            moref = str(rec.get("vm_moref") or "")
            vm_info = live_vm_moref.get((vc.lower(), moref), {})
            mode, _reason = _resolve_hide(rec, vm_info.get("vm_ref"), hide_choices, today)
            if mode == "hide":
                hidden_count += 1
                continue
            is_ignored = mode == "ignore"
            if is_ignored:
                ignored_count += 1
            cluster = rec.get("cluster") or ""
            info = live_cl.get((vc.lower(), cluster.lower()), {})
            item = _format_row(rec, info, vm_info, ignored=is_ignored)
            stamp = rec["run_at"]
            item["stale"] = now_ts - stamp.replace(tzinfo=dt.timezone.utc).timestamp() > self.stale_hours * 3600
            item["run_text"] = _fmt_run_time(stamp, self.zone)
            vms_out.append(item)
            ckey = (vc, cluster)
            if ckey not in cl_map:
                cl_map[ckey] = {
                    "name": cluster or "(no cluster)",
                    "site": item["site"] or str(info.get("site") or ""),
                    "vc": vc,
                    "cpu_avg": info.get("cpu_avg"),
                    "mem_avg": info.get("mem_avg"),
                    "cpu_limit": cpu_limit,
                }

        run_at = res.get("run_at")
        age_s = None
        stale = False
        run_iso = ""
        run_text = ""
        age_text = ""
        if run_at is not None:
            run_epoch = run_at.replace(tzinfo=dt.timezone.utc).timestamp()
            age_s = max(0, int(round(now_ts - run_epoch)))
            stale = age_s > int(self.stale_hours * 3600)
            run_iso = run_at.strftime("%Y-%m-%dT%H:%M:%SZ")
            run_text = _fmt_run_time(run_at, self.zone)
            age_text = _fmt_age(age_s)

        out = self._base("ok", "", now=now_ts)
        out.update(
            total=res["total"], shown=len(rows),
            stale=stale,
            run_at=run_iso,
            run_text=run_text,
            age_s=age_s,
            age_text=age_text,
            hidden_count=hidden_count,
            ignored_count=ignored_count,
            excluded_count=excluded_count,
            counts=_totals(vms_out),
            clusters=sorted(cl_map.values(), key=lambda c: (c["site"], c["name"].lower())),
            vms=vms_out,
        )
        return out

    def read_vm(self, vc_uuid, vm_uuid, now=None, hide_choices=None, live_doc=None, exclude_vms=None):
        """Read and format the stored right-sizing row for one VM through the shared DB reader."""
        if self.connect is None or not vc_uuid or not vm_uuid:
            return None
        now_ts = time.time() if now is None else float(now)
        conn = None
        try:
            conn = self.connect()
            res = rs_db.read_vm(conn, vc_uuid, vm_uuid)
        except Exception as exc:  # noqa: BLE001 - safe message only, never expose DB creds
            if self.log is not None:
                try:
                    self.log.add({"event": "ops_rightsize_vm", "ok": False, "why": str(exc)[:240]})
                except Exception:
                    pass
            return None
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        rec = res.get("row") if res and res.get("present") else None
        if not rec:
            return None
        if _matches_exclude(str(rec.get("name") or ""), exclude_vms):
            return None
        live_cl, live_vm_moref = _live_index(live_doc)
        vc = str(rec.get("vcenter") or "")
        moref = str(rec.get("vm_moref") or "")
        cluster = str(rec.get("cluster") or "")
        vm_info = live_vm_moref.get((vc.lower(), moref), {})
        cl_info = live_cl.get((vc.lower(), cluster.lower()), {})
        today = dt.datetime.fromtimestamp(now_ts, _tz(self.zone)).date().isoformat()
        mode, _reason = _resolve_hide(rec, vm_info.get("vm_ref"), hide_choices, today)
        if mode == "hide":
            return None
        item = _format_row(rec, cl_info, vm_info, ignored=(mode == "ignore"))
        stamp = rec["run_at"]
        item["stale"] = now_ts - stamp.replace(tzinfo=dt.timezone.utc).timestamp() > self.stale_hours * 3600
        item["run_text"] = _fmt_run_time(stamp, self.zone)
        return item
