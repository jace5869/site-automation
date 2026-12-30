# -*- coding: utf-8 -*-
"""The vm_metrics component of the report database. Only a VM batch lives in memory."""
import datetime as dt
import struct
import zlib

try:
    from ansible.module_utils import site_report_db as db
except ImportError:
    import site_report_db as db

COMPONENT = "vm_metrics"
SCHEMA_VERSION = 1
TABLE = "vm_metric_day"
ARIA_TABLE = "vm_metric_aria_day"
COMPONENTS = {TABLE: COMPONENT, ARIA_TABLE: "vm_metrics_aria"}
SOURCES = {TABLE: "vCenter collector", ARIA_TABLE: "Aria Operations"}
MISSING = 0xffffffff
BASE = {"cpu.usage.average": "cpu", "cpu.usagemhz.average": "mhz", "cpu.ready.summation": "ready",
        "mem.usage.average": "mem", "mem.consumed.average": "consumed", "mem.vmmemctl.average": "balloon",
        "mem.swapinRate.average": "swap_in", "mem.swapoutRate.average": "swap_out"}
OPTIONAL = {"cpu.demand.average": "demand", "cpu.costop.summation": "costop", "mem.active.average": "active",
            "mem.swapped.average": "swapped", "cpu.maxlimited.summation": "maxlimited"}
COUNTERS = dict(BASE, **OPTIONAL)
NAMES = tuple(COUNTERS.values())
CONFIG = ("name", "cpus", "memory_mb", "cores_per_socket", "host_mhz", "cpu_limit_mhz", "mem_limit_mb",
          "cpu_reservation_mhz", "mem_reservation_mb", "boot_time")
KEY = ("vc_uuid", "vm_uuid", "utc_day", "step_seconds")
STATS = ("_p50", "_p95", "_p99", "_max", "_n")
CREATE = """CREATE TABLE IF NOT EXISTS vm_metric_day (
  vc_uuid CHAR(36) NOT NULL, vm_uuid CHAR(36) NOT NULL, utc_day DATE NOT NULL, step_seconds SMALLINT UNSIGNED NOT NULL,
  name VARCHAR(255) NOT NULL, cpus INT, memory_mb INT, cores_per_socket INT, host_mhz INT,
  cpu_limit_mhz BIGINT, mem_limit_mb BIGINT, cpu_reservation_mhz BIGINT, mem_reservation_mb BIGINT, boot_time DATETIME,
  last_sample BIGINT NOT NULL, cpu_run_85 SMALLINT UNSIGNED NOT NULL, has_points TINYINT NOT NULL DEFAULT 1,
  """ + ",\n  ".join(k + " BLOB, " + ", ".join(k + s + " INT UNSIGNED" for s in STATS) for k in NAMES) + """,
  PRIMARY KEY (vc_uuid, vm_uuid, utc_day, step_seconds),
  KEY vm_metric_latest (vc_uuid, step_seconds, vm_uuid, last_sample),
  KEY vm_metric_age (utc_day), KEY vm_metric_points (has_points, utc_day)
) """ + db.TABLE_OPTS
# Only column names from the constants above enter SQL. Values always go through the driver.
DATA = ("last_sample", "cpu_run_85") + tuple(k + s for k in NAMES for s in ("",) + STATS)
COLUMNS = KEY + CONFIG + DATA
INSERT = ("INSERT INTO vm_metric_day (" + ",".join(COLUMNS) + ") VALUES (" + ",".join(["%s"] * len(COLUMNS)) +
          ") ON DUPLICATE KEY UPDATE host_mhz=COALESCE(vm_metric_day.host_mhz,VALUES(host_mhz))," +
          ",".join(k + "=VALUES(" + k + ")" for k in DATA))
