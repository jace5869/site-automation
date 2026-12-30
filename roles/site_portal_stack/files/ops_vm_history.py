# -*- coding: utf-8 -*-
"""Live VM performance history reader for VI & NetApp (release 1.207.0, daily only).

Reads vm_metric_day from the report database (MySQL 8.4 / MariaDB / SQLite test double)
through bounded, read-only SELECT queries strictly scoped to the vCenters this portal is
configured for (wall.collector.view()) and to what the viewer may see.

Design invariants:
- No process cache, no single-flight, no fingerprint query, no ETag/304 scheduler.
- List reads daily metrics plus at most one batch of stored Right-sizing references
  for visibility checks (zero per-VM queries, zero blob reads).
- Daily values only: list windows 7/30 days; VM sheet ranges 7d/30d/100d.
  No 24h range, no 5-minute blob reads, no day drill-down, no Same host view.
- One source of truth for a day's numbers: stored values as stored (percent of that day's
  configuration). Resizes appear as event markers only.
- Two configured vCenters sharing an instance UUID are refused before any DB query.
- Site and center filters are applied to configured vCenters before any DB query.
- "Days over" counts DISTINCT qualifying days in one SQL expression (ONLY_FULL_GROUP_BY safe).
- No sizing verdict is computed here; VM detail reads the stored result through the
  shared RightsizeReader used by the Right-sizing tab (#rightsize/vm/<id>).
- One strict input parser rejects duplicate keys and bounds string length before int() (<= 4 digits).
- Float literals (1e0, 10e0, 100e0) keep MySQL 8.4 and SQLite division identical.
"""
from __future__ import absolute_import, division, print_function

import collections
import datetime as dt
import re
import time
from urllib.parse import parse_qs, quote

import ops_rightsize

try:
    import ops_model
except ImportError:
    ops_model = None

ERROR_CODE = "SA-OPS-07"
BAD_INPUT_CODE = "SA-OPS-08"
LIST_DAYS = (7, 30)
VALID_RANGES = ("7d", "30d", "100d")
UNKNOWN_LIVE = "not known - not in the inventory now"
DEFAULT_LIMITS = {
    "cpu": 85.0,
    "mem": 90.0,
    "ready": 5.0,
    "taken_mb": 100.0,
}
SUMMARY_COLS = (
    "utc_day", "step_seconds", "name", "cpus", "memory_mb", "host_mhz",
    "cpu_limit_mhz", "mem_limit_mb", "boot_time", "last_sample",
    "cpu_p50", "cpu_p95", "cpu_p99", "cpu_max", "cpu_n",
    "mhz_p50", "mhz_p95", "mhz_p99", "mhz_max", "mhz_n",
    "ready_p50", "ready_p95", "ready_p99", "ready_max", "ready_n",
    "mem_p50", "mem_p95", "mem_p99", "mem_max", "mem_n",
    "consumed_p95", "consumed_max", "consumed_n",
    "balloon_p50", "balloon_p95", "balloon_p99", "balloon_max", "balloon_n",
    "swapped_p50", "swapped_p95", "swapped_p99", "swapped_max", "swapped_n",
    "maxlimited_max", "maxlimited_n",
)
CENTER_RE = re.compile(r"^[A-Z0-9_-]{1,32}$")
MAX_QUERY_LEN = 1024
MAX_QUERY_FIELDS = 10
MAX_INT_DIGITS = 4
MAX_ID_LEN = 256
EXPECTED_SCHEMA_VERSION = 1
NOT_FOUND_BODY = {"error": "Unknown VM."}
ALLOWED_PARAMS = {
    "list": frozenset(("days", "site", "center")),
    "vm": frozenset(("id", "range")),
}


def _short(name):
    s = str(name or "").strip()
    if not s:
        return ""
    return s if s.replace(".", "").isdigit() else s.split(".", 1)[0]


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


def _dup_vc_err(vcs_list):
    names = ", ".join(sorted({(v.get("short") or v.get("name") or v.get("vc_uuid") or "vCenter") for v in vcs_list}))
    return 409, {
        "ok": False,
        "configured": True,
        "code": ERROR_CODE,
        "error": "%s: Two configured vCenters share the same instance UUID (%s) - give each vCenter a unique instance UUID before reading history. See docs/SITE_PORTAL.md#sa-ops-07" % (ERROR_CODE, names),
        "cause": "duplicate vCenter instance UUID",
    }


