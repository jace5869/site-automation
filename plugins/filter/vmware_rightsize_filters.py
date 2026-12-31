# -*- coding: utf-8 -*-
"""The VM right-sizing report (playbooks/vm_rightsizing_report.yml): every powered-on VM's vCPUs and memory next to
what vCenter's statistics say it uses (roles/vmware_vm/library/site_vmware_rightsize.py) - too big, about right or too
small, with a suggested size. The math is here and is the same every run; ACT (vm_rightsize_act) only reviews it.
Suggestions only: nothing is changed.

CPU is measured by the hypervisor itself, so its suggestions are firm. Memory is not: vCenter sees the memory a guest
touched recently (active memory), not what the guest needs - so a memory suggestion keeps a lot of headroom
(vm_rightsize_mem_headroom_pct), never cuts more than vm_rightsize_mem_max_cut_pct at once, and is marked as the less
certain one.

1.31.0: more vCPUs or memory only from the last days and only from a pattern - busy on vm_rightsize_grow_days separate
days or more (fewer: watch); the year's busiest day only holds a cut back; each suggestion has a confidence (High, Medium, Low) from its doubts."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import fnmatch
import math
import os
import re
import sys

try:
    import site_disks
except ImportError:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "module_utils"))
    import site_disks

DEFAULTS = {"min_days": 7, "cpu_target_pct": 70, "cpu_high_pct": 85, "ready_warn_pct": 5, "min_vcpus": 2, "cpu_max_cut_pct": 50,
            "min_vcpus_windows": 2, "mem_headroom_pct": 100, "mem_high_pct": 90, "min_mem_gb": 2, "min_mem_gb_windows": 4,
            "mem_max_cut_pct": 50, "min_change_pct": 25, "disk_warn_pct": 90, "taken_mb": 100, "max_rows": 500, "days": 30,
            "grow_days": 3, "year_near_pts": 10, "conf_days": 21, "conf_margin_pts": 10, "conf_mem_large_gb": 32,
            "conf_mem_low_pct": 10, "mem_held_pct": 70}
TOO_BIG, TOO_SMALL, RIGHT, UNKNOWN = "Too big", "Too small", "About right", "Not enough history"
LIMITED = "Limited"
CONFIDENCE = ("High", "Medium", "Low")                  # 0 doubts, 1, 2 or more (1.31.0)


def _o(opts):
    o = dict(DEFAULTS, **{k: v for k, v in (opts or {}).items() if v is not None})
    for k in DEFAULTS:
        o[k] = float(o[k])
    return o


def _short(name):
    n = str(name or "")
    return n if n.replace(".", "").isdigit() else n.split(".")[0]


def _num(x):
    """12.0 -> 12, 12.5 -> 12.5."""
    if x is None:
        return None
    x = round(float(x), 1)
    return int(x) if x == int(x) else x


DATABASE_DISK = re.compile(r"tempdb|(?<![a-z])(?:ms)?sql(?![a-z])|sql[ _-]?(?:data|log|server)|mysql|postgres|pgsql|oradata", re.I)


def _keeps_memory(name, hostname, labels, patterns):
    """Why this VM's application keeps the memory it is given (a database, Java), or "". vCenter cannot size those."""
    names = {str(n or "").strip().lower() for n in (name, hostname, _short(hostname))} - {""}
    if not isinstance(patterns, (list, tuple)):          # one text, names split by spaces or commas
        patterns = str(patterns or "").replace(",", " ").split()
    if any(fnmatch.fnmatchcase(n, str(p).strip().lower()) for p in patterns if p for n in names):
        return "Listed in vm_rightsize_app_mem_vms"
    if any(DATABASE_DISK.search(str(x)) for x in labels if x):
        return "It has a database disk"
    return ""


def mem_size(gb):
    """A memory size people set: whole GB up to 4, then even GB, then multiples of 4 from 16."""
    gb = max(float(gb), 0.5)
    if gb <= 4:
        return int(math.ceil(gb))
    if gb <= 16:
        return int(math.ceil(gb / 2.0) * 2)
    return int(math.ceil(gb / 4.0) * 4)


def _pct(x):
    return "-" if x is None else ("%g%%" % round(float(x), 1))


def _busiest(st, k, o):
    """The year's busiest day of cpu or mem that is plausible: {value, date, near (days within year_near_pts of it), more
    (the list was full: near or more), suspect: (date, value) of the highest above 100% left out, or None}. From
    year_<k>_top (1.31.0), else year_<k>_day alone."""
    top = st.get("year_%s_top" % k)
    if top is None:
        top = [[st.get("year_%s_date" % k) or "", st["year_%s_day" % k]]] if st.get("year_%s_day" % k) is not None else []
    top = [(str(d), float(v)) for d, v in top if v is not None]
    bad = [x for x in top if k == "mem" and x[1] > 100]
    good = sorted((x for x in top if k == "cpu" or x[1] <= 100), key=lambda x: -x[1])
    out = {"value": None, "date": "", "near": 0, "more": False, "suspect": max(bad, key=lambda x: x[1]) if bad else None}
    if good:
        out.update(value=good[0][1], date=good[0][0], near=sum(1 for x in good if x[1] >= good[0][1] - o["year_near_pts"]),
                   more=len(top) >= 31 and all(x[1] >= good[0][1] - o["year_near_pts"] for x in good))
    return out


def _suspect(what, yb, after):
    """'a 118% day (2026-02-28) left out: above 100%' after the memory reason."""
    t = "a %s day (%s) left out: above 100%%" % (_pct(yb["suspect"][1]), yb["suspect"][0])
    return t if after else "%s: %s" % (what, t)


def _near(yb, o):
    """'a one-off', or how many days of the year were near the busiest one."""
    if yb["near"] <= 1:
        return "a one-off"
    return "%d%s days within %d points" % (yb["near"], "+" if yb["more"] else "", o["year_near_pts"])


def _busy_days(days, high):
    """(days at high or more, days) of the last days' busiest 2-hour averages ([[date, %]]); (None, 0) when not read."""
    if days is None:
        return None, 0
    return sum(1 for _, v in days if v is not None and float(v) >= high), len(days)


def _cpu_busy_days(st, high):
    if st.get("interval") != 300:
        return _busy_days(st.get("cpu_days"), high)
    count = st["busy_days"]
    if (st.get("cpu_p95_exact", st.get("cpu_p95")) or 0) < high and st.get("recurring"):
        count = st["recurring_days"]
    return count, len(st["cpu_days"])


def _window(st, days):
    days = int(st.get("window_days") or days)
    if st.get("interval") == 300:
        return "5 min, %d days" % days
    return "%s, %d day%s" % ("30 min" if st.get("interval") == 1800 else "2 h", days, "" if days == 1 else "s")


def _cpu_high(st, days):
    """The busiest interval average and the window it came from."""
    if st.get("interval") == 300:
        return max(st.get("sustained", 0), st.get("recurring", 0)), "15 min"
    return max(((st.get("cpu_max") or 0, _window(st, days)), (st.get("cpu_max_30m") or 0, "30 min, 7 days"),
                (st.get("cpu_max_5m") or 0, "5 min, 24 hours")), key=lambda x: x[0])


