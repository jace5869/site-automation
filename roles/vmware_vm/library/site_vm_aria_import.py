#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Check or import Aria VM history. Credentials stay in the execution environment."""

DOCUMENTATION = r'''
module: site_vm_aria_import
short_description: Check or import Aria Operations VM history
description:
  - Reads Aria Operations and current vCenter inventory. Import writes only the Aria history component.
  - Matches by vCenter and VM instance UUID only. Asks for one fixed list of statistics keys, 50 VMs and one
    whole UTC day per request. Whatever is not as expected is skipped and counted, never guessed.
options:
  mode: {type: str, choices: [Check only, Import], default: Check only, description: Operation.}
  days: {type: int, choices: [2, 7, 30, 60, 90], default: 30, description: Whole UTC days before today.}
  vcenters: {type: list, elements: str, default: [], description: Additional vCenters.}
  validate_certs: {type: bool, default: true, description: Check vCenter certificates.}
  connect_timeout: {type: int, default: 10, description: Database connect timeout.}
  create: {type: bool, default: true, description: Create missing tables.}
  point_days: {type: int, default: 100, description: Point retention in days.}
  summary_days: {type: int, default: 400, description: Summary retention in days.}
author: site automation
'''
RETURN = r'''
history: {type: dict, description: Matches, counts of what was left out and why, and the result line. No credentials.}
'''

from collections import Counter, defaultdict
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
from ansible.module_utils.site_aria import API, RESOURCE_ID, Client, Stop

SLOT = 300
SLOTS = 86400 // SLOT
# A key's VM-day is kept with at least 144 of its 288 five-minute slots (12 hours). Fewer: left out and counted.
MIN_SLOTS = 144
# 1.205.0 (review): one fixed table, no per-VM discovery.
# Aria key -> store column, unit, lowest and highest value (in that unit), factor to the store's unit.
# Absolute measures first (MHz, KB): a later resize cannot change what they mean.
WANTED = {
    "cpu|usagemhz_average": ("mhz", "MHz", 0, 4000000, 1),
    "mem|active_average": ("active", "KB", 0, store.MISSING - 1, 1),
    "mem|consumed_average": ("consumed", "KB", 0, store.MISSING - 1, 1),
    "cpu|usage_average": ("cpu", "%", 0, 150, 100),
    "mem|usage_average": ("mem", "%", 0, 100, 100),
}
# The VM's size that day: known only when every sample of the day has the same whole value.
SIZE = {"cpu|corecount_provisioned": ("cpus", "vCPUs", 1, 768, 1),
        "mem|guest_provisioned": ("memory_mb", "KB", 1024, 24 * 1024 ** 3, 1024)}
KEYS = sorted(WANTED) + sorted(SIZE)
NO_MATCH = "not imported: no instance UUID match"
RESERVE = 120       # seconds kept at the end for the last commit, pruning and the token release
LISTED = 200        # rows per list in the job output; the counts beside them are complete
SAMPLE_VMS = 3


class Deadline(BaseException):
    """Interrupt even a third-party inventory or database call that catches Exception."""


def clock():
    return time.monotonic()


def midnight(day):
    return int(dt.datetime.combine(day, dt.time(), dt.timezone.utc).timestamp())


def vcenter_cause(failed):
    """Short, with the vCenter names, without the driver's text."""
    names = ", ".join(s["name"] for s in failed) or "none read"
    text = " ".join(s["error"] for s in failed).lower()
    for words, cause in (("refused the login", "vCenter login refused"), ("no permission", "vCenter account has no permission"),
                         ("certificate", "vCenter TLS failed"), ("ssl", "vCenter TLS failed")):
        if words in text:
            return "%s: %s" % (cause, names)
    return "vCenter not read: %s" % names


def inventory(module):
    def read(si, content, name):
        center = vc.instance_uuid(content)
        props = ["name", "config.instanceUuid", "config.template"]
        # Templates stay in: a UUID they share with a VM makes that VM ambiguous.
        return [dict(vcenter=center, vm_uuid=str(pr.get("config.instanceUuid") or ""), name=str(pr.get("name") or ""),
                     template=bool(pr.get("config.template"))) for vm, pr in vc.vm_properties(content, props)]

    p = module.params
    done, statuses = vc.each_vcenter(module, read, p["vcenters"], p["validate_certs"], fail_empty=False)
    failed = [s for s in statuses if not s["ok"]]
    if failed or not done:
        raise Stop(10, vcenter_cause(failed))
    return [vm for _, vms in done for vm in vms]