def bad_input(what):
    msg = str(what or "invalid parameter").strip()[:120]
    return 400, {
        "ok": False,
        "code": BAD_INPUT_CODE,
        "error": "%s: invalid VM history request (%s) - use valid query values. See docs/SITE_PORTAL.md#sa-ops-08" % (BAD_INPUT_CODE, msg),
    }


def _is_missing_table_error(exc):
    code = exc.args[0] if getattr(exc, "args", ()) else None
    if code == 1146:
        return True
    low = str(exc or "").lower()
    return "no such table" in low or ("doesn't exist" in low and "vm_metric_day" in low)


# ---------- One strict input parser ----------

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
        return None, bad_input("range must be 7d, 30d, or 100d")
    return s, None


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

    Rejects unknown parameters and duplicate keys. Returns (params_dict, None) or (None, (400, body)).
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
    for key, vals in parsed.items():
        if key not in allowed:
            return None, bad_input("unexpected parameter %s" % key[:32])
        if len(vals) > 1:
            return None, bad_input("duplicate parameter %s" % key[:32])
    if endpoint == "list":
        days_raw = parsed["days"][0] if "days" in parsed else "7"
        days_n, err = _parse_bounded_int(days_raw, "days", allowed=LIST_DAYS)
        if err:
            return None, err
        has_site = "site" in parsed
        has_center = "center" in parsed
        site_val, err_s = _parse_center(parsed["site"][0]) if has_site else ("ALL", None)
        if err_s:
            return None, err_s
        center_val, err_c = _parse_center(parsed["center"][0]) if has_center else ("ALL", None)
        if err_c:
            return None, err_c
        if has_site and has_center and site_val != center_val:
            return None, bad_input("conflicting site and center parameters")
        return {"days": days_n, "site": center_val if has_center else site_val}, None
    vm_id, err = _parse_vm_id(parsed["id"][0] if "id" in parsed else "")
    if err:
        return None, err
    range_k, err = _parse_range(parsed["range"][0] if "range" in parsed else "30d")
    if err:
        return None, err
    return {"id": vm_id, "range": range_k}, None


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
    summary_days = int(getattr(cfg, "vm_metrics_summary_days", 400) or 0)
    keep_text = ("daily summaries %d days" % summary_days) if summary_days > 0 else "daily summaries kept indefinitely"
    return {
        "tz": tz_name,
        "summary_days": summary_days,
        "schedule": "History updates once a night (%s)" % tz_name,
        "keep_text": keep_text,
        "newest_day": str(newest_day) if newest_day else "",
        "newest_day_text": _fmt_day_short(newest_day) if newest_day else "",
        "update_line": _update_line(newest_day),
        "gaps": list(gaps or []),
    }


