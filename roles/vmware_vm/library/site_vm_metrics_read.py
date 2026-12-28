#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Stream bounded QueryPerf batches to vm_metric_day without putting samples in Ansible facts or job events."""

DOCUMENTATION = r'''
module: site_vm_metrics_read
short_description: Keep VM performance samples in the report database
description:
  - Reads vCenter only. Uses the VMware vCenter and Report database credentials.
  - Check mode reads inventory, counters and existing history without creating, changing or deleting rows.
options:
  vcenters: {description: Additional vCenters., type: list, elements: str, default: []}
  validate_certs: {description: Check the vCenter certificate., type: bool, default: true}
  workers: {description: Concurrent statistics queries., type: int, default: 4}
  batch: {description: Maximum VMs per query., type: int, default: 8}
  host: {description: Database server., type: str, required: true}
  port: {description: Database port., type: int, default: 3309}
  database: {description: Database name., type: str, required: true}
  user: {description: Database user., type: str, required: true}
  password: {description: Database password., type: str, required: true}
  tls: {description: Verify TLS., type: bool, default: false}
  ca_file: {description: Trusted CA file., type: str, default: ''}
  connect_timeout: {description: Database connection timeout., type: int, default: 10}
  create: {description: Make missing tables., type: bool, default: true}
  point_days: {description: Days to retain samples (0 forever)., type: int, default: 100}
  summary_days: {description: Days to retain summaries (0 forever)., type: int, default: 400}
author: site automation
'''

RETURN = r'''
metrics: {description: "VM counts, vCenter status, history span, table size and job timing.", type: dict}
'''

import concurrent.futures
import datetime as dt
import time

from ansible.module_utils import site_report_db as db
from ansible.module_utils import site_vm_metrics_db as store
from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_vcenters import HAS_PYVMOMI, each_vcenter, instance_uuid
from ansible.module_utils.site_vm_perf import MAX_METRICS, _list, _query, _series, vim


def windows(pm):
    intervals = {i.samplingPeriod: i for i in pm.historicalInterval or [] if i.enabled}
    if 300 not in intervals:
        raise RuntimeError("vCenter does not offer the 300-second statistics interval - enable five-minute history")
    counters = {"%s.%s.%s" % (c.groupInfo.key, c.nameInfo.key, c.rollupType): c for c in pm.perfCounter or []}
    result = {}
    for step in (300, 1800, 7200):
        if step not in intervals:
            continue
        level = getattr(intervals[step], "level", None)
        ids = {}
        for name, key in store.COUNTERS.items():
            c = counters.get(name)
            if c is None or (name in store.OPTIONAL and level and (getattr(c, "level", 1) or 1) > level):
                continue
            ids[c.key] = key
        if ids:
            result[step] = ids
    if 300 not in result:
        raise RuntimeError("no VM performance counters available at 300 seconds")
    return result


def utc(sec):
    return dt.datetime.fromtimestamp(sec, dt.timezone.utc)


def query(pm, step, ids, group, now):
    metric = [vim.PerformanceManager.MetricId(counterId=k, instance="") for k in ids]
    specs = [vim.PerformanceManager.QuerySpec(entity=vm, metricId=metric, intervalId=step,
                                             startTime=utc(start), endTime=utc(now)) for vm, _, start in group]
    calls = 0

    def sent():
        nonlocal calls
        calls += 1

    results, bad, err = _query(pm, specs, sent)
    return _series(results, ids, step), calls, bad, err