def _history(st, cpus):
    source = {300: "5-minute values", 1800: "vCenter 30-minute averages"}.get(st.get("interval"), "vCenter 2-hour averages")
    days = _num(st.get("days") or 0)
    lines = ["%s, %s day%s" % (source, days, "" if days == 1 else "s")]
    if st.get("history_sources"):
        lines.append("History since %s - from %s" % (st["history_since"], " / ".join(st["history_sources"])))
    if st.get("aria_left_out"):
        # 1.205.0 (review): an Aria percentage without the VM's size that day is never read as today's size
        n = st["aria_left_out"]
        lines.append("Aria days left out: %d (only percentages, VM size that day unknown)" % n if n != 1 else
                     "Aria day left out: 1 (only percentages, VM size that day unknown)")
    if st.get("recurring"):
        # 1.195.0: the label counts the busy days; the level beside it is the one at least three of them reached
        # counted as the row prints them: 99.8% and 99.9% of 8 vCPUs are both "8 of 8"
        level = _num(cpus * st["recurring"] / 100)
        levels = st.get("recurring_levels")
        hits = (st.get("recurring_hits") or 0 if levels is None    # figures stored without the day levels
                else sum(1 for v in levels if _num(cpus * v / 100) >= level))
        some = " on %d of them" % hits if hits and ("on %d days" % hits) not in st["pattern"] else ""
        lines.append("Busy %s, %s of %d vCPUs%s" % (st["pattern"], level, cpus, some))
    return lines


def _coverage(sized):
    if any(v["size"].get("history") for v in sized):
        return "%d of %d VMs on 5-minute values" % (sum(v["stats"].get("interval") == 300 for v in sized), len(sized))
    return ""


def saved_disk_labels(hostvars, swr=None):
    """Only locally available facts and already matched snapshot rows. Never guess across hosts."""
    labels = {}

    def add(host, disk):
        path, label = site_disks.identity(disk)
        if host and path and label:
            by_path = labels.setdefault(host.lower().rstrip("."), {})
            if by_path.setdefault(path, label).casefold() != label.casefold():
                by_path[path] = ""  # conflicting sources

    for host in hostvars:
        facts = hostvars[host].get("win_facts") or {}
        target = str(hostvars[host].get("ansible_host") or "")
        for disk in (facts.get("disk") or {}).get("volumes") or []:
            add(target if "." in target and _short(target).lower() == host.lower() else host, disk)
    for h in (swr or {}).get("hosts") or []:
        if not h.get("uncertain") and h.get("node"):
            host = h.get("fqdn") or h.get("host") or ""
            node = h["node"].get("name") or ""
            if "." in node and _short(node).lower() == host.lower():
                host = node
            for disk in h.get("volumes") or []:
                add(host, disk)
    return labels