def _format_daily_row(row):
    """Format one stored vm_metric_day row AS STORED (percent of that day's configuration)."""
    day_cpus = int(row.get("cpus") or 0)
    day_mem = int(row.get("memory_mb") or 0)
    day_mhz = int(row.get("host_mhz") or 0)
    step = int(row.get("step_seconds") or 300)

    def _cpu_val(pct_raw, mhz_raw):
        if mhz_raw is not None and mhz_raw >= 0 and day_cpus > 0 and day_mhz > 0:
            return float(mhz_raw) * 100.0 / (day_cpus * day_mhz)
        if pct_raw is None or pct_raw < 0:
            return None
        return float(pct_raw) / 100.0

    def _mem_val(mem_raw):
        if mem_raw is None or mem_raw < 0:
            return None
        return float(mem_raw) / 100.0

    def _ready_val(raw):
        if raw is None or raw < 0 or day_cpus <= 0 or step <= 0:
            return None
        return float(raw) / (step * 10.0 * day_cpus)

    def _mb_val(raw_kb):
        if raw_kb is None or raw_kb < 0:
            return None
        return float(raw_kb) / 1024.0

    return {
        "utc_day": str(row.get("utc_day") or ""),
        "step_seconds": step,
        "cpus": day_cpus or None,
        "memory_mb": day_mem or None,
        "host_mhz": day_mhz or None,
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
    """Return (has_table, error_str). Called once per list_history call, never on vm_detail."""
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


def configured_vcenters(view, cfg):
    """Separate unique and ambiguous instance UUIDs before resolving any VM."""
    sources = (view or {}).get("sources") or {}
    vcs_by_uuid_all = collections.defaultdict(list)
    raw_by_vc_key = []

    for src_key, src in sorted(sources.items()):
        if not isinstance(src, dict):
            continue
        is_vc = str(src_key).startswith("vcenter:") or src.get("kind") == "vcenter"
        if not is_vc:
            continue
        vc_name = str(src.get("name") or str(src_key).split(":", 1)[-1])
        vc_id = vc_name.casefold()
        vc_short = _short(vc_name)
        snap = src.get("snap") if isinstance(src.get("snap"), dict) else {}
        vc_uuid = str(src.get("vc_uuid") or snap.get("vc_uuid") or "").strip()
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
            vcs_by_uuid_all[vc_uuid.casefold()].append(vc_info)
        raw_by_vc_key.append((vc_info, snap))

    dup_vc_uuids = {u: vcs for u, vcs in vcs_by_uuid_all.items() if len(vcs) > 1}
    vcs_by_uuid = {u: vcs[0] for u, vcs in vcs_by_uuid_all.items() if len(vcs) == 1}

    return vcs_by_uuid, dup_vc_uuids, raw_by_vc_key


def _live_inventory(view, cfg):
    vcs_by_uuid, dup_vc_uuids, raw_by_vc_key = configured_vcenters(view, cfg)
    vms = []
    dup_vms = []
    vm_by_key = {}
    dup_vm_by_key = {}
    vm_by_uuid = {}
    vms_by_vc = collections.defaultdict(list)

    for vc_info, snap in raw_by_vc_key:
        vc_id = vc_info["id"]
        vc_name = vc_info["name"]
        vc_short = vc_info["short"]
        vc_uuid = vc_info["vc_uuid"]
        site = vc_info["site"]
        is_dup_vc = bool(vc_uuid and vc_uuid.casefold() in dup_vc_uuids)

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
                "in_inventory": True,
            }
            if is_dup_vc:
                dup_vms.append(rec)
                dup_vm_by_key[key] = rec
            else:
                vms.append(rec)
                vm_by_key[key] = rec
                if vc_uuid:
                    vms_by_vc[vc_uuid.casefold()].append(rec)
                if unique_uuid and vc_uuid:
                    vm_by_uuid[(vc_uuid.casefold(), unique_uuid.casefold())] = rec

    return {
        "all_vcs": [vc for vc, _ in raw_by_vc_key],
        "vcs_by_uuid": vcs_by_uuid,
        "dup_vc_uuids": dup_vc_uuids,
        "vms": vms,
        "dup_vms": dup_vms,
        "vm_by_key": vm_by_key,
        "dup_vm_by_key": dup_vm_by_key,
        "vm_by_uuid": vm_by_uuid,
        "vms_by_vc": vms_by_vc,
    }