def collect(content, p, now, latest, save):
    vc = instance_uuid(content)
    if not vc:
        raise RuntimeError("vCenter did not return its instance UUID")
    pm = content.perfManager
    available = windows(pm)
    inventory, skipped = _list(content, p, metrics=True)
    names = skipped.get("off_names", {})
    for _, e in inventory:
        if e["vm_uuid"]:
            names.setdefault(e["vm_uuid"], []).append(e["name"])
    vms = [(vm, e) for vm, e in inventory if e["vm_uuid"] and len(names[e["vm_uuid"]]) == 1]
    notes = ["Duplicate instanceUuid, skipped " + ", ".join(group) for group in names.values() if len(group) > 1]
    last = latest(vc)
    counts = dict(read=0, with_gaps=0, unreadable=len(inventory) - len(vms), queries=0, written=0, read_errors=0)
    error = ""
    workers = max(1, p["workers"])
    size = min(max(p["batch"], 1), MAX_METRICS // max(map(len, available.values())))
    # Bound the pending futures even on Python versions whose pool.map queues the entire iterable.
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for i in range(0, len(vms), workers * size):
            block = vms[i:i + workers * size]
            jobs, rows = [], {}
            for step, span in ((300, 1), (1800, 7), (7200, 30)):
                if step not in available:
                    continue
                group = []
                for vm, e in block:
                    uid = e["vm_uuid"]
                    if step != 300 and step in last.get(uid, {}):
                        continue
                    group.append((vm, e, now - span * 86400))
                for j in range(0, len(group), size):
                    part = group[j:j + size]
                    jobs.append((step, part, pool.submit(query, pm, step, available[step], part, now)))
            for step, group, future in jobs:
                series, calls, bad, err = future.result()
                counts["queries"] += calls
                counts["read_errors"] += bad
                error = error or err
                for vm, e, start in group:
                    uid = e["vm_uuid"]
                    data = store.days(series.get(vm._moId, ({}, [])), step, start, now)
                    for day, samples in data.items():
                        rows[vc, uid, day, step] = (e, samples)
                    if step == 300:
                        if not data:
                            counts["unreadable"] += 1
                            continue
                        counts["read"] += 1
                        expected = now // step - start // step
                        previous = last.get(uid, {}).get(step)
                        late = previous is not None and previous // step < start // step
                        if late or any(sum(len(d.get(k, ())) for d in data.values()) < expected for k in store.BASE.values()):
                            counts["with_gaps"] += 1
            if rows:
                counts["written"] += save(rows)
    if counts["unreadable"]:
        notes.append("%d unreadable VM(s)" % counts["unreadable"])
    if counts["read_errors"]:
        notes.append("%d failed VM reads: %s" % (counts["read_errors"], " ".join(error.split())[:160]))
    return dict(counts, vc_uuid=vc, note=". ".join(notes))


def run(module, conn, now):
    cur = conn.cursor()
    lock = "SHA2(CONCAT(DATABASE(), '.vm_metrics'), 256)"
    cur.execute("SELECT GET_LOCK(" + lock + ", 2)")
    if cur.fetchone()[0] != 1:
        module.fail_json(msg="SA-VMET-03: VM metrics database busy - wait for the other run and retry. See docs/VMWARE.md#sa-vmet-03")
    try:
        return collect_locked(module, conn, now)
    finally:
        try:
            cur.execute("SELECT RELEASE_LOCK(" + lock + ")")
        except Exception:                       # a lost connection has released it, keep the first error
            pass


def collect_locked(module, conn, now):
    p = module.params
    check = module.check_mode
    there, created = store.schema(conn, p["create"] and not check)
    if not there and not check:
        raise RuntimeError("vm_metric_day missing - make the table or enable vm_metrics_db_create")

    # A failed batch write is a database failure, never a partial vCenter success.
    def database(fn, *args):
        try:
            return fn(conn, *args)
        except Exception as exc:
            module.fail_json(msg="VM metrics database: " + db.explain(exc, p))

    def read(si, content, name):
        return collect(content, p, now, lambda vc: database(store.latest, vc) if there else {},
                       lambda rows: 0 if check else database(store.write, rows))

    done, statuses = each_vcenter(module, read, p["vcenters"], p["validate_certs"], "VM performance", fail_empty=False)
    summary = {k: sum(part[k] for _, part in done) for k in ("read", "with_gaps", "unreadable", "queries", "written", "read_errors")}
    summary["vcenters"] = statuses
    summary["deleted"] = summary["points_pruned"] = 0
    by_name = dict(done)
    for status in statuses:
        part = by_name.get(status["name"])
        if not part:
            continue
        status["note"] = part["note"]
        if not part["read"] and part["unreadable"]:
            status.update(ok=False, error="No five-minute samples from %d powered-on VM(s)" % part["unreadable"])
        elif part["read"] and not check:
            deleted, points = store.prune(conn, part["vc_uuid"], utc(now).date(), p["point_days"], p["summary_days"])
            summary["deleted"] += deleted
            summary["points_pruned"] += points
    summary.update(store.stats(conn) if there else dict(days=0, since="", points_since="", intervals={}, table_bytes=0))
    return bool(created or summary["written"] or summary["deleted"] or summary["points_pruned"]), summary


def main():
    module = AnsibleModule(
        argument_spec=dict(db.ARGS, vcenters=dict(type="list", elements="str", default=[]),
                           validate_certs=dict(type="bool", default=True), create=dict(type="bool", default=True),
                           batch=dict(type="int", default=8), workers=dict(type="int", default=4),
                           point_days=dict(type="int", default=100), summary_days=dict(type="int", default=400)),
        supports_check_mode=True)
    if not HAS_PYVMOMI or not db.HAS_PYMYSQL:
        module.fail_json(msg=db.NO_PYMYSQL if not db.HAS_PYMYSQL else "pyVmomi is missing from the execution environment")
    p = module.params
    if min(p["point_days"], p["summary_days"]) < 0:
        module.fail_json(msg="VM metrics retention must be zero or more days")
    started = time.monotonic()
    conn = None
    try:
        conn, _ = db.connect(p)
        changed, metrics = run(module, conn, int(time.time()))
    except Exception as exc:
        module.fail_json(msg="VM metrics database: " + db.explain(exc, p))
    finally:
        if conn:
            conn.close()
    metrics["seconds"] = round(time.monotonic() - started, 2)
    module.exit_json(changed=changed, metrics=metrics)


if __name__ == "__main__":
    main()