def rightsize(vm, opts=None):
    """One VM -> {verdict, cpu: {now, suggested, change}, mem: {...}, why: [..], notes: [..], taken, disk, ...}.
    change: 'down', 'up' or '' (none)."""
    o = _o(opts)
    st = vm.get("stats") or {}
    cpus, mem_gb = int(vm.get("cpus") or 0), float(vm.get("memory_mb") or 0) / 1024.0
    win = bool(vm.get("windows"))
    out = {"name": vm.get("name", ""), "verdict": RIGHT, "why": [], "notes": [], "watch": [], "doubts": [], "confidence": "",
           "cpu": {"now": cpus, "suggested": cpus, "change": ""}, "mem": {"now": _num(mem_gb), "suggested": _num(mem_gb), "change": ""},
           "taken": False, "check_guest": False, "held_cpu": None, "held_gb": None,
           "disk": None, "freed_vcpus": 0, "freed_gb": 0}

    stored = st.get("interval") == 300
    if stored or st.get("db_checked"):
        out["history"] = _history(st, cpus)

    # memory the host took back, a limit, and full guest disks: said whatever the history
    balloon, swapped = st.get("balloon_mb_max") or 0, st.get("swapped_mb_max") or 0
    limit = int(vm.get("mem_limit_mb") if vm.get("mem_limit_mb") is not None else -1)
    balloon, swapped = (x if x >= o["taken_mb"] else 0 for x in (balloon, swapped))      # a few MB now and then: not worth saying
    reclaimed = balloon > 0 or swapped > 0
    if reclaimed or 0 <= limit < (vm.get("memory_mb") or 0):
        out["taken"] = True
        bits = []
        if balloon > 0:
            bits.append("up to %s MB ballooned" % _num(balloon))
        if swapped > 0:
            bits.append("up to %s MB swapped by the host" % _num(swapped))
        if 0 <= limit < (vm.get("memory_mb") or 0):
            bits.append("a memory limit of %s GB is set, below its %s GB: the guest cannot use the rest" % (_num(limit / 1024.0), _num(mem_gb)))
        elif bits:
            bits.append("the ESXi host was short of memory (its other VMs, or the host itself): check the host before resizing")
        if reclaimed:
            bits.append("no memory cut suggested")
        out["notes"].append("Memory taken back: " + "; ".join(bits) + ".")
    cpu_limit = vm.get("cpu_limit_mhz")
    mhz = vm.get("host_mhz") or 0
    reserved_cpu = vm.get("cpu_reservation_mhz") or 0
    reserved_mem = (vm.get("mem_reservation_mb") or 0) / 1024.0
    policy = o.get("_policy") or site_disks.Policy(o)
    name = vm.get("name") or vm.get("hostname") or ""
    hostname = (vm.get("hostname") or name).lower().rstrip(".")
    labels = o.get("disk_labels") or {}
    known = labels.get(hostname, {}) if "." in hostname else {}
    short = _short(hostname)
    if not known and short in labels and (hostname == short or short == name.lower()):
        if not any(other != short and _short(other) == short for other in labels):
            known = labels[short]
    paths = [site_disks.path_key(d.get("path")) for d in vm.get("disks") or []]          # a saved label of a removed disk says nothing
    app_mem = _keeps_memory(name, hostname, [v for k, v in known.items() if not paths or k in paths]
                            + [d.get(k) for d in vm.get("disks") or [] for k in ("path", "label")],
                            o.get("app_mem_vms"))
    disks = []
    for d in vm.get("disks") or []:
        if not d.get("capacity_gb"):
            continue
        path = site_disks.path_key(d.get("path"))
        label = d.get("label") or known.get(path, "")
        pct = round(100.0 * (1 - float(d.get("free_gb") or 0) / float(d["capacity_gb"])), 1)
        guest_disk = dict(d, label=label, used_pct=pct)
        row = policy.row(name, guest_disk)
        if not row and hostname != name.lower():
            row = policy.row(hostname, guest_disk)
            if row:
                row[0] = name
        if row:
            out.setdefault("full_on_purpose", []).append(row)
        else:
            disks.append(d)
    if disks:
        full = max(disks, key=lambda d: 1 - float(d.get("free_gb") or 0) / float(d["capacity_gb"]))
        used = round(100.0 * (1 - float(full.get("free_gb") or 0) / float(full["capacity_gb"])), 1)
        out["disk"] = {"path": full.get("path", ""), "used_pct": used, "free_gb": full.get("free_gb"), "capacity_gb": full.get("capacity_gb"),
                       "full": used >= o["disk_warn_pct"]}

    days = st.get("samples", 0) / 288 if stored else float(st.get("days") or 0)
    if not st.get("samples") or days * 10 < (10 if stored else 9) * o["min_days"] or st.get("cpu_p95") is None:
        out["verdict"] = UNKNOWN
        out["why"].append("%s day(s) of statistics in vCenter (vm_rightsize_min_days: %d)" % (_num(days), o["min_days"]))
        return out
    doubts = []                                          # why a suggestion is less certain: its confidence (1.31.0)
    if days < o["conf_days"]:
        doubts.append("%s days of history" % _num(days))

    # Growth needs a high p95 or a recurring peak and enough separate busy days.
    # The year's busiest day and individual sustained runs may hold back a cut.
    p95 = float(st.get("cpu_p95_exact", st["cpu_p95"]))
    high, window = _cpu_high(st, o["days"])
    yb = _busiest(st, "cpu", o)
    day = yb["value"]
    floor = int(o["min_vcpus_windows"] if win else o["min_vcpus"])
    half = int(math.ceil(cpus * (1 - o["cpu_max_cut_pct"] / 100.0) - 1e-9))

    def want(pct):
        return int(math.ceil(cpus * pct / 100.0 / (o["cpu_target_pct"] / 100.0) - 1e-9))

    def vcpus_for(pct, minimum=0):
        n = max(want(pct), minimum, floor, half, 1)
        return n + (n % 2 if n > 2 else 0)                # an even number from 4 up: how vCPUs are usually given
    use = max(p95, min(100, day or 0))
    used_vcpus = cpus * use / 100.0
    # Interval averages may use all of the new size. Round up before applying the even-vCPU rule.
    reserve = int(math.ceil(reserved_cpu / float(mhz))) if mhz else (cpus if reserved_cpu else 0)
    recurring = st.get("recurring", 0)
    recurring_floor = int(math.ceil(cpus * recurring / 85.0 - 1e-9))
    minimum = max(reserve, recurring_floor, int(math.ceil(cpus * high / 100.0 - 1e-9)))
    need, need_p95 = vcpus_for(use, minimum), vcpus_for(p95, minimum)
    limited = False
    unchecked = False
    if cpu_limit is not None and cpu_limit >= 0:
        observed = max(high, p95, day or 0, st.get("cpu_max") or 0, st.get("cpu_max_5m") or 0, st.get("cpu_max_30m") or 0)
        busiest_mhz = observed * cpus * mhz / 100.0 if mhz and cpus else st.get("cpu_mhz_max", st.get("cpu_mhz_p95"))
        unchecked = busiest_mhz is None
        limited = not unchecked and busiest_mhz >= 0.9 * cpu_limit
        if unchecked:
            out["notes"].append("CPU limit %d MHz could not be checked. No CPU cut suggested." % cpu_limit)
        elif limited:
            out["why"].append("CPU reached at least 90%% of its %d MHz limit" % cpu_limit)
        else:
            out["notes"].append("CPU limit %d MHz." % cpu_limit)
    if reserved_cpu:
        out["notes"].append("Keep the CPU reservation of %d MHz%s." % (reserved_cpu, "" if mhz else " (host MHz unknown, kept all vCPUs)"))
    if reserved_mem:
        out["notes"].append("Keep the memory reservation of %d MB." % vm["mem_reservation_mb"])
    busy = _cpu_busy_days(st, o["cpu_high_pct"])
    hot = p95 >= o["cpu_high_pct"] or (recurring >= o["cpu_high_pct"] and recurring_floor > cpus)
    ready = st.get("ready_p95")
    cpu_doubts = []
    failed = st.get("failed_windows") or []
    if st.get("aria"):
        out["notes"].append("No cuts suggested. Aria history has no ballooning, swap or ready counters.")
    if failed:
        out["notes"].append("Statistics read failed. No %s cut suggested." % ("CPU or memory" if "year" in failed else "CPU"))
    if limited:
        out["verdict"] = LIMITED
    elif hot and busy[0] is not None and busy[0] >= o["grow_days"]:
        # A one-off may hold a cut but must never increase a growth suggestion.
        if stored:
            need_p95 = vcpus_for(p95, max(reserve, recurring_floor))
        sug = max(need_p95, cpus + 1)
        sug += sug % 2 if sug > 2 else 0
        out["cpu"].update(suggested=min(sug, cpus * 2), change="up")
        out["why"].append("CPU: busy on %d of %d days" % busy)
        if sug > cpus * 2:
            out["why"].append("CPU needs at least %d vCPUs. Growth stops at twice the current size" % sug)
        if max(p95, recurring) < o["cpu_high_pct"] + o["conf_margin_pts"] and busy[0] * 2 < busy[1]:
            cpu_doubts.append("CPU just over the line")
        if ready is not None and ready >= o["ready_warn_pct"]:
            out["notes"].append("It also waits for a physical CPU (CPU ready %s): check the ESXi host's load before adding vCPUs." % _pct(ready))
    elif hot:
        out["watch"].append("CPU")
        out["why"].append("CPU: busy on %d day(s): watch, not enough to grow" % busy[0] if busy[0] is not None else
                          "CPU: busy, its busy days not read: watch")
    elif need < cpus and not unchecked and not failed and not st.get("aria"):
        out["cpu"].update(suggested=need, change="down")
        out["why"].append("CPU: about %s of %d vCPUs used%s" % (_num(round(used_vcpus, 1)), cpus,
                                                               "; at most %d%% fewer at once" % o["cpu_max_cut_pct"]
                                                               if half > max(want(use), floor, minimum) else ""))
        if need > need_p95:
            out["why"].append("sized for its busiest day, %s on %s (%s)" % (_pct(day), yb["date"], _near(yb, o)))
            cpu_doubts.append("held by its busiest day")
        if o["cpu_target_pct"] - p95 < o["conf_margin_pts"]:
            cpu_doubts.append("CPU close to the target")
        if ready is not None and ready >= o["ready_warn_pct"]:
            out["notes"].append("It waits for a physical CPU (CPU ready %s): fewer vCPUs usually wait less." % _pct(ready))
    elif ready is not None and ready >= o["ready_warn_pct"]:
        out["notes"].append("It waits for a physical CPU (CPU ready %s): the ESXi host is busy." % _pct(ready))
    if not limited and not hot and need < cpus and not unchecked and not failed and st.get("aria"):
        out["held_cpu"] = need
    if not limited and "peak_age" in st and st["peak"] > high:
        out["notes"].append("Busiest 15 min averaged %s CPU %d days ago. This one-off counts at %s weight." %
                            (_pct(st["peak"]), st["peak_age"], _pct(st["peak_weight"])))
        if high > st["peak"] * st["peak_weight"] / 100.0 and not recurring and vcpus_for(use, reserve) < min(need, cpus):
            out["notes"].append("Kept for another %s that averaged %s CPU." % (window, _pct(high)))
    elif not limited and not recurring and vcpus_for(use, reserve) < min(need, cpus):
        out["notes"].append("Busiest %s averaged %s CPU." % (window, _pct(st.get("peak", high))))
    if not limited and day is not None and day > p95 and need_p95 < cpus <= need:
        out["notes"].append("Kept for its busiest day of the year, %s CPU on %s (%s)." % (_pct(day), yb["date"], _near(yb, o)))

    # memory: active memory (what the guest touched lately) with a lot of headroom - the less certain suggestion; growth
    # as for CPU (mem_high_pct on grow_days days or more); ballooned or swapped memory is said on its own (above)
    mp95 = st.get("mem_p95")
    consumed = (st.get("consumed_mb_p95") or 0) / 1024.0
    mem_doubts = []
    if mp95 is not None and mem_gb > 0:
        mp95 = float(mp95)
        myb = _busiest(st, "mem", o)
        mwhy_at = len(out["why"])
        mfloor = o["min_mem_gb_windows"] if win else o["min_mem_gb"]
        mbusy = _busy_days(st.get("mem_days"), o["mem_high_pct"])

        def held_by_guest():
            """A cut below what the guest holds: the application's own setting decides, not active memory."""
            if consumed < o["mem_held_pct"] / 100.0 * mem_gb:
                return False
            out["check_guest"] = True
            out["why"].append("Check in the guest. %s active, but %s consumed at p95: a database or Java may hold it" % (
                _pct(mp95), _pct(100 * consumed / mem_gb)))
            return True
        if app_mem:
            out["check_guest"] = True
            out["why"].append("Check in the guest. %s: it keeps the memory it is given, so vCenter cannot size it" % app_mem)
        elif mp95 <= 25 and consumed >= 0.85 * mem_gb:
            out["check_guest"] = True
            out["why"].append("Check in the guest. Only %s active, but %s consumed at p95." % (_pct(mp95), _pct(100 * consumed / mem_gb)))
        elif mp95 >= o["mem_high_pct"] and mbusy[0] is not None and mbusy[0] >= o["grow_days"]:
            out["mem"].update(suggested=_num(min(mem_size(max(mfloor, mem_gb * 1.25)), 2 * mem_gb)), change="up")
            out["why"].append("memory: nearly all active on %d of %d days" % mbusy)
            out["notes"].append("A database or Java? Check its own memory setting first: it may take whatever is added.")
            if mp95 < o["mem_high_pct"] + o["conf_margin_pts"] and mbusy[0] * 2 < mbusy[1]:
                mem_doubts.append("memory just over the line")
        elif mp95 >= o["mem_high_pct"]:
            out["watch"].append("memory")
            out["why"].append("memory: busy on %d day(s): watch, not enough to grow" % mbusy[0] if mbusy[0] is not None else
                              "memory: busy, its busy days not read: watch")
        elif not reclaimed and "year" not in failed and not st.get("aria"):
            muse = max(mp95, float(myb["value"] or 0))
            active = mem_gb * muse / 100.0
            cut = mem_gb * (1 - o["mem_max_cut_pct"] / 100.0)

            if 0.9 * consumed > max(cut, mfloor, reserved_mem, active * (1 + o["mem_headroom_pct"] / 100.0)):
                out["notes"].append("Kept at least 90%% of consumed memory (%s GB at p95)." % _num(consumed))
            mfloor = max(mfloor, reserved_mem, 0.9 * consumed)

            def gb_for(pct):
                return mem_size(max(mem_gb * pct / 100.0 * (1 + o["mem_headroom_pct"] / 100.0), mfloor, cut))
            sug = gb_for(muse)
            if sug <= mem_gb * (1 - o["min_change_pct"] / 100.0) and mem_gb - sug >= 2 and not held_by_guest():
                out["mem"].update(suggested=_num(sug), change="down")
                out["why"].append("memory: about %s GB active, plus %d%%%s" % (
                    _num(round(active, 1)), o["mem_headroom_pct"], "; at most %d%% less at once" % o["mem_max_cut_pct"]
                    if cut > max(active * (1 + o["mem_headroom_pct"] / 100.0), mfloor) else ""))
                if sug > gb_for(mp95):
                    out["why"].append("sized for its busiest memory day, %s on %s (%s)" % (_pct(myb["value"]), myb["date"], _near(myb, o)))
                    mem_doubts.append("memory held by its busiest day")
                if mem_gb >= o["conf_mem_large_gb"] and mp95 <= o["conf_mem_low_pct"]:
                    mem_doubts.append("large VM, little active memory")
                    out["notes"].append("Check the application's own memory setting (database, Java) first: active memory understates those.")
        elif not reclaimed and "year" not in failed and st.get("aria"):
            muse = max(mp95, float(myb["value"] or 0))
            cut = mem_gb * (1 - o["mem_max_cut_pct"] / 100.0)
            hmfloor = max(mfloor, reserved_mem, 0.9 * consumed)
            hsug = mem_size(max(mem_gb * muse / 100.0 * (1 + o["mem_headroom_pct"] / 100.0), hmfloor, cut))
            if hsug <= mem_gb * (1 - o["min_change_pct"] / 100.0) and mem_gb - hsug >= 2 and not held_by_guest():
                out["held_gb"] = _num(hsug)
        if myb["suspect"]:                              # a doubt whenever the VM changes, even when it changed nothing
            out["why"].append(_suspect("memory", myb, len(out["why"]) > mwhy_at))
            mem_doubts.insert(0, "a suspect memory day left out")
    if out["cpu"]["change"] or out["mem"]["change"]:
        doubts += cpu_doubts + mem_doubts
        out["doubts"] = doubts
        out["confidence"] = CONFIDENCE[min(len(doubts), 2)]
    mhigh = st.get("mem_max")
    if out["mem"]["change"] == "down" and mhigh is not None and mem_gb * float(mhigh) / 100.0 > out["mem"]["suggested"]:
        out["notes"].append("Busiest %s averaged %s GB active. Check before cutting." % (
            _window(st, o["days"]), _num(mem_gb * float(mhigh) / 100.0)))
    changes = (out["cpu"]["change"], out["mem"]["change"])
    if "up" in changes:
        out["verdict"] = TOO_SMALL
    elif not limited and "down" in changes:
        out["verdict"] = TOO_BIG
    out["freed_vcpus"] = cpus - out["cpu"]["suggested"] if out["cpu"]["change"] == "down" else 0
    out["freed_gb"] = _num(mem_gb - out["mem"]["suggested"]) if out["mem"]["change"] == "down" else 0
    cold = [w for w, k, hot in (("vCPUs", "cpu", "cpu_hot_add"), ("memory", "mem", "mem_hot_add"))
            if out[k]["change"] == "up" and not vm.get(hot)]
    if cold:
        out["notes"].append("Adding %s needs the VM shut down (hot add is off)." % " and ".join(cold))
    return out