def identity(center, uid):
    return center.strip().lower(), uid.strip().lower()


def redactions(values):
    """Redact a token before any shorter prefix, including secrets reflected without their padding."""
    stripped = {s.strip() for s in values if len(s.strip()) >= 4}
    return sorted(values | stripped, key=len, reverse=True)


def display(value, secrets, limit=64, strip=False):
    """Redact the whole field before cutting it for the report. Never cut a matching key."""
    text = public(str(value), secrets)
    return (text.strip() if strip else text)[:limit]


def match(resources, vms, report, secrets):
    """vCenter and VM instance UUID only. A UUID seen twice on either side, templates included, imports neither."""
    held = Counter(identity(vm["vcenter"], vm["vm_uuid"]) for vm in vms if vm["vm_uuid"])
    live = {identity(vm["vcenter"], vm["vm_uuid"]): vm for vm in vms if vm["vm_uuid"] and not vm["template"]}
    names, rows = set(), []
    for r in resources:
        key = r.get("resourceKey") if isinstance(r.get("resourceKey"), dict) else {}
        values = defaultdict(list)
        for field in key.get("resourceIdentifiers") or []:
            kind = field.get("identifierType") if isinstance(field, dict) else None
            kind = kind.get("name") if isinstance(kind, dict) else None
            if isinstance(kind, str):
                if len(names) < LISTED:
                    names.add(display(kind, secrets))
                if kind in API["identifiers"].values():
                    values[kind].append(str(field.get("value") or ""))
        ids = {k: values[v][0] if len(values[v]) == 1 else "" for k, v in API["identifiers"].items()}
        k = identity(ids["vc"], ids["uid"])
        rid = r.get("identifier")
        valid = isinstance(rid, str) and RESOURCE_ID.match(rid)
        name = display(ids["name"], secrets, 255, strip=True) or display(key.get("name") or "", secrets, 255)
        rows.append((rid if valid else None, k if k[0] and k in held else None,
                     display(rid, secrets), name, display(ids["vc"], secrets, strip=True)))
    aria = Counter(k for _, k, *_ in rows if k)
    rids = Counter(rid.lower() for rid, *_ in rows if rid)
    repeated = {k for rid, k, *_ in rows if rid and k and rids[rid.lower()] > 1}
    matched, reasons, listed = {}, Counter(), []
    for rid, k, label, name, center in rows:
        if not rid:
            reason = "resource id is not a UUID"
        elif rids[rid.lower()] > 1 or k in repeated:
            reason = "listed twice"
        elif not k:
            reason = NO_MATCH               # known only by MoRef or name, or not in current inventory
        elif aria[k] > 1 or held[k] > 1:
            reason = "instance UUID seen twice"
        elif k not in live:
            reason = "a template in vCenter"
        else:
            matched[rid] = live[k]
            continue
        reasons[reason] += 1
        if len(listed) < LISTED:
            listed.append(dict(resource_id=label, name=name, vcenter=center, reason=reason))
    found = set(identity(vm["vcenter"], vm["vm_uuid"]) for vm in matched.values())
    left, count = [], 0
    for vm in vms:
        k = identity(vm["vcenter"], vm["vm_uuid"])
        if not vm["template"] and k not in found:
            count += 1
            if len(left) >= LISTED:
                continue
            entry = dict(name=display(vm["name"], secrets, 255), vcenter=display(vm["vcenter"], secrets),
                         vm_uuid=display(vm["vm_uuid"], secrets))
            if k in repeated:
                entry["reason"] = "listed twice"
            left.append(entry)
    report.update(resources=len(rows), inventory=sum(not vm["template"] for vm in vms), identifier_names=sorted(names),
                  matched=len(matched), not_imported=dict(reasons), not_imported_resources=listed,
                  inventory_not_matched=count, inventory_not_matched_vms=left)
    return matched


