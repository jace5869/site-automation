# -*- coding: utf-8 -*-
"""Live VM performance history reader for VI & NetApp (release 1.207.0, narrowed).

Reads vm_metric_day from the report database (MySQL 8.4 / MariaDB / SQLite test double)
through bounded, read-only SELECT queries strictly scoped to the vCenters this portal is
configured for (wall.collector.view()) and to what the viewer may see.

Design invariants (N1-N7):
- No process cache, no single-flight, no fingerprint query, no ETag/304 scheduler.
- List reads ONLY the daily table (vm_metric_day) with a FIXED number of SQL statements
  per request regardless of VM count (zero per-VM loops, zero blob reads).
- No sizing verdict is computed here; VM detail reads the stored result through the
  shared RightsizeReader used by the Right-sizing tab (#rightsize/vm/<id>).
- No sustained-run / "busy days" logic computed from 5-minute samples.
- Day drill-down reads only the requested local calendar day [00:00, next 00:00) in
  report_time_zone, with no metadata queries, no retained-history count, and no p95.
- One strict input parser bounds string length before any int() conversion (<= 4 digits).
- Float literals (1e0, 10e0, 100e0) keep MySQL 8.4 and SQLite division identical.
"""
from __future__ import absolute_import, division, print_function

import collections
import datetime as dt
import os
import re
import sys
import time
from urllib.parse import parse_qs, quote

try:
    import site_vm_metrics_db as store
except ImportError:
    store = None
    _ROLE_MU = os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", "vmware_vm", "module_utils"))
    if _ROLE_MU not in sys.path:
        sys.path.insert(0, _ROLE_MU)
    try:
        import site_vm_metrics_db as store
    except ImportError:
        pass

try:
    import ops_model
except ImportError:
    ops_model = None

ERROR_CODE = "SA-OPS-07"
BAD_INPUT_CODE = "SA-OPS-08"
LIST_DAYS = (7, 30, 100)
VALID_RANGES = ("24h", "7d", "30d", "100d")
VALID_MEASURES = ("cpu", "mem", "ready", "balloon", "swapped")
DEFAULT_LIMITS = {
    "cpu": 85.0,
    "mem": 90.0,
    "ready": 5.0,
    "taken_mb": 100.0,
}
SUMMARY_COLS = (
    "utc_day", "step_seconds", "name", "cpus", "memory_mb", "host_mhz",
    "cpu_limit_mhz", "mem_limit_mb", "boot_time", "last_sample", "has_points",
    "cpu_p50", "cpu_p95", "cpu_p99", "cpu_max", "cpu_n",
    "mhz_p50", "mhz_p95", "mhz_p99", "mhz_max", "mhz_n",
    "ready_p50", "ready_p95", "ready_p99", "ready_max", "ready_n",
    "mem_p50", "mem_p95", "mem_p99", "mem_max", "mem_n",
    "consumed_p95", "consumed_max", "consumed_n",
    "balloon_p50", "balloon_p95", "balloon_p99", "balloon_max", "balloon_n",
    "swapped_p50", "swapped_p95", "swapped_p99", "swapped_max", "swapped_n",
    "maxlimited_max", "maxlimited_n",
)
DAY_DRILL_COLS = (
    "utc_day", "step_seconds", "name", "cpus", "memory_mb", "host_mhz",
    "cpu_limit_mhz", "mem_limit_mb", "boot_time", "last_sample", "has_points",
    "maxlimited_n", "swapped_n",
    "cpu", "mhz", "ready", "mem", "consumed", "balloon", "swapped",
)
BLOB_COLS = ("cpu", "mhz", "ready", "mem", "consumed", "balloon", "swapped")
ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CENTER_RE = re.compile(r"^[A-Z0-9_-]{1,32}$")
MIN_DAY = dt.date(1970, 1, 2)
MAX_DAY = dt.date(9999, 12, 30)
MAX_QUERY_LEN = 1024
MAX_QUERY_FIELDS = 10
MAX_INT_DIGITS = 4
MAX_ID_LEN = 256
EXPECTED_SCHEMA_VERSION = 1
NOT_FOUND_BODY = {"error": "Unknown VM."}
ALLOWED_PARAMS = {
    "list": frozenset(("days", "site", "center")),
    "vm": frozenset(("id", "range", "day")),
    "host": frozenset(("id", "range", "measure", "day", "limit")),
}


def _short(name):
    s = str(name or "").strip()
    if not s:
        return ""
    return s if s.replace(".", "").isdigit() else s.split(".", 1)[0]


def _r(x, n=1):
    return None if x is None else round(float(x), n)


def _redact(text):
    s = str(text or "").strip().splitlines()[0] if text else "database error"
    s = re.sub(r"(?i)(password|passwd|pwd|secret|token)=[^\s;,'\"]+", r"\1=<redacted>", s)
    return s[:180]


def _err(exc_or_msg, cfg_present=True):
    cause = _redact(exc_or_msg)
    return 503, {
        "ok": False,
        "configured": bool(cfg_present),
        "code": ERROR_CODE,
        "error": "%s: VM performance history database could not be read - check the Report database connection and vm_metric_day table. Cause: %s. See docs/SITE_PORTAL.md#sa-ops-07" % (ERROR_CODE, cause),
        "cause": cause,
    }


def bad_input(what):
    msg = str(what or "invalid parameter").strip()[:120]
    return 400, {
        "ok": False,
        "code": BAD_INPUT_CODE,
        "error": "%s: invalid VM history request (%s) - use valid query values. See docs/SITE_PORTAL.md#sa-ops-08" % (BAD_INPUT_CODE, msg),
    }


# ---------- One strict input parser (N5) ----------

def _parse_bounded_int(raw, name, allowed=None, lo=None, hi=None):
    if isinstance(raw, bool):
        return None, bad_input("%s is invalid" % name)
    if isinstance(raw, int):
        n = raw
    else:
        s = str(raw if raw is not None else "").strip()
        if not s or len(s) > MAX_INT_DIGITS or not (s.isascii() and s.isdigit()):
            return None, bad_input("%s must be a 1-%d digit integer" % (name, MAX_INT_DIGITS))
        n = int(s)
    if allowed is not None and n not in allowed:
        return None, bad_input("%s must be one of %s" % (name, ", ".join(str(x) for x in allowed)))
    if lo is not None and n < lo:
        return None, bad_input("%s must be %d to %d" % (name, lo, hi))
    if hi is not None and n > hi:
        return None, bad_input("%s must be %d to %d" % (name, lo, hi))
    return n, None


def _parse_range(raw):
    s = str(raw if raw is not None else "").strip()
    if len(s) > 8 or s not in VALID_RANGES:
        return None, bad_input("range must be 24h, 7d, 30d, or 100d")
    return s, None


def _parse_measure(raw):
    s = str(raw if raw is not None else "").strip()
    if len(s) > 16 or s not in VALID_MEASURES:
        return None, bad_input("measure must be cpu, mem, ready, balloon, or swapped")
    return s, None


def _parse_day(raw):
    s = str(raw if raw is not None else "").strip()
    if not s:
        return "", None, None
    if len(s) != 10 or not ISO_DAY_RE.match(s):
        return None, None, bad_input("day must be YYYY-MM-DD")
    try:
        d = dt.date.fromisoformat(s)
    except ValueError:
        return None, None, bad_input("day is not a valid calendar date")
    if d < MIN_DAY or d > MAX_DAY:
        return None, None, bad_input("day out of range")
    return s, d, None


def _parse_center(raw):
    s = str(raw if raw is not None else "").strip().upper()
    if not s:
        return "ALL", None
    if len(s) > 32 or not CENTER_RE.match(s):
        return None, bad_input("site/center must be 1-32 alphanumeric, dash, or underscore characters")
    return s, None


def _parse_vm_id(raw):
    raw_s = str(raw if raw is not None else "")
    if any(ord(c) < 32 or ord(c) == 127 for c in raw_s):
        return None, bad_input("id contains invalid control characters")
    s = raw_s.strip()
    if not s or len(s) > MAX_ID_LEN:
        return None, bad_input("id is required (max %d chars)" % MAX_ID_LEN)
    return s, None


def parse_query(endpoint, query_string):
    """Strict single entry point for parsing /api/ops/vm-history* query strings.

    Returns (params_dict, None) on success or (None, (400, error_body)) on any bad input.
    """
    if endpoint not in ALLOWED_PARAMS:
        return None, bad_input("unknown endpoint")
    qs = str(query_string or "")
    if len(qs) > MAX_QUERY_LEN:
        return None, bad_input("query string too long")
    try:
        parsed = parse_qs(qs, keep_blank_values=True, max_num_fields=MAX_QUERY_FIELDS)
    except ValueError:
        return None, bad_input("too many query parameters")
    allowed = ALLOWED_PARAMS[endpoint]
    for key in parsed:
        if key not in allowed:
            return None, bad_input("unexpected parameter %s" % key[:32])
    if endpoint == "list":
        days_raw = parsed["days"][-1] if "days" in parsed else "7"
        days_n, err = _parse_bounded_int(days_raw, "days", allowed=LIST_DAYS)
        if err:
            return None, err
        has_site = "site" in parsed
        has_center = "center" in parsed
        site_val, err_s = _parse_center(parsed["site"][-1]) if has_site else ("ALL", None)
        if err_s:
            return None, err_s
        center_val, err_c = _parse_center(parsed["center"][-1]) if has_center else ("ALL", None)
        if err_c:
            return None, err_c
        if has_site and has_center and site_val != center_val:
            return None, bad_input("conflicting site and center parameters")
        return {"days": days_n, "site": center_val if has_center else site_val}, None
    if endpoint == "vm":
        vm_id, err = _parse_vm_id(parsed["id"][-1] if "id" in parsed else "")
        if err:
            return None, err
        range_k, err = _parse_range(parsed["range"][-1] if "range" in parsed else "30d")
        if err:
            return None, err
        day_s, _day_d, err = _parse_day(parsed["day"][-1] if "day" in parsed else "")
        if err:
            return None, err
        return {"id": vm_id, "range": range_k, "day": day_s}, None
    # endpoint == "host"
    vm_id, err = _parse_vm_id(parsed["id"][-1] if "id" in parsed else "")
    if err:
        return None, err
    range_k, err = _parse_range(parsed["range"][-1] if "range" in parsed else "7d")
    if err:
        return None, err
    measure, err = _parse_measure(parsed["measure"][-1] if "measure" in parsed else "cpu")
    if err:
        return None, err
    day_s, _day_d, err = _parse_day(parsed["day"][-1] if "day" in parsed else "")
    if err:
        return None, err
    lim_n, err = _parse_bounded_int(parsed["limit"][-1] if "limit" in parsed else "16", "limit", lo=1, hi=16)
    if err:
        return None, err
    return {"id": vm_id, "range": range_k, "measure": measure, "day": day_s, "limit": lim_n}, None