def vm_rightsize(vms, opts=None):
    """Every VM (site_vmware_rightsize's vms) -> [VM with its 'size': rightsize()], too small first, then too big - each
    the most certain first (High, Medium, Low), then the most freed - then by name."""
    opts = dict(opts or {}, _policy=site_disks.Policy(opts))
    out = [dict(v, size=rightsize(v, opts)) for v in vms or []]
    order = {TOO_SMALL: 0, LIMITED: 1, TOO_BIG: 2, RIGHT: 3, UNKNOWN: 4}
    sure = {c: i for i, c in enumerate(CONFIDENCE)}
    return sorted(out, key=lambda v: (order[v["size"]["verdict"]], sure.get(v["size"]["confidence"], 3),
                                      -(v["size"]["freed_vcpus"] * 4 + v["size"]["freed_gb"]),
                                      str(v.get("vcenter", "")).lower(), str(v.get("name", "")).lower()))


def _where(v, multi):
    c = v.get("cluster") or (v.get("esxi_host") and "host " + _short(v.get("esxi_host"))) or "-"
    return "%s / %s" % (_short(v.get("vcenter")), c) if multi else c


NBSP = "\u00a0"                                          # "8 → 4" never breaks over lines in a table


def _change(part, gap=" "):
    if not part["change"]:
        return "%s" % part["now"]
    return "%s%s→%s%s" % (part["now"], gap, gap, part["suggested"])


def _used(st, k):
    high, window = _cpu_high(st, 30) if k == "cpu" else (st.get("mem_max"), _window(st, 30))
    if k == "cpu" and st.get("interval") == 300:
        high = st.get("peak")
    if st.get(k + "_p95") is None and high is None:
        return "-"
    return "%s / %s (%s)" % (_pct(st.get(k + "_p95")), _pct(high), window)


def _reasons(s, include_taken=True):
    notes = [n for n in s["notes"] if include_taken or not n.startswith("Memory taken back")]
    lines = [line.rstrip(".") for line in s["why"] + notes]
    return ". ".join(line if line.startswith("vCPU") else line[:1].upper() + line[1:] for line in lines)


