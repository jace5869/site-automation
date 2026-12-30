# -*- coding: utf-8 -*-
"""The vm_rightsize component of the report database (table vm_rightsize_result).

Stores each VM's right-sizing result so the VI & NetApp portal page's Right-sizing tab reads
it live instead of using a static snapshot. Follows site_vm_metrics_db.py conventions:
schema_version row, MySQL 8.4 safe SQL (no ON DUPLICATE KEY UPDATE VALUES()), and
ONLY_FULL_GROUP_BY safe queries.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import datetime as dt
import json
import uuid

try:
    from ansible.module_utils import site_report_db as db
except ImportError:
    import site_report_db as db  # noqa: E402

COMPONENT = "vm_rightsize"
SCHEMA_VERSION = 1
TABLE = "vm_rightsize_result"
STALE_HOURS = 36
LANES = ("back", "add", "check", "held", "wait", "none")
SOURCES = ("collector", "aria", "both", "vcenter", "none")

COLUMNS = (
    "vc_uuid", "vm_key", "vm_uuid", "vm_moref", "vcenter", "datacenter", "cluster", "esxi_host",
    "name", "guest_os", "windows", "verdict", "next_step", "confidence",
    "cpus_now", "cpus_suggested", "cpus_held",
    "mem_gb_now", "mem_gb_suggested", "mem_gb_held",
    "freed_vcpus", "freed_gb",
    "cpu_p95", "cpu_peak", "ready_p95", "mem_p95", "consumed_gb_p95",
    "balloon_mb_max", "swapped_mb_max",
    "cpu_busy_days", "mem_busy_days",
    "taken_back", "check_guest", "limited", "watch_flags", "cpu_limit_mhz",
    "cpu_hot_add", "mem_hot_add",
    "history_source", "days_used", "collector_days", "aria_days", "aria_left_out", "window_days",
    "history_since", "reason", "detail_json", "run_id", "run_at",
)

CREATE = """CREATE TABLE IF NOT EXISTS vm_rightsize_result (
  vc_uuid VARCHAR(64) NOT NULL,
  vm_key VARCHAR(128) NOT NULL,
  vm_uuid VARCHAR(64) NOT NULL DEFAULT '',
  vm_moref VARCHAR(64) NOT NULL DEFAULT '',
  vcenter VARCHAR(255) NOT NULL,
  datacenter VARCHAR(255) NOT NULL DEFAULT '',
  cluster VARCHAR(255) NOT NULL DEFAULT '',
  esxi_host VARCHAR(255) NOT NULL DEFAULT '',
  name VARCHAR(255) NOT NULL,
  guest_os VARCHAR(255) NOT NULL DEFAULT '',
  windows TINYINT NOT NULL DEFAULT 0,
  verdict VARCHAR(32) NOT NULL,
  next_step VARCHAR(32) NOT NULL,
  confidence VARCHAR(16) NOT NULL DEFAULT '',
  cpus_now INT NOT NULL,
  cpus_suggested INT NOT NULL,
  cpus_held INT,
  mem_gb_now DOUBLE NOT NULL,
  mem_gb_suggested DOUBLE NOT NULL,
  mem_gb_held DOUBLE,
  freed_vcpus INT NOT NULL DEFAULT 0,
  freed_gb DOUBLE NOT NULL DEFAULT 0,
  cpu_p95 DOUBLE,
  cpu_peak DOUBLE,
  ready_p95 DOUBLE,
  mem_p95 DOUBLE,
  consumed_gb_p95 DOUBLE,
  balloon_mb_max DOUBLE,
  swapped_mb_max DOUBLE,
  cpu_busy_days INT,
  mem_busy_days INT,
  taken_back TINYINT NOT NULL DEFAULT 0,
  check_guest TINYINT NOT NULL DEFAULT 0,
  limited TINYINT NOT NULL DEFAULT 0,
  watch_flags VARCHAR(32) NOT NULL DEFAULT '',
  cpu_limit_mhz BIGINT,
  cpu_hot_add TINYINT NOT NULL DEFAULT 0,
  mem_hot_add TINYINT NOT NULL DEFAULT 0,
  history_source VARCHAR(32) NOT NULL DEFAULT 'none',
  days_used DOUBLE NOT NULL DEFAULT 0,
  collector_days INT NOT NULL DEFAULT 0,
  aria_days INT NOT NULL DEFAULT 0,
  aria_left_out INT NOT NULL DEFAULT 0,
  window_days INT NOT NULL DEFAULT 60,
  history_since VARCHAR(16) NOT NULL DEFAULT '',
  reason TEXT NOT NULL,
  detail_json MEDIUMTEXT,
  run_id CHAR(36) NOT NULL,
  run_at DATETIME NOT NULL,
  PRIMARY KEY (vc_uuid, vm_key),
  KEY vm_rs_run (run_at),
  KEY vm_rs_step (next_step, cluster)
) """ + db.TABLE_OPTS

INSERT_SQL = (
    "INSERT INTO " + TABLE + " (" + ",".join(COLUMNS) + ") VALUES (" + ",".join(["%s"] * len(COLUMNS)) + ")"
)


class SchemaMismatch(RuntimeError):
    """Readers and writers must agree on vm_rightsize_result schema version."""


def _check_version(cur, required):
    cur.execute("SELECT version FROM schema_version WHERE component=%s", (COMPONENT,))
    version = cur.fetchone()
    if version and int(version[0]) != SCHEMA_VERSION:
        raise SchemaMismatch("unsupported %s schema version %s" % (COMPONENT, version[0]))
    if required and not version:
        raise SchemaMismatch("missing %s schema version" % COMPONENT)
    return version


def schema(conn, create, require_version=False):
    """Check or create vm_rightsize_result and its schema_version row.
    Version row is inserted first so an interrupted CREATE never leaves an unversioned table."""
    cur = conn.cursor()
    cur.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name IN (%s,%s)",
        (TABLE, "schema_version"),
    )
    tables = {r[0] for r in cur.fetchall()}
    if "schema_version" not in tables and create:
        cur.execute(db.SCHEMA_VERSION_TABLE)
    version = None
    if "schema_version" in tables or create:
        version = _check_version(cur, require_version and TABLE in tables)
    elif require_version and TABLE in tables:
        raise SchemaMismatch("missing %s schema version" % COMPONENT)
    if create:
        if not version:
            cur.execute(
                "INSERT IGNORE INTO schema_version (component,version,applied_at) VALUES (%s,%s,UTC_TIMESTAMP())",
                (COMPONENT, SCHEMA_VERSION),
            )
            conn.commit()
        if TABLE not in tables:
            cur.execute(CREATE)
        conn.commit()
    return TABLE in tables or create, create and (TABLE not in tables or not version)


def _fnum(value):
    if value is None or value == "":
        return None
    try:
        v = float(value)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def _inum(value):
    if value is None or value == "":
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _parse_utc(value):
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            return value.astimezone(dt.timezone.utc).replace(tzinfo=None, microsecond=0)
        return value.replace(microsecond=0)
    text = str(value or "").strip()
    if text:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo is not None:
            return parsed.astimezone(dt.timezone.utc).replace(tzinfo=None, microsecond=0)
        return parsed.replace(microsecond=0)
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, microsecond=0)


def classify_source(stats, verdict=""):
    """Classify the history source in one canonical key: collector, aria, both, vcenter, or none."""
    st = stats or {}
    if int(st.get("interval") or 0) == 300:
        coll = int(st.get("collector_days") or 0)
        aria = int(st.get("aria_days") or 0)
        if not coll and not aria and st.get("history_sources"):
            srcs = set(str(s) for s in st.get("history_sources") or ())
            has_c = any("collector" in s.lower() for s in srcs)
            has_a = any("aria" in s.lower() for s in srcs)
            if has_c and has_a:
                return "both"
            if has_c:
                return "collector"
            if has_a:
                return "aria"
        if coll > 0 and aria > 0:
            return "both"
        if coll > 0:
            return "collector"
        if aria > 0:
            return "aria"
        return "none"
    days = _fnum(st.get("days")) or 0.0
    if verdict == "Not enough history" or days <= 0 or not st.get("samples"):
        return "none"
    return "vcenter"


def _fmt_days(n):
    v = float(n or 0)
    if v == int(v):
        return "%d" % int(v)
    return "%.1f" % v


def source_words(source, collector_days=0, aria_days=0, days_used=0, aria_left_out=0, min_days=7):
    """Return (short_label, detail_label) in plain words with day counts."""
    coll = int(collector_days or 0)
    aria = int(aria_days or 0)
    left = int(aria_left_out or 0)
    days = _fnum(days_used) or 0.0
    md = int(min_days or 7)
    if source == "collector":
        detail = "vCenter collector (%d d)" % coll if coll > 0 else "vCenter collector (%s d)" % _fmt_days(days)
        short = "vCenter collector"
    elif source == "aria":
        detail = "Aria Operations (%d d)" % aria if aria > 0 else "Aria Operations (%s d)" % _fmt_days(days)
        short = "Aria Operations"
    elif source == "both":
        detail = "vCenter collector (%d d) + Aria Operations (%d d)" % (coll, aria)
        short = "vCenter collector + Aria Operations"
    elif source == "vcenter":
        detail = "vCenter averages (%s d)" % _fmt_days(days) if days > 0 else "vCenter averages"
        short = "vCenter averages"
    else:
        detail = "No history (%s of %d d)" % (_fmt_days(days), md) if days > 0 else "No history"
        short = "No history"
    if left > 0 and source in ("collector", "aria", "both"):
        detail += ", %d Aria %s left out" % (left, "day" if left == 1 else "days")
    return short, detail


def classify_next_step(vm, size, opts=None):
    """Assign exactly one lane matching the Variant B mockup rules."""
    o = opts or {}
    ready_warn = float(o.get("ready_warn_pct", 5.0))
    st = (vm or {}).get("stats") or {}
    s = size or {}
    verdict = str(s.get("verdict") or "About right")
    cpu_chg = ((s.get("cpu") or {}).get("change")) or ""
    mem_chg = ((s.get("mem") or {}).get("change")) or ""
    taken = bool(s.get("taken"))
    check_guest = bool(s.get("check_guest"))
    if not check_guest:
        check_guest = any("Check in the guest" in str(w) for w in (s.get("why") or ()))
    ready_p95 = _fnum(st.get("ready_p95"))
    ready_high = ready_p95 is not None and ready_p95 >= ready_warn
    limited = verdict == "Limited"
    is_check = limited or taken or (ready_high and cpu_chg == "up") or (check_guest and not cpu_chg and not mem_chg)
    held_cpu = _inum(s.get("held_cpu"))
    held_gb = _fnum(s.get("held_gb"))
    if verdict == "Not enough history":
        return "wait"
    if is_check:
        return "check"
    if verdict == "Too big":
        return "back"
    if verdict == "Too small":
        return "add"
    if verdict == "About right" and (held_cpu is not None or held_gb is not None):
        return "held"
    return "none"


def _vm_key(vm):
    uid = str(vm.get("vm_uuid") or "").strip()
    if uid:
        return uid[:128]
    moid = str(vm.get("moid") or "").strip()
    if moid:
        return ("moid:" + moid)[:128]
    return ("name:" + str(vm.get("name") or "").strip())[:128]


def _vc_key(vm, vc_uuids=None):
    v = str(vm.get("vc_uuid") or "").strip()
    if v:
        return v[:64]
    name = str(vm.get("vcenter") or "").strip()
    if vc_uuids and vc_uuids.get(name):
        return str(vc_uuids[name])[:64]
    return ("vc:" + name)[:64]


def _busy_count(days, threshold):
    if not isinstance(days, list):
        return None
    return sum(1 for item in days if isinstance(item, (list, tuple)) and len(item) >= 2 and item[1] is not None and float(item[1]) >= threshold)


def _reason_line(size):
    why = [str(w).strip().rstrip(".") for w in (size.get("why") or ()) if str(w).strip()]
    if why:
        return ". ".join(why)[:2000]
    notes = [str(n).strip().rstrip(".") for n in (size.get("notes") or ()) if str(n).strip()]
    return ". ".join(notes[:2])[:2000]


def row_from_vm(vm, run_id, run_at, opts=None, vc_uuids=None):
    """Build one DB insert tuple matching COLUMNS from a sized VM dict."""
    o = opts or {}
    s = vm.get("size") or {}
    st = vm.get("stats") or {}
    cpu = s.get("cpu") or {}
    mem = s.get("mem") or {}
    verdict = str(s.get("verdict") or "About right")
    next_step = classify_next_step(vm, s, o)
    source = classify_source(st, verdict)
    check_guest = bool(s.get("check_guest")) or any("Check in the guest" in str(w) for w in (s.get("why") or ()))
    cpu_high = float(o.get("cpu_high_pct", 85.0))
    mem_high = float(o.get("mem_high_pct", 90.0))
    if int(st.get("interval") or 0) == 300:
        cpu_busy = _inum(st.get("busy_days"))
        if (st.get("cpu_p95_exact", st.get("cpu_p95")) or 0) < cpu_high and st.get("recurring"):
            cpu_busy = _inum(st.get("recurring_days"))
        cpu_peak = _fnum(st.get("peak"))
    else:
        cpu_busy = _busy_count(st.get("cpu_days"), cpu_high)
        cpu_peak = _fnum(st.get("cpu_max"))
    mem_busy = _busy_count(st.get("mem_days"), mem_high)
    consumed_mb = _fnum(st.get("consumed_mb_p95"))
    consumed_gb = round(consumed_mb / 1024.0, 2) if consumed_mb is not None else None
    cpu_limit = _inum(vm.get("cpu_limit_mhz"))
    if cpu_limit is not None and cpu_limit < 0:
        cpu_limit = None
    watch = ",".join(str(w) for w in (s.get("watch") or ()))[:32]
    detail = {
        "why": [str(x) for x in (s.get("why") or ())],
        "notes": [str(x) for x in (s.get("notes") or ())],
        "doubts": [str(x) for x in (s.get("doubts") or ())],
        "history": [str(x) for x in (s.get("history") or ())],
        "watch": [str(x) for x in (s.get("watch") or ())],
        "cpu_change": str(cpu.get("change") or ""),
        "mem_change": str(mem.get("change") or ""),
        "year_cpu_day": _fnum(st.get("year_cpu_day")),
        "year_cpu_date": str(st.get("year_cpu_date") or ""),
        "year_mem_day": _fnum(st.get("year_mem_day")),
        "year_mem_date": str(st.get("year_mem_date") or ""),
        "mem_max": _fnum(st.get("mem_max")),
        "interval": _inum(st.get("interval")) or 0,
    }
    return (
        _vc_key(vm, vc_uuids),
        _vm_key(vm),
        str(vm.get("vm_uuid") or "")[:64],
        str(vm.get("moid") or "")[:64],
        str(vm.get("vcenter") or "")[:255],
        str(vm.get("datacenter") or "")[:255],
        str(vm.get("cluster") or "")[:255],
        str(vm.get("esxi_host") or "")[:255],
        str(vm.get("name") or "")[:255],
        str(vm.get("guest_os") or "")[:255],
        1 if vm.get("windows") else 0,
        verdict[:32],
        next_step[:32],
        str(s.get("confidence") or "")[:16],
        _inum(cpu.get("now")) or _inum(vm.get("cpus")) or 0,
        _inum(cpu.get("suggested")) or _inum(cpu.get("now")) or _inum(vm.get("cpus")) or 0,
        _inum(s.get("held_cpu")),
        _fnum(mem.get("now")) if _fnum(mem.get("now")) is not None else round((_fnum(vm.get("memory_mb")) or 0.0) / 1024.0, 2),
        _fnum(mem.get("suggested")) if _fnum(mem.get("suggested")) is not None else (_fnum(mem.get("now")) or 0.0),
        _fnum(s.get("held_gb")),
        _inum(s.get("freed_vcpus")) or 0,
        _fnum(s.get("freed_gb")) or 0.0,
        _fnum(st.get("cpu_p95")),
        cpu_peak,
        _fnum(st.get("ready_p95")),
        _fnum(st.get("mem_p95")),
        consumed_gb,
        _fnum(st.get("balloon_mb_max")),
        _fnum(st.get("swapped_mb_max")),
        cpu_busy,
        mem_busy,
        1 if s.get("taken") else 0,
        1 if check_guest else 0,
        1 if verdict == "Limited" else 0,
        watch,
        cpu_limit,
        1 if vm.get("cpu_hot_add") else 0,
        1 if vm.get("mem_hot_add") else 0,
        source,
        _fnum(st.get("days")) or 0.0,
        _inum(st.get("collector_days")) or 0,
        _inum(st.get("aria_days")) or 0,
        _inum(st.get("aria_left_out")) or 0,
        _inum(st.get("window_days")) or _inum(o.get("db_days")) or _inum(o.get("days")) or 60,
        str(st.get("history_since") or "")[:16],
        _reason_line(s),
        json.dumps(detail, separators=(",", ":"), ensure_ascii=False),
        str(run_id)[:36],
        run_at,
    )


def write_results(conn, vms, vcenters, run_at, opts=None, replace_vcenters=True, vc_uuids=None, run_id=None):
    """Replace saved results for the successfully read vCenters in one transaction.
    Uses DELETE + INSERT (no MySQL 8.4 deprecated ON DUPLICATE KEY UPDATE VALUES())."""
    ts = _parse_utc(run_at)
    rid = str(run_id or uuid.uuid4())[:36]
    ok_names = {str(v.get("name") or "") for v in (vcenters or ()) if v.get("ok")}
    if not ok_names:
        return 0
    vc_map = dict(vc_uuids or {})
    selected = [vm for vm in (vms or ()) if str(vm.get("vcenter") or "") in ok_names]
    rows = [row_from_vm(vm, rid, ts, opts, vc_uuids=vc_map) for vm in selected]
    # Deduplicate by primary key within one batch (last wins) so INSERT never collides.
    dedup = {}
    for row in rows:
        dedup[(row[0], row[1])] = row
    rows = list(dedup.values())

    ok_vc_keys = sorted({str(vc_map.get(name) or ("vc:" + name))[:64] for name in ok_names})
    cur = conn.cursor()
    try:
        if replace_vcenters:
            for vc_key in ok_vc_keys:
                cur.execute("DELETE FROM " + TABLE + " WHERE vc_uuid=%s", (vc_key,))
        else:
            for i in range(0, len(rows), 200):
                part = rows[i:i + 200]
                cur.execute(
                    "DELETE FROM " + TABLE + " WHERE (vc_uuid,vm_key) IN (" +
                    ",".join(["(%s,%s)"] * len(part)) + ")",
                    tuple(x for r in part for x in (r[0], r[1])),
                )
        for i in range(0, len(rows), 500):
            cur.executemany(INSERT_SQL, rows[i:i + 500])
        conn.commit()
        return len(rows)
    except Exception:
        conn.rollback()
        raise


def read_results(conn):
    """Read all rows from vm_rightsize_result (ONLY_FULL_GROUP_BY safe)."""
    present, _ = schema(conn, create=False, require_version=True)
    if not present:
        return {"present": False, "rows": [], "run_at": None}
    cur = conn.cursor()
    cur.execute("SELECT " + ",".join(COLUMNS) + " FROM " + TABLE + " ORDER BY vc_uuid, name")
    out = []
    newest = None
    for raw in cur.fetchall():
        rec = dict(zip(COLUMNS, raw))
        detail = {}
        if rec.get("detail_json"):
            try:
                parsed = json.loads(rec["detail_json"])
                if isinstance(parsed, dict):
                    detail = parsed
            except (TypeError, ValueError):
                detail = {}
        rec["detail"] = detail
        rec.pop("detail_json", None)
        ra = _parse_utc(rec["run_at"]) if rec.get("run_at") is not None else None
        rec["run_at"] = ra
        if ra is not None and (newest is None or ra > newest):
            newest = ra
        out.append(rec)
    return {"present": True, "rows": out, "run_at": newest}