PACK = {step: struct.Struct("<%dI" % (86400 // step)) for step in (300, 1800, 7200)}


class SchemaMismatch(RuntimeError):
    """Readers must know how the samples are packed."""


def schema(conn, create, require_version=False, table=TABLE):
    component = COMPONENTS[table]
    cur = conn.cursor()
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name IN (%s,%s)",
                (table, "schema_version"))
    tables = {r[0] for r in cur.fetchall()}
    if "schema_version" not in tables and create:
        cur.execute(db.SCHEMA_VERSION_TABLE)
    version = None
    if "schema_version" in tables or create:
        version = check_version(cur, component, require_version and table in tables)
    elif require_version and table in tables:
        raise SchemaMismatch("missing %s schema version" % component)
    if create:
        # 1.205.0 (review): the Aria table's version row first. CREATE TABLE commits on its own, so the other order could
        # leave that table without its version after an interrupted first Import. The collector keeps its order.
        insert = ("INSERT IGNORE INTO schema_version (component,version,applied_at) VALUES (%s,%s,UTC_TIMESTAMP())",
                  (component, SCHEMA_VERSION))
        if not version and table == ARIA_TABLE:
            cur.execute(*insert)
            conn.commit()
        if table not in tables:
            cur.execute(CREATE.replace(TABLE, table))
        if not version and table != ARIA_TABLE:
            cur.execute(*insert)
        conn.commit()
    return table in tables or create, create and (table not in tables or not version)


def check_version(cur, component, required):
    cur.execute("SELECT version FROM schema_version WHERE component=%s", (component,))
    version = cur.fetchone()
    if version and version[0] != SCHEMA_VERSION:
        raise SchemaMismatch("unsupported %s schema version %s" % (component, version[0]))
    if required and not version:
        raise SchemaMismatch("missing %s schema version" % component)
    return version


def history_tables(conn, notes=None):
    """The collector's table must be right. The Aria table is optional: a doubtful one is left out with one note."""
    cur = conn.cursor()
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE() "
                "AND table_name IN (%s,%s,%s)", (TABLE, ARIA_TABLE, "schema_version"))
    present = {row[0] for row in cur.fetchall()}
    tables = []
    for table in [t for t in COMPONENTS if t in present]:
        try:
            if "schema_version" not in present:
                raise SchemaMismatch("missing schema version")
            check_version(cur, COMPONENTS[table], True)
        except SchemaMismatch as exc:
            if table == TABLE:
                raise
            if notes is not None:
                notes.append("Aria history not used: %s - run VM - import Aria history again" % exc)
            continue
        tables.append(table)
    return tables


def aria_days(conn, first, last):
    """(vCenter, UTC day) pairs the Aria import committed. A day is committed whole, so one row marks it done."""
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT vc_uuid, utc_day FROM vm_metric_aria_day WHERE utc_day BETWEEN %s AND %s", (first, last))
    return {(center, day if isinstance(day, dt.date) else dt.date.fromisoformat(str(day)[:10]))
            for center, day in cur.fetchall()}


def history(conn, tables, vc, ids, start, end, counters):
    """Select whole UTC days in priority order. A retained summary or empty row cannot claim a day."""
    if not set(counters) <= set(NAMES):
        raise ValueError("unknown counter")
    rows = {}
    cur = conn.cursor()
    for table in (TABLE, ARIA_TABLE):
        if table not in tables:
            continue
        cur.execute("SELECT vm_uuid,utc_day,cpus,memory_mb," + ",".join(counters) +
                    " FROM " + table + " WHERE vc_uuid=%s AND vm_uuid IN (" + ",".join(["%s"] * len(ids)) +
                    ") AND utc_day BETWEEN %s AND %s AND step_seconds=300 AND has_points=1 AND (" +
                    " OR ".join(k + "_n>0 AND " + k + " IS NOT NULL" for k in NAMES) + ")",
                    (vc,) + tuple(ids) + (start, end))
        for uid, day, *data in cur.fetchall():
            rows.setdefault(uid, {}).setdefault(day, (day, table, *data))
    return {uid: [days[d] for d in sorted(days)] for uid, days in rows.items()}


def latest(conn, vc):
    """Last actual slot per VM and interval. Retry each missing backfill separately."""
    cur = conn.cursor()
    cur.execute("SELECT vm_uuid,step_seconds,MAX(last_sample) FROM vm_metric_day WHERE vc_uuid=%s "
                "GROUP BY step_seconds,vm_uuid", (vc,))
    result = {}
    for vm, step, last in cur.fetchall():
        result.setdefault(vm, {})[step] = int(last)
    conn.commit()
    return result


def days(series, step, start, end):
    """QueryPerf (exclusive start, inclusive end) -> UTC date -> counter -> slot -> raw value."""
    values, times = series
    result = {}
    for i, t in enumerate(times):
        if t is None:
            continue
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        sec = int(t.timestamp())
        if not start < sec <= end:
            continue
        day = dt.datetime.fromtimestamp(sec, dt.timezone.utc).date()
        slot = sec % 86400 // step
        for k, seq in values.items():
            value = seq[i] if i < len(seq) else None
            if value is not None and 0 <= value < MISSING:
                result.setdefault(day, {}).setdefault(k, {}).setdefault(slot, value)
    return result


def unpack(blob, step):
    return list(PACK[step].unpack(zlib.decompress(blob))) if blob is not None else [MISSING] * (86400 // step)


def summary(points):
    good = sorted(v for v in points if v != MISSING)
    n = len(good)
    if not n:
        return None, None, None, None, 0
    return tuple(good[(n * p - 1) // 100] for p in (50, 95, 99)) + (good[-1], n)


def merge(day, step, incoming, prior, fill_speed=False):
    """Fill holes only. Recompute from actual slots, never from earlier percentiles."""
    packed = []
    longest = run = 0
    last = -1
    changed = fill_speed
    for k in NAMES:
        points = unpack(prior.get(k), step)
        for i, v in incoming.get(k, {}).items():
            if points[i] == MISSING:
                points[i] = v
                changed = True
        if k == "cpu":
            for value in points:
                run = run + 1 if 8500 <= value < MISSING else 0
                longest = max(longest, run)
        stats = summary(points)
        if stats[-1]:
            last = max(last, next(i for i in reversed(range(len(points))) if points[i] != MISSING))
            blob = zlib.compress(PACK[step].pack(*points))
        else:
            blob = None
        packed.extend((blob,) + stats)
    if changed:
        midnight = dt.datetime.combine(day, dt.time(), dt.timezone.utc)
        return (int(midnight.timestamp()) + last * step, longest) + tuple(packed)


def write(conn, batch, table=TABLE, commit=True):
    """Lock and merge exactly the rows in this batch. The first observed configuration stays with its day.
    commit=False leaves the transaction open for the caller (the Aria import commits one whole day)."""
    if table not in COMPONENTS:
        raise ValueError("unknown metrics table")
    if not batch:
        return 0
    cur = conn.cursor()
    keys = sorted(batch)
    try:
        cols = KEY + ("has_points", "host_mhz") + NAMES
        existing = {}
        for i in range(0, len(keys), 200):
            part = keys[i:i + 200]
            cur.execute("SELECT " + ",".join(cols) + " FROM " + table + " WHERE (" + ",".join(KEY) + ") IN (" +
                        ",".join(["(%s,%s,%s,%s)"] * len(part)) + ") FOR UPDATE", tuple(v for key in part for v in key))
            existing.update({row[:4]: dict(zip(cols, row)) for row in cur.fetchall()})
        rows = []
        for key in keys:
            old = existing.get(key, {})
            if old and not old["has_points"]:
                continue
            config, incoming = batch[key]
            fill_speed = bool(old) and old.get("host_mhz") is None and bool(config.get("host_mhz"))
            data = merge(key[2], key[3], incoming, old, fill_speed)
            if data:
                boot = config.get("boot_time")
                boot = dt.datetime.strptime(boot, "%Y-%m-%dT%H:%M:%SZ") if boot else None
                rows.append(key + tuple(config.get(k) for k in CONFIG[:-1]) + (boot,) + data)
        if rows:
            cur.executemany(INSERT.replace(TABLE, table), rows)
        if commit:
            conn.commit()
        return len(rows)
    except Exception:
        conn.rollback()
        raise


def prune(conn, vc, today, points, summaries, limit=500, table=TABLE):
    if table not in COMPONENTS:
        raise ValueError("unknown metrics table")
    removed = [0, 0]
    for i, (age, sql) in enumerate((
            (summaries, "DELETE FROM vm_metric_day WHERE utc_day < %s"),
            (points, "UPDATE vm_metric_day SET has_points=0," + ",".join(k + "=NULL" for k in NAMES) +
             " WHERE has_points=1 AND utc_day < %s"))):
        if age > 0:
            while True:
                n = conn.cursor().execute(sql.replace(TABLE, table) + " AND vc_uuid=%s ORDER BY utc_day LIMIT %s",
                                          (today - dt.timedelta(days=age), vc, limit))
                conn.commit()
                removed[i] += n
                if n < limit:
                    break
    return removed


def stats(conn):
    cur = conn.cursor()
    cur.execute("SELECT MIN(utc_day), COUNT(DISTINCT utc_day) FROM vm_metric_day")
    first, count = cur.fetchone()
    cur.execute("SELECT step_seconds,MIN(utc_day),COUNT(DISTINCT utc_day) FROM vm_metric_day "
                "WHERE has_points=1 GROUP BY step_seconds")
    intervals = {str(step): dict(since=str(day), days=n) for step, day, n in cur.fetchall()}
    points = min((v["since"] for v in intervals.values()), default="")
    cur.execute("SELECT data_length+index_length FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name=%s",
                (TABLE,))
    return dict(days=count, since=str(first or ""), points_since=points, intervals=intervals,
                table_bytes=int(cur.fetchone()[0] or 0))