def _size_row(v, multi):
    s, st = v["size"], v.get("stats") or {}
    why = ".\n".join(filter(None, [_reasons(s, include_taken=False)] + s.get("history", [])))
    return [v.get("name", ""), _where(v, multi), _change(s["cpu"], NBSP), _used(st, "cpu"), _pct(st.get("ready_p95")), _change(s["mem"], NBSP),
            _used(st, "mem"), s["confidence"], why]


SIZE_COLS = ["VM", "Cluster", "vCPUs", "CPU p95 / busiest", "CPU ready", "Memory (GB)", "Active p95 / busiest",
             "Confidence", "Why"]


def _table(title, text, rows, status, max_rows, columns=None, row_status=None, cell=None):
    sec = {"title": title, "columns": columns or SIZE_COLS, "rows": rows[:max_rows]}
    if status:
        sec["status"] = status
    if row_status:
        sec["row_status"] = row_status[:max_rows]
    if cell:
        sec["cell_status"] = cell[:max_rows]
    more = len(rows) - max_rows
    sec["text"] = text + ((" %d more not listed (vm_rightsize_max_rows: %d): the workbook has every VM." % (more, max_rows)) if more > 0 else "")
    return sec


def _cells(v, o):
    """Colour the cells that change (amber up, green down), CPU ready from vm_rightsize_ready_warn_pct (amber) and the
    confidence (High green, Low: the Low level - 1.56.0, was amber)."""
    s, ready = v["size"], (v.get("stats") or {}).get("ready_p95")
    col = {"up": "warning", "down": "ok", "": ""}
    return ["", "", col[s["cpu"]["change"]], "", "warning" if ready is not None and ready >= o["ready_warn_pct"] else "",
            col[s["mem"]["change"]], "", {"High": "ok", "Low": "low"}.get(s["confidence"], ""), ""]


