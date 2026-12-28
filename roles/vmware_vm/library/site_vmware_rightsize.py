#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Read what the VM right-sizing report needs from vCenter (read-only): every powered-on VM with its vCPUs, memory,
limits, reservations and guest disks (VMware Tools), and vCenter's own statistics of it - CPU used and ready, active memory,
ballooned and swapped memory - over the last days (the past-month interval: 2-hour averages) and its busiest day of the
last year (the past-year interval: daily averages). The numbers are summed up here (average, 95th percentile, busiest average);
the suggestions are plugins/filter/vmware_rightsize_filters.py's. pyVmomi only."""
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
  - Also the busiest CPU averages over 5 minutes (last day) and 30 minutes (last week), where kept.
  - The last I(days) days from the past-month interval (2-hour averages, kept 30 days), else the past-week one (30
    minutes, 7 days); the busiest day of the last I(year_days) days from the past-year interval (daily averages).
  - Returns each VM's numbers summed up (average, 95th percentile, busiest average), each day's busiest 2-hour average of the last
    days (cpu_days, mem_days: how many separate days were busy) and the year's busiest days (year_cpu_top,
    year_mem_top: up to 31, the busiest first - a value above 100% is the report's to judge), not the samples.
  - vCenter's address and account come from VMWARE_HOST, VMWARE_USER, VMWARE_PASSWORD (and VMWARE_PORT); vcenters
    adds more vCenters (the same account). A read-only vCenter role is enough. Changes nothing.
options:
  datacenter: {description: Only this datacenter's VMs., type: str}
  vcenters: {description: More vCenters to read besides the credential's (same account; name or name:port)., type: list, elements: str, default: []}
  clusters: {description: Only the VMs of these clusters (names; * and ? allowed)., type: list, elements: str, default: []}
  vms: {description: Only these VMs (names; * and ? allowed)., type: list, elements: str, default: []}
  exclude: {description: Not these VMs (names; * and ? allowed)., type: list, elements: str, default: []}
  days: {description: Days of history (at most 30 - what vCenter keeps of 2-hour averages)., type: int, default: 30}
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
import time

from ansible.module_utils import site_time
from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_vcenters import each_vcenter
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


def percentile(values, p):
    """The p-th percentile (nearest rank) of values; None when there are none."""
    v = sorted(x for x in values or [] if x is not None)
    if not v:
        return None
    k = max(int(math.ceil(p / 100.0 * len(v))) - 1, 0)
    return v[min(k, len(v) - 1)]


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
    return {"vms": out, "skipped": skipped, "notes": notes, "info": info, "interval": interval, "days": days}


def main():
    module = AnsibleModule(
        argument_spec=dict(datacenter=dict(type="str"), vcenters=dict(type="list", elements="str", default=[]),
                           clusters=dict(type="list", elements="str", default=[]), vms=dict(type="list", elements="str", default=[]),
                           exclude=dict(type="list", elements="str", default=[]), days=dict(type="int", default=30),
                           time_zone=dict(type="str"), year_days=dict(type="int", default=365), batch=dict(type="int", default=10),
                           workers=dict(type="int", default=4), validate_certs=dict(type="bool", default=True), now=dict(type="float")),
        supports_check_mode=True,
    )
    if not HAS_PYVMOMI:
        module.fail_json(msg="pyVmomi is not installed in the execution environment (the vmware.vmware collection needs it too)")
    p = module.params
    now = p["now"] or time.time()
    done, statuses = each_vcenter(module, lambda si, content, name: _read(content, p, now, name), p["vcenters"],
                                  p["validate_certs"], "the VMs' statistics")
    skipped = {"off": 0, "templates": 0}
    notes, info = [], []
    for name, part in done:
        for k in skipped:
            skipped[k] += part["skipped"][k]
        notes += [("%s: %s" % (name, n)) if len(done) > 1 else n for n in part["notes"]]
        info += [("%s: %s" % (name, n)) if len(done) > 1 else n for n in part["info"]]
    module.exit_json(changed=False, vms=[x for _, part in done for x in part["vms"]], not_checked=skipped, notes=notes, info=info,
                     days=min([part["days"] for _, part in done] or [p["days"]]),
                     interval=max([part["interval"] or 0 for _, part in done] or [0]), vcenters=statuses,
                     read_at=datetime.datetime.fromtimestamp(now, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))


if __name__ == "__main__":
    main()