def series(stat, start, low, high):
    """One key of one UTC day -> {slot: [values]}, or why not. A stamp counts for its nearest five-minute mark."""
    stamps, data = stat.get("timestamps"), stat.get("data")
    if not isinstance(stamps, list) or not isinstance(data, list) or len(stamps) != len(data):
        return "answer shape"
    slots = defaultdict(list)
    for stamp, value in zip(stamps, data):
        if value is None:
            continue
        if type(stamp) is not int or type(value) not in (int, float) or not math.isfinite(value):
            return "answer shape"
        if not start * 1000 <= stamp < (start + 86400) * 1000:
            continue
        slot = int(round((stamp / 1000.0 - start) / SLOT))
        if slot >= SLOTS:
            continue                        # nearer to the next day's first mark
        if not low <= value <= high:
            return "value out of range"
        slots[slot].append(value)
    return slots


def unpack_day(reply, group, day, start, report):
    """One batch of one UTC day -> store rows. Anything unexpected skips that key or that VM-day and is counted."""
    values = reply.get("values")
    if not isinstance(values, list):
        raise Stop(7, "No values list in the statistics answer")
    items = defaultdict(list)
    for item in values:
        if isinstance(item, dict) and item.get("resourceId") in group:
            items[item["resourceId"]].append(item)
    rows = {}
    for rid, vm in group.items():
        got = items.get(rid, [])
        stats = got[0].get("stat-list") if len(got) == 1 else None
        stats = stats.get("stat") if isinstance(stats, dict) else [] if not got else None
        why, by_key = None, defaultdict(list)
        if len(got) > 1:
            why = "VM twice in one answer"
        elif not isinstance(stats, list):
            why = "answer shape"
        for stat in stats or []:
            key = stat.get("statKey") if isinstance(stat, dict) else None
            key = key.get("key") if isinstance(key, dict) else None
            if key in WANTED or key in SIZE:
                by_key[key].append(stat)
        config, incoming, cpu_size = dict(name=vm["name"]), {}, set()
        for key in KEYS:
            if why:
                break
            column, _, low, high, factor = WANTED.get(key) or SIZE[key]
            if not by_key[key]:
                report["no_data"][key] += 1
                continue
            slots = series(by_key[key][0], start, low, high) if len(by_key[key]) == 1 else "key twice in one answer"
            if isinstance(slots, str):
                if key in WANTED:
                    why = slots if slots == "answer shape" else "%s: %s" % (slots, key)
                continue
            if key in SIZE:                 # a whole value, the same all day
                seen = set(v for vs in slots.values() for v in vs)
                size = seen.pop() if len(seen) == 1 and len(slots) >= MIN_SLOTS else None
                if size is not None and float(size).is_integer() and int(size) % factor == 0:
                    config[column] = int(size) // factor
                    if column == "cpus":
                        cpu_size.update(slots)
                continue
            if len(slots) < MIN_SLOTS:
                report["too_few"][key] += 1
                continue
            incoming[column] = {s: int(round(sum(vs) / len(vs) * factor)) for s, vs in slots.items()}
        if not why and "cpu" in incoming:
            incoming["cpu"] = {s: v for s, v in incoming["cpu"].items() if s in cpu_size}
            if len(incoming["cpu"]) < MIN_SLOTS:
                del incoming["cpu"]
                report["too_few"]["cpu|usage_average"] += 1
        if not why and not incoming:
            why = "too few samples" if any(by_key[k] for k in WANTED) else "no data"
        if why:
            report["left_out"][why] += 1
            continue
        if not config.get("cpus") or not config.get("memory_mb"):
            report["size_unknown"] += 1     # stored, but right-sizing uses no percentage of it
        rows[vm["vcenter"], vm["vm_uuid"], day, SLOT] = config, incoming
    return rows


def number(x):
    return ("%.2f" % x).rstrip("0").rstrip(".")


def describe(column, slots):
    unit, scale = {"mhz": ("MHz", 1), "active": ("MB", 1024), "consumed": ("MB", 1024)}.get(column, ("%", 100))
    v = [x / float(scale) for x in slots.values()]
    return "%d samples, %s to %s %s, mean %s" % (len(v), number(min(v)), number(max(v)), unit, number(sum(v) / len(v)))