def vm_rightsize_doc(result, sized, opts=None):
    """The report: {title, status, subtitle, summary, sections}. result: the module's answer (vcenters, skipped, notes,
    days, interval); sized: vm_rightsize."""
    o = _o(opts)
    r = result or {}
    mx = int(o["max_rows"])
    read = [s.get("name", "") for s in r.get("vcenters") or [] if s.get("ok")] or sorted(set(v.get("vcenter", "") for v in sized))
    multi = len(set(v.get("vcenter") for v in sized)) > 1
    by = {k: [v for v in sized if v["size"]["verdict"] == k] for k in (TOO_SMALL, LIMITED, TOO_BIG, RIGHT, UNKNOWN)}
    taken = [v for v in sized if v["size"]["taken"]]
    full = [v for v in sized if (v["size"]["disk"] or {}).get("full")]
    watch = [v for v in sized if v["size"]["watch"]]
    readies = [(v.get("stats") or {}).get("ready_p95") for v in sized if v["size"]["verdict"] != UNKNOWN]
    vcpus = sum(v["size"]["freed_vcpus"] for v in sized)
    gb = _num(sum(v["size"]["freed_gb"] for v in sized)) or 0
    grow_c = sum(v["size"]["cpu"]["suggested"] - v["size"]["cpu"]["now"] for v in by[TOO_SMALL] if v["size"]["cpu"]["change"] == "up")
    grow_m = _num(sum(v["size"]["mem"]["suggested"] - v["size"]["mem"]["now"] for v in by[TOO_SMALL] if v["size"]["mem"]["change"] == "up")) or 0
    sk = r.get("not_checked") or {}
    days, iv = int(r.get("days") or o["days"]), int(r.get("interval") or 7200)
    avg = {7200: "2-hour averages", 1800: "30-minute averages", 300: "5-minute averages"}.get(iv, "%d-second averages" % iv)

    coverage = _coverage(sized)
    span = " in the selected window" if coverage else " of the last %d" % days
    sections = []
    if r.get("notes"):
        sections.append({"title": "What vCenter's statistics could not give", "status": "warning", "lines": list(r["notes"])})
    if by[TOO_BIG] and readies and all(x is not None and x < o["ready_warn_pct"] for x in readies):
        sections.append({"title": "Before you resize", "lines": [
            "CPU ready is low on every VM (at most %s): none waits for a physical CPU. Fewer vCPUs free capacity for other "
            "VMs; they do not make anything faster." % _pct(max(readies))]})
    if by[TOO_SMALL]:
        sections.append(_table("Too small", "CPU busy, or active memory near all it has, on %d days or more%s. More "
                               "vCPUs or memory suggested (amber), the most certain first.%s" % (
                                   o["grow_days"], span, " Together: %s more." % " and ".join(
                                       ["%d vCPUs" % grow_c] * bool(grow_c) + ["%s GB" % grow_m] * bool(grow_m)) if grow_c or grow_m else ""),
                               [_size_row(v, multi) for v in by[TOO_SMALL]], "warning", mx,
                               row_status=["warning"] * len(by[TOO_SMALL]), cell=[_cells(v, o) for v in by[TOO_SMALL]]))
    if by[LIMITED]:
        sections.append(_table(LIMITED, "Check the CPU limit before changing vCPUs.",
                               [_size_row(v, multi) for v in by[LIMITED]], "warning", mx,
                               row_status=["warning"] * len(by[LIMITED]), cell=[_cells(v, o) for v in by[LIMITED]]))
    if taken:
        rows = [[v.get("name", ""), _where(v, multi), _short(v.get("esxi_host")) or "-",
                 "%s MB" % _num((v.get("stats") or {}).get("balloon_mb_max") or 0),
                 "%s MB" % _num((v.get("stats") or {}).get("swapped_mb_max")) if (v.get("stats") or {}).get("swapped_mb_max") is not None else "-",
                 ("%s GB" % _num(v["mem_limit_mb"] / 1024.0)) if int(v.get("mem_limit_mb") if v.get("mem_limit_mb") is not None else -1) >= 0 else "none",
                 " ".join(n for n in v["size"]["notes"] if n.startswith("Memory taken back"))] for v in taken]
        sections.append(_table("Memory taken back by the host",
                               "The ESXi host took memory back from these VMs (ballooning, swapping) or a limit caps them: they run "
                               "slower than their size says. Not a sizing problem of the VM: its host, or the limit.",
                               rows, "warning", mx, columns=["VM", "Cluster", "ESXi host", "Ballooned (max avg)", "Swapped (max avg)",
                                                             "Memory limit", "Why"], row_status=["warning"] * len(rows)))
    if by[TOO_BIG]:
        sections.append(_table("Too big", "Suggested cuts are green, the most certain first. Across the report they free "
                               "%d vCPUs and %s GB of memory for other VMs." % (vcpus, gb),
                               [_size_row(v, multi) for v in by[TOO_BIG]], "", mx, cell=[_cells(v, o) for v in by[TOO_BIG]]))
    if watch:
        rows = [[v.get("name", ""), _where(v, multi), "%s" % v["size"]["cpu"]["now"], _used(v.get("stats") or {}, "cpu"),
                 "%s" % v["size"]["mem"]["now"], _used(v.get("stats") or {}, "mem"),
                 "; ".join(w for w in v["size"]["why"] if "watch" in w)] for v in watch]
        sections.append(_table("Watch: busy on a few days", "Low - worth knowing, nothing to do now. Busy (%d%% CPU, %d%% active memory "
                               "or more) on fewer than %d days%s: not enough to grow (vm_rightsize_grow_days). Suggested "
                               "when it happens on more days."
                               % (o["cpu_high_pct"], o["mem_high_pct"], o["grow_days"], span), rows, "low", mx,
                               columns=["VM", "Cluster", "vCPUs", "CPU p95 / busiest", "Memory (GB)",
                                        "Active p95 / busiest", "Why"], row_status=["low"] * len(rows)))
    if full:
        rows = [[v.get("name", ""), _where(v, multi), v["size"]["disk"]["path"], "%s%%" % v["size"]["disk"]["used_pct"],
                 "%s GB" % _num(v["size"]["disk"]["free_gb"]), "%s GB" % _num(v["size"]["disk"]["capacity_gb"])] for v in full]
        sections.append(_table("Guest disks nearly full", "As VMware Tools reports them (%d%% used or more: vm_rightsize_disk_warn_pct)."
                               % o["disk_warn_pct"], rows, "warning", mx, columns=["VM", "Cluster", "Disk", "Used", "Free", "Size"],
                               row_status=["warning"] * len(rows)))
    sections += site_disks.sections(row for v in sized for row in v["size"].get("full_on_purpose", []))
    if by[UNKNOWN]:
        rows = [[v.get("name", ""), _where(v, multi), "%s" % v["size"]["cpu"]["now"], "%s" % v["size"]["mem"]["now"],
                 ".\n".join(["; ".join(v["size"]["why"])] + v["size"].get("history", []))] for v in by[UNKNOWN]]
        sections.append(_table(UNKNOWN, "Too little of vCenter's statistics to size them (new VMs, or moved in from another "
                               "vCenter): checked again next run.", rows, "", mx, columns=["VM", "Cluster", "vCPUs", "Memory (GB)", "Why"]))
    if by[RIGHT]:
        sections.append(_table(RIGHT, "Sized for what they use.", [_size_row(v, multi) for v in by[RIGHT]], "", mx,
                               cell=[_cells(v, o) for v in by[RIGHT]]))
    history_note = ("Stored 5-minute values need enough samples, including half the last 3 days. Otherwise use vCenter history."
                    if coverage else "vCenter recorded %s for %d days." % (avg, days))
    peak_note = ("Allow for every 15-minute CPU average. Discount one-offs after 30 days. Repeated high runs must fit at 85%. "
                 "For vCenter history keep the busiest average."
                 if coverage else "Keep enough vCPUs for the busiest average across the available intervals (5 min, 30 min and 2 h).")
    sections.append({"title": "How the suggestions are worked out", "role": "notes", "collapsed": True, "lines": [
        history_note + " The busiest value is an interval average. Bursts under 5 minutes are not seen.",
        "CPU p95 leaves out the busiest 5%% of samples. The target is %d%% busy, with at most %d%% fewer vCPUs at once "
        "and at least %d (Windows %d)." % (o["cpu_target_pct"], o["cpu_max_cut_pct"], o["min_vcpus"], o["min_vcpus_windows"]),
        "CPU MHz divided by today's capacity accounts for size changes. Where MHz is missing we use the recorded percentage."
        + (" Stored percentages are adjusted for vCPU changes." if coverage else ""),
        peak_note + " At 90% of a CPU limit check the limit first. Keep CPU and memory reservations.",
        "The busiest day of the year can only hold back a cut. CPU above 100% counts as 100%. Memory above 100% is suspect and left out.",
        "Growth needs %s of at least %d%% CPU or %d%% active memory and that much use on %d separate days. "
        "Growth stops at twice the current size." % ("p95 or a recurring CPU peak" if coverage else "p95", o["cpu_high_pct"], o["mem_high_pct"], o["grow_days"]),
        "CPU ready of %d%% or more means time waiting for a physical CPU. Check the host's load." % o["ready_warn_pct"],
        "Memory is the less certain part. Never resize databases or Java on this report alone.",
        "Allow %d%% extra on active memory. Cut at most %d%% and keep at least %d GB (Windows %d). "
        "A cut must save at least %d%% and 2 GB." % (o["mem_headroom_pct"], o["mem_max_cut_pct"], o["min_mem_gb"],
                                                      o["min_mem_gb_windows"], o["min_change_pct"]),
        "At p95, 25%% active or less and 85%% consumed or more means check in the guest. Otherwise keep at least 90%% of "
        "consumed p95. No memory cut with %d MB or more ballooned or swapped." % o["taken_mb"],
        "Confidence is High with no doubts, Medium with one and Low with more. The workbook lists the doubts.",
        ] + list(r.get("info") or []) + [
        "Nothing was changed. Check backups and month-end work before resizing. Removing vCPUs or memory needs a shutdown."]})

    status = "warning" if by[TOO_SMALL] or by[LIMITED] or taken or full or r.get("notes") else "ok"
    n = len(sized)
    summary = [{"label": "VMs checked", "value": n},
               {"label": TOO_BIG, "value": len(by[TOO_BIG])},
               {"label": TOO_SMALL, "value": len(by[TOO_SMALL]), "status": "warning" if by[TOO_SMALL] else "ok"},
               {"label": RIGHT, "value": len(by[RIGHT])},
               {"label": "vCPUs to free", "value": vcpus}, {"label": "Memory to free (GB)", "value": gb}]
    if by[LIMITED]:
        summary.append({"label": LIMITED, "value": len(by[LIMITED]), "status": "warning"})
    if by[UNKNOWN]:
        summary.append({"label": UNKNOWN, "value": len(by[UNKNOWN])})
    if taken:
        summary.append({"label": "Memory taken back", "value": len(taken), "status": "warning"})
    if watch:
        summary.append({"label": "Watch", "value": len(watch), "status": "low", "note": "Low: busy on a few days"})
    if full:
        summary.append({"label": "Disks nearly full", "value": len(full), "status": "warning"})
    doc = {"title": "VM right-sizing: %d too big, %d too small of %d VM%s" % (len(by[TOO_BIG]), len(by[TOO_SMALL]), n, "" if n == 1 else "s"),
            "status": status,
            "subtitle": "vCPUs and memory next to what vCenter's statistics of the last %d days say each VM uses - %s; %s - "
                        "suggestions only, nothing was changed" % (
                            days, ", ".join(_short(x) for x in read) or "no vCenter",
                            "%d powered off and %d templates not checked" % (sk.get("off", 0), sk.get("templates", 0))),
            "summary": summary, "sections": sections}
    if coverage:
        doc.update(coverage=coverage, subtitle="%s. %s. Skipped %d powered off and %d templates. Suggestions only." % (
            coverage, ", ".join(_short(x) for x in read) or "No vCenter", sk.get("off", 0), sk.get("templates", 0)))
    return doc


def vm_rightsize_web(doc):
    """Fold the Why cell into each VM's detail on the website. Keep plain text in email."""
    if not doc.get("coverage"):
        return doc
    sections = []
    for sec in doc["sections"]:
        if sec.get("columns") == SIZE_COLS or sec.get("title") == UNKNOWN:
            sec = dict(sec, columns=[""] + sec["columns"][:-1], kinds=["x"],
                       rows=[[""] + row[:-1] for row in sec["rows"]],
                       details=[[{"text": line} for line in row[-1].splitlines()] for row in sec["rows"]])
            if "cell_status" in sec:
                sec["cell_status"] = [[""] + row[:-1] for row in sec["cell_status"]]
        sections.append(sec)
    return dict(doc, sections=sections)


