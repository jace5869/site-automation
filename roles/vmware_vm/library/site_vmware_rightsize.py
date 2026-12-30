#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Read what the VM right-sizing report needs from vCenter (read-only): every powered-on VM with its vCPUs, memory,
limits, reservations and guest disks (VMware Tools), and vCenter's own statistics of it - CPU used and ready, active memory,
ballooned and swapped memory - over the last days (the past-month interval: 2-hour averages) and its busiest day of the
last year (the past-year interval: daily averages). The numbers are summed up here (average, 95th percentile, busiest average);
Stored five-minute history can replace the main window. The sizing rules are in vmware_rightsize_filters.py."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_vmware_rightsize
short_description: Read every VM's size and its usage history from vCenter's statistics (read-only)
description:
  - Every powered-on VM (not templates) of the credential's vCenter and of vcenters - name, where it is, guest OS,
    vCPUs, memory, CPU and memory limits, its guest disks as VMware Tools reports them - and its usage from vCenter's
    own statistics, kept at statistics level 1 (vCenter's default) - cpu.usage, cpu.usagemhz, cpu.ready, mem.usage (active
    memory), mem.consumed, mem.vmmemctl (ballooned) - and mem.swapped where level 2 keeps it.
  - With REPORT_DB_HOST, REPORT_DB_USER and REPORT_DB_PASSWORD the report can read stored five-minute values.
    REPORT_DB_NAME, REPORT_DB_PORT, REPORT_DB_TLS and REPORT_DB_CA_FILE select the database and connection settings.
  - Also the busiest CPU averages over 5 minutes (last day) and 30 minutes (last week), where kept.
  - The last I(days) days from the past-month interval (2-hour averages, kept 30 days), else the past-week one (30
    minutes, 7 days); the busiest day of the last I(year_days) days from the past-year interval (daily averages).
  - Returns summaries, daily maxima, up to 31 busiest days of the year and, for stored values,
    sustained and recurring CPU peaks. Raw samples stay in the module.
  - vCenter's address and account come from VMWARE_HOST, VMWARE_USER, VMWARE_PASSWORD (and VMWARE_PORT); vcenters
    adds more vCenters (the same account). A read-only vCenter role is enough. Changes nothing.