def sample(client, matched, day, report):
    """Check only: up to three matched VMs, the newest whole day, as Import would store it. Nothing is written."""
    pick = sorted(matched, key=lambda r: (matched[r]["name"], r))[:SAMPLE_VMS]
    start = midnight(day)
    rows = unpack_day(client.stats(pick, KEYS, start), {r: matched[r] for r in pick}, day, start, report)
    report["sample"] = []
    for r in pick:
        vm = matched[r]
        entry = dict(vm=vm["name"], day=str(day))
        row = rows.get((vm["vcenter"], vm["vm_uuid"], day, SLOT))
        if row:
            config, incoming = row
            entry.update(size="%s, %s" % ("%d vCPUs" % config["cpus"] if config.get("cpus") else "vCPUs unknown",
                                          "%d MB" % config["memory_mb"] if config.get("memory_mb") else "memory unknown"),
                         values={c: describe(c, incoming[c]) for c in sorted(incoming)})
        else:
            entry["values"] = "nothing would be stored - see left_out, no_data and too_few"
        report["sample"].append(entry)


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
            conn, _ = db.connect(dict(host=env["REPORT_DB_HOST"].strip(), port=int(env.get("REPORT_DB_PORT") or 3309),
                                      database=(env.get("REPORT_DB_NAME") or "site_reports").strip(),
                                      user=env["REPORT_DB_USER"].strip(), password=env["REPORT_DB_PASSWORD"],
                                      tls=env.get("REPORT_DB_TLS", "").strip().lower() in ("true", "1", "yes", "on"),
                                      ca_file=env.get("REPORT_DB_CA_FILE", "").strip(),
                                      connect_timeout=max(1, p["connect_timeout"]), read_timeout=API["read"]))
            cur = conn.cursor()
            cur.execute("SELECT GET_LOCK(SHA2(CONCAT(DATABASE(), '.vm_metrics_aria'), 256), 2)")
            if cur.fetchone()[0] != 1:
                raise Stop(8, "Import lock busy")
            there, report["created"] = store.schema(conn, p["create"], require_version=True, table=store.ARIA_TABLE)
            if not there:
                raise Stop(8, "Aria table missing")
        yield conn
    except BaseException:
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        if conn:
            try:
                conn.close()                # releases the session lock; never replaces the real cause
            except Exception:
                pass


class Sink:
    """The rows of one UTC day, written batch by batch in one transaction."""
    def __init__(self, conn, report):
        self.conn, self.report, self.pending = conn, report, 0

    def add(self, rows):
        with db_operation():
            self.pending += store.write(self.conn, rows, table=store.ARIA_TABLE, commit=False)

    def commit(self):
        with db_operation():
            self.conn.commit()
        self.report["written"] += self.pending
        self.report["vm_days_stored"] += self.pending
        stored = self.pending
        self.pending = 0
        return stored

    def rollback(self):
        self.pending = 0
        try:
            self.conn.rollback()
        except Exception:
            pass


def scan(client, matched, days, done, sink, report, stop_at):
    """Newest whole UTC day first. A day is committed only when every batch of it answered."""
    for day in days:
        todo = sorted(r for r, vm in matched.items() if (vm["vcenter"].lower(), day) not in done)
        if not todo:
            report["days_already"] += 1
            continue
        start = midnight(day)
        try:
            for i in range(0, len(todo), API["batch"]):
                if clock() >= stop_at:
                    report["stopped"] = "time limit"
                    sink.rollback()
                    return
                part = todo[i:i + API["batch"]]
                reply = client.stats(part, KEYS, start)
                sink.add(unpack_day(reply, {r: matched[r] for r in part}, day, start, report))
                del reply
            stored = sink.commit()
        except BaseException:
            sink.rollback()
            raise
        report["days_imported" if stored else "days_without_data"] += 1