# ---------- Helpers ----------

def _access_allowed(cfg, cn):
    if cn is None:
        return True
    fn = getattr(cfg, "page_allowed", None)
    if callable(fn):
        return bool(fn(cn, "ops"))
    return True


def _site_matches(item_site, requested_site):
    req = str(requested_site or "ALL").strip().upper() or "ALL"
    if req == "ALL":
        return True
    s = str(item_site or "").strip().upper()
    if req == "NONE":
        return s == ""
    return s == req


def _as_date(val):
    if val is None:
        return None
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    s = str(val).strip()[:10]
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        return None


def _as_dt_utc(val):
    if val is None:
        return None
    if isinstance(val, dt.datetime):
        return val.replace(tzinfo=dt.timezone.utc) if val.tzinfo is None else val.astimezone(dt.timezone.utc)
    s = str(val).strip()
    m = re.match(r"^(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d)(?::(\d\d))?", s)
    if not m:
        return None
    try:
        return dt.datetime(*[int(x or 0) for x in m.groups()], tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _q(cur, mark, sql, args=()):
    cur.execute(sql.replace("%s", mark), tuple(args))
    return cur.fetchall()


def _limits_of(cfg):
    raw = getattr(cfg, "vm_rightsize_limits", None) or {}
    out = dict(DEFAULT_LIMITS)
    for k in DEFAULT_LIMITS:
        v = raw.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            out[k] = float(v)
    return out


def _tz_info(cfg):
    tz = getattr(cfg, "tz", None) or dt.timezone.utc
    name = getattr(cfg, "tz_name", "") or "UTC"
    return tz, name


def _fmt_day_short(d):
    if d is None:
        return ""
    if isinstance(d, (int, float)):
        d = dt.datetime.fromtimestamp(d, dt.timezone.utc).date()
    return "%d %s" % (d.day, d.strftime("%b").replace("Sept", "Sep"))


def _fmt_hm(epoch_s, tz):
    if not epoch_s:
        return ""
    d = dt.datetime.fromtimestamp(float(epoch_s), tz)
    return d.strftime("%H:%M")


def _fmt_time(epoch_s, tz):
    if not epoch_s:
        return ""
    d = dt.datetime.fromtimestamp(float(epoch_s), tz)
    return "%s %d %s %s" % (d.strftime("%a"), d.day, d.strftime("%b").replace("Sept", "Sep"), d.strftime("%H:%M"))


def _coverage(days_present, win_from, win_to):
    """Single source of truth for 'N of M days' derived from the exact displayed range."""
    expected = max(1, (win_to - win_from).days + 1) if (win_from and win_to and win_to >= win_from) else 1
    n = max(0, min(int(days_present or 0), expected))
    return {"days_present": n, "days_expected": expected, "text": "%d of %d days" % (n, expected)}


def _update_line(newest_day):
    if newest_day:
        return "History updates once a night \u00b7 newest day %s" % _fmt_day_short(newest_day)
    return "History updates once a night"


def _meta_of(cfg, newest_day, gaps):
    _tz, tz_name = _tz_info(cfg)
    point_days = int(getattr(cfg, "vm_metrics_point_days", 100) or 0)
    summary_days = int(getattr(cfg, "vm_metrics_summary_days", 400) or 0)
    keep_parts = [
        ("5-minute points %d days" % point_days) if point_days > 0 else "5-minute points kept indefinitely",
        ("daily summaries %d days" % summary_days) if summary_days > 0 else "daily summaries kept indefinitely",
    ]
    return {
        "tz": tz_name,
        "point_days": point_days,
        "summary_days": summary_days,
        "schedule": "History updates once a night (%s)" % tz_name,
        "keep_text": " \u00b7 ".join(keep_parts),
        "newest_day": str(newest_day) if newest_day else "",
        "newest_day_text": _fmt_day_short(newest_day) if newest_day else "",
        "update_line": _update_line(newest_day),
        "gaps": list(gaps or []),
    }


def _scale_daily_row(row, vm):
    """Scale one stored vm_metric_day summary row (no blobs) onto today's VM size using float division."""
    vm_cpus = vm.get("cpus") or 0
    vm_mem = vm.get("memory_mb") or 0
    host_mhz = vm.get("host_mhz") or row.get("host_mhz") or 0
    day_cpus = row.get("cpus") or vm_cpus or 0
    day_mem = row.get("memory_mb") or vm_mem or 0
    step = int(row.get("step_seconds") or 300)

    def _cpu_val(pct_raw, mhz_raw):
        if mhz_raw is not None and mhz_raw >= 0 and vm_cpus > 0 and host_mhz > 0:
            return _r(float(mhz_raw) * 100.0 / float(vm_cpus * host_mhz))
        if pct_raw is None or pct_raw < 0:
            return None
        scale = (float(day_cpus) / float(vm_cpus)) if (day_cpus > 0 and vm_cpus > 0 and day_cpus != vm_cpus) else 1.0
        return _r((float(pct_raw) / 100.0) * scale)

    def _mem_val(mem_raw):
        if mem_raw is None or mem_raw < 0:
            return None
        scale = (float(day_mem) / float(vm_mem)) if (day_mem > 0 and vm_mem > 0 and day_mem != vm_mem) else 1.0
        return _r((float(mem_raw) / 100.0) * scale)

    def _ready_val(raw):
        if raw is None or raw < 0 or day_cpus <= 0 or step <= 0:
            return None
        return _r(float(raw) / float(step * 10.0 * day_cpus), 2)

    def _mb_val(raw_kb):
        if raw_kb is None or raw_kb < 0:
            return None
        return _r(float(raw_kb) / 1024.0)

    return {
        "utc_day": str(row.get("utc_day") or ""),
        "step_seconds": step,
        "cpus": day_cpus or None,
        "memory_mb": day_mem or None,
        "host_mhz": host_mhz or None,
        "n": int(row.get("cpu_n") or 0),
        "expected": 86400 // step if step > 0 else 288,
        "cpu": {
            "p50": _cpu_val(row.get("cpu_p50"), row.get("mhz_p50")),
            "p95": _cpu_val(row.get("cpu_p95"), row.get("mhz_p95")),
            "p99": _cpu_val(row.get("cpu_p99"), row.get("mhz_p99")),
            "max": _cpu_val(row.get("cpu_max"), row.get("mhz_max")),
        },
        "mem": {
            "p50": _mem_val(row.get("mem_p50")),
            "p95": _mem_val(row.get("mem_p95")),
            "p99": _mem_val(row.get("mem_p99")),
            "max": _mem_val(row.get("mem_max")),
        },
        "ready": {
            "p50": _ready_val(row.get("ready_p50")),
            "p95": _ready_val(row.get("ready_p95")),
            "p99": _ready_val(row.get("ready_p99")),
            "max": _ready_val(row.get("ready_max")),
        },
        "balloon": {
            "p50": _mb_val(row.get("balloon_p50")),
            "p95": _mb_val(row.get("balloon_p95")),
            "p99": _mb_val(row.get("balloon_p99")),
            "max": _mb_val(row.get("balloon_max")),
        },
        "swapped": {
            "p50": _mb_val(row.get("swapped_p50")),
            "p95": _mb_val(row.get("swapped_p95")),
            "p99": _mb_val(row.get("swapped_p99")),
            "max": _mb_val(row.get("swapped_max")),
        },
    }


def _check_schema(cur, mark):
    """Return (has_table, error_str). Supports MySQL information_schema and SQLite sqlite_master."""
    if mark == "?":
        rows = _q(cur, mark, "SELECT name FROM sqlite_master WHERE type='table' AND name IN (%s,%s)",
                  ("vm_metric_day", "schema_version"))
    else:
        rows = _q(cur, mark, "SELECT table_name FROM information_schema.tables "
                  "WHERE table_schema=DATABASE() AND table_name IN (%s,%s)",
                  ("vm_metric_day", "schema_version"))
    tables = {r[0] for r in rows}
    if "vm_metric_day" not in tables:
        return False, ""
    if "schema_version" in tables:
        vr = _q(cur, mark, "SELECT version FROM schema_version WHERE component=%s", ("vm_metrics",))
        if vr and int(vr[0][0] or 0) != EXPECTED_SCHEMA_VERSION:
            return True, "unsupported vm_metrics schema version %s" % vr[0][0]
    return True, ""


def _site_of(vc_name, cfg):
    opts = getattr(cfg, "wall_opts", None) or {}
    pat = opts.get("site_pattern") or ""
    if ops_model is not None and hasattr(ops_model, "_site_of_name"):
        s = ops_model._site_of_name(vc_name, pat, "")
        if s and s not in ("unknown", "VI"):
            return s
    m = re.search(r"\b(SITE[A-Z0-9]+)\b", str(vc_name or ""), re.I)
    return m.group(1).upper() if m else ""


def _live_inventory(view, cfg):
    """Extract full (non-truncated) VM, host, and vCenter inventory from collector view."""
    sources = (view or {}).get("sources") or {}
    vcs_by_uuid = {}
    vms = []
    vm_by_key = {}
    vm_by_uuid = {}
    vms_by_vc = collections.defaultdict(list)
    host_vms = collections.defaultdict(list)
    for src_key, src in sorted(sources.items()):
        if not isinstance(src, dict):
            continue
        is_vc = str(src_key).startswith("vcenter:") or src.get("kind") == "vcenter"
        if not is_vc:
            continue
        vc_name = str(src.get("name") or str(src_key).split(":", 1)[-1])
        vc_id = vc_name.casefold()
        vc_short = _short(vc_name)
        vc_uuid = str(src.get("vc_uuid") or "").strip()
        snap = src.get("snap") if isinstance(src.get("snap"), dict) else {}
        if not vc_uuid:
            vc_uuid = str(snap.get("vc_uuid") or "").strip()
        site = _site_of(vc_name, cfg)
        vc_info = {
            "id": vc_id,
            "name": vc_name,
            "short": vc_short,
            "site": site,
            "vc_uuid": vc_uuid,
            "state": str(src.get("state") or "never"),
        }
        if vc_uuid:
            vcs_by_uuid[vc_uuid.casefold()] = vc_info
        hosts_by_name = {}
        for h in snap.get("hosts") or ():
            if isinstance(h, dict) and h.get("name"):
                hosts_by_name[str(h["name"])] = h
        all_vms = [v for v in (snap.get("vms") or ()) if isinstance(v, dict) and v.get("name")]
        uuid_counts = collections.Counter(
            str(v.get("vm_uuid") or "").strip().casefold()
            for v in all_vms if str(v.get("vm_uuid") or "").strip()
        )
        for v in all_vms:
            if v.get("template") or v.get("vcls"):
                continue
            hname = str(v.get("host") or "").strip()
            hobj = hosts_by_name.get(hname) or {}
            hshort = _short(hname)
            moid = str(v.get("id") or "").strip()
            raw_uuid = str(v.get("vm_uuid") or "").strip()
            unique_uuid = raw_uuid if (raw_uuid and uuid_counts.get(raw_uuid.casefold(), 0) == 1) else ""
            key = "%s:%s" % (vc_id, quote(moid, safe="")) if moid else "%s:%s" % (vc_id, quote(str(v["name"]), safe=""))
            vcpus = v.get("vcpu")
            mem_mb = v.get("mem_mb")
            mem_gb = round(mem_mb / 1024.0, 1) if isinstance(mem_mb, (int, float)) and mem_mb > 0 else None
            sizing = ""
            if isinstance(vcpus, int) and vcpus > 0 and mem_gb is not None:
                gb_txt = str(int(mem_gb)) if mem_gb == int(mem_gb) else str(mem_gb)
                sizing = "%d vCPU \u00b7 %s GB" % (vcpus, gb_txt)
            power_raw = str(v.get("power") or "poweredOn")
            power_label = "Powered Off" if "off" in power_raw.lower() else ("Suspended" if "susp" in power_raw.lower() else "Powered On")
            rec = {
                "key": key,
                "id": moid or key,
                "name": str(v["name"]),
                "vc_id": vc_id,
                "vc": vc_name,
                "vc_short": vc_short,
                "vc_uuid": vc_uuid,
                "vm_uuid": unique_uuid,
                "site": site,
                "cluster": str(hobj.get("cluster") or ""),
                "host": hname,
                "host_short": hshort,
                "host_id": "%s:%s" % (vc_id, quote(hname.casefold(), safe="")) if hname else "",
                "host_mhz": hobj.get("cpu_mhz") or 0,
                "svc": str(v.get("svc") or ("Active Directory" if v.get("ad_dc") else "VMware Workload")),
                "pri": str(v.get("pri") or "P3"),
                "power": power_label,
                "powered_off": "off" in power_raw.lower(),
                "cpus": vcpus if isinstance(vcpus, int) and vcpus > 0 else 0,
                "memory_mb": int(mem_mb) if isinstance(mem_mb, (int, float)) and mem_mb > 0 else 0,
                "mem_gb": mem_gb,
                "sizing": sizing,
                "ha": "Protected" if v.get("das_protected") is True else "",
            }
            vms.append(rec)
            vm_by_key[key] = rec
            if vc_uuid:
                vms_by_vc[vc_uuid.casefold()].append(rec)
            if unique_uuid and vc_uuid:
                vm_by_uuid[(vc_uuid.casefold(), unique_uuid.casefold())] = rec
            if hname:
                host_vms[(vc_id, hname.casefold())].append(rec)
    return {
        "vcs_by_uuid": vcs_by_uuid,
        "vms": vms,
        "vm_by_key": vm_by_key,
        "vm_by_uuid": vm_by_uuid,
        "vms_by_vc": vms_by_vc,
        "host_vms": host_vms,
    }


def _detect_vc_gaps(cur, mark, vc_uuid, start_day, completed_end_day, vc_info):
    """Detect completed UTC days with missing/low samples or backfill-only rows for ONE vCenter."""
    if not start_day or not completed_end_day or completed_end_day < start_day:
        return []
    rows = _q(
        cur, mark,
        "SELECT utc_day, "
        "SUM(CASE WHEN step_seconds = 300 THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN step_seconds = 300 AND COALESCE(cpu_n, 0) < 259 THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN step_seconds > 300 THEN 1 ELSE 0 END) "
        "FROM vm_metric_day WHERE vc_uuid = %s AND step_seconds IN (300, 1800, 7200) "
        "AND utc_day BETWEEN %s AND %s "
        "GROUP BY utc_day ORDER BY utc_day",
        (vc_uuid, start_day, completed_end_day),
    )
    site = (vc_info or {}).get("site") or ""
    label = (vc_info or {}).get("short") or str(vc_uuid)
    gaps = []
    present_days = set()
    first_seen = None
    for day_v, n300, low300, n_coarse in rows:
        d = _as_date(day_v)
        if not d:
            continue
        present_days.add(d)
        if first_seen is None or d < first_seen:
            first_seen = d
        n300_i = int(n300 or 0)
        low300_i = int(low300 or 0)
        coarse_i = int(n_coarse or 0)
        if n300_i >= 2 and low300_i * 2 >= n300_i:
            gaps.append({
                "vc_uuid": str(vc_uuid),
                "site": site,
                "day": str(d),
                "day_text": _fmt_day_short(d),
                "why": "%s: %d of %d VMs had fewer than 90%% of expected 5-minute samples (UTC day)" % (label, low300_i, n300_i),
            })
        elif n300_i == 0 and coarse_i > 0:
            gaps.append({
                "vc_uuid": str(vc_uuid),
                "site": site,
                "day": str(d),
                "day_text": _fmt_day_short(d),
                "why": "%s: coarser backfill averages only (UTC day)" % label,
            })
    if first_seen is not None:
        cur_d = first_seen
        while cur_d <= completed_end_day:
            if cur_d not in present_days:
                gaps.append({
                    "vc_uuid": str(vc_uuid),
                    "site": site,
                    "day": str(cur_d),
                    "day_text": _fmt_day_short(cur_d),
                    "why": "%s: no stored readings (UTC day)" % label,
                })
            cur_d += dt.timedelta(days=1)
    gaps.sort(key=lambda g: (g["day"], g["vc_uuid"]))
    return gaps


def _dict_rows(raw_rows, cols):
    return [dict(zip(cols, r)) for r in raw_rows]


def _pick_daily_rows(raw_rows):
    """Prefer step_seconds=300 per utc_day; fallback to 1800 then 7200 when 300 is absent."""
    rank = {300: 0, 1800: 1, 7200: 2}
    best = {}
    for row in raw_rows:
        d = str(_as_date(row.get("utc_day")) or "")
        if not d:
            continue
        cur = best.get(d)
        if cur is None or rank.get(int(row.get("step_seconds") or 0), 9) < rank.get(int(cur.get("step_seconds") or 0), 9):
            best[d] = row
    return [best[k] for k in sorted(best)]


def _empty_list(configured, reason, cfg, days=7, site="ALL", extra=None):
    out = {
        "ok": True if configured else False,
        "configured": bool(configured),
        "empty_reason": reason,
        "days": days,
        "site": site,
        "window_from": "",
        "window_to": "",
        "counts": {"all": 0, "cpu": 0, "ready": 0, "mem": 0, "balloon": 0, "limit": 0, "gaps": 0},
        "vms": [],
        "sources": [],
        "meta": _meta_of(cfg, None, []),
        "limits": _limits_of(cfg),
    }
    if extra:
        out.update(extra)
    return 200, out


def list_history(connect, mark, view, cfg, cn, days=7, site="ALL", now=None):
    """GET /api/ops/vm-history — daily table only, FIXED statement count regardless of VM count."""
    if not _access_allowed(cfg, cn):
        return 403, {"error": "Access denied."}
    days_n, err = _parse_bounded_int(days, "days", allowed=LIST_DAYS)
    if err:
        return err
    site_val, err_s = _parse_center(site)
    if err_s:
        return err_s
    now_s = float(now if now is not None else time.time())
    if connect is None or not getattr(cfg, "report_db", None):
        return _empty_list(False, "not_configured", cfg, days=days_n, site=site_val)
    if store is None:
        return _err("vm_metrics helper module missing")

    inv = _live_inventory(view, cfg)
    allowed_vcs = sorted({v["vc_uuid"] for v in inv["vcs_by_uuid"].values() if v.get("vc_uuid")})
    today_utc = dt.datetime.fromtimestamp(now_s, dt.timezone.utc).date()
    win_to = today_utc
    win_from = win_to - dt.timedelta(days=days_n - 1)
    if not allowed_vcs:
        items = []
        for live in inv["vms"]:
            if not _site_matches(live["site"], site_val):
                continue
            cov = _coverage(0, win_from, win_to)
            hstate = "off" if live["powered_off"] else "none"
            hlabel = "Powered off" if live["powered_off"] else "No history"
            items.append({
                "id": live["key"], "vm_uuid": live["vm_uuid"], "vc_uuid": live["vc_uuid"],
                "name": live["name"], "site": live["site"], "vc_short": live["vc_short"],
                "host": live["host_short"], "svc": live["svc"],
                "over": {"all": 0, "cpu": 0, "ready": 0, "mem": 0, "balloon": 0, "limit": 0, "gaps": 0},
                "days_present": cov["days_present"], "days_expected": cov["days_expected"],
                "coverage_text": cov["text"], "since": "", "hist_state": hstate, "hist_label": hlabel,
            })
        return _empty_list(
            True, "no_data", cfg, days=days_n, site=site_val,
            extra={
                "window_from": str(win_from), "window_to": str(win_to), "vms": items,
                "counts": {"all": len(items), "cpu": 0, "ready": 0, "mem": 0, "balloon": 0, "limit": 0, "gaps": 0},
            },
        )

    limits = _limits_of(cfg)
    mem_hi_raw = int(round(limits["mem"] * 100.0))
    taken_hi_kb = int(round(limits["taken_mb"] * 1024.0))
    cpu_hi = float(limits["cpu"])
    ready_hi = float(limits["ready"])
    conn = None
    try:
        conn = connect()
        cur = conn.cursor()
        has_table, ver_err = _check_schema(cur, mark)
        if ver_err:
            return _err(ver_err)
        if not has_table:
            return _empty_list(True, "no_table", cfg, days=days_n, site=site_val)

        vc_entries = []
        max_day = None
        all_items = []
        all_gaps = []
        tz, _ = _tz_info(cfg)

        for vc_uuid in allowed_vcs:
            vc_info = inv["vcs_by_uuid"].get(vc_uuid.casefold()) or {}
            vc_site = vc_info.get("site") or _site_of(vc_info.get("name") or "", cfg)
            if not _site_matches(vc_site, site_val):
                continue
            live_vms = inv["vms_by_vc"].get(vc_uuid.casefold()) or []
            live_by_uid = {lv["vm_uuid"].casefold(): lv for lv in live_vms if lv.get("vm_uuid")}

            # Query 1 (fixed, zero blobs, float division for MySQL 8.4/SQLite parity, ONLY_FULL_GROUP_BY clean).
            agg_rows = _q(
                cur, mark,
                "WITH picked AS ("
                "  SELECT vm_uuid, utc_day, step_seconds, name, cpus, memory_mb, host_mhz, "
                "         cpu_limit_mhz, mem_limit_mb, last_sample, cpu_n, "
                "         cpu_p95, cpu_max, mhz_p95, mhz_max, "
                "         mem_p95, ready_p95, balloon_max, swapped_max, maxlimited_max, "
                "         maxlimited_n, swapped_n, "
                "         CASE WHEN mhz_p95 IS NOT NULL AND cpus > 0 AND host_mhz > 0 "
                "              THEN (mhz_p95 * 100e0) / (cpus * host_mhz * 1e0) "
                "              WHEN cpu_p95 IS NOT NULL THEN (cpu_p95 * 1e0) / 100e0 "
                "              ELSE NULL END AS norm_cpu_p95, "
                "         COALESCE(mhz_max, "
                "                  CASE WHEN cpu_max IS NOT NULL AND cpus > 0 AND host_mhz > 0 "
                "                       THEN (cpu_max * 1e0 / 10000e0) * cpus * host_mhz "
                "                       ELSE mhz_p95 END) AS busiest_mhz, "
                "         ROW_NUMBER() OVER (PARTITION BY vm_uuid, utc_day ORDER BY step_seconds ASC) AS rn "
                "  FROM vm_metric_day "
                "  WHERE vc_uuid = %s AND utc_day BETWEEN %s AND %s AND step_seconds IN (300, 1800, 7200) "
                ") "
                "SELECT vm_uuid, COUNT(*), MIN(utc_day), MAX(utc_day), MAX(last_sample), "
                "       SUM(CASE WHEN norm_cpu_p95 >= %s THEN 1 ELSE 0 END), "
                "       SUM(CASE WHEN mem_p95 >= %s THEN 1 ELSE 0 END), "
                "       SUM(CASE WHEN ready_p95 IS NOT NULL AND cpus > 0 AND step_seconds > 0 AND (ready_p95 * 1e0) >= %s * step_seconds * 10e0 * cpus THEN 1 ELSE 0 END), "
                "       SUM(CASE WHEN COALESCE(balloon_max, 0) >= %s OR COALESCE(swapped_max, 0) >= %s "
                "                     OR (mem_limit_mb IS NOT NULL AND mem_limit_mb >= 0 AND memory_mb > 0 AND mem_limit_mb < memory_mb) "
                "                THEN 1 ELSE 0 END), "
                "       SUM(CASE WHEN (maxlimited_max IS NOT NULL AND cpus > 0 AND step_seconds > 0 AND (maxlimited_max * 1e0) >= step_seconds * 10e0 * cpus) "
                "                     OR (cpu_limit_mhz IS NOT NULL AND cpu_limit_mhz >= 0 AND busiest_mhz IS NOT NULL AND busiest_mhz >= 0.9e0 * cpu_limit_mhz) "
                "                THEN 1 ELSE 0 END), "
                "       SUM(CASE WHEN utc_day < %s THEN 1 ELSE 0 END), "
                "       MIN(CASE WHEN utc_day < %s THEN utc_day ELSE NULL END), "
                "       SUM(CASE WHEN utc_day < %s AND COALESCE(cpu_n, 0) < (CASE step_seconds WHEN 300 THEN 259 WHEN 1800 THEN 43 ELSE 11 END) THEN 1 ELSE 0 END), "
                "       SUM(CASE WHEN COALESCE(maxlimited_n, 0) > 0 OR COALESCE(swapped_n, 0) > 0 THEN 1 ELSE 0 END), "
                "       MAX(name) "
                "FROM picked "
                "WHERE rn = 1 "
                "GROUP BY vm_uuid",
                (
                    vc_uuid, win_from, win_to,
                    cpu_hi, mem_hi_raw, ready_hi, taken_hi_kb, taken_hi_kb,
                    today_utc, today_utc, today_utc,
                ),
            )

            vc_newest = None
            vc_last_s = 0
            vc_opt_cnt = 0
            for r in agg_rows:
                rmax = _as_date(r[3])
                if rmax and (vc_newest is None or rmax > vc_newest):
                    vc_newest = rmax
                rlast = int(r[4] or 0)
                if rlast > vc_last_s:
                    vc_last_s = rlast
                vc_opt_cnt += int(r[13] or 0)

            # Avoid false gap alarms between 00:00 UTC and nightly collection when yesterday is still partial.
            yesterday = today_utc - dt.timedelta(days=1)
            completed_end_day = yesterday
            if vc_newest == yesterday and vc_last_s:
                y_end = int(dt.datetime(yesterday.year, yesterday.month, yesterday.day, 23, 50, tzinfo=dt.timezone.utc).timestamp())
                if vc_last_s < y_end:
                    completed_end_day = today_utc - dt.timedelta(days=2)

            if vc_newest and (max_day is None or vc_newest > max_day):
                max_day = vc_newest

            seen_uids = set()
            for r in agg_rows:
                vm_u = str(r[0] or "").strip()
                lk = vm_u.casefold()
                seen_uids.add(lk)
                live = live_by_uid.get(lk)
                d_cnt = int(r[1] or 0)
                d_min = _as_date(r[2])
                ov_cpu = int(r[5] or 0)
                ov_mem = int(r[6] or 0)
                ov_rdy = int(r[7] or 0)
                ov_bal = int(r[8] or 0)
                ov_lim = int(r[9] or 0)
                completed_cnt = int(r[10] or 0)
                completed_min_day = _as_date(r[11])
                partial_completed = int(r[12] or 0)
                if completed_end_day < yesterday and vc_newest == yesterday:
                    # Do not count still-collecting yesterday as partial or missing.
                    partial_completed = 0
                missing_interior = 0
                if completed_min_day is not None and completed_end_day >= completed_min_day:
                    expected_completed = (completed_end_day - completed_min_day).days + 1
                    missing_interior = max(0, expected_completed - min(completed_cnt, expected_completed))
                ov_gap = partial_completed + missing_interior
                cov = _coverage(d_cnt, win_from, win_to)
                if live and live["powered_off"]:
                    hstate = "off"
                    hlabel = "Powered off"
                    ov_gap = 0
                elif ov_gap:
                    hstate = "ok"
                    hlabel = "%d gap%s" % (ov_gap, "" if ov_gap == 1 else "s")
                else:
                    hstate = "ok"
                    hlabel = cov["text"]
                ov_all = max(ov_cpu, ov_rdy, ov_mem, ov_bal)
                all_items.append({
                    "id": live["key"] if live else ("%s:%s" % (vc_uuid, vm_u)),
                    "vm_uuid": vm_u,
                    "vc_uuid": vc_uuid,
                    "name": live["name"] if live else str(r[14] or vm_u),
                    "site": (live["site"] if live else "") or vc_site,
                    "vc_short": live["vc_short"] if live else (vc_info.get("short") or _short(vc_uuid)),
                    "host": live["host_short"] if live else "",
                    "svc": live["svc"] if live else "VMware Workload",
                    "over": {
                        "all": ov_all,
                        "cpu": ov_cpu,
                        "ready": ov_rdy,
                        "mem": ov_mem,
                        "balloon": ov_bal,
                        "limit": ov_lim,
                        "gaps": ov_gap,
                    },
                    "days_present": cov["days_present"],
                    "days_expected": cov["days_expected"],
                    "coverage_text": cov["text"],
                    "since": str(d_min) if d_min else "",
                    "hist_state": hstate,
                    "hist_label": hlabel,
                })

            for live in live_vms:
                uid = (live.get("vm_uuid") or "").casefold()
                if uid and uid in seen_uids:
                    continue
                if uid:
                    seen_uids.add(uid)
                cov = _coverage(0, win_from, win_to)
                hstate = "off" if live["powered_off"] else "none"
                hlabel = "Powered off" if live["powered_off"] else "No history"
                all_items.append({
                    "id": live["key"],
                    "vm_uuid": live["vm_uuid"],
                    "vc_uuid": live["vc_uuid"],
                    "name": live["name"],
                    "site": live["site"],
                    "vc_short": live["vc_short"],
                    "host": live["host_short"],
                    "svc": live["svc"],
                    "over": {"all": 0, "cpu": 0, "ready": 0, "mem": 0, "balloon": 0, "limit": 0, "gaps": 0},
                    "days_present": cov["days_present"],
                    "days_expected": cov["days_expected"],
                    "coverage_text": cov["text"],
                    "since": "",
                    "hist_state": hstate,
                    "hist_label": hlabel,
                })

            # Query 2 (fixed, zero blobs, bounded to vCenter + day range).
            vc_gaps = _detect_vc_gaps(cur, mark, vc_uuid, win_from, completed_end_day, vc_info)
            all_gaps.extend(vc_gaps)

            if vc_newest:
                level = 2 if vc_opt_cnt > 0 else 1
                vc_entries.append({
                    "kind": "vCenter",
                    "name": vc_info.get("name") or vc_uuid,
                    "short": vc_info.get("short") or _short(vc_uuid),
                    "site": vc_site,
                    "vc_uuid": vc_uuid,
                    "newest_day": str(vc_newest),
                    "newest_day_text": _fmt_day_short(vc_newest),
                    "as_of_ms": vc_last_s * 1000 if vc_last_s else None,
                    "as_of_text": _fmt_hm(vc_last_s, tz) if vc_last_s else "",
                    "stats_level": level,
                    "stats_note": ("All counters read" if level == 2 else
                                   "Statistics level 1: no CPU demand, co-stop, active MB, swapped MB or limit time"),
                })

        if not max_day and not all_items:
            return _empty_list(True, "no_data", cfg, days=days_n, site=site_val,
                               extra={"window_from": str(win_from), "window_to": str(win_to), "sources": vc_entries})

        vc_entries.sort(key=lambda s: (s["site"], s["short"].lower(), s["name"].lower()))
        all_gaps.sort(key=lambda g: (g["day"], g["vc_uuid"]))
        counts = {
            "all": len(all_items),
            "cpu": sum(1 for x in all_items if x["over"]["cpu"] > 0),
            "ready": sum(1 for x in all_items if x["over"]["ready"] > 0),
            "mem": sum(1 for x in all_items if x["over"]["mem"] > 0),
            "balloon": sum(1 for x in all_items if x["over"]["balloon"] > 0),
            "limit": sum(1 for x in all_items if x["over"]["limit"] > 0),
            "gaps": sum(1 for x in all_items if x["over"]["gaps"] > 0),
        }
        return 200, {
            "ok": True,
            "configured": True,
            "empty_reason": "" if max_day else "no_data",
            "days": days_n,
            "site": site_val,
            "window_from": str(win_from),
            "window_to": str(win_to),
            "counts": counts,
            "vms": all_items,
            "sources": vc_entries,
            "meta": _meta_of(cfg, max_day, all_gaps),
            "limits": limits,
        }
    except Exception as exc:
        return _err(exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _resolve_vm(cur, mark, inv, vm_id, has_table=True):
    """Resolve a VM strictly within server-authorized vCenters (no WHERE name = fallback)."""
    raw = str(vm_id or "").strip()
    if not raw:
        return None, "", ""
    live = inv["vm_by_key"].get(raw)
    if live:
        return live, live["vc_uuid"], live["vm_uuid"]
    if ":" in raw:
        left, right = raw.split(":", 1)
        left_cf = left.casefold()
        lk = (left_cf, right.casefold())
        live = inv["vm_by_uuid"].get(lk)
        if live:
            return live, live["vc_uuid"], live["vm_uuid"]
        vc_info = inv["vcs_by_uuid"].get(left_cf)
        if not vc_info:
            return None, "", ""
        if has_table:
            rows = _q(
                cur, mark,
                "SELECT vc_uuid, vm_uuid FROM vm_metric_day "
                "WHERE vc_uuid = %s AND vm_uuid = %s ORDER BY utc_day DESC LIMIT 1",
                (vc_info["vc_uuid"], right),
            )
            if rows:
                return None, str(rows[0][0]), str(rows[0][1])
        return None, "", ""
    raw_cf = raw.casefold()
    for cand in inv["vms"]:
        if cand["id"] == raw or cand["name"] == raw or (cand["vm_uuid"] and cand["vm_uuid"].casefold() == raw_cf):
            return cand, cand["vc_uuid"], cand["vm_uuid"]
    return None, "", ""


def _build_events(daily_rows, tz):
    """Derive resize, reboot, rename, and CPU-limit events; reboot day uses report_time_zone."""
    events = []
    prev = None
    seen_boots = set()
    for r in daily_rows:
        d = _as_date(r.get("utc_day"))
        if not d:
            continue
        day_ms = int(dt.datetime(d.year, d.month, d.day, 12, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        day_key = str(d)
        boot = _as_dt_utc(r.get("boot_time"))
        if boot:
            b_sec = int(boot.timestamp())
            b_key = b_sec // 60
            if b_key not in seen_boots and boot.date() == d:
                seen_boots.add(b_key)
                events.append({
                    "t": b_sec * 1000,
                    "day": boot.astimezone(tz).date().isoformat(),
                    "kind": "reboot",
                    "text": "Restarted (%s)" % _fmt_time(b_sec, tz),
                })
        if prev is not None:
            oc, nc = prev.get("cpus") or 0, r.get("cpus") or 0
            om, nm = prev.get("memory_mb") or 0, r.get("memory_mb") or 0
            if oc and nc and (oc != nc or (om and nm and om != nm)):
                og = int(round(om / 1024.0)) if om else 0
                ng = int(round(nm / 1024.0)) if nm else 0
                events.append({
                    "t": day_ms,
                    "day": day_key,
                    "kind": "resize",
                    "text": "Size changed: %d \u2192 %d vCPU, %d \u2192 %d GB" % (oc, nc, og, ng),
                })
            on, nn = str(prev.get("name") or ""), str(r.get("name") or "")
            if on and nn and on != nn:
                events.append({
                    "t": day_ms,
                    "day": day_key,
                    "kind": "rename",
                    "text": "Renamed from %s - history kept" % on,
                })
            ol = prev.get("cpu_limit_mhz")
            nl = r.get("cpu_limit_mhz")
            if ol != nl and nl is not None and int(nl) >= 0:
                events.append({
                    "t": day_ms,
                    "day": day_key,
                    "kind": "limit",
                    "text": "CPU limit %s MHz set" % format(int(nl), ","),
                })
        prev = r
    events.sort(key=lambda e: e["t"])
    return events


def _unpack_point_series(blob_rows, vm_cfg, from_sec, next_sec):
    """Unpack stored 300-second blobs strictly inside [from_sec, next_sec).

    Never bridges missing data: MISSING slots emit null. Never pulls samples outside bounds.
    """
    by_day = {}
    for row in blob_rows:
        d = _as_date(row[0])
        step = int(row[1] or 300)
        if not d or step != 300:
            continue
        by_day[d] = row
    vm_cpus = vm_cfg.get("cpus") or 0
    vm_mem = vm_cfg.get("memory_mb") or 0
    host_mhz = vm_cfg.get("host_mhz") or 0
    raw_slots = {k: {} for k in ("cpu", "mem", "ready", "balloon", "swapped")}
    for d in sorted(by_day):
        _, step, day_cpus, day_mem, day_mhz, *blobs = by_day[d]
        eff_cpus = day_cpus or vm_cpus or 0
        eff_mem = day_mem or vm_mem or 0
        eff_mhz = host_mhz or day_mhz or 0
        midnight = int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc).timestamp())
        unpacked = {k: store.unpack(b, step) for k, b in zip(BLOB_COLS, blobs)}
        for i in range(288):
            t_s = midnight + i * 300
            if t_s < from_sec or t_s >= next_sec:
                continue
            cpu_v = None
            mhz_raw = unpacked["mhz"][i]
            cpu_raw = unpacked["cpu"][i]
            if mhz_raw != store.MISSING and vm_cpus > 0 and eff_mhz > 0:
                cpu_v = round(float(mhz_raw) * 100.0 / float(vm_cpus * eff_mhz), 1)
            elif cpu_raw != store.MISSING:
                sc = (float(eff_cpus) / float(vm_cpus)) if (eff_cpus > 0 and vm_cpus > 0 and eff_cpus != vm_cpus) else 1.0
                cpu_v = round((float(cpu_raw) / 100.0) * sc, 1)
            mem_raw = unpacked["mem"][i]
            mem_v = None
            if mem_raw != store.MISSING:
                sc = (float(eff_mem) / float(vm_mem)) if (eff_mem > 0 and vm_mem > 0 and eff_mem != vm_mem) else 1.0
                mem_v = round((float(mem_raw) / 100.0) * sc, 1)
            rdy_raw = unpacked["ready"][i]
            rdy_v = None
            if rdy_raw != store.MISSING and eff_cpus > 0:
                rdy_v = round(float(rdy_raw) / float(step * 10.0 * eff_cpus), 2)
            bal_raw = unpacked["balloon"][i]
            bal_v = round(float(bal_raw) / 1024.0, 1) if bal_raw != store.MISSING else None
            swp_raw = unpacked["swapped"][i]
            swp_v = round(float(swp_raw) / 1024.0, 1) if swp_raw != store.MISSING else None
            raw_slots["cpu"][t_s] = cpu_v
            raw_slots["mem"][t_s] = mem_v
            raw_slots["ready"][t_s] = rdy_v
            raw_slots["balloon"][t_s] = bal_v
            raw_slots["swapped"][t_s] = swp_v

    pts = {}
    start_slot = ((from_sec + 299) // 300) * 300
    for m in ("cpu", "mem", "ready", "balloon", "swapped"):
        arr = []
        for t_s in range(start_slot, next_sec, 300):
            arr.append([t_s * 1000, raw_slots[m].get(t_s)])
        pts[m] = arr

    gaps = []
    cpu_arr = pts["cpu"]
    first_ok = next((idx for idx, p in enumerate(cpu_arr) if p[1] is not None), None)
    last_ok = next((idx for idx in range(len(cpu_arr) - 1, -1, -1) if cpu_arr[idx][1] is not None), None)
    if first_ok is not None and last_ok is not None and last_ok > first_ok:
        run_start = None
        for idx in range(first_ok + 1, last_ok + 1):
            if cpu_arr[idx][1] is None:
                if run_start is None:
                    run_start = idx
            elif run_start is not None:
                if idx - run_start >= 2:
                    gaps.append({
                        "from": cpu_arr[run_start][0],
                        "to": cpu_arr[idx][0],
                        "kind": "nodata",
                        "why": "No readings",
                    })
                run_start = None
    return pts, gaps


def _daily_missing_gaps(win_from, win_to, present_dates, first_vm_day, today_utc):
    """Build explicit missing-day gap ranges strictly inside (first_vm_day, today_utc)."""
    if not first_vm_day or not win_from or not win_to or win_to < win_from:
        return []
    gaps = []
    run_start = None
    cur_d = win_from
    end_check = min(win_to, today_utc - dt.timedelta(days=1))

    def _emit(start_d, end_incl_d):
        cnt = (end_incl_d - start_d).days + 1
        g_from = int(dt.datetime(start_d.year, start_d.month, start_d.day, 0, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        g_to = int(dt.datetime(end_incl_d.year, end_incl_d.month, end_incl_d.day, 23, 59, tzinfo=dt.timezone.utc).timestamp() * 1000)
        gaps.append({
            "from": g_from,
            "to": g_to,
            "kind": "nodata",
            "why": "No readings (UTC day)" if cnt == 1 else "No readings (%d UTC days)" % cnt,
        })

    while cur_d <= end_check:
        if cur_d > first_vm_day and cur_d not in present_dates:
            if run_start is None:
                run_start = cur_d
        elif run_start is not None:
            _emit(run_start, cur_d - dt.timedelta(days=1))
            run_start = None
        cur_d += dt.timedelta(days=1)
    if run_start is not None:
        _emit(run_start, end_check)
    return gaps


def _format_stored_sizing(rs_reader, vc_uuid, vm_uuid, now_s, hide_choices=None, exclude_vms=None):
    """Read stored right-sizing verdict via the shared RightsizeReader. Never computes one."""
    if rs_reader is None or not vc_uuid or not vm_uuid:
        return {"present": False}
    item = rs_reader.read_vm(
        vc_uuid, vm_uuid, now=now_s, hide_choices=hide_choices, exclude_vms=exclude_vms,
    )
    if not item:
        return {"present": False}
    return {
        "present": True,
        "id": item["id"],
        "verdict": item["verdict"],
        "lane": item["lane"],
        "lane_reason": item["lane_reason"],
        "confidence": item["confidence"],
        "cpu": item["cpu"],
        "mem": item["mem"],
        "reason": item["reason"],
        "run_text": item["run_text"],
        "stale": bool(item["stale"]),
        "href": "#rightsize/vm/" + quote(item["id"], safe=""),
    }


def vm_detail(connect, mark, view, cfg, cn, vm_id, range_key="30d", day_str="", now=None,
              rs_reader=None, hide_choices=None, exclude_vms=None):
    """GET /api/ops/vm-history/vm — stored daily series (7d/30d/100d), 24h or 1-day 5-min points."""
    if not _access_allowed(cfg, cn):
        return 403, {"error": "Access denied."}
    vm_id, err = _parse_vm_id(vm_id)
    if err:
        return err
    range_key, err = _parse_range(range_key)
    if err:
        return err
    day_str, drill_day, err = _parse_day(day_str)
    if err:
        return err

    now_s = float(now if now is not None else time.time())
    tz, _ = _tz_info(cfg)
    limits = _limits_of(cfg)
    point_days = int(getattr(cfg, "vm_metrics_point_days", 100) or 0)
    if connect is None or not getattr(cfg, "report_db", None):
        return 200, {
            "ok": False, "configured": False, "empty_reason": "not_configured",
            "vm": None, "series": {}, "daily": [], "events": [], "gaps": [],
            "sizing": {"present": False}, "sources": [], "meta": _meta_of(cfg, None, []),
            "limits": limits,
        }
    if store is None:
        return _err("vm_metrics helper module missing")

    inv = _live_inventory(view, cfg)
    conn = None
    try:
        conn = connect()
        cur = conn.cursor()
        has_table, ver_err = _check_schema(cur, mark)
        if ver_err:
            return _err(ver_err)
        live, vc_uuid, vm_uuid = _resolve_vm(cur, mark, inv, vm_id, has_table=has_table)
        if not live and not vm_uuid:
            return 404, dict(NOT_FOUND_BODY)

        vc_info = inv["vcs_by_uuid"].get(vc_uuid.casefold()) if vc_uuid else None
        same_host_count = len(inv["host_vms"].get((live["vc_id"], live["host"].casefold()), [])) if (live and live["host"]) else 1
        base_vm = dict(live) if live else {
            "key": "%s:%s" % (vc_uuid, vm_uuid),
            "id": vm_uuid,
            "name": vm_id,
            "site": (vc_info or {}).get("site") or "",
            "vc": (vc_info or {}).get("name") or vc_uuid,
            "vc_short": (vc_info or {}).get("short") or _short(vc_uuid),
            "vc_uuid": vc_uuid,
            "vm_uuid": vm_uuid,
            "host": "", "host_short": "", "host_id": "", "host_mhz": 0, "cluster": "",
            "svc": "VMware Workload", "pri": "P3", "power": "Powered On", "powered_off": False,
            "cpus": 0, "memory_mb": 0, "mem_gb": None, "sizing": "", "ha": "",
        }
        today_utc = dt.datetime.fromtimestamp(now_s, dt.timezone.utc).date()

        # ---------- day= drill-down (N4): ONE bounded query, no metadata, no rs_reader, no p95 ----------
        if drill_day:
            local_start = dt.datetime.combine(drill_day, dt.time(0, 0), tzinfo=tz)
            local_next = dt.datetime.combine(drill_day + dt.timedelta(days=1), dt.time(0, 0), tzinfo=tz)
            from_sec = int(local_start.timestamp())
            next_sec = int(local_next.timestamp())
            to_sec = next_sec - 300
            utc_start = dt.datetime.fromtimestamp(from_sec, dt.timezone.utc).date()
            utc_end = dt.datetime.fromtimestamp(next_sec - 1, dt.timezone.utc).date()

            raw_rows = _q(
                cur, mark,
                "SELECT " + ",".join(DAY_DRILL_COLS) + " FROM vm_metric_day "
                "WHERE vc_uuid = %s AND vm_uuid = %s AND utc_day BETWEEN %s AND %s "
                "AND step_seconds IN (300, 1800, 7200) ORDER BY utc_day, step_seconds",
                (vc_uuid, vm_uuid, utc_start, utc_end),
            ) if (has_table and vc_uuid and vm_uuid) else []
            dict_rows = _dict_rows(raw_rows, DAY_DRILL_COLS)
            win_daily = _pick_daily_rows(dict_rows)
            if win_daily:
                lr = win_daily[-1]
                if not base_vm["cpus"] and lr.get("cpus"):
                    base_vm["cpus"] = int(lr["cpus"])
                if not base_vm["memory_mb"] and lr.get("memory_mb"):
                    base_vm["memory_mb"] = int(lr["memory_mb"])
                    base_vm["mem_gb"] = round(base_vm["memory_mb"] / 1024.0, 1)
                if not base_vm["host_mhz"] and lr.get("host_mhz"):
                    base_vm["host_mhz"] = int(lr["host_mhz"])
                if not live and lr.get("name"):
                    base_vm["name"] = str(lr["name"])

            blob_rows = [
                (r["utc_day"], r["step_seconds"], r["cpus"], r["memory_mb"], r["host_mhz"],
                 r["cpu"], r["mhz"], r["ready"], r["mem"], r["consumed"], r["balloon"], r["swapped"])
                for r in dict_rows
                if int(r.get("step_seconds") or 0) == 300 and int(r.get("has_points") or 0) == 1
                and r.get("cpu") is not None
            ]
            pts, gaps = _unpack_point_series(blob_rows, base_vm, from_sec, next_sec)
            has_any_pt = any(pt[1] is not None for pt in pts["cpu"])
            detail_expired = False
            detail_note = ""
            if not has_any_pt:
                had_summary_only = any(int(r.get("has_points") or 0) == 0 or int(r.get("step_seconds") or 0) > 300 for r in dict_rows)
                older_than_keep = point_days > 0 and drill_day < (today_utc - dt.timedelta(days=point_days))
                if had_summary_only or older_than_keep:
                    detail_expired = True
                    detail_note = (
                        "5-minute detail is no longer kept for this day (kept %d days)." % point_days
                        if point_days > 0 else "5-minute detail is no longer kept for this day."
                    )
                else:
                    detail_note = "No 5-minute points recorded for this day."
            stats_level = 2 if any(int(r.get("maxlimited_n") or 0) > 0 or int(r.get("swapped_n") or 0) > 0 for r in win_daily) else 1
            events = [e for e in _build_events(win_daily, tz) if from_sec * 1000 <= e["t"] < next_sec * 1000]
            cov = {"days_present": 1 if has_any_pt else 0, "days_expected": 1, "text": day_str}
            return 200, {
                "ok": True, "configured": True,
                "empty_reason": "" if (has_any_pt or dict_rows) else "no_history",
                "vm": dict(base_vm, hist_state="ok" if has_any_pt else "none",
                           hist_text="day %s" % day_str, hist_days=cov["days_present"],
                           same_host_count=same_host_count, stats_level=stats_level),
                "range": range_key, "day": day_str,
                "coverage": cov,
                "detail_expired": detail_expired,
                "detail_note": detail_note,
                "series": {
                    "from": from_sec * 1000, "to": to_sec * 1000, "next_ms": next_sec * 1000,
                    "step": 300 * 1000, "step_text": "5-minute samples",
                    "pts": pts if has_any_pt else {},
                    "missing": {"swapped": ("Not collected: %s keeps statistics level 1" % base_vm["vc_short"]) if stats_level < 2 else ""},
                },
                "daily": [], "events": events, "gaps": gaps,
                "sizing": None,
                "sources": [],
                "meta": _meta_of(cfg, None, []),
                "limits": limits,
            }

        # ---------- Normal range (24h / 7d / 30d / 100d) ----------
        span_days = 2 if range_key == "24h" else int(range_key[:-1])
        win_to = today_utc
        win_from = win_to - dt.timedelta(days=span_days - 1)

        # Read stored right-sizing verdict independently of whether daily rows exist in this range.
        sizing_out = _format_stored_sizing(
            rs_reader, vc_uuid, vm_uuid, now_s, hide_choices=hide_choices, exclude_vms=exclude_vms
        )

        raw_sum = _dict_rows(
            _q(cur, mark,
               "SELECT " + ",".join(SUMMARY_COLS) + " FROM vm_metric_day "
               "WHERE vc_uuid = %s AND vm_uuid = %s AND utc_day BETWEEN %s AND %s "
               "AND step_seconds IN (300, 1800, 7200) ORDER BY utc_day, step_seconds",
               (vc_uuid, vm_uuid, win_from, win_to)),
            SUMMARY_COLS,
        ) if (has_table and vc_uuid and vm_uuid) else []
        all_daily = _pick_daily_rows(raw_sum)
        cov = _coverage(len(all_daily), win_from, win_to)
        newest_day = _as_date(all_daily[-1]["utc_day"]) if all_daily else None
        pub_source = None
        if vc_info and newest_day:
            stats_level = 2 if any(int(r.get("maxlimited_n") or 0) > 0 or int(r.get("swapped_n") or 0) > 0 for r in all_daily) else 1
            last_s = max((int(r.get("last_sample") or 0) for r in all_daily), default=0)
            pub_source = {
                "kind": "vCenter", "name": vc_info["name"], "short": vc_info["short"],
                "site": vc_info["site"], "vc_uuid": vc_uuid,
                "newest_day": str(newest_day), "newest_day_text": _fmt_day_short(newest_day),
                "as_of_text": _fmt_hm(last_s, tz) if last_s else "",
                "stats_level": stats_level,
                "stats_note": ("All counters read" if stats_level == 2 else
                               "Statistics level 1: no CPU demand, co-stop, active MB, swapped MB or limit time"),
            }
        else:
            stats_level = 1

        if not all_daily:
            hstate = "off" if base_vm["powered_off"] else "none"
            htext = "Powered off - no history in this range" if base_vm["powered_off"] else "No history in this range"
            return 200, {
                "ok": True, "configured": True,
                "empty_reason": "no_table" if not has_table else "no_history",
                "vm": dict(base_vm, hist_state=hstate, hist_text=htext, hist_days=0,
                           same_host_count=same_host_count, stats_level=stats_level),
                "range": range_key, "day": "",
                "coverage": cov,
                "window_from": str(win_from), "window_to": str(win_to),
                "series": {}, "daily": [], "events": [], "gaps": [],
                "sizing": sizing_out,
                "sources": [pub_source] if pub_source else [],
                "meta": _meta_of(cfg, None, []),
                "limits": limits,
            }

        latest_row = all_daily[-1]
        if not base_vm["cpus"] and latest_row.get("cpus"):
            base_vm["cpus"] = int(latest_row["cpus"])
        if not base_vm["memory_mb"] and latest_row.get("memory_mb"):
            base_vm["memory_mb"] = int(latest_row["memory_mb"])
            base_vm["mem_gb"] = round(base_vm["memory_mb"] / 1024.0, 1)
        if not base_vm["sizing"] and base_vm["cpus"] and base_vm["mem_gb"]:
            gb_txt = str(int(base_vm["mem_gb"])) if base_vm["mem_gb"] == int(base_vm["mem_gb"]) else str(base_vm["mem_gb"])
            base_vm["sizing"] = "%d vCPU \u00b7 %s GB" % (base_vm["cpus"], gb_txt)
        if not base_vm["host_mhz"] and latest_row.get("host_mhz"):
            base_vm["host_mhz"] = int(latest_row["host_mhz"])
        if not live and latest_row.get("name"):
            base_vm["name"] = str(latest_row["name"])

        first_vm_day = _as_date(all_daily[0]["utc_day"])
        last_sample = max((int(r.get("last_sample") or 0) for r in all_daily), default=0)
        events = _build_events(all_daily, tz)
        scaled_daily = [_scale_daily_row(r, base_vm) for r in all_daily]
        gaps = []

        if range_key == "24h":
            data_end_s = last_sample or int(dt.datetime(newest_day.year, newest_day.month, newest_day.day, 23, 55, tzinfo=dt.timezone.utc).timestamp())
            to_sec = data_end_s
            next_sec = to_sec + 300
            from_sec = next_sec - 86400
            blob_rows = _q(
                cur, mark,
                "SELECT utc_day, step_seconds, cpus, memory_mb, host_mhz, " + ",".join(BLOB_COLS) +
                " FROM vm_metric_day WHERE vc_uuid = %s AND vm_uuid = %s "
                "AND utc_day BETWEEN %s AND %s AND step_seconds = 300 AND has_points = 1 "
                "ORDER BY utc_day, step_seconds",
                (vc_uuid, vm_uuid, win_from, win_to),
            )
            pts, blob_gaps = _unpack_point_series(blob_rows, base_vm, from_sec, next_sec)
            gaps.extend(blob_gaps)
            series = {
                "from": from_sec * 1000, "to": to_sec * 1000,
                "step": 300 * 1000, "step_text": "5-minute samples", "pts": pts,
                "missing": {"swapped": ("Not collected: %s keeps statistics level 1" % base_vm["vc_short"]) if stats_level < 2 else ""},
            }
        else:
            # 7d / 30d / 100d: ZERO BLOBS. Stored daily p50/p95/max only; explicit nulls for missing days.
            from_sec = int(dt.datetime(win_from.year, win_from.month, win_from.day, 0, 0, tzinfo=dt.timezone.utc).timestamp())
            to_sec = int(dt.datetime(win_to.year, win_to.month, win_to.day, 23, 59, tzinfo=dt.timezone.utc).timestamp())
            by_day = {}
            for s in scaled_daily:
                d = _as_date(s["utc_day"])
                if d:
                    by_day[d] = s
            pts = {k: [] for k in ("cpu", "mem", "ready", "balloon", "swapped")}
            cur_d = win_from
            while cur_d <= win_to:
                t_ms = int(dt.datetime(cur_d.year, cur_d.month, cur_d.day, 12, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
                s = by_day.get(cur_d)
                if s is not None:
                    for m in ("cpu", "mem", "ready", "balloon", "swapped"):
                        mv = s[m]
                        pts[m].append([t_ms, mv["p95"], mv["max"], mv["p50"]])
                else:
                    for m in ("cpu", "mem", "ready", "balloon", "swapped"):
                        pts[m].append([t_ms, None, None, None])
                cur_d += dt.timedelta(days=1)
            gaps.extend(_daily_missing_gaps(win_from, win_to, set(by_day), first_vm_day, today_utc))
            series = {
                "from": from_sec * 1000, "to": to_sec * 1000,
                "step": 86400 * 1000, "step_text": "Stored daily p50\u2013p95 (UTC day) \u00b7 dots show busiest reading",
                "pts": pts,
                "missing": {"swapped": ("Not collected: %s keeps statistics level 1" % base_vm["vc_short"]) if stats_level < 2 else ""},
            }

        hstate = "off" if base_vm["powered_off"] else "ok"
        htext = "Powered off now - history up to when it was on" if base_vm["powered_off"] else cov["text"]
        daily_out = []
        for s in scaled_daily:
            d = _as_date(s["utc_day"])
            daily_out.append({
                "day": s["utc_day"], "day_short": _fmt_day_short(d),
                "n": s["n"], "expected": s["expected"],
                "step": "%dm" % (s["step_seconds"] // 60) if s["step_seconds"] > 300 else "5m",
                "cpus": s["cpus"], "memory_mb": s["memory_mb"],
                "cpu": s["cpu"], "mem": s["mem"], "ready": s["ready"],
                "balloon": s["balloon"], "swapped": s["swapped"],
            })

        win_events = [e for e in events if series["from"] <= e["t"] <= series["to"] + 86400 * 1000]
        return 200, {
            "ok": True, "configured": True, "empty_reason": "",
            "vm": dict(base_vm, hist_state=hstate, hist_text=htext, hist_days=cov["days_present"],
                       same_host_count=same_host_count, stats_level=stats_level),
            "range": range_key, "day": "",
            "coverage": cov,
            "window_from": str(win_from), "window_to": str(win_to),
            "series": series, "daily": daily_out, "events": win_events,
            "gaps": gaps, "sizing": sizing_out,
            "sources": [pub_source] if pub_source else [],
            "meta": _meta_of(cfg, newest_day, []),
            "limits": limits,
        }
    except Exception as exc:
        return _err(exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def host_tiles(connect, mark, view, cfg, cn, vm_id, range_key="7d", measure="cpu", day_str="", limit=16, now=None):
    """GET /api/ops/vm-history/host — bounded same-host small multiples (<= 16 VMs), no computed p95."""
    if not _access_allowed(cfg, cn):
        return 403, {"error": "Access denied."}
    vm_id, err = _parse_vm_id(vm_id)
    if err:
        return err
    range_key, err = _parse_range(range_key)
    if err:
        return err
    measure, err = _parse_measure(measure)
    if err:
        return err
    lim_n, err = _parse_bounded_int(limit, "limit", lo=1, hi=16)
    if err:
        return err
    day_str, drill_day, err = _parse_day(day_str)
    if err:
        return err

    now_s = float(now if now is not None else time.time())
    tz, _ = _tz_info(cfg)
    limits = _limits_of(cfg)
    unit = "MB" if measure in ("balloon", "swapped") else "%"
    lim_val = limits["taken_mb"] if unit == "MB" else limits[measure]

    if connect is None or not getattr(cfg, "report_db", None):
        return 200, {
            "ok": False, "configured": False, "empty_reason": "not_configured",
            "host": "", "total_vms": 0, "shown_vms": 0, "truncated": False,
            "range": range_key, "measure": measure, "unit": unit, "limit": lim_val,
            "shared_max": 100 if unit == "%" else 150, "res_label": "", "tiles": [],
        }
    if store is None:
        return _err("vm_metrics helper module missing")

    inv = _live_inventory(view, cfg)
    conn = None
    try:
        conn = connect()
        cur = conn.cursor()
        has_table, ver_err = _check_schema(cur, mark)
        if ver_err:
            return _err(ver_err)
        live, vc_uuid, vm_uuid = _resolve_vm(cur, mark, inv, vm_id, has_table=has_table)
        if not live and not vm_uuid:
            return 404, dict(NOT_FOUND_BODY)
        if not live or not live["host"]:
            peers = [live] if live else []
            host_label = live["host_short"] if live else ""
        else:
            peers = list(inv["host_vms"].get((live["vc_id"], live["host"].casefold()), [live]))
            host_label = live["host_short"] or live["host"]
        total_vms = len(peers)
        self_key = live["key"] if live else ""

        if not has_table:
            return 200, {
                "ok": True, "configured": True, "empty_reason": "no_table",
                "host": host_label, "total_vms": total_vms, "shown_vms": min(total_vms, lim_n),
                "truncated": total_vms > lim_n, "range": range_key, "measure": measure,
                "unit": unit, "limit": lim_val, "shared_max": 10 if measure == "ready" else (100 if unit == "%" else 150),
                "res_label": "", "tiles": [],
            }

        today_utc = dt.datetime.fromtimestamp(now_s, dt.timezone.utc).date()
        if drill_day:
            local_start = dt.datetime.combine(drill_day, dt.time(0, 0), tzinfo=tz)
            local_next = dt.datetime.combine(drill_day + dt.timedelta(days=1), dt.time(0, 0), tzinfo=tz)
            from_sec = int(local_start.timestamp())
            next_sec = int(local_next.timestamp())
            to_sec = next_sec - 300
            win_from = dt.datetime.fromtimestamp(from_sec, dt.timezone.utc).date()
            win_to = dt.datetime.fromtimestamp(next_sec - 1, dt.timezone.utc).date()
        else:
            span_days = 2 if range_key == "24h" else int(range_key[:-1])
            win_to = today_utc
            win_from = win_to - dt.timedelta(days=span_days - 1)
            to_sec = int(dt.datetime(win_to.year, win_to.month, win_to.day, 23, 55, tzinfo=dt.timezone.utc).timestamp())
            next_sec = to_sec + 300
            from_sec = int(dt.datetime(win_from.year, win_from.month, win_from.day, 0, 0, tzinfo=dt.timezone.utc).timestamp())

        # Rank all peers on this host via ONE zero-blob summary query when truncated.
        peer_uuids = [p["vm_uuid"] for p in peers if p.get("vm_uuid") and p.get("vc_uuid")]
        rank_score = {}
        if len(peers) > lim_n and peer_uuids and vc_uuid:
            marks = ",".join(["%s"] * len(peer_uuids))
            col_expr = {
                "cpu": "MAX(CASE WHEN mhz_p95 IS NOT NULL AND cpus > 0 AND host_mhz > 0 THEN (mhz_p95 * 100e0) / (cpus * host_mhz * 1e0) ELSE (cpu_p95 * 1e0) / 100e0 END)",
                "mem": "MAX(mem_p95)",
                "ready": "MAX(CASE WHEN cpus > 0 AND step_seconds > 0 THEN (ready_p95 * 1e0) / (step_seconds * 10e0 * cpus) ELSE NULL END)",
                "balloon": "MAX(balloon_max)",
                "swapped": "MAX(swapped_max)",
            }[measure]
            rrows = _q(
                cur, mark,
                "SELECT vm_uuid, " + col_expr + " FROM vm_metric_day "
                "WHERE vc_uuid = %s AND vm_uuid IN (" + marks + ") "
                "AND step_seconds IN (300, 1800, 7200) AND utc_day BETWEEN %s AND %s GROUP BY vm_uuid",
                [vc_uuid] + peer_uuids + [win_from, win_to],
            )
            rank_score = {str(uid).casefold(): float(val or 0) for uid, val in rrows}
            peers.sort(key=lambda p: (
                0 if p["key"] == self_key else 1,
                -rank_score.get(p["vm_uuid"].casefold(), -1),
                p["name"].lower(),
            ))
            selected = peers[:lim_n]
        else:
            selected = peers

        sel_uuids = [p["vm_uuid"] for p in selected if p.get("vm_uuid")]
        tiles = []
        sortable = []

        if drill_day or range_key == "24h":
            step_out = 300
            res_label = "5-min samples"
            if range_key == "24h" and not drill_day:
                from_sec = next_sec - 86400
            by_vm_blobs = collections.defaultdict(list)
            if sel_uuids and vc_uuid:
                marks = ",".join(["%s"] * len(sel_uuids))
                brows = _q(
                    cur, mark,
                    "SELECT vm_uuid, utc_day, step_seconds, cpus, memory_mb, host_mhz, " + ",".join(BLOB_COLS) +
                    " FROM vm_metric_day WHERE vc_uuid = %s AND vm_uuid IN (" + marks + ") "
                    "AND utc_day BETWEEN %s AND %s AND step_seconds = 300 AND has_points = 1 "
                    "ORDER BY vm_uuid, utc_day, step_seconds",
                    [vc_uuid] + sel_uuids + [win_from, win_to],
                )
                for r in brows:
                    by_vm_blobs[str(r[0]).casefold()].append(r[1:])
            for p in selected:
                brows_vm = by_vm_blobs.get(p["vm_uuid"].casefold()) or []
                is_self = p["key"] == self_key
                if p["powered_off"]:
                    tile = {
                        "id": p["key"], "name": p["name"], "svc": p["svc"], "is_self": is_self,
                        "hist_state": "off", "hist_days": 0, "days_expected": 1, "coverage_text": "Powered off",
                        "pts": [], "gaps": [], "missing": "",
                        "from": from_sec * 1000, "to": to_sec * 1000, "step": step_out * 1000,
                    }
                    sortable.append((0 if is_self else 1, -1, p["name"].lower(), tile))
                    continue
                if not brows_vm:
                    tile = {
                        "id": p["key"], "name": p["name"], "svc": p["svc"], "is_self": is_self,
                        "hist_state": "none", "hist_days": 0, "days_expected": 1, "coverage_text": "No history",
                        "pts": [], "gaps": [], "missing": "",
                        "from": from_sec * 1000, "to": to_sec * 1000, "step": step_out * 1000,
                    }
                    sortable.append((0 if is_self else 1, -1, p["name"].lower(), tile))
                    continue
                pts_map, gaps = _unpack_point_series(brows_vm, p, from_sec, next_sec)
                m_pts = pts_map[measure]
                good = [pt[1] for pt in m_pts if pt[1] is not None]
                peak_sort = max(good) if good else -1
                distinct_days = len({_as_date(r[0]) for r in brows_vm if _as_date(r[0])})
                tile = {
                    "id": p["key"], "name": p["name"], "svc": p["svc"], "is_self": is_self,
                    "hist_state": "ok" if good else "none",
                    "hist_days": distinct_days, "days_expected": (win_to - win_from).days + 1,
                    "coverage_text": "%d d" % distinct_days if good else "No history",
                    "pts": m_pts if good else [], "gaps": gaps, "missing": "",
                    "from": from_sec * 1000, "to": to_sec * 1000, "step": step_out * 1000,
                }
                sortable.append((0 if is_self else 1, -peak_sort, p["name"].lower(), tile))
        else:
            # 7d / 30d / 100d: ZERO BLOBS. Stored daily summaries only.
            res_label = "Stored daily p95 (UTC day)"
            by_vm_sum = collections.defaultdict(list)
            if sel_uuids and vc_uuid:
                marks = ",".join(["%s"] * len(sel_uuids))
                srows = _q(
                    cur, mark,
                    "SELECT vm_uuid, " + ",".join(SUMMARY_COLS) +
                    " FROM vm_metric_day WHERE vc_uuid = %s AND vm_uuid IN (" + marks + ") "
                    "AND utc_day BETWEEN %s AND %s AND step_seconds IN (300, 1800, 7200) "
                    "ORDER BY vm_uuid, utc_day, step_seconds",
                    [vc_uuid] + sel_uuids + [win_from, win_to],
                )
                for r in srows:
                    by_vm_sum[str(r[0]).casefold()].append(dict(zip(SUMMARY_COLS, r[1:])))
            for p in selected:
                drows = _pick_daily_rows(by_vm_sum.get(p["vm_uuid"].casefold()) or [])
                is_self = p["key"] == self_key
                cov = _coverage(len(drows), win_from, win_to)
                if p["powered_off"]:
                    tile = {
                        "id": p["key"], "name": p["name"], "svc": p["svc"], "is_self": is_self,
                        "hist_state": "off", "hist_days": 0, "days_expected": cov["days_expected"],
                        "coverage_text": "Powered off", "pts": [], "gaps": [], "missing": "",
                        "from": from_sec * 1000, "to": to_sec * 1000, "step": 86400 * 1000,
                    }
                    sortable.append((0 if is_self else 1, -1, p["name"].lower(), tile))
                    continue
                if not drows:
                    tile = {
                        "id": p["key"], "name": p["name"], "svc": p["svc"], "is_self": is_self,
                        "hist_state": "none", "hist_days": 0, "days_expected": cov["days_expected"],
                        "coverage_text": "No history", "pts": [], "gaps": [], "missing": "",
                        "from": from_sec * 1000, "to": to_sec * 1000, "step": 86400 * 1000,
                    }
                    sortable.append((0 if is_self else 1, -1, p["name"].lower(), tile))
                    continue
                scaled = [_scale_daily_row(r, p) for r in drows]
                by_day = {_as_date(s["utc_day"]): s for s in scaled if _as_date(s["utc_day"])}
                first_d = min(by_day) if by_day else None
                m_pts = []
                peak_sort = -1
                cur_d = win_from
                while cur_d <= win_to:
                    t_ms = int(dt.datetime(cur_d.year, cur_d.month, cur_d.day, 12, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
                    s = by_day.get(cur_d)
                    if s is not None:
                        mv = s[measure]
                        m_pts.append([t_ms, mv["p95"], mv["max"], mv["p50"]])
                        sv = mv["max"] if unit == "MB" else mv["p95"]
                        if sv is not None and sv > peak_sort:
                            peak_sort = sv
                    else:
                        m_pts.append([t_ms, None, None, None])
                    cur_d += dt.timedelta(days=1)
                tile_gaps = _daily_missing_gaps(win_from, win_to, set(by_day), first_d, today_utc)
                tile = {
                    "id": p["key"], "name": p["name"], "svc": p["svc"], "is_self": is_self,
                    "hist_state": "ok", "hist_days": cov["days_present"],
                    "days_expected": cov["days_expected"], "coverage_text": cov["text"],
                    "pts": m_pts, "gaps": tile_gaps, "missing": "",
                    "from": from_sec * 1000, "to": to_sec * 1000, "step": 86400 * 1000,
                }
                sortable.append((0 if is_self else 1, -peak_sort, p["name"].lower(), tile))

        sortable.sort(key=lambda item: (item[0], item[1], item[2]))
        tiles = [item[3] for item in sortable]

        if measure in ("cpu", "mem"):
            shared_max = 100.0
        else:
            hi = 10.0 if measure == "ready" else 150.0
            for t in tiles:
                for pt in t["pts"]:
                    v = pt[2] if (len(pt) > 2 and pt[2] is not None) else pt[1]
                    if v is not None and v > hi:
                        hi = float(v)
            if measure == "ready":
                shared_max = float(((int(hi) + 4) // 5) * 5) if hi > 10 else 10.0
            else:
                step = 50 if hi <= 200 else (100 if hi <= 1000 else 500)
                shared_max = float(((int(hi) + step - 1) // step) * step)

        return 200, {
            "ok": True, "configured": True, "empty_reason": "",
            "host": host_label, "total_vms": total_vms, "shown_vms": len(tiles),
            "truncated": total_vms > len(tiles),
            "range": range_key, "measure": measure, "unit": unit,
            "limit": lim_val, "shared_max": shared_max, "res_label": res_label,
            "tiles": tiles,
        }
    except Exception as exc:
        return _err(exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