options:
  datacenter: {description: Only this datacenter's VMs., type: str}
  vcenters: {description: More vCenters to read besides the credential's (same account; name or name:port)., type: list, elements: str, default: []}
  clusters: {description: "Only the VMs of these clusters (names; * and ? allowed).", type: list, elements: str, default: []}
  vms: {description: "Only these VMs (names; * and ? allowed).", type: list, elements: str, default: []}
  exclude: {description: "Not these VMs (names; * and ? allowed).", type: list, elements: str, default: []}
  days: {description: Days of history (at most 30 - what vCenter keeps of 2-hour averages)., type: int, default: 30}
  db: {description: Read optional five-minute history with the Report database credential., type: bool, default: true}
  db_days: {description: Days of stored samples to read., type: int, default: 60}
  point_days: {description: Collector retention in days (zero for unlimited)., type: int, default: 100}
  db_timeout: {description: Report database timeout in seconds., type: int, default: 10}
  min_days: {description: Minimum sample coverage in days., type: int, default: 7}
  cpu_high_pct: {description: CPU threshold for sustained peaks., type: float, default: 85}
  time_zone: {description: Report time zone for calendar days (UTC if unset)., type: str}
  year_days: {description: Days to look back for the busiest day (daily averages; 0 = none)., type: int, default: 365}
  batch: {description: VMs per statistics query (vCenter refuses large queries - vpxd.stats.maxQueryMetrics)., type: int, default: 10}
  workers: {description: Queries at a time., type: int, default: 4}
  validate_certs: {description: Check vCenter's certificate., type: bool, default: true}
  now: {description: The time to measure from (seconds since 1970; tests only)., type: float}
author: site automation
'''

RETURN = r'''
vms:
  description: One per powered-on VM, with its numbers (stats) - percentages of what the VM has.
  type: list
  returned: success
  sample: [{name: web01, vcenter: vc01.example.mil, datacenter: DC1, cluster: PROD, esxi_host: esx01.example.mil,
            folder: /DC1/vm/Linux, guest_os: Red Hat Enterprise Linux 9 (64-bit), windows: false, cpus: 4, memory_mb: 16384,
            host_mhz: 2500, cpu_limit_mhz: -1, mem_limit_mb: -1, cpu_reservation_mhz: 0, mem_reservation_mb: 0,
            disks: [{path: /, capacity_gb: 50.0, free_gb: 21.3}],
            stats: {interval: 7200, days: 30.0, samples: 360, cpu_avg: 8.1, cpu_p95: 21.4, cpu_max: 55.0,
                    cpu_mhz_p95: 2140, cpu_max_5m: 61.0, cpu_max_30m: 58.0, consumed_mb_p95: 16000, ready_avg: 0.4,
                    ready_p95: 1.1, mem_avg: 9.0, mem_p95: 14.2, mem_max: 31.0, consumed_mb_avg: 15800, balloon_mb_max: 0,
                    swapped_mb_max: null, year_cpu_day: 30.2, year_cpu_date: "2026-03-31", year_mem_day: 18.0,
                    year_mem_date: "2026-03-31", cpu_days: [["2026-10-14", 41.2]], mem_days: [["2026-10-14", 16.0]],
                    year_cpu_top: [["2026-03-31", 30.2]], year_mem_top: [["2026-03-31", 18.0]]}}]
not_checked: {description: "VMs not checked: {off, templates}.", type: dict, returned: success}
vcenters: {description: Each vCenter and whether it was read (ok), or why not (error)., type: list, returned: success}
notes: {description: "What vCenter's statistics could not give: a gap in the report (intervals off, a level-1 counter missing, VMs not read).", type: list, returned: success}
info: {description: "What is expected and only said (a level-2 counter not collected, guest counters vCenter offers).", type: list, returned: success}
'''

import concurrent.futures
import datetime
import math
import os
import time
from bisect import bisect_right
from functools import lru_cache

from ansible.module_utils import site_report_db as db
from ansible.module_utils import site_vm_metrics_db as store
from ansible.module_utils import site_time
from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_vcenters import each_vcenter, instance_uuid
from ansible.module_utils.site_vm_perf import MAX_METRICS, _list, _query, _r, _series

try:
    from pyVmomi import vim
    HAS_PYVMOMI = True
except ImportError:
    HAS_PYVMOMI = False

# what is read, and how: (counter, rollup) -> our name. Percent counters come in hundredths.
COUNTERS = {"cpu.usage.average": "cpu", "cpu.usagemhz.average": "mhz", "cpu.ready.summation": "ready", "mem.usage.average": "mem",
            "mem.consumed.average": "consumed", "mem.vmmemctl.average": "balloon", "mem.swapped.average": "swapped"}
CPU = ("cpu.usage.average", "cpu.usagemhz.average")
YEAR = CPU + ("mem.usage.average",)
RECENT_DAYS = 3
READ = tuple(COUNTERS.values()) + ("active",)      # stored history: Aria's active memory (KB) as well


def percentile(values, p):
    """The p-th percentile (nearest rank) of values; None when there are none."""
    v = sorted(x for x in values or [] if x is not None)
    if not v:
        return None
    k = max(int(math.ceil(p / 100.0 * len(v))) - 1, 0)
    return v[min(k, len(v) - 1)]


@lru_cache(maxsize=32768)
def _date(t, tz):
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return t.astimezone(tz or datetime.timezone.utc).strftime("%Y-%m-%d")


def daily_max(values, times, tz=None):
    """Samples (hundredths of a percent) with their times -> [[date 'YYYY-MM-DD', that day's highest in %]], by report date:
    how many separate days were busy, not only how busy (1.31.0)."""
    days = {}
    for t, v in zip(times or [], values or []):
        if v is None or v < 0 or t is None:
            continue
        d = _date(t, tz)
        days[d] = max(days.get(d, v), v)
    return [[d, _r(days[d] / 100.0)] for d in sorted(days)]


def top_days(values, times, n=31, tz=None):
    """Daily averages (hundredths of a percent) with their dates -> the n highest [[date, %]], the highest first (the
    report counts the days near the busiest, and leaves out memory above 100%)."""
    got = [(v, t) for t, v in zip(times or [], values or []) if v is not None and v >= 0 and t is not None]
    got.sort(key=lambda x: (-x[0], x[1]))
    return [[_date(t, tz), _r(v / 100.0)] for v, t in got[:n]]


def _cpu(samples, cpus, host_mhz):
    """Hundredths of today's capacity, even if the VM changed size. Fall back sample by sample."""
    pct, mhz = samples.get("cpu") or [], samples.get("mhz") or []
    if not host_mhz or not cpus or not mhz:
        return pct
    used = list(pct) + [None] * max(0, len(mhz) - len(pct))
    for i, value in enumerate(mhz):
        if value is not None and value >= 0:
            used[i] = value * 10000.0 / (cpus * host_mhz)
    return used


def summarize(samples, interval, cpus, times=None, host_mhz=None, tz=None):
    """{our name: [values]} of one VM (vCenter's units: hundredths of a percent, milliseconds, KB) -> its stats; with the
    samples' times, each day's busiest 2-hour average too (cpu_days, mem_days)."""
    def good(k):
        return [float(x) for x in samples.get(k) or [] if x is not None and x >= 0]
    usage = _cpu(samples, cpus, host_mhz)
    cpu, mem = [x / 100.0 for x in usage if x is not None and x >= 0], [x / 100.0 for x in good("mem")]
    # cpu.ready: milliseconds the VM's vCPUs waited for a physical CPU in each sample, all vCPUs together -> % per vCPU
    ready = [x / (interval * 1000.0) * 100.0 / max(int(cpus or 1), 1) for x in good("ready")]
    consumed, balloon, swapped = good("consumed"), good("balloon"), good("swapped")
    n = max(len(cpu), len(mem))
    return {"interval": interval, "samples": n, "days": _r(n * interval / 86400.0),
            "cpu_avg": _r(sum(cpu) / len(cpu)) if cpu else None, "cpu_p95": _r(percentile(cpu, 95)),
            "cpu_mhz_p95": percentile(good("mhz"), 95), "cpu_max": max(cpu, default=None),
            "ready_avg": _r(sum(ready) / len(ready), 2) if ready else None, "ready_p95": _r(percentile(ready, 95), 2),
            "mem_avg": _r(sum(mem) / len(mem)) if mem else None, "mem_p95": _r(percentile(mem, 95)), "mem_max": _r(max(mem)) if mem else None,
            "consumed_mb_avg": _r(sum(consumed) / len(consumed) / 1024.0, 0) if consumed else None,
            "consumed_mb_p95": percentile(consumed, 95) / 1024.0 if consumed else None,
            "balloon_mb_max": max(balloon) / 1024.0 if balloon else None,
            "balloon_mb_avg": _r(sum(balloon) / len(balloon) / 1024.0, 0) if balloon else None,
            "swapped_mb_max": max(swapped) / 1024.0 if swapped else None,
            "cpu_days": daily_max(usage, times, tz), "mem_days": daily_max(samples.get("mem"), times, tz)}


def busiest_day(values, times, tz=None):
    """Daily averages -> (the highest in %, its report date)."""
    top = top_days(values, times, 1, tz)
    return (top[0][1], top[0][0]) if top else (None, "")


def cpu_peaks(values, times, high, now, tz):
    """UTC slots keep runs continuous across clock changes. Classify them by local calendar."""
    groups, older, busy, hot_hours = {}, {}, set(), {}
    sustained = peak = 0.0
    discount = {}
    threshold = high * 100
    step = datetime.timedelta(seconds=300)
    # Newest first: a lower, older run cannot raise the cut floor.
    for i in range(len(values) - 3, -1, -1):
        a, b, c = values[i], values[i + 1], values[i + 2]
        if a is None or b is None or c is None:
            continue
        level = (a + b + c) / 300.0
        hot = a >= threshold and b >= threshold and c >= threshold
        if level <= sustained and not hot:
            continue
        stamp = times[i]
        if times[i + 1] - stamp != step or times[i + 2] - times[i + 1] != step:
            continue
        if level > sustained:
            # One-offs older than 30 days start at half weight and fade to zero at 90.
            age = (now - stamp.timestamp()) / 86400
            weight = 1 if age <= 30 else max(0, (90 - age) / 120)
            if level > peak:
                peak = level
                if weight < 1:
                    discount = dict(peak_age=max(31, int(age)), peak_weight=weight * 100)
            sustained = max(sustained, level * weight)
        if not hot and level <= sustained:
            continue
        local = stamp.astimezone(tz or datetime.timezone.utc)
        day, hour = local.date(), local.hour
        if hot:
            busy.add(_date(stamp, tz))
            hot_hours.setdefault(day, set()).add(hour)
        keys = [("hour", hour), (day.weekday(), hour)]
        if day.day == 1:
            keys.append(("first", None))
        if (day + datetime.timedelta(days=1)).day == 1:
            keys.append(("last", None))
        for key in keys:
            if level > sustained:  # Repeated older runs keep full weight, even below the growth threshold.
                days = older.setdefault(key, {})
                days[day] = max(days.get(day, 0), level)
            if hot:
                days = groups.setdefault(key, {})
                days[day] = max(days.get(day, 0), level)

    # Nearest-rank daily p95 is high if more than 5% of that day's readings are high.
    daily = {}
    for t, value in zip(times, values):
        if value is not None:
            counts = daily.setdefault(_date(t, tz), [0, 0])
            counts[0] += 1
            counts[1] += value >= threshold
    busy.update(d for d, (n, hits) in daily.items() if hits * 20 > n)

    for (_, hour), days in older.items():
        need = 2 if hour is None else 3
        if len(days) >= need:
            sustained = max(sustained, sorted(days.values(), reverse=True)[need - 1])

    best, label, dates, levels = (0.0, 0, False), "", set(), None
    for (kind, hour), days in groups.items():
        # A weekday on three distinct dates necessarily spans three weeks.
        # First (or last) days on two distinct dates span two months.
        need = 2 if hour is None else 3
        if len(days) < need:
            continue
        dates.update(days)
        rank = (sorted(days.values(), reverse=True)[need - 1], len(days), kind != "hour")
        if rank <= best:
            continue
        best = rank
        levels = list(days.values()) if kind == "hour" else None    # of the days the label counts
        if hour is None:
            label = "on the %s day of the month" % kind
        else:
            when = "on %d days" % len(days) if kind == "hour" else "on " + (
                "Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays")[kind]
            label = "%s %02d:00-%02d:00" % (when, hour, (hour + 1) % 24)
    # The long days carry the label only when three of them reached the level printed beside it.
    reached = set(d for (kind, _), days in groups.items() if kind == "hour" for d, v in days.items() if v >= best[0])
    # A long day is busy for more than half of its readings (a clock-change day has 276 or 300, a full day 288);
    # a quarter of an hour in each of 13 hours is not one.
    full = [d for d, hours in hot_hours.items() if len(hours) > 12
            and daily[d.strftime("%Y-%m-%d")][1] * 2 > max(daily[d.strftime("%Y-%m-%d")][0], 288)]
    if best[0] and len(reached.intersection(full)) >= 3 and len(full) * 2 >= len(dates):    # no single hour to name
        label = "most of the day on %d days" % len(full)
        levels = [max(days[d] for (kind, _), days in groups.items() if kind == "hour" and d in days) for d in full]
    # The thresholds compare the exact value: 84.99% is not 85%. summarize() rounds it for display.
    exact = percentile(values, 95)
    return dict(cpu_p95_exact=exact / 100.0 if exact is not None else None,
                sustained=sustained, peak=peak, busy_days=len(busy), recurring=best[0],
                recurring_days=len(dates), pattern=label, recurring_levels=levels,
                recurring_hits=sum(1 for v in levels if v >= best[0]) if levels else None, **discount)


def stored_stats(rows, vm, p, now, tz, calendar):
    """One VM at a time. Normalize ready and active memory before taking percentiles.
    1.205.0 (review): an Aria percentage counts only with the VM's size that day (else the day is left out and counted);
    Aria's active memory (KB) and MHz are measured against today's size."""
    cpus, memory = vm["cpus"], vm["memory_mb"]
    samples = {k: [] for k in COUNTERS.values()}
    times = []
    used, left_out = {}, 0
    used_days = {store.TABLE: set(), store.ARIA_TABLE: set()}
    aria_mem_only = []
    aria_mem_days = []
    for day, table, old_cpus, old_mb, *blobs in rows:
        if day not in calendar:
            midnight = datetime.datetime.combine(day, datetime.time(), datetime.timezone.utc)
            first = max(0, int((now - midnight.timestamp()) // 300) + 1 - p["db_days"] * 288)
            stop = min(288, int((now - midnight.timestamp()) // 300) + 1)
            calendar[day] = (first, stop, [midnight + datetime.timedelta(seconds=i * 300) for i in range(first, stop)])
        first, stop, stamps = calendar[day]
        aria = table == store.ARIA_TABLE
        data = {k: store.unpack(blob, 300)[first:stop] for k, blob in zip(READ if aria else samples, blobs)}
        got = {}
        for k in samples:
            if k == "cpu" and aria and not old_cpus:
                scale = None
            elif k == "cpu" and old_cpus and cpus and old_cpus != cpus:
                scale = old_cpus / cpus
            elif k == "ready":
                scale = cpus / old_cpus if old_cpus and cpus else None
            elif k == "mem":
                scale = old_mb / memory if old_mb and memory else None
            else:
                scale = 1
            got[k] = [None if x == store.MISSING or scale is None else x * scale for x in data[k]]
        if aria and memory:
            got["mem"] = [x * 10000.0 / (memory * 1024) if x != store.MISSING else m for x, m in zip(data["active"], got["mem"])]
        cpu = [i for i, (a, b) in enumerate(zip(got["cpu"], got["mhz"])) if a is not None or (b is not None and cpus and vm.get("host_mhz"))]
        mem = [i for i, x in enumerate(got["mem"]) if x is not None]
        if aria and not cpu and not mem:
            if any(x != store.MISSING for v in data.values() for x in v):
                left_out += 1
            continue
        if aria and not cpu:
            aria_mem_only.append((len(times), len(times) + len(stamps)))
            aria_mem_days.append(day)
        times.extend(stamps)
        for k in samples:
            samples[k].extend(got[k])
        if cpu or mem:
            used_days[table].add(day)
        if cpu:
            used.setdefault((table, "cpu"), stamps[cpu[0]])
        if mem:
            used.setdefault((table, "mem"), stamps[mem[0]])
    usage = _cpu(samples, cpus, vm.get("host_mhz"))
    count = sum(x is not None for x in usage)
    if not count or count < p["min_days"] * 288:
        return None
    recent = min(RECENT_DAYS, p["db_days"])
    cutoff = datetime.datetime.fromtimestamp(now - recent * 86400, datetime.timezone.utc)
    if sum(x is not None for x in usage[bisect_right(times, cutoff):]) < recent * 288 / 2:
        return None
    samples["cpu"] = usage
    # Do not recommend a memory change on a handful of active memory readings.
    if sum(x is not None for x in samples["mem"]) < p["min_days"] * 288:
        for start, end in reversed(aria_mem_only):
            del times[start:end]
            for values in samples.values():
                del values[start:end]
        for d in aria_mem_days:
            used_days[store.ARIA_TABLE].discard(d)
        samples["mem"] = []
        used = {k: v for k, v in used.items() if k[1] == "cpu"}
    st = summarize(samples, 300, cpus, times, tz=tz)
    st["cpu_mhz_max"] = max((x for x in samples["mhz"] if x is not None), default=None)
    st.update(cpu_peaks(usage, times, p["cpu_high_pct"], now, tz))
    tables = set(t for t, _ in used)
    st.update(samples=count, days=_r(count / 288), window_days=p["db_days"], aria=store.ARIA_TABLE in tables,
              history_since=_date(min(used.values()), tz) if used else "", aria_left_out=left_out,
              collector_days=len(used_days[store.TABLE]), aria_days=len(used_days[store.ARIA_TABLE]),
              history_sources=[label for table, label in store.SOURCES.items() if table in tables])
    return st


def stored_batch(conn, vc, batch, p, now, tz, calendar):
    """Only SQL constants and parameter markers go into the statement."""
    start, end = [datetime.datetime.fromtimestamp(sec, datetime.timezone.utc).date()
                  for sec in (now - p["db_days"] * 86400, now)]
    rows = store.history(conn, p.get("history_tables", [store.TABLE]), vc, batch, start, end, READ)
    result = []
    for uid, data in rows.items():
        vm = batch[uid]
        st = stored_stats(data, vm, p, now, tz, calendar)
        if st:
            result.append((vm, st))
    return result


def read_history(conn, done, p, now):
    """Keep only summaries between SELECTs. Publish nothing until every batch succeeds."""
    days = max(1, p["db_days"])
    if p["point_days"] > 0:
        days = min(days, p["point_days"])
    p = dict(p, db_days=days)
    size = min(max(p["batch"], 1), 32)
    tz, _ = site_time.zone(p.get("time_zone"))
    calendar, updates = {}, []
    for _, part in done:
        vc = part["vc_uuid"]
        if not vc:
            continue
        keyed = [(vm["vm_uuid"], vm) for vm in part["vms"] if vm.get("vm_uuid")]
        for i in range(0, len(keyed), size):
            updates.extend(stored_batch(conn, vc, dict(keyed[i:i + size]), p, now, tz, calendar))
    for vm, st in updates:
        old = vm["stats"]
        st.update({k: v for k, v in old.items() if k.startswith("year_") or k in ("cpu_max_5m", "cpu_max_30m")})
        st["failed_windows"] = [k for k in old.get("failed_windows", []) if k == "year"]
        vm["stats"] = st
    return len(updates)


def use_history(done, p, now, env, info=None):
    """Return one safe reason for falling back, even for several vCenters. A left-out Aria table adds one info line."""
    host, user = (env.get("REPORT_DB_" + k, "").strip() for k in ("HOST", "USER"))
    password = env.get("REPORT_DB_PASSWORD")
    if not (host and user and password):
        return "no Report database credential"
    if not db.HAS_PYMYSQL:
        return "PyMySQL unavailable"
    conn = None
    try:
        timeout = max(1, p["db_timeout"])
        conn, _ = db.connect(dict(host=host, user=user, password=password, port=int(env.get("REPORT_DB_PORT") or 3309),
                                  database=(env.get("REPORT_DB_NAME") or "site_reports").strip(),
                                  tls=env.get("REPORT_DB_TLS", "").strip().lower() in ("1", "true", "yes", "on"),
                                  ca_file=env.get("REPORT_DB_CA_FILE", "").strip(), connect_timeout=timeout, read_timeout=timeout))
        tables = store.history_tables(conn, info)
        if not tables:
            return "vm_metric_day missing"
        read_history(conn, done, dict(p, history_tables=tables), now)
    except store.SchemaMismatch:
        return "missing or unsupported vm_metrics schema version"
    except Exception:  # Never expose credentials or fail a report on a DB or decoding error.
        return "report database unavailable" if conn is None else "could not read VM history"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return ""


def _read(content, p, now, vcenter):
    vms, skipped = _list(content, p)
    notes, info = [], []
    tz, note = site_time.zone(p.get("time_zone"))
    if note:
        info.append(note)
    pm = content.perfManager
    counters = {}
    for c in pm.perfCounter or []:
        counters["%s.%s.%s" % (c.groupInfo.key, c.nameInfo.key, c.rollupType)] = c
    intervals = {i.samplingPeriod: i for i in pm.historicalInterval or [] if i.enabled}
    days = max(min(int(p["days"]), 30), 1)
    interval = 7200 if 7200 in intervals else (1800 if 1800 in intervals else None)
    if interval == 1800:
        notes.append("vCenter keeps no past-month statistics (2-hour averages): using 30-minute averages instead")
        days = min(days, 7)
    if interval is None:
        notes.append("vCenter's past-week and past-month statistics intervals are turned off: no history")
    ids = {counters[n].key: k for n, k in COUNTERS.items() if n in counters}
    level = {k: getattr(counters[n], "level", 1) for n, k in COUNTERS.items() if n in counters}
    missing = [n for n in COUNTERS if n not in counters and n not in ("mem.swapped.average", "cpu.usagemhz.average")]
    if missing:
        notes.append("vCenter has no %s counter" % ", ".join(missing))
    # Keep the short windows separate from the p95 and the busy-day count.
    windows = [("days", interval, days, COUNTERS), ("year", 86400, p["year_days"], YEAR),
               ("cpu_max_5m", 300, 1, CPU), ("cpu_max_30m", 1800, 7, CPU)]
    jobs, got = [], {}
    size = max(int(p["batch"]), 1)
    for kind, seconds, span, names in windows:
        got[kind] = {}
        if seconds not in intervals or not span:
            continue
        if kind == "cpu_max_30m" and interval == 1800 and days == 7:
            got[kind] = got["days"]
            continue
        metric = [vim.PerformanceManager.MetricId(counterId=counters[n].key, instance="") for n in names if n in counters]
        if not metric:
            continue
        start = datetime.datetime.fromtimestamp(now - span * 86400, tz=datetime.timezone.utc)
        step = min(size, max(MAX_METRICS // len(metric), 1))        # one refused batch means a query per VM
        for i in range(0, len(vms), step):
            jobs.append((kind, [vim.PerformanceManager.QuerySpec(entity=v, metricId=metric, intervalId=seconds, startTime=start)
                                for v, _ in vms[i:i + step]]))
    failed = {k: set() for k in got}
    errors = {}
    labels = {"days": "main", "year": "year", "cpu_max_5m": "5 min", "cpu_max_30m": "30 min"}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(int(p["workers"]), 1)) as pool:
        for (kind, specs), (res, bad, err) in zip(jobs, pool.map(lambda j: _query(pm, j[1]), jobs)):
            batch = _series(res, ids, step=specs[0].intervalId)
            got[kind].update(batch)
            if bad or err:
                failed[kind].update(s.entity._moId for s in specs if s.entity._moId not in batch)
                if err:
                    errors.setdefault(kind, " ".join(err.split())[:160])
    for kind, missed in failed.items():
        if missed:
            notes.append("%s statistics could not be read for %d VM(s): %s" % (labels[kind], len(missed), errors.get(kind, "QueryPerf failed")))
    if p["year_days"] and not failed["year"] and (86400 not in intervals or (vms and not got["year"])):
        info.append("vCenter keeps no past-year statistics (daily averages): no busiest day of the year")

    out = []
    for v, e in vms:
        vals, times = got["days"].get(v._moId, ({}, []))
        cpus, mhz = e["cpus"], e.get("host_mhz")
        st = summarize(vals, interval or 7200, cpus, times, mhz, tz)
        st["window_days"] = days
        st["failed_windows"] = [k for k in failed if v._moId in failed[k]]
        for key in ("cpu_max_5m", "cpu_max_30m"):
            short, _ = got[key].get(v._moId, ({}, []))
            values = _cpu(short, cpus, mhz)
            st[key] = max((x / 100.0 for x in values if x is not None and x >= 0), default=None)
        yv, yt = got["year"].get(v._moId, ({}, []))
        for k, values in (("cpu", _cpu(yv, cpus, mhz)), ("mem", yv.get("mem"))):
            top = top_days(values, yt, tz=tz)
            st["year_%s_top" % k] = top
            st["year_%s_date" % k], st["year_%s_day" % k] = top[0] if top else ("", None)
        e["stats"], e["vcenter"] = st, vcenter
        out.append(e)
    for key, label in (("cpu_max_5m", "5 min, 24 hours"), ("cpu_max_30m", "30 min, 7 days")):
        unavailable = sum(x["stats"][key] is None for x in out)
        if unavailable:
            info.append("CPU averages (%s) unavailable for %d VM(s)." % (label, unavailable))
    if any(level.get(k, 1) > 1 for k in ("swapped",)) and not any(x["stats"]["swapped_mb_max"] is not None for x in out):
        info.append("swapped memory is kept at statistics level 2 only: not in this vCenter's history (ballooned memory is)")
    guest = sorted(n for n in counters if n.split(".")[0] == "guest" or ".guest" in n or "estimated" in n)
    if guest:
        info.append("vCenter also offers %s: not used by this report yet" % ", ".join(guest[:12]))
    return {"vc_uuid": instance_uuid(content), "vms": out, "skipped": skipped, "notes": notes, "info": info, "interval": interval, "days": days}


def normalize_scope(p):
    """Use exactly the same scope to select VMs and authorize a full replacement."""
    p["datacenter"] = (p.get("datacenter") or "").strip()
    for key in ("clusters", "vms"):
        p[key] = [value.strip() for value in p.get(key, []) if value.strip()]
    return not (p["datacenter"] or p["clusters"] or p["vms"])


def main():
    module = AnsibleModule(
        argument_spec=dict(datacenter=dict(type="str"), vcenters=dict(type="list", elements="str", default=[]),
                           clusters=dict(type="list", elements="str", default=[]), vms=dict(type="list", elements="str", default=[]),
                           exclude=dict(type="list", elements="str", default=[]), days=dict(type="int", default=30),
                           db=dict(type="bool", default=True), db_days=dict(type="int", default=60),
                           point_days=dict(type="int", default=100), db_timeout=dict(type="int", default=10),
                           min_days=dict(type="int", default=7), cpu_high_pct=dict(type="float", default=85),
                           time_zone=dict(type="str"), year_days=dict(type="int", default=365), batch=dict(type="int", default=10),
                           workers=dict(type="int", default=4), validate_certs=dict(type="bool", default=True), now=dict(type="float")),
        supports_check_mode=True,
    )
    if not HAS_PYVMOMI:
        module.fail_json(msg="pyVmomi is not installed in the execution environment (the vmware.vmware collection needs it too)")
    p = module.params
    unrestricted = normalize_scope(p)
    now = p["now"] or time.time()
    inventory = p if os.environ.get("REPORT_DB_HOST") else dict(p, db=False)
    done, statuses = each_vcenter(module, lambda si, content, name: _read(content, inventory, now, name), p["vcenters"],
                                  p["validate_certs"], "the VMs' statistics")
    skipped = {"off": 0, "templates": 0}
    notes, info = [], []
    for name, part in done:
        for k in skipped:
            skipped[k] += part["skipped"][k]
        notes += [("%s: %s" % (name, n)) if len(done) > 1 else n for n in part["notes"]]
        info += [("%s: %s" % (name, n)) if len(done) > 1 else n for n in part["info"]]
    vms = []
    vc_uuids = {}
    for name, part in done:
        vc_uuids[name] = part["vc_uuid"]
        for x in part["vms"]:
            x["vc_uuid"] = part["vc_uuid"]
            vms.append(x)
    reason = use_history(done, p, now, os.environ, info) if p["db"] else ""
    if reason:
        info.append("SA-RIGHT-01: %s - using vCenter history. See docs/VMWARE.md#sa-right-01" % reason)
    for vm in vms:
        if p["db"] and not reason:
            vm["stats"]["db_checked"] = True
    module.exit_json(changed=False, vms=vms, not_checked=skipped, notes=notes, info=info, vc_uuids=vc_uuids, unrestricted=unrestricted,
                     days=min([part["days"] for _, part in done] or [p["days"]]),
                     interval=max([part["interval"] or 0 for _, part in done] or [0]), vcenters=statuses,
                     read_at=datetime.datetime.fromtimestamp(now, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"))


if __name__ == "__main__":
    main()
