#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Discover or import Aria VM history. Credentials stay in the execution environment."""

DOCUMENTATION = r'''
module: site_vm_aria_import
short_description: Check or import Aria Operations VM history
description:
  - Reads Aria Operations and current vCenter inventory. Import writes only the Aria history component.
options:
  mode: {type: str, choices: [Check only, Import], default: Check only, description: Operation.}
  days: {type: int, choices: [2, 7, 30, 60, 90], default: 30, description: History window.}
  stat_keys: {type: dict, default: {}, description: Site counter names.}
  vcenters: {type: list, elements: str, default: [], description: Additional vCenters.}
  validate_certs: {type: bool, default: true, description: Check vCenter certificates.}
  connect_timeout: {type: int, default: 10, description: Database connect timeout.}
  create: {type: bool, default: true, description: Create missing tables.}
  point_days: {type: int, default: 100, description: Point retention in days.}
  summary_days: {type: int, default: 400, description: Summary retention in days.}
author: site automation
'''
RETURN = r'''
history: {type: dict, description: Discovery and coverage without samples or credentials.}
'''

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import datetime as dt
import math
import os
import signal
import time

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils import site_report_db as db
from ansible.module_utils import site_vcenters as vc
from ansible.module_utils import site_vm_metrics_db as store
from ansible.module_utils.site_aria import API, Client, Stop


class Deadline(BaseException):
    """Interrupt even a third-party inventory or database call that catches Exception."""


def utc(sec):
    return dt.datetime.fromtimestamp(sec, dt.timezone.utc)


def inventory(module):
    def read(si, content, name):
        center = vc.instance_uuid(content)
        props = ["name", "config.instanceUuid", "config.template"]
        return [dict(vcenter=center, vm_uuid=str(pr.get("config.instanceUuid") or ""),
                     moid=str(vm._moId), name=pr.get("name") or "")
                for vm, pr in vc.vm_properties(content, props) if not pr.get("config.template")]

    p = module.params
    done, statuses = vc.each_vcenter(module, read, p["vcenters"], p["validate_certs"], fail_empty=False)
    if not done or any(not s["ok"] for s in statuses):
        raise Stop(9, "Incomplete vCenter inventory")
    return [vm for _, vms in done for vm in vms]


def match(resources, vms, report):
    """Both supplied identifiers must resolve to the same unique inventory row."""
    indexes = {key: defaultdict(list) for key in ("vm_uuid", "moid")}
    for vm in vms:
        for key in indexes:
            indexes[key][vm["vcenter"].lower(), vm[key].lower()].append(vm)
    identifiers = API["identifiers"]
    names, candidates = set(), []
    counts = Counter(r.get("identifier") for r in resources)
    report.update(resources=len(resources), inventory=len(vms), unmatched=[])
    for resource in resources:
        rid = resource.get("identifier") or ""
        key = resource.get("resourceKey") or {}
        values = defaultdict(list)
        for field in key.get("resourceIdentifiers") or []:
            kind = field.get("identifierType", {}).get("name")
            if kind:
                names.add(kind)
                values[kind].append(str(field.get("value") or "").strip())
        ids = {k: values[v][0] if values[v] else "" for k, v in identifiers.items()}
        center = ids["vc"].lower()
        row = dict(resource_id=rid, name=ids["name"] or key.get("name", ""), vcenter=ids["vc"])
        uid, moid = ids["uid"].lower(), ids["moid"].lower()
        by_uid = indexes["vm_uuid"].get((center, uid), [])
        by_ref = indexes["moid"].get((center, moid), [])
        found = by_uid if uid else by_ref
        if not rid or not center or not (uid or moid):
            reason = "Missing resource, vCenter or VM identifier"
        elif counts[rid] > 1 or any(len(values[identifiers[k]]) > 1 for k in ("vc", "uid", "moid")):
            reason = "Duplicate resource ID or identifiers"
        elif not found:
            reason = "Identifier absent from current inventory"
        elif len(found) != 1 or not found[0]["vm_uuid"] or len(indexes["vm_uuid"][center, found[0]["vm_uuid"].lower()]) != 1:
            reason = "Missing or ambiguous inventory UUID"
        elif moid and by_ref != found:
            reason = "Conflicting VM UUID and MoRef"
        else:
            candidates.append((row, found[0]))
            continue
        report["unmatched"].append(dict(row, reason=reason))

    def identity(vm):
        return vm["vcenter"].lower(), vm["vm_uuid"].lower()

    duplicates = Counter(identity(vm) for _, vm in candidates)
    matched = {}
    for row, vm in candidates:
        if duplicates[identity(vm)] > 1:
            report["unmatched"].append(dict(row, reason="Multiple resources for one VM"))
        else:
            matched[row["resource_id"]] = vm
    report.update(identifier_names=sorted(names), matched=len(matched), unmatched_count=len(report["unmatched"]),
                  unmatched_inventory=[vm for vm in vms if duplicates[identity(vm)] != 1])
    report["unmatched_inventory_count"] = len(report["unmatched_inventory"])
    return matched