def vm_rightsize_xlsx(sized, opts=None):
    """The email's workbook: every VM with every number, and every guest disk."""
    rows, disks, o = [], [], _o(opts)
    columns = ["vCenter", "VM", "Disk", "Size (GB)", "Free (GB)", "Used %"]
    annotated = any(v["size"].get("full_on_purpose") for v in sized or [])
    if annotated:
        columns += ["Label", "Full on purpose"]
    coverage = _coverage(sized)
    windows = {_window(v.get("stats") or {}, o["days"]) for v in sized or []}
    main = next(iter(windows)) if len(windows) == 1 else "main interval"
    for v in sorted(sized or [], key=lambda v: (str(v.get("vcenter", "")).lower(), str(v.get("cluster", "")).lower(), str(v.get("name", "")).lower())):
        s, st = v["size"], v.get("stats") or {}
        d = s["disk"] or {}
        cb, mb = _cpu_busy_days(st, o["cpu_high_pct"]), _busy_days(st.get("mem_days"), o["mem_high_pct"])
        rows.append([v.get("vcenter", ""), v.get("datacenter", ""), v.get("cluster", ""), v.get("esxi_host", ""), v.get("name", ""),
                     v.get("guest_os", ""), s["verdict"], s["confidence"], "; ".join(s["doubts"]), "Watch" if s["watch"] else "",
                     cb[0], mb[0], s["cpu"]["now"], s["cpu"]["suggested"], st.get("cpu_avg"), st.get("cpu_p95"),
                     st.get("cpu_mhz_p95"), v.get("host_mhz"), v.get("cpu_limit_mhz"), v.get("cpu_reservation_mhz"), v.get("mem_reservation_mb"),
                     st.get("cpu_max_5m"), st.get("cpu_max_30m"), _window(st, o["days"]), st.get("cpu_max"), st.get("ready_p95"),
                     st.get("year_cpu_day"), st.get("year_cpu_date") or "", s["mem"]["now"],
                     s["mem"]["suggested"], st.get("mem_p95"), st.get("mem_max"), st.get("year_mem_day"),
                     _num((st.get("consumed_mb_avg") or 0) / 1024.0) if st.get("consumed_mb_avg") is not None else None,
                     st.get("consumed_mb_p95"), st.get("balloon_mb_max"), st.get("swapped_mb_max"), st.get("days"), d.get("path", ""), d.get("used_pct"),
                     _reasons(s)])
        if coverage:
            rows[-1].append(". ".join(s.get("history", [])))
        purpose = {r[1]: [r[2], r[4]] for r in s.get("full_on_purpose", [])}
        for x in v.get("disks") or []:
            cap = float(x.get("capacity_gb") or 0)
            disks.append([v.get("vcenter", ""), v.get("name", ""), x.get("path", ""), x.get("capacity_gb"), x.get("free_gb"),
                          round(100.0 * (1 - float(x.get("free_gb") or 0) / cap), 1) if cap else None])
            if annotated:
                disks[-1].extend(purpose.get(site_disks.path_key(x.get("path")), ["", ""]))
    return [{"name": "Right-sizing",
             "columns": ["vCenter", "Datacenter", "Cluster", "ESXi host", "VM", "Guest OS", "Verdict", "Confidence",
                         "Confidence because", "Watch", "CPU busy days", "Memory busy days", "vCPUs", "Suggested vCPUs",
                         "CPU avg %", "CPU 95th %", "CPU 95th (MHz)", "Host MHz per core", "CPU limit (MHz)",
                         "CPU reservation (MHz)", "Memory reservation (MB)",
                         "CPU busiest 5 min, 24 hours %", "CPU busiest 30 min, 7 days %", "Main interval and window",
                         "CPU busiest %s %%" % main, "CPU ready 95th %", "Busiest day CPU %", "Busiest day", "Memory (GB)",
                         "Suggested memory (GB)", "Active memory 95th %", "Active memory busiest %s %%" % main, "Busiest day memory %",
                         "Consumed memory avg (GB)", "Consumed memory 95th (MB)", "Ballooned max avg (MB)", "Swapped max avg (MB)", "Days of history", "Fullest disk",
                         "Fullest disk used %", "Why"] + (["History (%s)" % coverage] if coverage else []),
             "rows": rows},
            {"name": "Guest disks", "columns": columns, "rows": disks}]


def vm_rightsize_change(v):
    """One VM's suggestion, short (the job's artifacts)."""
    s = v["size"]
    change = {"vcenter": v.get("vcenter", ""), "name": v.get("name", ""), "verdict": s["verdict"], "confidence": s["confidence"],
            "vcpus": [s["cpu"]["now"], s["cpu"]["suggested"]], "memory_gb": [s["mem"]["now"], s["mem"]["suggested"]]}
    if s.get("history"):
        change["history"] = ". ".join(s["history"])
    return change


def vm_rightsize_lines(sized):
    """A line per VM to change, for the job's output: 'web01 (vc01): Too big - vCPUs 8 → 4, memory 32 → 16 GB'."""
    multi = len(set(v.get("vcenter") for v in sized or [])) > 1
    return ["%s%s: %s%s - vCPUs %s, memory %s GB" % (v.get("name", ""), " (%s)" % _short(v.get("vcenter")) if multi else "",
                                                     v["size"]["verdict"], " (%s)" % v["size"]["confidence"] if v["size"]["confidence"] else "",
                                                     _change(v["size"]["cpu"]), _change(v["size"]["mem"]))
            + "".join(". " + line for line in v["size"].get("history", []))
            for v in sized or [] if v["size"]["confidence"] or v["size"]["verdict"] == LIMITED]


# ---- ACT ------------------------------------------------------------------------------------------
def vm_rightsize_items(sized, opts=None):
    """The suggestions ACT reviews: too small first, then too big (the most freed first), at most max_items. [{id, name, ...}]"""
    n = int((opts or {}).get("max_items") or 40)
    pick = [v for v in sized or [] if v["size"]["confidence"] or v["size"]["verdict"] == LIMITED][:n]
    return [{"id": "P%d" % (i + 1), "name": v.get("name", ""), "vcenter": v.get("vcenter", ""), "verdict": v["size"]["verdict"],
             "status": "warning" if v["size"]["verdict"] in (TOO_SMALL, LIMITED) else ""} for i, v in enumerate(pick)]