def run(module, env, report, now, held):
    p = module.params
    importing = p["mode"] == "Import" and not module.check_mode
    fields = ("ARIA_ADDRESS", "ARIA_USERNAME", "ARIA_PASSWORD", "ARIA_AUTH_SOURCE", "VMWARE_HOST", "VMWARE_USER",
              "VMWARE_PASSWORD") + (("REPORT_DB_HOST", "REPORT_DB_USER", "REPORT_DB_PASSWORD") if importing else ())
    if any(not env.get(k, "").strip() for k in fields):
        raise Stop(1, "Required credential fields absent")
    if min(p["point_days"], p["summary_days"]) < 0:
        raise Stop(8, "Use non-negative retention days")
    if not getattr(vc, "HAS_PYVMOMI", False):
        raise Stop(10, "pyVmomi missing in the execution environment")
    if not vc.vcenter_list(p["vcenters"], env):
        raise Stop(10, "No vCenter address")
    if importing and not db.HAS_PYMYSQL:
        raise Stop(8, "PyMySQL missing in the execution environment")
    today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
    days = [today - dt.timedelta(days=i) for i in range(1, p["days"] + 1)]     # whole UTC days, never today
    report.update(mode="Import" if importing else "Check only", days=p["days"], first=str(days[-1]), last=str(days[0]),
                  complete=False, written=0, deleted=0, points_pruned=0, created=False, left_out=Counter(),
                  no_data=Counter(), too_few=Counter(), size_unknown=0, min_samples_per_key_day=MIN_SLOTS)
    client = Client(env, time.monotonic() + API["limit"], module.no_log_values)
    held.append(client)
    client.login(env)
    version = client.request("version")
    secrets = redactions(module.no_log_values)
    report["version"] = display(version.get("version") or version.get("releaseName") or "unknown", secrets)
    del version
    matched = match(client.resources(), inventory(module), report, secrets)
    # A credential reflected into inventory metadata must never enter a stored name or key.
    for vm in matched.values():
        if any(secret and secret in vm[k] for secret in module.no_log_values for k in ("name", "vcenter", "vm_uuid")):
            raise Stop(6, "Unsafe inventory metadata")
    if not matched:
        raise Stop(6, "No VM matched by instance UUID")
    if not importing:
        sample(client, matched, days[0], report)
        report.update(result="Check only: %d VMs matched, nothing written" % len(matched), complete=True)
        return
    report.update(days_imported=0, days_without_data=0, days_already=0, vm_days_stored=0)
    with database(env, p, report) as conn:
        with db_operation():
            done = set((c.lower(), d) for c, d in store.aria_days(conn, days[-1], days[0]))
        scan(client, matched, days, done, Sink(conn, report), report, client.deadline - RESERVE)
        for center in sorted(set(vm["vcenter"] for vm in matched.values())):
            with db_operation():
                removed, pruned = store.prune(conn, center, today, p["point_days"], p["summary_days"], table=store.ARIA_TABLE)
            report["deleted"] += removed
            report["points_pruned"] += pruned
    n = report["days_imported"] + report["days_already"]
    if report.get("stopped") and not report["days_imported"]:
        raise Stop(9, "Time limit before the first day was stored")
    report.update(result="%d of %d days imported, %d without data%s" % (
                  n, len(days), report["days_without_data"], " - run again to continue" if report.get("stopped") else ""),
                  complete=n == len(days))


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
                           vcenters=dict(type="list", elements="str", default=[]),
                           validate_certs=dict(type="bool", default=True), create=dict(type="bool", default=True),
                           connect_timeout=dict(type="int", default=10), point_days=dict(type="int", default=100),
                           summary_days=dict(type="int", default=400)), supports_check_mode=True)
    module.no_log_values.update(os.environ[k] for k in ("ARIA_PASSWORD", "VMWARE_PASSWORD", "REPORT_DB_PASSWORD")
                                if os.environ.get(k))
    report = dict(complete=False)
    error, held = None, []

    def expired(signum, frame):
        raise Deadline()

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, API["limit"] - API["connect"])
    try:
        run(module, os.environ, report, int(time.time()), held)
    except Deadline:
        error = Stop(9, "Job deadline reached")
    except Stop as exc:
        error = exc
    except Exception as exc:
        error = Stop(5, type(exc).__name__)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)     # the release below is never cut by the alarm
        signal.signal(signal.SIGALRM, previous)
    try:
        if held:
            held[0].release()               # its own short limit
    except Exception as exc:
        report["release"] = "token not released (%s) - it expires on its own" % getattr(exc, "cause", type(exc).__name__)
    changed = any(report.get(k) for k in ("created", "written", "deleted", "points_pruned"))
    secrets = redactions(module.no_log_values)
    report = public(report, secrets)
    if error:
        module.fail_json(changed=changed, msg=public(str(error), secrets), cause=public(error.cause, secrets),
                         full_log=public("AAP > Jobs > this job > Output", secrets), history=report)
        return
    module.exit_json(changed=changed, msg=public(report.get("result", ""), secrets), history=report)


if __name__ == "__main__":
    main()