def discover(client, rid, keys, report):
    data = client.request("keys", rid=rid)
    entries = data.get("stat-key", data.get("resource-stat-key"))
    if not isinstance(entries, list):
        raise Stop(5, "Unexpected stat key list")
    units = {}
    for item in entries:
        key = item.get("key")
        if not isinstance(key, str):
            continue
        unit = str(item.get("unit") or item.get("unitId") or "")
        if key in keys:
            units[key] = unit
            report["found"].add(key)
            report["units"][key].add(unit or "unknown")
        elif key.lower().startswith(API["alternative_prefixes"]):
            report["alternatives"].add(key)
    report["missing"].update(set(keys) - set(units))
    return units


def unpack_stats(reply, group, units, keys, start, end, report):
    """Verify cadence and units before converting values. Never infer a different counter."""
    batch, seen = {}, set()
    days = {sec // 86400: utc(sec).date() for sec in (start, end)}
    if not isinstance(reply.get("values"), list):
        raise Stop(7, "Unexpected statistics response")
    for item in reply["values"]:
        rid = item.get("resourceId")
        if rid not in group or rid in seen:
            raise Stop(9, "Unexpected or repeated statistics resource")
        seen.add(rid)
        vm = group[rid]
        stats = item.get("stat-list", {}).get("stat")
        if not isinstance(stats, list):
            raise Stop(7, "No statistics list")
        counters = set()
        for stat in stats:
            key = stat.get("statKey", {}).get("key")
            if key not in units[rid]:
                continue
            if key in counters:
                raise Stop(7, "Repeated statistics key")
            counters.add(key)
            counter = keys[key]
            unit = str(stat.get("unit") or stat.get("unitId") or units[rid][key])
            report["units"][key].add(unit or "unknown")
            accepted = ("mhz",) if counter == "mhz" else ("%", "percent", "percentage")
            stamps, data = stat.get("timestamps", []), stat.get("data", [])
            if not isinstance(stamps, list) or not isinstance(data, list):
                raise Stop(7, "Expected timestamps and values")
            if len(stamps) != len(data):
                raise Stop(9, "Unequal sample and timestamp counts")
            if not stamps:
                continue
            if any(type(t) is not int for t in stamps):
                raise Stop(7, "Expected millisecond timestamps")
            spacing = {b - a for a, b in zip(stamps, stamps[1:])}
            report["spacing_seconds"].update(n / 1000 for n in spacing)
            if (unit.lower() not in accepted or (units[rid][key] and units[rid][key].lower() not in accepted)
                    or 300000 not in spacing or any(n <= 0 or n % 300000 for n in spacing)):
                raise Stop(7, "Unverified units or spacing for " + key)
            for stamp, value in zip(stamps, data):
                if not start * 1000 < stamp <= end * 1000 or value is None:
                    continue
                if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                    continue
                if counter != "mhz" and value > 100:
                    raise Stop(7, "Percentage outside 0-100 for " + key)
                raw = round(value if counter == "mhz" else value * 100)
                if raw >= store.MISSING:
                    raise Stop(7, "Counter out of range")
                sec = stamp // 1000
                day = days[sec // 86400]
                row = (vm["vcenter"], vm["vm_uuid"], day, 300)
                # The inventory gives today's name, not the historical hardware configuration.
                _, incoming = batch.setdefault(row, (dict(name=vm["name"]), {}))
                incoming.setdefault(counter, {})[sec % 86400 // 300] = raw
    for _, _, day, _ in batch:
        date = str(day)
        report["first"] = min(report["first"] or date, date)
        report["last"] = max(report["last"], date)
    if seen != set(group):
        raise Stop(9, "Missing statistics resource")
    return batch


@contextmanager
def db_operation():
    """Never include driver text in a job event. It can contain credentials or query values."""
    try:
        yield
    except Stop:
        raise
    except Exception as exc:
        number = exc.args[0] if exc.args and isinstance(exc.args[0], int) else ""
        raise Stop(8, ("%s %s" % (type(exc).__name__, number)).strip())


@contextmanager
def database(env, p, report):
    conn = None
    try:
        with db_operation():
            conn, _ = db.connect(dict(host=env["REPORT_DB_HOST"], port=int(env.get("REPORT_DB_PORT") or 3309),
                                      database=env.get("REPORT_DB_NAME") or "site_reports",
                                      user=env["REPORT_DB_USER"], password=env["REPORT_DB_PASSWORD"],
                                      tls=env.get("REPORT_DB_TLS", "").strip().lower() in ("true", "1", "yes", "on"),
                                      ca_file=env.get("REPORT_DB_CA_FILE", ""), connect_timeout=max(1, p["connect_timeout"]),
                                      read_timeout=API["read"]))
            cur = conn.cursor()
            cur.execute("SELECT GET_LOCK(SHA2(CONCAT(DATABASE(), '.vm_metrics_aria'), 256), 2)")
            if cur.fetchone()[0] != 1:
                raise Stop(8, "Import lock busy")
            there, report["created"] = store.schema(conn, p["create"], require_version=True, table=store.ARIA_TABLE)
            if not there:
                raise Stop(8, "Aria table missing")
        yield conn
    finally:
        if conn:
            with db_operation():
                conn.close()  # releases the session lock


def scan(client, matched, keys, report, now, days, save):
    units, groups = {}, defaultdict(list)
    for rid in matched:
        units[rid] = discover(client, rid, keys, report)
        if units[rid]:
            groups[tuple(sorted(units[rid]))].append(rid)
    if not groups:
        raise Stop(7, "No configured keys found")
    jobs = [(names, ids[i:i + API["batch"]]) for names, ids in groups.items()
            for i in range(0, len(ids), API["batch"])]
    report.update(batches_total=len(jobs) * days, batches_done=0)
    # Oldest first. Keep only two replies live and commit each verified batch separately.
    with ThreadPoolExecutor(max_workers=API["workers"]) as pool:
        for offset in reversed(range(days)):
            end = now - offset * 86400
            start = end - 86400
            for i in range(0, len(jobs), API["workers"]):
                block = jobs[i:i + API["workers"]]
                futures = [pool.submit(client.stats, ids, names, start, end) for names, ids in block]
                for (_, ids), future in zip(block, futures):
                    report["unfinished"] = dict(from_exclusive=utc(start).isoformat(), through=utc(now).isoformat(),
                                                next_resources=ids)
                    batch = unpack_stats(future.result(), {r: matched[r] for r in ids}, units, keys, start, end, report)
                    if batch:
                        save(batch)
                    report["batches_done"] += 1
    if not report["first"]:
        raise Stop(7, "No verified samples in the selected window")
    report.pop("unfinished", None)


def run(module, env, report, now):
    p = module.params
    importing = p["mode"] == "Import" and not module.check_mode
    if any(not env.get(k, "").strip() for k in (
            "ARIA_ADDRESS", "ARIA_USERNAME", "ARIA_PASSWORD", "ARIA_AUTH_SOURCE",
            "VMWARE_HOST", "VMWARE_USER", "VMWARE_PASSWORD", "REPORT_DB_HOST", "REPORT_DB_USER", "REPORT_DB_PASSWORD")):
        raise Stop(1, "Required credential fields absent")
    if min(p["point_days"], p["summary_days"]) < 0:
        raise Stop(8, "Use non-negative retention days")
    defaults = API["keys_default"]
    configured = dict(defaults, **p["stat_keys"])
    keys = {key: name for name, key in configured.items() if isinstance(key, str) and key}
    if set(configured) != set(defaults) or len(keys) != len(defaults):
        raise Stop(7, "Use distinct cpu, mhz and mem keys")
    report.update(mode="Import" if importing else "Check only", days=p["days"], found=set(), missing=set(),
                  alternatives=set(), units=defaultdict(set), spacing_seconds=set(), first="", last="",
                  complete=False, written=0, deleted=0, points_pruned=0, created=False)
    report["unfinished"] = dict(from_exclusive=utc(now - p["days"] * 86400).isoformat(), through=utc(now).isoformat())
    client = Client(env, time.monotonic() + API["limit"])
    client.login(env)
    try:
        module.no_log_values.add(client.token)
        version = client.request("version")
        report["version"] = version.get("version") or version.get("releaseName") or "unknown"
        resources = list(client.resources())
        matched = match(resources, inventory(module), report)
        # A credential reflected into inventory metadata must never enter a stored name or key.
        for vm in matched.values():
            if any(secret in value for secret in module.no_log_values if secret for value in vm.values()):
                raise Stop(6, "Unsafe inventory metadata")
        if not matched:
            raise Stop(6, "No unique inventory identity")
        if importing:
            with database(env, p, report) as conn:
                centers = set()

                def save(batch):
                    with db_operation():
                        report["written"] += store.write(conn, batch, table=store.ARIA_TABLE)
                    centers.update(row[0] for row in batch)

                scan(client, matched, keys, report, now, p["days"], save)
                for center in centers:
                    with db_operation():
                        removed, pruned = store.prune(conn, center, utc(now).date(), p["point_days"], p["summary_days"],
                                                      table=store.ARIA_TABLE)
                    report["deleted"] += removed
                    report["points_pruned"] += pruned
        else:
            scan(client, matched, keys, report, now, p["days"], lambda batch: None)
        report["complete"] = True
    finally:
        try:
            client.request("release", {})
        except Stop:
            if report["complete"]:
                raise


def public(value, secrets):
    """JSON-safe diagnostics, including keys and text reflected by a misconfigured API."""
    if isinstance(value, dict):
        return {public(k, secrets): public(v, secrets) for k, v in value.items()}
    if isinstance(value, set):
        value = sorted(value)
    if isinstance(value, list):
        return [public(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[redacted]")
    return value


def main():
    module = AnsibleModule(
        argument_spec=dict(mode=dict(default="Check only", choices=["Check only", "Import"]),
                           days=dict(type="int", default=30, choices=[2, 7, 30, 60, 90]),
                           stat_keys=dict(type="dict", default={}), vcenters=dict(type="list", elements="str", default=[]),
                           validate_certs=dict(type="bool", default=True), create=dict(type="bool", default=True),
                           connect_timeout=dict(type="int", default=10), point_days=dict(type="int", default=100),
                           summary_days=dict(type="int", default=400)), supports_check_mode=True)
    module.no_log_values.update(os.environ[k] for k in ("ARIA_PASSWORD", "VMWARE_PASSWORD", "REPORT_DB_PASSWORD")
                                if os.environ.get(k))
    report = dict(complete=False)
    error = None

    def expired(signum, frame):
        raise Deadline()

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, API["limit"] - API["connect"])
    try:
        run(module, os.environ, report, int(time.time()))
    except Deadline:
        error = Stop(9, "Job deadline reached")
    except Stop as exc:
        error = exc
    except Exception as exc:
        error = Stop(5, type(exc).__name__)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    changed = any(report.get(k) for k in ("created", "written", "deleted", "points_pruned"))
    report = public(report, module.no_log_values)
    if error:
        module.fail_json(changed=changed, msg=str(error), cause=public(error.cause, module.no_log_values),
                         full_log="AAP > Jobs > this job > Output", history=report)
        return
    module.exit_json(changed=changed, history=report)


if __name__ == "__main__":
    main()