def vm_rightsize_evidence(items, sized, opts=None):
    """What ACT reads: the rules, then one line per item with its numbers and the job's suggestion."""
    o = _o(opts)
    by = {(v.get("vcenter", ""), v.get("name", "")): v for v in sized or []}
    coverage = _coverage(sized)
    intro = ("VM right-sizing. %s. Allow for every stored 15-minute CPU average. Discount one-offs after 30 days. "
             "Repeated high runs must fit at 85%%. " % coverage
             if coverage else "VM right-sizing over %d days. " % o["days"])
    rule = "Keep reservations." if coverage else "Keep the busiest interval average and reservations."
    L = [intro + "CPU target %d%% at p95. %s "
         "Check a CPU limit at 90%%. The year can only hold a cut back (CPU above 100%% counts as 100%%, memory above 100%% is suspect). "
         "Growth needs %d busy days and stops at twice the current size. Active memory plus %d%%, cut at most %d%%. "
         "Keep 90%% of consumed p95. No memory cut when the host took memory back. Check in the guest at <=25%% active and >=85%% consumed, "
         "when a cut meets >=%d%% consumed, and for databases and Java. "
         "Never resize databases or Java on this report alone. Bursts under 5 minutes are not seen."
         % (o["cpu_target_pct"], rule, o["grow_days"], o["mem_headroom_pct"], o["mem_max_cut_pct"], o["mem_held_pct"]), ""]
    for it in items or []:
        v = by.get((it.get("vcenter", ""), it.get("name", "")))
        if v is None:
            continue
        s, st = v["size"], v.get("stats") or {}
        cb, mb = _cpu_busy_days(st, o["cpu_high_pct"]), _busy_days(st.get("mem_days"), o["mem_high_pct"])
        L.append("%s VM %s (%s; guest %s): job says %s, confidence %s%s. vCPUs %s -> %s; CPU avg %s, 95th %s (%s MHz), "
                 "busiest 5 min, 24 hours %s, busiest 30 min, 7 days %s, busiest %s %s, ready 95th %s, "
                 "busy on %s of %s days, busiest day %s (%s). Host %s MHz/core, CPU limit %s MHz, reserved %s MHz and %s MB. "
                 "Memory %s GB -> %s GB; active 95th %s, busiest %s %s, busy on %s days, busiest "
                 "day %s; consumed avg %s MB, p95 %s MB; ballooned max avg %s MB; swapped max avg %s MB; %s days of history. Job's reasons: %s"
                 % (it["id"], v.get("name", ""), v.get("cluster") or "-", v.get("guest_os") or "-", s["verdict"], s["confidence"] or "-",
                    " (%s)" % "; ".join(s["doubts"]) if s["doubts"] else "", s["cpu"]["now"],
                    s["cpu"]["suggested"], _pct(st.get("cpu_avg")), _pct(st.get("cpu_p95")), st.get("cpu_mhz_p95"),
                    _pct(st.get("cpu_max_5m")),
                    _pct(st.get("cpu_max_30m")), _window(st, o["days"]), _pct(st.get("cpu_max")),
                    _pct(st.get("ready_p95")), "-" if cb[0] is None else cb[0], cb[1], _pct(st.get("year_cpu_day")),
                    st.get("year_cpu_date") or "-", v.get("host_mhz"), v.get("cpu_limit_mhz"), v.get("cpu_reservation_mhz"),
                    v.get("mem_reservation_mb"), s["mem"]["now"], s["mem"]["suggested"], _pct(st.get("mem_p95")),
                    _window(st, o["days"]), _pct(st.get("mem_max")), "-" if mb[0] is None else mb[0], _pct(st.get("year_mem_day")),
                    st.get("consumed_mb_avg"), st.get("consumed_mb_p95"), st.get("balloon_mb_max"), st.get("swapped_mb_max"), st.get("days"),
                    _reasons(s) or "-"))
        if s.get("history"):
            L[-1] += ". " + ". ".join(s["history"])
    return "\n".join(L)


def vm_rightsize_act_task(items, opts=None):
    o = opts or {}
    ids = ", ".join(i["id"] for i in items or [])
    return "\n".join([
        "VM right-sizing review for an operations team.",
        "You cannot run any commands in this task, and none are needed: the evidence piped to you holds each VM's size, what "
        "vCenter's statistics say it used, and the job's suggested size. Use those numbers; do not invent others.",
        "",
        "For each item (%s) give:" % ids,
        "- recommendation: start with 'Agree:' or 'Adjust:' and then the size you would set, in vCPUs and GB, and how safe the change "
        "is. Be careful with memory: vCenter's active memory understates what databases, Java and file caches need - say so when the "
        "guest OS or the name suggests one;",
        "- reasoning: the numbers from the evidence that support it, in one or two sentences;",
        "- confidence: how sure you are, a whole number from 0 to 100.",
        "Do not write buy, purchase, order, procure, budget or cost: state sizes as vCPUs and GB.",
        "",
        "End your answer with exactly one JSON object between a line BEGIN_ACT_ANALYSIS and a line END_ACT_ANALYSIS, nothing else between them:",
        "BEGIN_ACT_ANALYSIS",
        '{"overall": "one or two short sentences: the safest change to make first (the details belong in the items)",',
        ' "items": [{"id": "P1", "recommendation": "Agree: ...", "reasoning": "...", "confidence": 75}]}',
        "END_ACT_ANALYSIS",
        "Include every id. Use plain text inside the JSON strings (no markdown).",
    ] + (["", str(o["extra"])] if o.get("extra") else []))


def vm_rightsize_act_section(items, sized, parsed=None, opts=None):
    """ACT's review as report sections (or why it did not run)."""
    o, pa = opts or {}, parsed or {}
    if not o.get("ran"):
        return [{"title": "ACT's review", "status": "warning", "lines": ["ACT did not run: %s" % (o.get("reason") or "unknown")]}]
    if not pa.get("parsed"):
        return [{"title": "ACT's review", "text": pa.get("error", ""),
                 "lines": [x for x in str(o.get("raw") or "").splitlines() if x.strip()] or ["(empty)"]}]
    by = pa.get("by_id") or {}
    sz = {(v.get("vcenter", ""), v.get("name", "")): v for v in sized or []}
    rows, cells, agree = [], [], 0
    for it in items or []:
        a = by.get(it["id"]) or {}
        v = sz.get((it.get("vcenter", ""), it.get("name", "")))
        rec = a.get("recommendation", "")
        ok = rec.lower().startswith("agree")
        agree += ok
        c = a.get("confidence")
        job = ("%s; %s; %s" % ("vCPUs " + _change(v["size"]["cpu"]), "memory " + _change(v["size"]["mem"]) + " GB",
                                v["size"]["confidence"] or "-")) if v else ""
        rows.append([it["id"], it.get("name", ""), it.get("verdict", ""), job, rec or "?", a.get("reasoning", ""),
                     ("%d%%" % c) if c is not None else ""])
        cells.append(["", "", "", "", "ok" if ok else ("warning" if rec else ""), "",
                      "" if c is None else ("ok" if c >= 80 else ("warning" if c >= 50 else "critical"))])
    out = [{"title": "ACT's review of each suggestion",
            "text": "ACT (an AI assistant) read the same numbers and reviewed the job's suggestion: %d of %d agreed. Where it "
                    "adjusts one, read its reasoning; the job's own math is in the tables above. Confidence is ACT's own (green "
                    "80+, amber 50-79, red under 50)." % (agree, len(items or []))
                    + ((" " + str(o["cache_note"])) if o.get("cache_note") else ""),
            "columns": ["#", "VM", "Job says", "Job's size (its confidence)", "ACT's recommendation", "Reasoning", "Confidence"],
            "rows": rows, "cell_status": cells}]
    # asked in batches: a line per batch, each its own sentences on a line - not one paragraph
    lines = [x for x in (pa.get("overall_lines") or [pa.get("overall")]) if x]
    if lines:
        out.append({"title": "GenAI (ACT): what to change first", "lines": lines})
    return out


def vm_rightsize_names(vms):
    """Every name ACT's evidence may hold (VMs, clusters, hosts, vCenters, datacenters): masked before the model sees them."""
    out = set()
    for v in vms or []:
        for k in ("name", "cluster", "datacenter", "vcenter", "esxi_host", "hostname"):
            x = str(v.get(k) or "")
            out.update([x, _short(x)])
    return sorted(n for n in out if n and len(n) > 2 and "," not in n)


class FilterModule(object):
    def filters(self):
        return {"saved_disk_labels": saved_disk_labels, "vm_rightsize": vm_rightsize, "vm_rightsize_doc": vm_rightsize_doc,
                "vm_rightsize_web": vm_rightsize_web, "vm_rightsize_xlsx": vm_rightsize_xlsx,
                "vm_rightsize_change": vm_rightsize_change, "vm_rightsize_lines": vm_rightsize_lines,
                "vm_rightsize_items": vm_rightsize_items, "vm_rightsize_evidence": vm_rightsize_evidence,
                "vm_rightsize_act_task": vm_rightsize_act_task, "vm_rightsize_act_section": vm_rightsize_act_section,
                "vm_rightsize_names": vm_rightsize_names}