def _detect_vc_gaps(cur, mark, vc_uuid, start_day, completed_end_day, vc_info, excluded):
    """Detect completed UTC days with missing/low samples or backfill-only rows for ONE vCenter."""
    if not start_day or not completed_end_day or completed_end_day < start_day:
        return []
    omit = "AND vm_uuid NOT IN (" + ",".join(["%s"] * len(excluded)) + ") " if excluded else ""
    rows = _q(
        cur, mark,
        "SELECT utc_day, "
        "SUM(CASE WHEN step_seconds = 300 THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN step_seconds = 300 AND COALESCE(cpu_n, 0) < 259 THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN step_seconds > 300 THEN 1 ELSE 0 END) "
        "FROM vm_metric_day WHERE vc_uuid = %s AND step_seconds IN (300, 1800, 7200) "
        "AND utc_day BETWEEN %s AND %s " + omit +
        "GROUP BY utc_day ORDER BY utc_day",
        (vc_uuid, start_day, completed_end_day) + tuple(excluded),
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


def _stored_refs(cur, mark, pairs, hide_choices, rs_reader):
    """Resolve inventory references only for historical VMs on this page."""
    if not pairs or not (hide_choices or {}).get("entries"):
        return {}
    conn = rs_reader.connect() if rs_reader and rs_reader.connect else None
    try:
        if conn is not None:
            cur, mark = conn.cursor(), "%s"
        rows = []
        for at in range(0, len(pairs), 500):            # a few statements for the page, never one per VM
            part = pairs[at:at + 500]
            rows += _q(cur, mark,
                       "SELECT vc_uuid, vm_uuid, vcenter, vm_moref FROM vm_rightsize_result "
                       "WHERE (vc_uuid, vm_uuid) IN (" + ",".join(["(%s,%s)"] * len(part)) + ")",
                       [value for pair in part for value in pair])
    except Exception as exc:
        if _is_missing_table_error(exc):
            return {}  # Right-sizing has not run yet.
        raise
    finally:
        if conn is not None:
            conn.close()
    return {(vc.casefold(), vm.casefold()): dict(vcenter=name, vm_moref=moref)
            for vc, vm, name, moref in rows}


def _visible(rec, name, hide_choices, exclude_vms, today):
    # A live record names its vCenter "vc" and its VM id "id"; the shared matcher reads vcenter / vm_moref.
    moref = rec.get("vm_moref") or (rec.get("id") if rec.get("id") != rec.get("key") else "")
    rec = dict(rec, vcenter=rec.get("vcenter") or rec.get("vc") or "", vm_moref=moref or "")
    for candidate in {name, rec.get("name") or name}:
        if ops_rightsize._matches_exclude(candidate, exclude_vms):
            return False
        mode, _ = ops_rightsize._resolve_hide(dict(rec, name=candidate), rec.get("key"), hide_choices, today)
        if mode in ("hide", "ignore"):
            return False
    return True


def list_history(connect, mark, view, cfg, cn, days=7, site="ALL", now=None,
                 hide_choices=None, exclude_vms=None, rs_reader=None):
    """GET /api/ops/vm-history — daily metrics and one optional reference lookup."""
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

    # Apply site/center filter and check duplicate vCenter instance UUIDs BEFORE any DB query.
    inv = _live_inventory(view, cfg)
    selected_vcs = [vc for vc in inv["all_vcs"] if _site_matches(vc["site"], site_val)]
    conflicting_vcs = []
    seen_conflict = set()
    for vc in selected_vcs:
        u = (vc.get("vc_uuid") or "").casefold()
        if u and u in inv["dup_vc_uuids"] and u not in seen_conflict:
            seen_conflict.add(u)
            conflicting_vcs.extend(inv["dup_vc_uuids"][u])
    if conflicting_vcs:
        return _dup_vc_err(conflicting_vcs)

    allowed_vcs = sorted({vc["vc_uuid"] for vc in selected_vcs if vc.get("vc_uuid")})
    today_utc = dt.datetime.fromtimestamp(now_s, dt.timezone.utc).date()
    win_to = today_utc
    win_from = win_to - dt.timedelta(days=days_n - 1)
    tz, _ = _tz_info(cfg)
    today = dt.datetime.fromtimestamp(now_s, tz).date().isoformat()

    def visible(rec, name):
        return _visible(rec, name, hide_choices, exclude_vms, today)

    if not allowed_vcs:
        selected_vc_ids = {vc["id"] for vc in selected_vcs}
        items = []
        for live in inv["vms"]:
            if live["vc_id"] not in selected_vc_ids or not visible(live, live["name"]):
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
    mem_hi = limits["mem"]
    taken_hi = limits["taken_mb"]
    cpu_hi = float(limits["cpu"])
    ready_hi = float(limits["ready"])
    yesterday = today_utc - dt.timedelta(days=1)
    y_end = int(dt.datetime(yesterday.year, yesterday.month, yesterday.day, 23, 50, tzinfo=dt.timezone.utc).timestamp())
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

        aggregates = {}
        for vc_uuid in allowed_vcs:
            # Query 1 (fixed, zero blobs, float division for MySQL 8.4/SQLite parity, ONLY_FULL_GROUP_BY clean).
            # Days over = DISTINCT qualifying days via a single SQL CASE over per-day flags (rn = 1).
            # Completed-day aggregates are computed for BOTH < today_utc AND < yesterday so excusing
            # an unfinished yesterday never hides an earlier gap or partial day.
            aggregates[vc_uuid] = _q(
                cur, mark,
                "WITH picked AS ("
                "  SELECT vm_uuid, utc_day, step_seconds, name, cpus, memory_mb, host_mhz, "
                "         cpu_limit_mhz, mem_limit_mb, last_sample, cpu_n, "
                "         cpu_p95, cpu_max, mhz_p95, mhz_max, "
                "         mem_p95, ready_p95, balloon_max, swapped_max, maxlimited_max, "
                "         maxlimited_n, swapped_n, "
                "         CASE WHEN mhz_p95 IS NOT NULL AND mhz_p95 >= 0 AND cpus > 0 AND host_mhz > 0 "
                "              THEN (mhz_p95 * 100e0) / (cpus * host_mhz * 1e0) "
                "              WHEN cpu_p95 IS NOT NULL AND cpu_p95 >= 0 THEN (cpu_p95 * 1e0) / 100e0 "
                "              ELSE NULL END AS norm_cpu_p95, "
                "         COALESCE(mhz_max, "
                "                  CASE WHEN cpu_max IS NOT NULL AND cpu_max >= 0 AND cpus > 0 AND host_mhz > 0 "
                "                       THEN (cpu_max * 1e0 / 10000e0) * cpus * host_mhz "
                "                       ELSE mhz_p95 END) AS busiest_mhz, "
                "         ROW_NUMBER() OVER (PARTITION BY vm_uuid, utc_day ORDER BY step_seconds ASC) AS rn "
                "  FROM vm_metric_day "
                "  WHERE vc_uuid = %s AND utc_day BETWEEN %s AND %s AND step_seconds IN (300, 1800, 7200) "
                "), flagged AS ("
                "  SELECT vm_uuid, utc_day, step_seconds, last_sample, cpu_n, maxlimited_n, swapped_n, "
                "         FIRST_VALUE(name) OVER (PARTITION BY vm_uuid ORDER BY utc_day DESC) AS latest_name, "
                "         CASE WHEN norm_cpu_p95 >= %s THEN 1 ELSE 0 END AS over_cpu, "
                "         CASE WHEN mem_p95 IS NOT NULL AND mem_p95 / 100e0 >= %s THEN 1 ELSE 0 END AS over_mem, "
                "         CASE WHEN ready_p95 IS NOT NULL AND ready_p95 >= 0 AND cpus > 0 AND step_seconds > 0 "
                "                   AND ready_p95 / (step_seconds * 10e0 * cpus) >= %s THEN 1 ELSE 0 END AS over_ready, "
                "         CASE WHEN balloon_max / 1024e0 >= %s OR swapped_max / 1024e0 >= %s "
                "                   OR (mem_limit_mb IS NOT NULL AND mem_limit_mb >= 0 AND memory_mb > 0 AND mem_limit_mb < memory_mb) "
                "              THEN 1 ELSE 0 END AS over_balloon, "
                "         CASE WHEN (maxlimited_max IS NOT NULL AND maxlimited_max >= 0 AND cpus > 0 AND step_seconds > 0 "
                "                    AND (maxlimited_max * 1e0) >= step_seconds * 10e0 * cpus) "
                "                   OR (cpu_limit_mhz IS NOT NULL AND cpu_limit_mhz >= 0 AND busiest_mhz IS NOT NULL "
                "                       AND busiest_mhz >= 0.9e0 * cpu_limit_mhz) "
                "              THEN 1 ELSE 0 END AS over_limit "
                "  FROM picked WHERE rn = 1"
                ") "
                "SELECT vm_uuid, COUNT(*), MIN(utc_day), MAX(utc_day), MAX(last_sample), "
                "       SUM(over_cpu), "
                "       SUM(over_mem), "
                "       SUM(over_ready), "
                "       SUM(over_balloon), "
                "       SUM(over_limit), "
                "       SUM(CASE WHEN over_cpu = 1 OR over_mem = 1 OR over_ready = 1 OR over_balloon = 1 OR over_limit = 1 THEN 1 ELSE 0 END), "
                "       SUM(CASE WHEN utc_day < %s THEN 1 ELSE 0 END), "
                "       MIN(CASE WHEN utc_day < %s THEN utc_day ELSE NULL END), "
                "       SUM(CASE WHEN utc_day < %s AND COALESCE(cpu_n, 0) < (CASE step_seconds WHEN 300 THEN 259 WHEN 1800 THEN 43 ELSE 11 END) THEN 1 ELSE 0 END), "
                "       SUM(CASE WHEN utc_day < %s THEN 1 ELSE 0 END), "
                "       MIN(CASE WHEN utc_day < %s THEN utc_day ELSE NULL END), "
                "       SUM(CASE WHEN utc_day < %s AND COALESCE(cpu_n, 0) < (CASE step_seconds WHEN 300 THEN 259 WHEN 1800 THEN 43 ELSE 11 END) THEN 1 ELSE 0 END), "
                "       SUM(CASE WHEN COALESCE(maxlimited_n, 0) > 0 OR COALESCE(swapped_n, 0) > 0 THEN 1 ELSE 0 END), "
                "       MAX(latest_name) "
                "FROM flagged "
                "GROUP BY vm_uuid",
                (
                    vc_uuid, win_from, win_to,
                    cpu_hi, mem_hi, ready_hi, taken_hi, taken_hi,
                    today_utc, today_utc, today_utc,
                    yesterday, yesterday, yesterday,
                ),
            )

        retired = [(vc, row[0]) for vc, rows in aggregates.items() for row in rows
                   if (vc.casefold(), row[0].casefold()) not in inv["vm_by_uuid"]]
        refs = _stored_refs(cur, mark, retired, hide_choices, rs_reader)
        for vc_uuid, agg_rows in aggregates.items():
            vc_info = inv["vcs_by_uuid"].get(vc_uuid.casefold()) or {}
            vc_site = vc_info.get("site") or _site_of(vc_info.get("name") or "", cfg)
            live_vms = inv["vms_by_vc"].get(vc_uuid.casefold()) or []
            vc_newest = None
            vc_last_s = 0
            vc_opt_cnt = 0
            seen_uids = set()
            excluded = []
            visible_rows = []
            for r in agg_rows:
                vm_u = str(r[0] or "").strip()
                lk = vm_u.casefold()
                seen_uids.add(lk)
                pair = (vc_uuid.casefold(), lk)
                live = inv["vm_by_uuid"].get(pair)
                name = str(r[18] or (live["name"] if live else vm_u))
                if not visible(live or dict(refs.get(pair, {}), vc_uuid=vc_uuid, vm_uuid=vm_u), name):
                    excluded.append(vm_u)
                    continue
                visible_rows.append((r, vm_u, live, name))
                rmax = _as_date(r[3])
                if rmax and (vc_newest is None or rmax > vc_newest):
                    vc_newest = rmax
                rlast = int(r[4] or 0)
                if rlast > vc_last_s:
                    vc_last_s = rlast
                vc_opt_cnt += int(r[17] or 0)

            # Excuse ONLY yesterday when collection for yesterday has not finished yet.
            excuse_yesterday = (vc_newest == yesterday and vc_last_s > 0 and vc_last_s < y_end)
            completed_end_day = (today_utc - dt.timedelta(days=2)) if excuse_yesterday else yesterday

            if vc_newest and (max_day is None or vc_newest > max_day):
                max_day = vc_newest

            for r, vm_u, live, name in visible_rows:
                d_cnt = int(r[1] or 0)
                d_min = _as_date(r[2])
                ov_cpu = int(r[5] or 0)
                ov_mem = int(r[6] or 0)
                ov_rdy = int(r[7] or 0)
                ov_bal = int(r[8] or 0)
                ov_lim = int(r[9] or 0)
                ov_all = int(r[10] or 0)
                if excuse_yesterday:
                    completed_cnt = int(r[14] or 0)
                    completed_min_day = _as_date(r[15])
                    partial_completed = int(r[16] or 0)
                else:
                    completed_cnt = int(r[11] or 0)
                    completed_min_day = _as_date(r[12])
                    partial_completed = int(r[13] or 0)
                missing_interior = 0
                if completed_min_day is not None and completed_end_day >= completed_min_day:
                    expected_completed = (completed_end_day - completed_min_day).days + 1
                    missing_interior = max(0, expected_completed - min(completed_cnt, expected_completed))
                ov_gap = partial_completed + missing_interior
                cov = _coverage(d_cnt, win_from, win_to)
                hlabel = ("%d gap%s" % (ov_gap, "" if ov_gap == 1 else "s")) if ov_gap else cov["text"]
                all_items.append({
                    "id": live["key"] if live else ("%s:%s" % (vc_uuid, vm_u)),
                    "vm_uuid": vm_u,
                    "vc_uuid": vc_uuid,
                    "name": name,
                    "site": (live["site"] if live else "") or vc_site,
                    "vc_short": live["vc_short"] if live else (vc_info.get("short") or _short(vc_uuid)),
                    "host": live["host_short"] if live else "",
                    "svc": live["svc"] if live else "",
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
                    "hist_state": "ok",
                    "hist_label": hlabel,
                })

            for live in live_vms:
                uid = (live.get("vm_uuid") or "").casefold()
                if (uid and uid in seen_uids) or not visible(live, live["name"]):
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
            vc_gaps = _detect_vc_gaps(cur, mark, vc_uuid, win_from, completed_end_day, vc_info, excluded)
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


def _resolve_vm(inv, vm_id):
    """Resolve a VM strictly in memory against authorized vCenters (zero DB queries).

    Returns (live_or_None, vc_uuid, vm_uuid, dup_vcs_or_None).
    """
    raw = str(vm_id or "").strip()
    if not raw:
        return None, "", "", None
    dup_live = inv["dup_vm_by_key"].get(raw)
    if dup_live:
        u = dup_live["vc_uuid"].casefold()
        return None, "", "", inv["dup_vc_uuids"].get(u)
    live = inv["vm_by_key"].get(raw)
    if live:
        return live, live["vc_uuid"], live["vm_uuid"], None
    if ":" in raw:
        left, right = raw.split(":", 1)
        left_cf = left.casefold()
        if left_cf in inv["dup_vc_uuids"]:
            return None, "", "", inv["dup_vc_uuids"][left_cf]
        lk = (left_cf, right.casefold())
        live = inv["vm_by_uuid"].get(lk)
        if live:
            return live, live["vc_uuid"], live["vm_uuid"], None
        vc_info = inv["vcs_by_uuid"].get(left_cf)
        if not vc_info or not right:
            return None, "", "", None
        return None, vc_info["vc_uuid"], right, None
    raw_cf = raw.casefold()
    for cand in inv["vms"]:
        if cand["id"] == raw or cand["name"] == raw or (cand["vm_uuid"] and cand["vm_uuid"].casefold() == raw_cf):
            return cand, cand["vc_uuid"], cand["vm_uuid"], None
    for cand in inv["dup_vms"]:
        if cand["id"] == raw or cand["name"] == raw or (cand["vm_uuid"] and cand["vm_uuid"].casefold() == raw_cf):
            u = cand["vc_uuid"].casefold()
            return None, "", "", inv["dup_vc_uuids"].get(u)
    return None, "", "", None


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
                    "text": "Restarted",
                })
        if prev is not None:
            oc, nc = prev.get("cpus"), r.get("cpus")
            om, nm = prev.get("memory_mb"), r.get("memory_mb")
            changes = []
            if oc and nc and oc != nc:
                changes.append("%d \u2192 %d vCPU" % (oc, nc))
            og, ng = ("%g" % round(m / 1024.0, 1) if m else "" for m in (om, nm))
            if og and ng and og != ng:                  # 512 MB reads 0.5 GB, never 0
                changes.append("%s \u2192 %s GB" % (og, ng))
            if changes:
                events.append({
                    "t": day_ms,
                    "day": day_key,
                    "kind": "resize",
                    "text": "Size changed: " + ", ".join(changes),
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
    if not item or item.get("ignored"):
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


def vm_detail(connect, mark, view, cfg, cn, vm_id, range_key="30d", now=None,
              rs_reader=None, hide_choices=None, exclude_vms=None):
    """GET /api/ops/vm-history/vm — stored daily rows only (7d/30d/100d), zero metadata queries."""
    if not _access_allowed(cfg, cn):
        return 403, {"error": "Access denied."}
    vm_id, err = _parse_vm_id(vm_id)
    if err:
        return err
    range_key, err = _parse_range(range_key)
    if err:
        return err

    now_s = float(now if now is not None else time.time())
    tz, _ = _tz_info(cfg)
    limits = _limits_of(cfg)
    if connect is None or not getattr(cfg, "report_db", None):
        return 200, {
            "ok": False, "configured": False, "empty_reason": "not_configured",
            "vm": None, "series": {}, "daily": [], "events": [], "gaps": [],
            "sizing": {"present": False}, "sources": [], "meta": _meta_of(cfg, None, []),
            "limits": limits,
        }

    inv = _live_inventory(view, cfg)
    live, vc_uuid, vm_uuid, dup_vcs = _resolve_vm(inv, vm_id)
    if dup_vcs:
        return _dup_vc_err(dup_vcs)
    if not live and not vm_uuid:
        return 404, dict(NOT_FOUND_BODY)

    vc_info = inv["vcs_by_uuid"].get(vc_uuid.casefold()) if vc_uuid else None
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
        "svc": "", "pri": UNKNOWN_LIVE, "power": UNKNOWN_LIVE, "powered_off": False,
        "cpus": 0, "memory_mb": 0, "mem_gb": None, "sizing": "", "ha": "",
        "in_inventory": False,
    }
    today_utc = dt.datetime.fromtimestamp(now_s, dt.timezone.utc).date()
    span_days = int(range_key[:-1])
    win_to = today_utc
    win_from = win_to - dt.timedelta(days=span_days - 1)

    conn = None
    try:
        conn = connect()
        cur = conn.cursor()
        has_table = True
        raw_sum = []
        if vc_uuid and vm_uuid:
            try:
                raw_sum = _dict_rows(
                    _q(cur, mark,
                       "SELECT " + ",".join(SUMMARY_COLS) + " FROM vm_metric_day "
                       "WHERE vc_uuid = %s AND vm_uuid = %s AND utc_day BETWEEN %s AND %s "
                       "AND step_seconds IN (300, 1800, 7200) ORDER BY utc_day, step_seconds",
                       (vc_uuid, vm_uuid, win_from, win_to)),
                    SUMMARY_COLS,
                )
            except Exception as q_exc:
                if _is_missing_table_error(q_exc):
                    has_table = False
                else:
                    raise

        all_daily = _pick_daily_rows(raw_sum) if has_table else []
        name = (all_daily and all_daily[-1].get("name")) or base_vm["name"]
        today = dt.datetime.fromtimestamp(now_s, tz).date().isoformat()
        rec = live
        if not rec:
            refs = _stored_refs(cur, mark, [(vc_uuid, vm_uuid)], hide_choices, rs_reader)
            rec = dict(refs.get((vc_uuid.casefold(), vm_uuid.casefold()), {}), vc_uuid=vc_uuid, vm_uuid=vm_uuid)
        if not _visible(rec, name, hide_choices, exclude_vms, today):
            return 404, dict(NOT_FOUND_BODY)
        base_vm["name"] = str(name)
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

        # Read stored right-sizing verdict only through the shared RightsizeReader.
        sizing_out = _format_stored_sizing(
            rs_reader, vc_uuid, vm_uuid, now_s, hide_choices=hide_choices, exclude_vms=exclude_vms
        )

        if not all_daily:
            if not live and not has_table:
                return 200, {
                    "ok": True, "configured": True, "empty_reason": "no_table",
                    "vm": dict(base_vm, hist_state="none", hist_text="No history in this range",
                               hist_days=0, stats_level=stats_level),
                    "range": range_key, "coverage": cov,
                    "window_from": str(win_from), "window_to": str(win_to),
                    "series": {}, "daily": [], "events": [], "gaps": [],
                    "sizing": sizing_out, "sources": [], "meta": _meta_of(cfg, None, []),
                    "limits": limits,
                }
            hstate = "off" if base_vm["powered_off"] else "none"
            htext = "Powered off - no history in this range" if base_vm["powered_off"] else "No history in this range"
            return 200, {
                "ok": True, "configured": True,
                "empty_reason": "no_table" if not has_table else "no_history",
                "vm": dict(base_vm, hist_state=hstate, hist_text=htext, hist_days=0, stats_level=stats_level),
                "range": range_key, "coverage": cov,
                "window_from": str(win_from), "window_to": str(win_to),
                "series": {}, "daily": [], "events": [], "gaps": [],
                "sizing": sizing_out,
                "sources": [pub_source] if pub_source else [],
                "meta": _meta_of(cfg, None, []),
                "limits": limits,
            }

        first_vm_day = _as_date(all_daily[0]["utc_day"])
        events = _build_events(all_daily, tz)
        formatted_daily = [_format_daily_row(r) for r in all_daily]

        from_sec = int(dt.datetime(win_from.year, win_from.month, win_from.day, 0, 0, tzinfo=dt.timezone.utc).timestamp())
        to_sec = int(dt.datetime(win_to.year, win_to.month, win_to.day, 23, 59, tzinfo=dt.timezone.utc).timestamp())
        by_day = {}
        for s in formatted_daily:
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
        gaps = _daily_missing_gaps(win_from, win_to, set(by_day), first_vm_day, today_utc)
        series = {
            "from": from_sec * 1000, "to": to_sec * 1000,
            "step": 86400 * 1000, "step_text": "Stored daily p50\u2013p95 (UTC day) \u00b7 dots show busiest reading",
            "pts": pts,
            "missing": {"swapped": ("Not collected: %s keeps statistics level 1" % base_vm["vc_short"]) if stats_level < 2 else ""},
        }

        daily_out = []
        for s in formatted_daily:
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
            "vm": dict(base_vm, hist_state="ok", hist_text=cov["text"], hist_days=cov["days_present"],
                       stats_level=stats_level),
            "range": range_key,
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
