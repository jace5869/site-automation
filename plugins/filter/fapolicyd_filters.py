# -*- coding: utf-8 -*-
"""The report of playbooks/fapolicyd_denials.yml: every host's fapolicyd denials and ACT's analysis of them,
from what ACT's playbook (vendor/act/ansible/playbooks/fapolicyd_denials.yml) left in each host's variables -
_fa_rpm, _fa_active, _fa_auditd, _fa_count, _fa_paths, _fa_exes, _fa_findings and act_triage_result (only where
ACT ran: a host with denials or a problem). One report (roles/site_email's _report) for the whole job.
And playbooks/fapolicyd.yml's (roles/fapolicyd and its two parts, roles/fapolicyd_fix and roles/fapolicyd_rules):
getting fapolicyd running, its blocks, trust entries and rules, the rules files' clean-up - the plans, the way back,
the workflow's plan, one report."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import datetime
import importlib.util
import os
import re
from collections import Counter
from shlex import quote

# the audit log's parser (ausearch -i): the job's own (plugins/module_utils/site_fapolicyd.py), loaded as the filters load each other
_sp = importlib.util.spec_from_file_location("site_fapolicyd_for_filters", os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "module_utils", "site_fapolicyd.py"))
_audit = importlib.util.module_from_spec(_sp)
_sp.loader.exec_module(_audit)

# ACT's labelled answer as causes, and the cause cards (plugins/module_utils/act_causes.py; site_filters.report_cause_cards) - 1.82.0
_sp = importlib.util.spec_from_file_location("act_causes_for_fapolicyd", os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "module_utils", "act_causes.py"))
_ac = importlib.util.module_from_spec(_sp)
_sp.loader.exec_module(_ac)
_sp = importlib.util.spec_from_file_location("site_filters_for_fapolicyd", os.path.join(os.path.dirname(os.path.abspath(__file__)), "site_filters.py"))
_sf = importlib.util.module_from_spec(_sp)
_sp.loader.exec_module(_sf)

ORDER = {"critical": 0, "warning": 1, "ok": 2}
APPROVAL = ("Every fix below changes what fapolicyd trusts: it needs ISSO / change approval before you apply it. ACT read the "
            "evidence only; nothing was applied.")
NOTE = ("ACT's proposals (a trust entry, a narrow rule) are security-control changes: route them through your "
        "security approval (e.g. the ISSO) before anyone applies them.")


def _get(hv, key, default=None):
    try:
        v = hv[key] if key in hv else default
    except Exception:            # a variable that does not template is as good as missing
        return default
    return default if v is None else v


def act_md_blocks(text):
    """ACT's answer (Markdown) as [(heading, [lines])]: a block per heading (the text before the first one: heading ""),
    a line per paragraph, list item and command - no **, `, # or --- left. A report section shows its lines as a list;
    the answer as one paragraph ran its headings, lists and commands together."""
    blocks, lines, heading, code, para = [], [], "", False, False
    for raw in str(text or "").replace("\r\n", "\n").split("\n"):
        s = raw.strip()
        if s.startswith("```"):
            code, para = not code, False
            continue
        if code:
            if s:
                lines.append(s)
            continue
        if not s:
            para = False
            continue
        if re.match(r"^([-*_])(\s*\1){2,}$", s):                   # a rule: ---
            para = False
            continue
        m = re.match(r"^#{1,6}\s+(.*)$", s)
        if m:
            if lines or heading:
                blocks.append((heading, lines))
            heading, lines, para = _md_plain(m.group(1)).rstrip(":"), [], False
            continue
        m = re.match(r"^(?:[-*+\u2022]\s+|(\d{1,2})[.)]\s+)(.*)$", s)
        if m:
            lines.append(((m.group(1) + ". ") if m.group(1) else "") + _md_plain(m.group(2)))
            para = True
            continue
        if para and lines:
            lines[-1] = lines[-1] + " " + _md_plain(s)
        else:
            lines.append(_md_plain(s))
            para = True
    if lines or heading:
        blocks.append((heading, lines))
    return [(h, [x for x in ls if x]) for h, ls in blocks if h or [x for x in ls if x]]


def _md_plain(s):
    return " ".join(re.sub(r"\*\*|__|`+", "", str(s)).split())


def _out(reg):
    return str(_get(reg, "stdout", "") if hasattr(reg, "__contains__") else "").strip()


def _site_read(hv):
    """1.158.0: the job's own read of the audit log (_fa_denials_site: ausearch --input-logs, stdin closed) when it came
    back - ACT's read (_fa_denials) runs ausearch without --input-logs: with pipelining its stdin is a pipe, ausearch reads
    that instead of the audit log and says "<no matches>"."""
    reg = _get(hv, "_fa_denials_site")
    if not hasattr(reg, "__contains__") or "rc" not in reg or _get(reg, "skipped") or _get(reg, "unreachable"):
        return None
    try:
        return reg if int(reg["rc"]) in (0, 1) else None
    except (TypeError, ValueError):
        return None


def _site_ran(hv):
    """The job's own read ran on the host (whatever it returned)."""
    reg = _get(hv, "_fa_denials_site")
    return hasattr(reg, "__contains__") and "rc" in reg and not _get(reg, "skipped")


def _denial_reg(hv):
    """The read the report counts: the job's own (_fa_denials_site) when it ran - gate: a failed one (rc 2) is "not read",
    never ACT's empty read instead - else ACT's (_fa_denials)."""
    return _get(hv, "_fa_denials_site") if _site_ran(hv) else _get(hv, "_fa_denials")


def _deny_count(text):
    return sum(1 for e in _audit.parse_events(str(text or "")) if str(e["fan"].get("resp", "")).lower() in _audit.DENY_RESP)


def host_result(name, hv):
    """One host -> {host, state: 'not read' | 'not installed' | 'read', status, ...}."""
    rpm = _get(hv, "_fa_rpm")
    if not hasattr(rpm, "__contains__") or "rc" not in rpm:
        return {"host": name, "state": "not read", "status": "warning"}
    if rpm["rc"] != 0:
        return {"host": name, "state": "not installed", "status": "ok"}
    active, auditd = _out(_get(hv, "_fa_active", {})) or "not running", _out(_get(hv, "_fa_auditd", {})) or "not running"
    try:
        count = int(_get(hv, "_fa_count", 0) or 0)
    except (TypeError, ValueError):
        count = 0
    act_count, site = count, _site_read(hv)
    if site is not None:                          # 1.158.0: the audit log itself, not what ACT's ausearch saw
        count = _deny_count(_get(site, "stdout", ""))
    status = "critical" if active != "active" else ("warning" if count or auditd != "active" else "ok")
    act = _get(hv, "act_triage_result")
    act = dict(act) if hasattr(act, "keys") else None
    return {"host": name, "state": "read", "status": status, "active": active, "auditd": auditd, "count": count,
            "paths": list(_get(hv, "_fa_paths", []) or []), "exes": list(_get(hv, "_fa_exes", []) or []),
            "findings": list(_get(hv, "_fa_findings", []) or []), "act": act,
            "act_missed": max(0, count - act_count) if site is not None else 0}


def act_sections(host, a, findings=None, status=None):
    """ACT's analysis of one host as report sections: what the job found, then ACT's answer by its own headings (the part
    before the first heading in the first section, each heading a section of its own), then ACT's proposals."""
    lines, more = list(findings or []), []
    if a is None:
        text = "ACT did not run on this host (a Check run, or the host failed before it): the findings only."
    elif str(a.get("status")) == "error":
        text = "ACT could not analyse it: %s" % (a.get("stop_reason") or a.get("summary") or "no reason given")
    else:
        blocks = act_md_blocks(a.get("summary") or a.get("stop_reason") or "") or [("", ["(ACT gave no summary)"])]
        text = "What the job found, then ACT's analysis - it read the evidence only and ran nothing on the host."
        if not blocks[0][0]:
            lines += blocks.pop(0)[1]
        more = [{"title": "%s: %s" % (host, b[0]), "lines": b[1] or ["-"]} for b in blocks]
    props = ["ACT proposes (for your security approval): %s" % d["command"]
             for d in (a or {}).get("denied") or [] if isinstance(d, dict) and d.get("command")]
    first = {"title": "%s: ACT's analysis" % host, "text": text, "lines": lines + props}
    if status:
        first["status"] = status
    return [first] + more


def fapolicyd_report(hostvars_list, names, since="today", title=""):
    """The report website's page of playbooks/fapolicyd_denials.yml (see fapolicyd_denials_report; the email's is web=False)."""
    return fapolicyd_denials_report(hostvars_list, names, since, title, web=True)


# ---- the denials report, easy to scan (1.67.0) ----------------------------------------------------------------------------
# At a glance first (hosts with denials, denials, the top 5 programs and hosts), then ONE table of the denials grouped by
# program and file (count, hosts, last seen, ACT's verdict) with a host and a program filter, then the hosts, each one's
# ACT answer collapsed under it. The email is the tiles and the top of that table; the workbook has all of it.
TOP = 5
EMAIL_TOP = 10


def _short(host):
    h = str(host)
    return h if re.match(r"^[0-9.]+$", h) or ":" in h else h.split(".")[0]


def _when(stamp):
    """ausearch's '10/27/2026 08:00:01' -> a sortable '2026-10-27 08:00' ('' when it is not one)."""
    try:
        return datetime.datetime.strptime(stamp.strip(), "%m/%d/%Y %H:%M:%S").strftime("%Y-%m-%d %H:%M")
    except (ValueError, AttributeError):
        return ""


def _groups(hv):
    """One host's denials from its ausearch -i output (_fa_denials.stdout): {(program, file): {count, last}}. A host whose
    output is not there (an older run) has none: the report then has the host's totals only."""
    reg = _denial_reg(hv)
    text = str(_get(reg, "stdout", "") if hasattr(reg, "__contains__") else "")
    out = {}
    for e in _audit.parse_events(text):
        if str(e["fan"].get("resp", "")).lower() not in _audit.DENY_RESP:      # 1.157.0: raw resp=2 too
            continue
        path = _audit.event_path(e)[0]
        # 1.157.0: a program run from memory (exe=/) is named by its command line - ACT's exe list misses it
        exe = _audit.program_label(str(e["syscall"].get("exe", "")), e.get("proctitle")) or "(unknown)"
        g = out.setdefault((exe, path or "(unknown)"), {"count": 0, "last": "", "ex": []})
        g["count"] += 1
        g["last"] = max(g["last"], _when(e["time"]))
        if len(g["ex"]) < 3:         # the newest lines are not kept apart: three of the first are enough to show the kind
            g["ex"].append({"time": _when(e["time"]), "sort": str(e["time"]), "message": "denied %s -> %s" % (exe, path or "(unknown)")})
    return out


def _prog(p):
    """A program for a column, a filter or the top line: its base name - one run from memory as a whole
    ('/ (run from memory: /usr/bin/conmon)')."""
    p = str(p or "")
    if "(run from memory" in p:
        return p
    return p.rsplit("/", 1)[-1] or p


def _run_time(hv, run_time=""):
    """1.157.0: when the host's denials were read - its ausearch task's end (the host's clock), else the run's time given,
    else now (the controller) -> datetime."""
    reg = _denial_reg(hv)
    for k in ("end", "start"):
        v = str(_get(reg, k, "") if hasattr(reg, "__contains__") else "")
        try:
            return datetime.datetime.strptime(v.split(".")[0], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(str(run_time or "").split(".")[0].replace("Z", ""), fmt)
        except ValueError:
            continue
    return datetime.datetime.now()


def denial_window(since, end):
    """1.157.0: the ausearch -ts keyword and the time it was read -> (from, to) as the report says them: today ->
    00:00 of that day, yesterday -> 00:00 the day before, recent -> 10 minutes before, this-month / this-year -> their
    first day; boot, this-week and anything else as the keyword (from 'boot'); a date given ('11/30/2026 [08:00:00]') as it."""
    k = str(since or "today").strip()
    day = end.replace(hour=0, minute=0, second=0, microsecond=0)
    start = {"today": day, "yesterday": day - datetime.timedelta(days=1), "recent": end - datetime.timedelta(minutes=10),
             "this-month": day.replace(day=1), "this-year": day.replace(month=1, day=1)}.get(k)
    if start is None:
        for fmt in ("%m/%d/%Y %H:%M:%S", "%m/%d/%Y", "%m/%d/%y %H:%M:%S", "%m/%d/%y"):
            try:
                start = datetime.datetime.strptime(k, fmt)
                break
            except ValueError:
                continue
    return (start.strftime("%Y-%m-%d %H:%M") if start else k), end.strftime("%Y-%m-%d %H:%M")


def _denials_read(hv):
    """1.157.0: the host's ausearch came back (matches, rc 0, or none, rc 1) - else its denials were not read."""
    reg = _denial_reg(hv)
    if not hasattr(reg, "__contains__") or "rc" not in reg:
        return False
    if _get(reg, "skipped") or _get(reg, "unreachable"):
        return False
    try:
        return int(reg["rc"]) in (0, 1)
    except (TypeError, ValueError):
        return False


def _verdict(h, program, path):
    """ACT's verdict for a program and file on one host: (word, status for the chip)."""
    a = h.get("act")
    if a is None:
        return "ACT did not run", ""
    if str(a.get("status")) == "error":
        return "ACT error", "warning"
    for d in a.get("denied") or []:
        if isinstance(d, dict) and d.get("command") and (path in str(d["command"]) or (program and program in str(d["command"]))):
            return "Fix proposed", "info"
    return "Analysed", "ok"


def _denial_model(hostvars_list, names):
    """Everything the report shows, once: the hosts, the groups (program, file) over the hosts, the totals."""
    hosts = [host_result(n, hv) for n, hv in zip(names, hostvars_list)]
    for h, hv in zip(hosts, hostvars_list):
        h["groups"] = _groups(hv) if h["state"] == "read" else {}
    read = [h for h in hosts if h["state"] == "read"]
    rank = {"Fix proposed": 0, "ACT error": 1, "Analysed": 2, "ACT did not run": 3}
    groups = {}
    for h in read:
        for (exe, path), g in h["groups"].items():
            x = groups.setdefault((exe, path), {"program": exe, "file": path, "count": 0, "hosts": [], "last": "", "verdicts": {}, "examples": []})
            x["count"] += g["count"]
            x["examples"] += [dict(e, host=_short(h["host"])) for e in g.get("ex") or []]
            x["hosts"].append(h["host"])
            x["last"] = max(x["last"], g["last"])
            w, st = _verdict(h, exe, path)
            x["verdicts"][w] = st
    rows = sorted(groups.values(), key=lambda x: (-x["count"], x["program"], x["file"]))
    for x in rows:
        x["verdict"] = sorted(x["verdicts"], key=lambda w: rank[w])[0]
        x["status"] = x["verdicts"][x["verdict"]]
        x["hosts"] = sorted(x["hosts"])
    by_program, by_host = {}, {}
    for x in rows:
        p = by_program.setdefault(x["program"], {"count": 0, "hosts": set()})
        p["count"] += x["count"]
        p["hosts"].update(x["hosts"])
        for hn in x["hosts"]:
            by_host.setdefault(hn, {"count": 0, "programs": set()})["programs"].add(x["program"])
    for h in read:
        if h["host"] in by_host:
            by_host[h["host"]]["count"] = sum(g["count"] for g in h["groups"].values())
    return {"hosts": hosts, "read": read, "rows": rows, "by_program": by_program, "by_host": by_host}


def _act_word(a):
    return "ACT did not run" if a is None else ("ACT error" if str(a.get("status")) == "error" else "Analysed")


def _hosts_cell(names, n=2):
    s = [_short(x) for x in names]
    return "%d: %s%s" % (len(s), ", ".join(s[:n]), " ..." if len(s) > n else "") if len(s) > 1 else (s[0] if s else "")


def _denial_rows(m, top=None):
    rows, cell_status, tips, filt = [], [], [], []
    for x in m["rows"][:top]:
        rows.append([_prog(x["program"]), x["file"], x["count"], _hosts_cell(x["hosts"]), x["last"] or "-", x["verdict"]])
        cell_status.append(["", "", "warning", "", "", x["status"]])
        tips.append([x["program"], x["file"], "", ", ".join(x["hosts"]), "", ""])
        filt.append([[_short(h) for h in x["hosts"]], [_prog(x["program"])]])
    return rows, cell_status, tips, filt


def _top_sections(m):
    """At a glance, under the tiles: the top programs and the top hosts, two lines."""
    lines = []
    progs = sorted(m["by_program"].items(), key=lambda kv: (-kv[1]["count"], kv[0]))[:TOP]
    if progs:
        lines.append("Top programs: " + ", ".join("%s %d (%d host%s)" % (_prog(p), v["count"], len(v["hosts"]), "" if len(v["hosts"]) == 1 else "s")
                                                  for p, v in progs))
    hosts = sorted(m["by_host"].items(), key=lambda kv: (-kv[1]["count"], kv[0]))[:TOP]
    if hosts:
        lines.append("Top hosts: " + ", ".join("%s %d" % (_short(h), v["count"]) for h, v in hosts))
    return [{"title": "At a glance", "lines": lines}] if lines else []


def _host_detail(h, cards=False):
    """One host's ACT answer as ONE section, collapsed under the hosts table and not in the rail. cards: its answer is shown as
    cards already - only what the job found stays (fapolicyd off at boot, permissive, a config error), never dropped with the text."""
    if cards:
        if not h.get("findings"):
            return None
        sec = {"title": "%s: what the job found" % _short(h["host"]), "text": "The job's own findings. ACT's analysis is in the cards above.",
               "lines": list(h["findings"]), "collapsed": True, "rail": False}
        if h["status"] != "ok":
            sec["status"] = h["status"]
        return sec
    secs = act_sections(h["host"], h["act"], h["findings"], h["status"])
    lines = list(secs[0].get("lines") or [])
    for s in secs[1:]:
        lines.append("%s:" % s["title"].split(": ", 1)[-1])
        lines += ["  " + l for l in s.get("lines") or []]
    sec = {"title": "%s: ACT's analysis" % _short(h["host"]), "text": secs[0].get("text", ""), "lines": lines, "collapsed": True, "rail": False}
    if h["status"] != "ok":
        sec["status"] = h["status"]
    return sec


def act_cards(hosts, items, opts=None):
    """ACT's answers of several hosts as the cause cards (1.82.0). hosts: [{host, act, ...}] (host_result); items: [{id, file, level,
    hosts, count, examples}] - what the report is about, a denied file each. Each host's text goes through act_causes.from_text (its
    findings that name a file of the items become causes); the hosts' causes are joined (merge) and shown by report_cause_cards.
    -> {sections: [What to do first, the cards], email: [...], left: [hosts whose answer is shown as text because ACT did not run,
    erred, or said something that names no file], cards}; None when no host's answer gave a cause."""
    by_item = dict((i["id"], i) for i in items)
    parsed, left, ran = [], [], False
    for h in hosts:
        a = h.get("act")
        if a is None or str(a.get("status")) == "error":
            if a is not None:
                left.append(h["host"])
            continue
        ran = True
        mine = [{"id": i["id"], "needles": [i["file"]]} for i in items if h["host"] in i.get("hosts_full", i.get("hosts", []))]
        r = _ac.from_text(a.get("summary") or a.get("stop_reason") or "", mine)
        for c in r["causes"]:
            c["hosts"] = [_short(h["host"])]
        if r["causes"]:
            parsed.append(r)
        if not r["causes"] or r.get("unplaced"):
            left.append(h["host"])
    if not parsed:
        return None
    merged = _ac.merge(parsed)
    o = dict({"noun": "denied file", "label": "File", "note": APPROVAL, "own_evidence": True, "max_evidence": 4,
              "title": "Why the denials: causes and fixes"}, **(opts or {}))
    cc = _sf.report_cause_cards(merged, [dict(i, hosts=[_short(x) for x in i.get("hosts", [])]) for i in items], o)
    return {"sections": cc["web"], "email": cc["email"], "left": left, "cards": cc["cards"], "sheet": cc["sheet"]}


def _items(rows):
    """The denied files of the model (_denial_model's rows) as the cards' items."""
    out = []
    for n, x in enumerate(rows, 1):
        out.append({"id": "D%d" % n, "file": x["file"], "level": "warning", "title": "%s denied" % x["file"], "hosts": x["hosts"],
                    "count": x["count"], "examples": x.get("examples") or []})
    return out


def _block_items(hostvars_list, names):
    """The block groups of the hosts' reading (_fr.blocks: what fapolicyd blocked, or would block) as the cards' items, over the hosts."""
    groups = {}
    for n, hv in zip(names, hostvars_list):
        fr = _get(hv, "_fr")
        for g in (fr.get("blocks") if hasattr(fr, "get") else None) or []:
            x = groups.setdefault((g.get("program") or g.get("exe") or "?", g.get("path") or "?"), {"file": g.get("path") or "?", "count": 0, "hosts": [], "examples": []})
            x["count"] += int(g.get("count") or 0)
            if n not in x["hosts"]:
                x["hosts"].append(n)
            x["examples"].append({"time": str(g.get("last") or ""), "sort": str(g.get("last") or ""), "host": _short(n),
                                  "message": "%s %s -> %s (%s) x%d" % ("blocked" if g.get("kind") == "denied" else "would block", g.get("program") or g.get("exe") or "?",
                                                                      g.get("path") or "?", g.get("perm", "?"), int(g.get("count") or 0))})
    rows = sorted(groups.values(), key=lambda x: (-x["count"], x["file"]))
    return _items(rows)


def fapolicyd_denials_report(hostvars_list, names, since="today", title="", web=True, top=None, run_time=""):
    """[hostvars of each host], [their names], the ausearch -ts keyword, the title -> roles/site_email's _report. web: the
    website's page (everything); not web: the email (the tiles, the top of the table, the hosts with a problem).
    run_time: when the job ran (a host's own ausearch end time wins) - the "No denials" line names the window."""
    m = _denial_model(hostvars_list, names)
    hv_of = dict(zip(names, hostvars_list))
    hosts, read = m["hosts"], m["read"]
    unread = [h["host"] for h in hosts if h["state"] == "not read"]
    missing = [h["host"] for h in hosts if h["state"] == "not installed"]
    problem = sorted([h for h in read if h["status"] != "ok"], key=lambda h: (ORDER[h["status"]], -h["count"], h["host"]))
    quiet_all = [h["host"] for h in read if h["status"] == "ok"]
    # 1.157.0: a host whose ausearch did not come back is not read - never in the green line
    quiet = [x for x in quiet_all if _denials_read(hv_of.get(x, {}))]
    blind = [x for x in quiet_all if x not in quiet]
    denied = [h for h in read if h["count"]]
    down = [h for h in read if h["active"] != "active"]
    noaudit = [h for h in read if h["auditd"] != "active"]
    total = sum(h["count"] for h in read)
    status = "critical" if down else ("warning" if problem or unread or blind else "ok")
    head = []
    if denied:
        head.append("%d host(s) with denials" % len(denied))
    if down:
        head.append("fapolicyd not running on %d" % len(down))
    if noaudit:
        head.append("auditd not running on %d" % len(noaudit))
    if blind:
        head.append("denials not read on %d" % len(blind))
    report = {
        "title": "%s: %s" % (title or "fapolicyd denials", ", ".join(head) if head else "no denials since %s" % since),
        "head_counts": [[n, w, st] for n, w, st in ((len(denied), "hosts with denials" if len(denied) != 1 else "host with denials", "warning"),
                                                     (len(down), "fapolicyd not running", "critical"), (len(noaudit), "auditd not running", "warning")) if n] or None,
        "subtitle": "%d host(s) read - denials since %s (the audit log: ausearch -m FANOTIFY -ts %s)" % (len(read), since, since),
        "status": status,
        "head_scope": ["%d host%s read" % (len(read), "" if len(read) == 1 else "s"), "denials since %s" % since, "ausearch -m FANOTIFY -ts %s" % since],
        "summary": [{"label": "Denials", "value": total, "status": "warning" if total else "ok"},
                    {"label": "Hosts with denials", "value": len(denied), "status": "warning" if denied else "ok"}]
                   + ([{"label": "Programs denied", "value": len(m["by_program"]), "status": "warning"}] if m["by_program"] else [])
                   + [{"label": "fapolicyd not running", "value": len(down), "status": "critical" if down else "ok"},
                      {"label": "Hosts read", "value": len(read)}]
                   + ([{"label": "Not read", "value": len(unread), "status": "warning"}] if unread else []),
        "sections": [],
        "footer": NOTE,
    }
    secs = report["sections"]
    rows, cell_status, tips, filt = _denial_rows(m, None if web else (top or EMAIL_TOP))
    if web:
        secs.extend(_top_sections(m))
    if rows:
        more = len(m["rows"]) - len(rows)
        sec = {"title": "Denials by program and file" if web else "The denials that happen most", "status": "warning",
               "text": ("One row for each program and file denied, over all the hosts. A denial is fapolicyd doing its job, or a "
                        "legitimate program missing from the trust database." if web else
                        "The most frequent: the whole list is on the report website%s." % (" (%d more)" % more if more > 0 else "")),
               "columns": ["Program", "File denied", "Denials", "Hosts", "Last seen", "ACT's verdict"],
               "rows": rows, "cell_status": cell_status, "tips": tips, "kinds": ["", "path", "num", "", "nw", ""]}
        if web:
            sec["filters"] = [{"label": "Host", "options": sorted(set(_short(h["host"]) for h in read if h["groups"]))},
                              {"label": "Program", "options": sorted(set(_prog(x["program"]) for x in m["rows"]))}]
            sec["row_filters"] = filt
        secs.append(sec)
    elif denied:       # hosts counted denials, but no ausearch text came back (an older run of the job): the totals only
        secs.append({"title": "Denials", "lines": ["%d denial(s) on %d host(s); the programs and files are in the hosts table." % (total, len(denied))]})
    cards = act_cards(read, _items(m["rows"])) if problem and m["rows"] else None          # 1.82.0: ACT's answers as cause cards
    if problem:
        hrows, hstatus, hcell = [], [], []
        for h in problem:
            hrows.append([h["host"], h["active"], h["auditd"], h["count"], ", ".join(sorted(set(_prog(p) for p, _ in h["groups"]))) or "-",
                          _act_word(h["act"])])
            hstatus.append(h["status"])
            hcell.append(["", "ok" if h["active"] == "active" else "critical", "ok" if h["auditd"] == "active" else "warning",
                          "warning" if h["count"] else "", "", ""])
        secs.append({"title": "Hosts with denials or a problem", "status": status if status != "ok" else "warning",
                     "text": (("ACT's analysis is under this table: What to do first, then a card for each denied file. " if cards else
                               "Each host's ACT analysis is under this table, closed. ") + "auditd not running = denials are not recorded." if web else
                              "auditd not running = denials are not recorded. ACT's analysis of each host is on the report website."),
                     "columns": ["Host", "fapolicyd", "auditd", "Denials", "Programs", "ACT"], "rows": hrows,
                     "row_status": hstatus, "cell_status": hcell, "kinds": ["wrap", "", "", "num", "wrap", ""]})
        if web:
            if cards:
                secs.extend(cards["sections"])
            # a host whose ACT answer became cards keeps its findings only; one where ACT did not run (a Check run, the host
            # failed) or whose text the cards do not show keeps everything - the findings are never lost with the text
            for h in problem:
                shown = cards is not None and h["act"] is not None and str(h["act"].get("status")) != "error" and h["host"] not in cards["left"]
                sec = _host_detail(h, cards=shown)
                if sec:
                    secs.append(sec)
        elif cards:
            secs.extend(cards["email"])
    if quiet:
        # 1.157.0: the window each host was read over - hosts with the same window on one line
        windows = {}
        for x in sorted(quiet):
            windows.setdefault(denial_window(since, _run_time(hv_of.get(x, {}), run_time)), []).append(x)
        lines = ["%d host(s): fapolicyd running, auditd running, nothing denied from %s to %s (since %s) - %s"
                 % (len(hs), w[0], w[1], since, ", ".join(hs)) for w, hs in sorted(windows.items())]
        secs.append({"title": "No denials", "status": "ok", "lines": lines})
    if blind:
        secs.append({"title": "Denials not read", "status": "warning",
                     "lines": ["not read: %s - fapolicyd and auditd running, but the audit log's denials did not come back "
                               "(ausearch failed or did not run): look at the host's job output" % ", ".join(sorted(blind))]})
    missed = [h for h in read if h.get("act_missed")]
    if missed:                                     # 1.158.0
        secs.append({"title": "Denials ACT's read did not see", "status": "warning",
                     "text": "The job read the audit log itself (ausearch --input-logs). ACT's own read runs ausearch without it: with "
                             "pipelining its stdin is a pipe, it reads that instead of the audit log and finds nothing (SA-FAPO-01). ACT's "
                             "analysis did not cover these denials - the counts above are the audit log's.",
                     "lines": ["%s: %d denial(s) in the audit log that ACT's read did not see" % (h["host"], h["act_missed"])
                               for h in sorted(missed, key=lambda h: h["host"])]})
    if missing:
        secs.append({"title": "fapolicyd not installed", "lines": ["%d host(s), not looked at: %s" % (len(missing), ", ".join(sorted(missing)))]})
    if unread:
        secs.append({"title": "Not read", "status": "warning",
                     "lines": ["%d host(s) could not be reached or failed before their denials were read: %s"
                               % (len(unread), ", ".join(sorted(unread)))]})
    return report


def fapolicyd_denials_sheets(hostvars_list, names):
    """The workbook (report_email_xlsx): every denial group and every host, all the columns."""
    m = _denial_model(hostvars_list, names)
    return [{"name": "Denials by program and file",
             "columns": ["Program", "File denied", "Denials", "Hosts", "Last seen", "ACT's verdict"],
             "rows": [[x["program"], x["file"], x["count"], ", ".join(x["hosts"]), x["last"], x["verdict"]] for x in m["rows"]]},
            {"name": "Hosts", "columns": ["Host", "fapolicyd", "auditd", "Denials", "ACT"],
             # re-gate: a host whose denials did not come back says "not read", as the web report (never 0)
             "rows": [[h["host"], h.get("active", ""), h.get("auditd", ""), h.get("count", "") if _denials_read(hv) or h.get("count") else "not read",
                       _act_word(h.get("act"))] for h, hv in zip(m["hosts"], hostvars_list) if h["state"] == "read"]}]


# ---- getting fapolicyd running (a part of playbooks/fapolicyd.yml: roles/fapolicyd_fix) ----------------------------
FNOTE = ("Each fix changes how fapolicyd, a security control, runs: approve it through your security approval (e.g. the "
         "ISSO) before it is listed in fapolicyd_approved. A host where fapolicyd was running and is not after a fix "
         "gets everything put back and fapolicyd restarted.")
FIX_KNOWN = re.compile(r"^(trust file access: |SELinux label: |restart fapolicyd \(it is |db_max_size: |permissive: |enable fapolicyd at boot )")
FIX_DB = re.compile(r"^db_max_size:\s*(\S+)\s*->\s*(\S+)$")
# each line exactly as the report gives it - a line copied with anything more (a host name after it) is refused
FIX_FORM = (re.compile(r"^trust file access: /\S+ \S+:\S+ [0-7]{4} -> \S+:\S+ [0-7]{4}$"),
            re.compile(r"^SELinux label: /\S+ \S+:\S+ -> \S+:\S+$"),
            re.compile(r"^restart fapolicyd \(it is [a-z-]+\)$"),
            re.compile(r"^permissive: [01] -> [01]$"),
            re.compile(r"^enable fapolicyd at boot \(it is [a-z-]+\)$"),
            FIX_DB)
FIX_ORDER = {"access": 0, "label": 1, "db": 2, "enable": 3, "permissive": 4, "restart": 5}


def _norm(s):
    return " ".join(str(s or "").split())


def fapolicyd_fix_plan(ff, approved):
    """What to change on one host: the read module's result (_ff) and the approved lines (fapolicyd_fix_approved) ->
    {apply: [fixes], db_to, bad: [{line, why}] (a line this job never gives: nothing changes on any host), refused:
    [{line, why}] (approved, not possible on this host), not_here: [lines] (not proposed on this host now), restart,
    update (fapolicyd-cli --update: trust files changed while it runs), changed}. A line is applied only when this run
    proposes it again - the state it was approved for; a db_max_size line: its "from" must be this host's, its "to" may
    be the approver's own number (or auto, where this fapolicyd sizes its database itself)."""
    ff = ff or {}
    want = []
    for a in approved or []:
        a = _norm(a)
        if a and a not in want:
            want.append(a)
    bad, refused, apply, used = [], [], [], set()
    for a in want:
        m = FIX_DB.match(a)
        if not FIX_KNOWN.match(a):
            bad.append({"line": a, "why": "not a line this job gives (trust file access, SELinux label, db_max_size, enable at boot, permissive, restart fapolicyd)"})
        elif a.startswith("db_max_size:") and not m:
            bad.append({"line": a, "why": "a db_max_size line is db_max_size: <now> -> <MB or auto>"})
        elif not any(f.match(a) for f in FIX_FORM):
            bad.append({"line": a, "why": "not exactly as the report gives it (copied with a host name or more after it?)"})
        elif m and not (m.group(2) == "auto" or (m.group(2).isdigit() and 1 <= int(m.group(2)) <= 1048576)):
            bad.append({"line": a, "why": "db_max_size takes a number of MB (1 to 1048576) or auto"})
    badl = set(b["line"] for b in bad)
    for f in sorted(ff.get("fixes") or [], key=lambda f: FIX_ORDER.get(f.get("kind"), 9)):
        if f.get("kind") == "db":
            for a in want:
                m = FIX_DB.match(a)
                if a in badl or not m or m.group(1) != f.get("from"):
                    continue
                used.add(a)
                if m.group(2) == "auto" and not f.get("auto"):
                    refused.append({"line": a, "why": "this fapolicyd (%s) does not size its database itself: give a number" % ff.get("version", "?")})
                else:
                    apply.append(dict(f, to=m.group(2), proposed=f.get("line"), line="db_max_size: %s -> %s" % (f.get("from"), m.group(2))))
                break
        elif _norm(f.get("line")) in want:
            apply.append(f)
            used.add(_norm(f.get("line")))
    kinds = set(f["kind"] for f in apply)
    active = ff.get("active") == "active"
    restart = "restart" in kinds or (bool(kinds & set(["db", "permissive"])) and active)
    return {"apply": apply, "db_to": ([f["to"] for f in apply if f["kind"] == "db"] + [""])[0],
            "permissive_to": ([f["to"] for f in apply if f["kind"] == "permissive"] + [""])[0], "enable": "enable" in kinds,
            "bad": bad, "refused": refused,
            "not_here": [a for a in want if a not in used and a not in badl], "restart": restart,
            "update": active and not restart and bool(kinds & set(["access", "label"])), "changed": bool(apply)}


def fapolicyd_fix_rollback(apply, conf="/etc/fapolicyd/fapolicyd.conf", backup=""):
    """The shell function back() that puts back what the fixes change (owner, group, mode, SELinux label,
    fapolicyd.conf), the last change first, and fails when any of it does not go back. Sent inline with the restart
    (fapolicyd_fix_reload.sh) - never a file run on the host while fapolicyd runs."""
    out = ["back() {", "    rc=0"]
    for f in reversed(list(apply or [])):
        if f.get("kind") == "access":
            og, mode = (f.get("from") or "").rsplit(" ", 1)
            out.append("    chown -h %s %s || rc=1" % (quote(og), quote(f["path"])))
            out.append("    chmod %s %s || rc=1" % (quote(mode), quote(f["path"])))
        elif f.get("kind") == "label":
            out.append("    chcon -h %s %s || rc=1" % (quote(f["from"]), quote(f["path"])))
        elif f.get("kind") == "enable":
            out.append("    systemctl disable fapolicyd >/dev/null 2>&1 || rc=1")
        elif f.get("kind") in ("db", "permissive") and backup and not any("cp -p" in x for x in out):
            out.append("    cp -p %s %s || rc=1" % (quote(backup), quote(conf)))
    return "\n".join(out + ["    return $rc", "}"]) + "\n"


def _fix_host(name, hv):
    ff = _get(hv, "_ff")
    if not hasattr(ff, "keys") or "state" not in ff:
        return {"host": name, "state": "not read", "error": "", "fixes": [], "by_hand": [], "journal": [], "db": {}}
    h = dict(ff)
    h["host"] = name
    ap = _get(hv, "_ff_apply")
    h["apply"] = dict(ap) if hasattr(ap, "keys") else None
    return h


_PIPE_PATTERN = 'Cannot handle data "..." from pipe'
_PIPE_MESSAGE = re.compile(r'^Cannot handle data ".*" from pipe$')
_JOURNAL_FIELDS = re.compile(
    r'"(?:\\.|[^"\\])*"|(?<!\w)\'(?:\\.|[^\'\\])*\''
    r'|(?<![\w/])(?:[\w.-]+)?/[^\s"\'<>()\[\]{},;:]*'
    r'|\b(?:0x)?[0-9a-f]{8,}\b|\b\d+(?:[.,]\d+)*\b',
    re.IGNORECASE,
)


def journal_items(fix_state, *sources):
    """Group distinct timestamped occurrences and keep legacy untimestamped repeats."""
    counts = Counter()
    for source in (fix_state,) + sources:
        snapshot = Counter(str(line).strip() for line in (source or {}).get("journal") or [] if line and str(line).strip())
        for line, count in snapshot.items():
            counts[line] = 1 if _audit.JOURNAL_PREFIX.match(line) else max(counts[line], count)
    db_fix = next((f["line"] for f in fix_state.get("fixes") or []
                   if isinstance(f, dict) and f.get("kind") == "db" and f.get("line")), "")
    db_auto = (fix_state.get("db") or {}).get("current") == "auto"
    groups = {}
    for line, count in counts.items():
        message = _audit.JOURNAL_PREFIX.sub("", line)
        pattern = _PIPE_PATTERN if _PIPE_MESSAGE.fullmatch(message) else _JOURNAL_FIELDS.sub(
            lambda m: m[0][0] + "..." + m[0][-1] if m[0][0] in "\"'" else "...", message)
        item = groups.setdefault(pattern, {"pattern": pattern, "count": 0, "samples": [],
                                           "severity": "low", "chip": "Journal"})
        item["count"] += count
        if line != pattern and len(item["samples"]) < 2:
            item["samples"].append(line if len(line) <= 300 else line[:297] + "...")
        if pattern == _PIPE_PATTERN:
            item.update(why="fapolicyd's RPM loader lines were cut. The affected files may be missing from the trust database and can be blocked.",
                        fix="Re-run this report after these commands.",
                        fix_commands=["dnf update fapolicyd", "fapolicyd-cli --update", "fapolicyd-cli --check-trustdb"])
        elif (_audit.DB_SAYS.search(line) or _audit.CAPACITY.search(line)
              or re.search(r"\bdb_max_size\b", pattern)):
            item.update(why="fapolicyd reported a trust database sizing problem.",
                        fix=db_fix or (_audit.DB_AUTO_FIX.capitalize() + "." if db_auto else
                                       "Review db_max_size in /etc/fapolicyd/fapolicyd.conf and re-run."))
    for item in groups.values():
        item["code"] = "%s x%d" % (item["pattern"], item["count"])
    return list(groups.values())


def _journal_section(host, status, items):
    rows = []
    for item in items:
        detail = []
        if item.get("why"):
            detail.append("Why: " + item["why"])
        if item.get("fix"):
            detail.append("What to do: " + "\n  ".join(item.get("fix_commands", []) + [item["fix"]]))
        detail.extend("Sample: " + sample for sample in item["samples"])
        rows.append([item["code"], "\n".join(detail)])
    text = ("Low - fapolicyd runs. " if status == "low" else "") + "Journal messages from this boot."
    return {"title": "%s: fapolicyd's journal" % host, "status": status, "text": text, "journal_items": items,
            "columns": ["Message", "Detail"], "kinds": ["wrap", "wrap"], "rows": rows}


def fapolicyd_fix_report(hostvars_list, names, title="", check=False):
    """[hostvars of each host], [their names], the report title, a Check run -> roles/site_email's _report: what keeps
    fapolicyd down or near its limits, the fixes to approve, what this run fixed, what only a person can judge."""
    hosts = [_fix_host(n, hv) for n, hv in zip(names, hostvars_list)]
    read = [h for h in hosts if h["state"] == "read" and not h.get("error")]
    unread = [h for h in hosts if h["state"] == "not read" or (h["state"] == "read" and h.get("error"))]
    missing = [h["host"] for h in hosts if h["state"] == "not installed"]
    applied = [h for h in hosts if h.get("apply")]
    bad_states = ("failed", "rolled back", "refused", "still down")
    failed = [h for h in applied if h["apply"].get("state") in bad_states]
    fixed = [h for h in applied if h["apply"].get("state") in ("changed", "would change")]
    done = {}
    for h in fixed:
        done[h["host"]] = set(_norm(f.get("proposed") or f.get("line")) for f in h["apply"].get("applied") or [])
    down = [h for h in read if (h["apply"] or {}).get("active_after", h.get("active")) != "active"]
    proposals = {}
    for h in read:
        for f in h.get("fixes") or []:
            if _norm(f.get("line")) not in done.get(h["host"], set()):
                proposals.setdefault(f["line"], []).append(h["host"])
    by_hand = [(h["host"], b) for h in read for b in h.get("by_hand") or []]
    status = "critical" if down or failed else ("warning" if proposals or unread or by_hand else "ok")
    head = []
    if proposals:
        head.append("%d fix(es) to approve on %d host(s)" % (len(proposals), len(set(x for hs in proposals.values() for x in hs))))
    if fixed:
        head.append(("would fix %d host(s)" if check else "fixed on %d host(s)") % len(fixed))
    if failed:
        head.append("not fixed on %d host(s)" % len(failed))
    if down:
        head.append("fapolicyd not running on %d" % len(down))
    report = {
        "title": "%s: %s" % (title or "fapolicyd fix", ", ".join(head) if head else "nothing to fix"),
        "subtitle": "%d host(s) read - fapolicyd's trust files, SELinux labels, db_max_size and service%s"
                    % (len(read), " - Check: nothing changed" if check else ""),
        "head_scope": ["%d host%s" % (len(read), "" if len(read) == 1 else "s")] + (["Check: nothing changed"] if check else []),
        "status": status,
        "summary": [{"label": "Fixes to approve", "value": len(proposals), "status": "warning" if proposals else "ok"},
                    {"label": "fapolicyd not running", "value": len(down), "status": "critical" if down else "ok"}]
                   + ([{"label": "Hosts fixed" if not check else "Hosts it would fix", "value": len(fixed), "status": "ok"}] if applied else [])
                   + ([{"label": "Not fixed", "value": len(failed), "status": "critical"}] if failed else [])
                   + [{"label": "For a person", "value": len(by_hand), "status": "warning" if by_hand else "ok"},
                      {"label": "Hosts read", "value": len(read)}]
                   + ([{"label": "Not read", "value": len(unread), "status": "warning"}] if unread else []),
        "sections": [],
        "footer": FNOTE,
    }
    secs = report["sections"]
    if applied:
        rows, rs = [], []
        for h in applied:
            a = h["apply"]
            st = a.get("state", "")
            why = "; ".join([x for x in [a.get("error"), a.get("note"), a.get("back")] if x]
                            + ["%s: %s" % (b["line"], b["why"]) for b in (a.get("bad") or []) + (a.get("refused") or [])])
            rows.append([h["host"], st, "\n".join(f["line"] for f in a.get("applied") or []) or "-",
                         "%s -> %s" % (h.get("active", "?"), a.get("active_after") or h.get("active", "?")),
                         "\n".join(a.get("not_here") or []) or "-", why or "-"])
            rs.append("critical" if st in bad_states else "ok")
        secs.append({"title": "What this run fixed" if not check else "What this run would fix",
                     "status": "critical" if failed else "ok",
                     "text": "The fixes approved (fapolicyd_approved) that this run proposed again on the host - a line for "
                             "a state the host is no longer in is not applied (\"Not proposed here\"). After them: fapolicyd "
                             "restarted (approved, or db_max_size changed while it ran) or its trust reloaded (fapolicyd-cli "
                             "--update), and a program still runs (python). Running before and not after: everything put back."
                             + (" Check: nothing was changed." if check else ""),
                     "columns": ["Host", "Result", "Fixed", "fapolicyd", "Not proposed here", "Why"], "rows": rows, "row_status": rs})
    used = set()
    for h in applied:
        a = h["apply"]
        used |= set(_norm(f.get("proposed") or f.get("line")) for f in a.get("applied") or [])
        used |= set(_norm(f.get("line")) for f in a.get("applied") or [])
        used |= set(_norm(b.get("line")) for b in (a.get("refused") or []) + (a.get("bad") or []))
    idle = sorted(set(_norm(x) for h in applied for x in h["apply"].get("not_here") or []) - used)
    if idle:
        secs.append({"title": "Approved, made on no host", "status": "warning",
                     "text": "Lines in fapolicyd_approved that no host of this run has now: fixed already (a run before), for "
                             "a host outside this run's Limit, or not exactly the report's line. Nothing was changed for them.",
                     "lines": idle})
    if proposals:
        rows, rs = [], []
        for h in read:
            for f in h.get("fixes") or []:
                if f["line"] in proposals:
                    rows.append([h["host"], f["line"], f.get("why", "")])
                    rs.append("critical" if f["kind"] == "restart" else "warning")
        secs.append({"title": "Fixes to approve", "status": "warning",
                     "text": "Each line is a fix (its hosts and why: below). To apply them, after your security approval, list the "
                             "lines in fapolicyd_fix_approved (the template's Variables) exactly as here and run the job again - a Check "
                             "run first shows what it would change. A db_max_size line may end in your own number of MB. A line is "
                             "applied on every host of the run that has it (use a Limit for fewer). Trust file access: to the "
                             "owner, group and mode the fapolicyd package gives its own trust files.",
                     "lines": [line for line, _ in sorted(proposals.items(), key=lambda x: (FIX_ORDER.get(_kind(x[0]), 9), x[0]))]})
        secs.append({"title": "Why each fix", "columns": ["Host", "Fix", "Why"], "rows": rows, "row_status": rs})
    if by_hand:
        secs.append({"title": "For a person", "status": "warning",
                     "text": "What the job does not change: decide it with the system's owner and your security approval.",
                     "lines": ["%s: %s" % x for x in by_hand]})
    if read:
        rows, rs = [], []
        for h in read:
            d = h.get("db") or {}
            rows.append([h["host"], h.get("active", "?") + (" (permissive)" if h.get("permissive") else ""), h.get("enabled", "?"), h.get("version", ""),
                         "%s%s" % (d.get("current", "?"), " (auto possible)" if d.get("auto") and d.get("current") != "auto" else ""),
                         "%s MB (%s MB of trust files, %s RPM files)" % (d.get("need_mb", "?"), d.get("trust_mb", "?"), d.get("rpm_files", "?")),
                         len(h.get("fixes") or [])])
            rs.append("critical" if h.get("active") != "active" else ("warning" if h.get("fixes") else "ok"))
        secs.append({"title": "The hosts", "status": "critical" if down else ("warning" if proposals else "ok"),
                     "text": "fapolicyd on each host, db_max_size and the estimate it is weighed against (the trust files and the "
                             "RPM files, about twice that in the database), and how many fixes it has.",
                     "columns": ["Host", "fapolicyd", "At boot", "Version", "db_max_size", "Estimate", "Fixes"], "rows": rows, "row_status": rs})
    for h in read:
        items = journal_items(h, h["apply"])
        if items:
            up = (h["apply"] or {}).get("active_after", h.get("active")) == "active"
            secs.append(_journal_section(h["host"], "low" if up else "critical", items))
    if missing:
        secs.append({"title": "fapolicyd not installed", "lines": ["%d host(s), not looked at: %s" % (len(missing), ", ".join(sorted(missing)))]})
    if unread:
        secs.append({"title": "Not read", "status": "warning",
                     "lines": ["%s: %s" % (h["host"], h.get("error") or "could not be reached, or failed before it was read")
                               for h in sorted(unread, key=lambda h: h["host"])]})
    return report


# ---- its blocks and rules (a part of playbooks/fapolicyd.yml: roles/fapolicyd_rules) -------------------------------
RNOTE = ("Each change is to a security control: approve it through your security approval (e.g. the ISSO) before it is "
         "listed in fapolicyd_approved. A host where fapolicyd was running and is not after the change - or a "
         "program no longer starts - gets every file put back.")
RULES_FORM = (re.compile(r"^trust file: /\S+ size \d+ sha256 [0-9a-f]{64}$"),
              re.compile(r"^trust update: /\S+ size \d+ sha256 [0-9a-f]{64}$"),
              re.compile(r"^reload trust database \(fapolicyd-cli --update\)$"),
              re.compile(r"^reinstall package: \S+ \(/\S+ does not match it\)$"),
              re.compile(r"^allow rule: allow\S* perm=\S+ .+ : .+$"),
              re.compile(r"^remove rule: [A-Za-z0-9._+-]+\.rules: \S.*$"),
              re.compile(r"^rename rules file: [A-Za-z0-9._+-]+\.rules -> [A-Za-z0-9._+-]+\.rules$"),
              re.compile(r"^permissive: [01] -> [01]$"),
              _audit.PROFILE_FORM)                          # 1.158.0: the container profile, one line for the whole file
RULES_ORDER = {"reinstall": 0, "trust": 1, "update": 2, "reload": 3, "profile": 4, "rule": 4, "remove": 5, "rename": 6, "permissive": 7}


def fapolicyd_rules_job_plan(fr, approved, when_enforcing=False):
    """What to change on one host: the read module's result (_fr) and the approved lines (fapolicyd_rules_approved) ->
    {apply, trust: [paths], trust_update: [{path, file, entry}], reinstall: [packages], add: [rules], remove: {file: [rules]},
    rename: [[from, to]], permissive_to, action (restart, rules, update or none), bad, refused, not_here, changed}. A line
    is applied only when this run proposes it again.
    A clean-up that blocks more (a rule that opened too much, taken out) is applied only while fapolicyd is permissive,
    unless when_enforcing - a program it would break shows up as a would-be block, not as an outage."""
    fr = fr or {}
    want = []
    for a in approved or []:
        a = _norm(a)
        if a and a not in want:
            want.append(a)
    bad = [{"line": a, "why": "not exactly a line this job gives (trust file, trust update, reload trust database, reinstall "
                              "package, allow rule, container profile, remove rule, rename rules file, permissive) - copied with a host name or more "
                              "after it?"}
           for a in want if not any(f.match(a) for f in RULES_FORM)]
    badl = set(b["line"] for b in bad)
    permissive = bool(fr.get("permissive"))
    # enforcing in this run too: permissive: 1 -> 0 approved beside it leaves no window to see what it breaks
    to_enforce = permissive and any(_norm(c.get("line")) == "permissive: 1 -> 0" for c in fr.get("changes") or []) \
        and "permissive: 1 -> 0" in want
    apply, refused, used = [], [], set()
    for c in sorted(fr.get("changes") or [], key=lambda c: RULES_ORDER.get(c.get("kind"), 9)):
        line = _norm(c.get("line"))
        if line not in want or line in badl:
            continue
        used.add(line)
        if c.get("stricter") and not when_enforcing and (not permissive or to_enforce):
            refused.append({"line": line, "why": ("it blocks more, and permissive: 1 -> 0 is in this run: make it first, watch "
                                                  "for would-be blocks, enforce in a later run") if to_enforce else
                            "it blocks more, and fapolicyd is enforcing: approve permissive: 0 -> 1 first "
                            "(or fapolicyd_rules_when_enforcing: true)"})
            continue
        apply.append(c)
    kinds = set(c["kind"] for c in apply)
    remove = {}
    for c in apply:
        if c["kind"] == "remove":
            remove.setdefault(c["file"], []).append(c["rule"])
    if "permissive" in kinds:
        action = "restart"
    elif kinds & set(["rule", "profile", "remove", "rename"]):
        action = "rules"
    elif kinds & set(["trust", "update", "reload", "reinstall"]):
        action = "update"
    else:
        action = "none"
    return {"apply": apply, "trust": [c["path"] for c in apply if c["kind"] == "trust"],
            "trust_lines": ["%s %s %s" % (c["path"], c["size"], c["sha256"]) for c in apply if c["kind"] == "trust"],
            "trust_update": [{"path": c["path"], "file": c["file"], "entry": "%s %s %s" % (c["path"], c["size"], c["sha256"])}
                       for c in apply if c["kind"] == "update"],
            "reinstall": [{"package": c["package"], "path": c["path"]} for c in apply if c["kind"] == "reinstall"],
            "add": [c["rule"] for c in apply if c["kind"] == "rule" and not c.get("file")],
            # 1.157.0: a container runtime run from memory - its own rules file (05-site-container-runtime.rules)
            "add_runtime": [c["rule"] for c in apply if c["kind"] == "rule" and c.get("file")], "remove": remove,
            # 1.158.0: the container profile - its own 04-site-container-profile.rules, as this run read the host
            "profile": ([{"line": c["line"], "content": c.get("content", ""), "rules": c.get("rules") or []}
                         for c in apply if c["kind"] == "profile"] + [None])[0],
            "rename": [[c["file"], c["to"]] for c in apply if c["kind"] == "rename"],
            "permissive_to": ([c["to"] for c in apply if c["kind"] == "permissive"] + [""])[0], "action": action,
            "bad": bad, "refused": refused, "not_here": [a for a in want if a not in used and a not in badl], "changed": bool(apply)}


def fapolicyd_rules_job_edit(text, rules, stamp=""):
    """A rules file's text with each rule in rules commented out - its last copy in the file (a repeat is the later one),
    the line kept, marked: '# removed by site-automation (fapolicyd rules job, STAMP): <rule>'."""
    lines = str(text or "").split("\n")
    for rule in rules or []:
        want = _norm(rule)
        for i in range(len(lines) - 1, -1, -1):
            if _norm(lines[i]) == want:
                lines[i] = "# removed by site-automation (fapolicyd rules job%s): %s" % ((", " + stamp) if stamp else "", lines[i].strip())
                break
    return "\n".join(lines)


def fapolicyd_rules_job_file(managed, add, playbook="playbooks/fapolicyd.yml", what="the allow rules approved for this host"):
    """The job's own rules file: the rules in it now, then the approved ones."""
    rules = list(managed or [])
    rules += [r for r in add or [] if r not in rules]
    return ("# Managed by site-automation (%s): %s.\n"
            "# Do not edit: approve them in fapolicyd_rules_approved and run the job.\n" % (playbook, what)) + "".join("%s\n" % r for r in rules)


def fapolicyd_rules_job_backups(plan, fr):
    """[[the file, its copy's name in the way-back folder]] for each file the change touches that is there now - the
    names fapolicyd_rules_job_rollback puts back from."""
    fr = fr or {}
    rules_d = (fr.get("own_rules") or "/etc/fapolicyd/rules.d/x").rsplit("/", 1)[0]
    out = []
    if plan.get("add") and fr.get("own_rules_exists"):
        out.append([fr["own_rules"], "own.rules"])
    if plan.get("add_runtime") and fr.get("runtime_rules_exists"):
        out.append([fr["runtime_rules"], "runtime.rules"])
    if plan.get("profile") and fr.get("profile_rules_exists"):
        out.append([fr["profile_rules"], "profile.rules"])
    if plan.get("trust") and fr.get("own_trust_exists"):
        out.append([fr["own_trust"], "own.trust"])
    for f in _update_files(plan, fr):
        out.append([f, "upd." + f.replace("/", "_")])
    out += [[rules_d + "/" + f, "rules." + f] for f in sorted((plan.get("remove") or {}).keys())]
    if plan.get("permissive_to"):
        out.append([rules_d.rsplit("/", 1)[0] + "/fapolicyd.conf", "fapolicyd.conf"])
    return out


def fapolicyd_rules_job_rollback(plan, fr, backup):
    """The shell function back() that puts every file the change touches as it was - from the copies in backup (made
    before anything changed), a file that did not exist taken out again - and fails when any of it does not go back."""
    fr = fr or {}
    rules_d = (fr.get("own_rules") or "/etc/fapolicyd/rules.d/x").rsplit("/", 1)[0]
    conf = rules_d.rsplit("/", 1)[0] + "/fapolicyd.conf"
    out = ["back() {", "    rc=0"]

    def put(path, existed, name):
        if existed:
            out.append("    cp -p %s %s || rc=1" % (quote(backup + "/" + name), quote(path)))
        else:
            out.append("    rm -f %s || rc=1" % quote(path))
    for a, b in reversed(plan.get("rename") or []):
        out.append("    [ -e %s ] && mv -f %s %s || true" % (quote(rules_d + "/" + b), quote(rules_d + "/" + b), quote(rules_d + "/" + a)))
    for f in sorted((plan.get("remove") or {}).keys()):
        put(rules_d + "/" + f, True, "rules." + f)
    if plan.get("add"):
        put(fr.get("own_rules"), fr.get("own_rules_exists"), "own.rules")
    if plan.get("add_runtime"):
        put(fr.get("runtime_rules"), fr.get("runtime_rules_exists"), "runtime.rules")
    if plan.get("profile"):
        put(fr.get("profile_rules"), fr.get("profile_rules_exists"), "profile.rules")
    if plan.get("trust"):
        put(fr.get("own_trust"), fr.get("own_trust_exists"), "own.trust")
    for f in _update_files(plan, fr):
        put(f, True, "upd." + f.replace("/", "_"))
    if plan.get("permissive_to"):
        put(conf, True, "fapolicyd.conf")
    # a package reinstalled stays: it is the package's own file back, not a change of fapolicyd's
    return "\n".join(out + ["    return $rc", "}"]) + "\n"


def _ctr_cells(c):
    """1.158.0: one host's container runtimes -> (podman, docker / containerd, rootless, runtime denials, profile) for a row."""
    c = c or {}
    pod, dk, dn, pr = c.get("podman") or {}, c.get("docker") or {}, c.get("denials") or {}, c.get("profile") or {}
    if not pod:
        pc = "-"
    elif pod.get("rootful"):
        pc = "as root: %s, storage %s - %s" % (pod.get("runtime") or "?", pod.get("graphroot") or "?", pod.get("why") or "")
    else:
        pc = pod.get("why") or "not as root"
    dc = ("as root: runc - %s" % dk.get("why")) if dk.get("rootful") else (dk.get("why") or "-") if dk else "-"
    rl = ", ".join(c.get("rootless") or []) or "-"
    n = int(dn.get("crun") or 0) + int(dn.get("runc") or 0)
    dd = ("%d since %s (crun %d, runc %d), last %s" % (n, dn.get("since") or "?", dn.get("crun") or 0, dn.get("runc") or 0, dn.get("last") or "?")
          if n else "none since %s" % (dn.get("since") or "?"))
    if dn.get("wide_error"):
        dd += " - the wider window not read: %s" % dn["wide_error"]
    if dn.get("journal"):
        dd += "; journal x%d: %s" % (dn["journal"], dn.get("journal_last") or "")
    prof = pr.get("state") or "-"
    if pr.get("missing") and pr.get("rules"):
        prof += ": " + "; ".join(pr["missing"][:3]) + (" ..." if len(pr["missing"]) > 3 else "")
    return pc, dc, rl, dd, prof


def fapolicyd_containers_text(c):
    """1.158.0: what runs containers on one host, in one line (the job's output)."""
    pc, dc, rl, dd, prof = _ctr_cells(c)
    return "podman %s | docker/containerd %s | rootless %s | runtime denials %s | profile %s" % (pc, dc, rl, dd, prof)


def _ctr_section(read):
    """1.158.0: the report's "Container runtimes": each host that runs containers or had a runtime denied - what was found,
    and the container profile's state. None when no host has any."""
    rows, rs = [], []
    for h in read:
        c = h.get("containers") or {}
        pr, dn = c.get("profile") or {}, c.get("denials") or {}
        if not (c.get("podman") or c.get("docker") or dn.get("crun") or dn.get("runc") or dn.get("journal")):
            continue
        pc, dc, rl, dd, prof = _ctr_cells(c)
        rows.append([h["host"], pc, dc, rl, dd, prof])
        rs.append("warning" if pr.get("missing") and pr.get("rules") else "ok")
    if not rows:
        return None
    return {"title": "Container runtimes", "status": "warning" if "warning" in rs else "ok",
            "text": "What runs containers on each host, read from the host itself (not only from what was denied): rootful podman "
                    "(its runtime and storage, podman info), docker / containerd as root, users with rootless podman or docker (they "
                    "need no rule). Runtime denials: the rootful runtime run from memory (crun exe=/, runc exe=/runc) denied over a "
                    "wider window, and its own error in the journal. Profile: 04-site-container-profile.rules - missing lines are one "
                    "change to approve (container profile: ...).",
            "columns": ["Host", "Podman", "Docker / containerd", "Rootless", "Runtime denials", "Profile"],
            "kinds": ["wrap", "wrap", "wrap", "wrap", "wrap", "wrap"], "rows": rows, "row_status": rs}


def _update_files(plan, fr):
    """The trust files a trust update edits - the job's own trust file not twice (its copy is own.trust)."""
    own = (fr or {}).get("own_trust") if plan.get("trust") else None
    return sorted(set(u["file"] for u in plan.get("trust_update") or [] if u.get("file") and u["file"] != own))


def _rules_host(name, hv):
    fr = _get(hv, "_fr")
    if not hasattr(fr, "keys") or "state" not in fr:
        return {"host": name, "state": "not read", "error": "", "changes": [], "blocks": [], "by_hand": []}
    h = dict(fr)
    h["host"] = name
    ap = _get(hv, "_fr_apply")
    h["apply"] = dict(ap) if hasattr(ap, "keys") else None
    return h


def fapolicyd_rules_job_report(hostvars_list, names, since="today", title="", check=False):
    """[hostvars of each host], [their names], the ausearch -ts keyword, the report title, a Check run -> roles/site_email's
    _report: what fapolicyd blocked (or would, permissive), the changes to approve (trust entries, allow rules, the rules
    files' clean-up, permissive), what this run changed."""
    hosts = [_rules_host(n, hv) for n, hv in zip(names, hostvars_list)]
    read = [h for h in hosts if h["state"] == "read" and not h.get("error")]
    unread = [h for h in hosts if h["state"] == "not read" or (h["state"] == "read" and h.get("error"))]
    missing = [h["host"] for h in hosts if h["state"] == "not installed"]
    applied = [h for h in hosts if h.get("apply")]
    bad_states = ("failed", "rolled back", "refused")
    failed = [h for h in applied if h["apply"].get("state") in bad_states]
    changed = [h for h in applied if h["apply"].get("state") in ("changed", "would change")]
    done = {}
    for h in changed:
        done[h["host"]] = set(_norm(c.get("line")) for c in h["apply"].get("applied") or [])
    perm_hosts = [h for h in read if h.get("permissive") and not (h["apply"] or {}).get("permissive_after") == "0"]
    down = [h for h in read if (h["apply"] or {}).get("active_after", h.get("active")) != "active"]
    denied = sum(g["count"] for h in read for g in h.get("blocks") or [] if g["kind"] == "denied")
    would = sum(g["count"] for h in read for g in h.get("blocks") or [] if g["kind"] == "would deny")
    proposals = {}
    for h in read:
        for c in h.get("changes") or []:
            if _norm(c.get("line")) not in done.get(h["host"], set()):
                proposals.setdefault(c["line"], []).append((h["host"], c))
    by_hand = [(h["host"], b) for h in read for b in h.get("by_hand") or []]
    status = "critical" if failed or down or perm_hosts else ("warning" if proposals or denied or would or unread else "ok")
    head = []
    if denied or would:
        head.append("%d block(s)%s on %d host(s)" % (denied + would, (", %d of them would-be (permissive)" % would) if would else "",
                                                     len([h for h in read if h.get("blocks")])))
    if proposals:
        head.append("%d change(s) to approve" % len(proposals))
    if changed:
        head.append(("would change %d host(s)" if check else "changed on %d host(s)") % len(changed))
    if failed:
        head.append("not changed on %d host(s)" % len(failed))
    if perm_hosts:
        head.append("permissive on %d" % len(perm_hosts))
    if down:
        head.append("fapolicyd not running on %d" % len(down))
    report = {
        "title": "%s: %s" % (title or "fapolicyd rules", ", ".join(head) if head else "nothing blocked since %s, nothing to change" % since),
        "subtitle": "%d host(s) read - what fapolicyd blocked since %s (ausearch -m FANOTIFY -ts %s), the trust entries and rules "
                    "to let it through, the rules files' clean-up%s" % (len(read), since, since, " - Check: nothing changed" if check else ""),
        "head_scope": ["%d host%s" % (len(read), "" if len(read) == 1 else "s"), "blocked since %s" % since] + (["Check: nothing changed"] if check else []),
        # the counts as the job knows them ("3 of them would-be" is no count)
        "head_counts": [[k, w, st] for k, w, st in (
            (len(failed), "not changed", "critical"), (len(perm_hosts), "permissive", "critical"), (len(down), "fapolicyd not running", "critical"),
            (denied, "blocked" if denied != 1 else "block", "warning"), (would, "would-be block" if would == 1 else "would-be blocks", "info"),
            (len(proposals), "change to approve" if len(proposals) == 1 else "changes to approve", "warning"),
            (len(changed), ("would change" if check else "changed") + (" host" if len(changed) == 1 else " hosts"), "ok")) if k] or [["no", "blocks", "ok"]],
        "status": status,
        "summary": [{"label": "Blocked", "value": denied, "status": "warning" if denied else "ok"},
                    {"label": "Would be blocked (permissive)", "value": would, "status": "warning" if would else "ok"},
                    {"label": "Changes to approve", "value": len(proposals), "status": "warning" if proposals else "ok"}]
                   + ([{"label": "Hosts changed" if not check else "Hosts it would change", "value": len(changed), "status": "ok"}] if applied else [])
                   + ([{"label": "Not changed", "value": len(failed), "status": "critical"}] if failed else [])
                   + [{"label": "Permissive", "value": len(perm_hosts), "status": "critical" if perm_hosts else "ok"},
                      {"label": "For a person", "value": len(by_hand), "status": "warning" if by_hand else "ok"},
                      {"label": "Hosts read", "value": len(read)}]
                   + ([{"label": "Not read", "value": len(unread), "status": "warning"}] if unread else []),
        "sections": [],
        "footer": RNOTE,
    }
    secs = report["sections"]
    if applied:
        rows, rs = [], []
        for h in applied:
            a = h["apply"]
            st = a.get("state", "")
            why = "; ".join([x for x in [a.get("error"), a.get("note"), a.get("back")] if x]
                            + ["%s: %s" % (b["line"], b["why"]) for b in (a.get("bad") or []) + (a.get("refused") or [])])
            rows.append([h["host"], st, "\n".join(c["line"] for c in a.get("applied") or []) or "-",
                         "%s -> %s" % (h.get("active", "?"), a.get("active_after") or h.get("active", "?")),
                         "\n".join(a.get("not_here") or []) or "-", why or "-"])
            rs.append("critical" if st in bad_states else "ok")
        secs.append({"title": "What this run changed" if not check else "What this run would change", "status": "critical" if failed else "ok",
                     "text": "The changes approved (fapolicyd_approved) that this run proposed again on the host. Then: the rules "
                             "loaded (fagenrules --load), the trust reloaded (fapolicyd-cli --update) or fapolicyd restarted (permissive "
                             "changed), checked in the same go - running, a program (python) still starts, the rules as approved. Running "
                             "before and not after: every file put back." + (" Check: nothing was changed." if check else ""),
                     "columns": ["Host", "Result", "Changed", "fapolicyd", "Not proposed here", "Why"], "rows": rows, "row_status": rs})
    used = set()
    for h in applied:
        a = h["apply"]
        used |= set(_norm(c.get("line")) for c in a.get("applied") or [])
        used |= set(_norm(b.get("line")) for b in (a.get("refused") or []) + (a.get("bad") or []))
    idle = sorted(set(_norm(x) for h in applied for x in h["apply"].get("not_here") or []) - used)
    if idle:
        secs.append({"title": "Approved, made on no host", "status": "warning",
                     "text": "Lines in fapolicyd_approved that no host of this run has now: made already (a run before), for a "
                             "host outside this run's Limit, a file that changed since (its size or hash), or not exactly the report's "
                             "line. Nothing was changed for them.", "lines": idle})
    if proposals:
        secs.append({"title": "Changes to approve", "status": "warning",
                     "text": "Each line is a change (its hosts, why and what it does: below). To make them, after your security approval, "
                             "list the lines in fapolicyd_approved (the template's Variables) exactly as here and run the job again - "
                             "a Check run first shows what it would change. Trust file: that file, as it is now (its size and sha256: a "
                             "changed file is a new line), added to the job's own trust file. Allow rule: a container's file, to the job's "
                             "own rules file. Remove rule: the rule commented out in its file, marked. A change that blocks more is made only "
                             "while fapolicyd is permissive.",
                     "lines": [line for line, _ in sorted(proposals.items(), key=lambda x: (RULES_ORDER.get(x[1][0][1].get("kind"), 9), x[0]))]})
        rows, rs = [], []
        for line, hs in sorted(proposals.items(), key=lambda x: (RULES_ORDER.get(x[1][0][1].get("kind"), 9), x[0])):
            c = hs[0][1]
            rows.append([", ".join(sorted(set(hn for hn, _ in hs))), line, c.get("why", ""), c.get("effect", "")])
            rs.append("critical" if c.get("stricter") or c.get("kind") == "permissive" else "warning")
        secs.append({"title": "Why each change", "columns": ["Hosts", "Change", "Why", "What it does"], "rows": rows, "row_status": rs})
    blocks = [(h["host"], g) for h in read for g in h.get("blocks") or []]
    if blocks:
        rows, rs = [], []
        for hn, g in sorted(blocks, key=lambda x: (x[1]["kind"] != "denied", -x[1]["count"], x[0])):
            rows.append([hn, "blocked" if g["kind"] == "denied" else "Low - would be (permissive)", g.get("program") or g["exe"] or "?", g["path"] or "?", g["perm"],
                         g["count"], g.get("last", ""), ("%s. %s" % (g["rule_no"], g["rule"])) if g.get("rule") else (g.get("rule_no") or "?"),
                         g.get("where", ""), g.get("change") or g.get("note") or "-"])
            rs.append("warning" if g["kind"] == "denied" else "low")      # 1.56.0: would-be blocks are Low
        secs.append({"title": "What fapolicyd blocked", "status": "warning",
                     "text": "Since %s: the program, the file, how often, the rule (its text only for blocks since the rules last "
                             "changed - an older block's number may point at another rule now), where the file is, and the change "
                             "proposed. Would be: fapolicyd is permissive - it let it through and logged it." % since,
                     "columns": ["Host", "Blocked", "Program", "File", "Permission", "Times", "Last", "Rule", "File on", "Change"],
                     "rows": rows, "row_status": rs})
    if by_hand:
        secs.append({"title": "For a person", "status": "warning",
                     "text": "What the job does not change: decide it with the system's owner and your security approval.",
                     "lines": ["%s: %s" % x for x in by_hand]})
    kept = [(h["host"], k) for h in read for k in h.get("kept") or []]
    if kept:                                     # 1.79.15: never proposed - Ansible could no longer run on the host
        secs.append({"title": "Kept: needed by Ansible", "status": "info",
                     "text": "These rules let Ansible's module files run from its remote tmp folder; without them no job (this one "
                             "too) can run on the host. They are never proposed for removal. With pipelining (ansible.cfg: "
                             "pipelining = True) Ansible runs its modules without those files, and the rule is no longer needed.",
                     "lines": ["%s: %s" % x for x in kept]})
    ctr = _ctr_section(read)              # 1.158.0
    if ctr:
        secs.append(ctr)
    if read:
        rows, rs = [], []
        for h in read:
            rows.append([h["host"], h.get("active", "?"), "yes" if h.get("permissive") else "no", h.get("auditd", "?"), h.get("version", ""),
                         len(h.get("blocks") or []), len(h.get("changes") or [])])
            rs.append("critical" if h.get("active") != "active" or h.get("permissive") else ("warning" if h.get("changes") else "ok"))
        secs.append({"title": "The hosts", "status": "critical" if down or perm_hosts else ("warning" if proposals else "ok"),
                     "text": "fapolicyd on each host: running, permissive (it blocks nothing: a STIG finding), auditd (without it no "
                             "block is recorded).",
                     "columns": ["Host", "fapolicyd", "Permissive", "auditd", "Version", "Block groups", "Changes"], "rows": rows, "row_status": rs})
    for h in read:
        items = journal_items({}, h, h["apply"])
        if items:
            bad = (h["apply"] or {}).get("state") in bad_states
            secs.append(_journal_section(h["host"], "critical" if bad else "low", items))
    if missing:
        secs.append({"title": "fapolicyd not installed", "lines": ["%d host(s), not looked at: %s" % (len(missing), ", ".join(sorted(missing)))]})
    if unread:
        secs.append({"title": "Not read", "status": "warning",
                     "lines": ["%s: %s" % (h["host"], h.get("error") or "could not be reached, or failed before it was read")
                               for h in sorted(unread, key=lambda h: h["host"])]})
    return report


# ---- the fapolicyd job (playbooks/fapolicyd.yml, roles/fapolicyd): the fix and the rules, one plan, one report ------
def fapolicyd_split(lines):
    """The approved lines -> {fix: [...], rules: [...]}: each to the part that gives it (permissive lines to both - each
    makes it only where it proposes it); a line neither gives goes to both, so each refuses everything."""
    fix, rules = [], []
    for a in lines or []:
        a = _norm(a)
        if not a:
            continue
        f, r = any(x.match(a) for x in FIX_FORM), any(x.match(a) for x in RULES_FORM)
        if f or not r:
            fix.append(a)
        if r or not f:
            rules.append(a)
    return {"fix": fix, "rules": rules}


def fapolicyd_workflow(hostvars_list, names):
    """The workflow's plan (playbooks/fapolicyd.yml with fapolicyd_workflow: true): {host: [lines]} - what the approval
    step approves for each host and the approved job makes - and what it holds back for a person [(host, line, why)].
    Made: what gets fapolicyd running - trust files it cannot read, labels, db_max_size, enabled at boot, and a stopped
    fapolicyd started permissive (it blocks nothing) - then trust entries, container rules and the clean-up. Held:
    permissive: 0 -> 1 on a running, enforcing host; a clean-up that blocks more on an enforcing host; permissive: 1 -> 0
    while fapolicyd is not running, has would-be blocks in the window, or a clean-up that blocks more to make first -
    enforcing comes on a quiet day, after the rest."""
    plan, held = {}, []
    for n, hv in zip(names, hostvars_list):
        ff, fr = _fix_host(n, hv), _rules_host(n, hv)
        lines = []
        if ff["state"] == "read" and not ff.get("error"):
            lines += [_norm(f.get("line")) for f in ff.get("fixes") or []]
        if fr["state"] == "read" and not fr.get("error"):
            changes = fr.get("changes") or []
            would = sum(g.get("count", 0) for g in fr.get("blocks") or [] if g.get("kind") == "would deny")
            stricter = [c for c in changes if c.get("stricter")]
            running = fr.get("active") == "active"
            for c in changes:
                line = _norm(c.get("line"))
                if line == "permissive: 0 -> 1":
                    held.append((n, line, "fapolicyd would stop blocking: a person decides"))
                elif c.get("stricter") and not fr.get("permissive"):
                    held.append((n, line, "it blocks more and fapolicyd is enforcing: only while permissive"))
                elif line == "permissive: 1 -> 0" and (would or stricter or not running):
                    held.append((n, line, ("fapolicyd is not running: it starts permissive first" if not running else
                                           "%d would-be block(s) in the window: their changes first, enforcing on a quiet day" % would
                                           if would else "a clean-up that blocks more comes first, while permissive")))
                elif line not in lines:
                    lines.append(line)
        if lines:
            plan[n] = lines
    return {"plan": plan, "held": held, "count": sum(len(v) for v in plan.values())}


def fapolicyd_act_findings(fr, ff=None):
    """What ACT is asked about on one host: fapolicyd's state and its blocks, in a line each."""
    fr, ff = fr or {}, ff or {}
    out = []
    if fr.get("active") != "active":
        out.append("fapolicyd is %s: nothing is allow-listed" % (fr.get("active") or "not running"))
    if fr.get("permissive"):
        out.append("fapolicyd is permissive: it blocks nothing, it logs what it would block")
    for g in (fr.get("blocks") or [])[:20]:
        out.append("fapolicyd %s %s -> %s (%s) x%d" % ("blocked" if g.get("kind") == "denied" else "would block",
                                                      g.get("program") or g.get("exe") or "?", g.get("path") or "?", g.get("perm", "?"), g.get("count", 0)))
    return out


def fapolicyd_act_evidence(fr, ff=None):
    """The job's own reading of one host, for ACT: each block group with the rule that decided it and the change the job
    proposes (or why a person must decide), what keeps fapolicyd down, the rules files' review."""
    fr, ff = fr or {}, ff or {}
    out = ["### The job's reading of this host (fapolicyd %s%s)" % (fr.get("active", "?"), ", permissive" if fr.get("permissive") else "")]
    for g in fr.get("blocks") or []:
        out.append("- %s %s -> %s (%s) x%d, last %s, rule %s%s; where: %s; the job proposes: %s" % (
            "blocked" if g.get("kind") == "denied" else "would block", g.get("program") or g.get("exe") or "?", g.get("path") or "?", g.get("perm", "?"),
            g.get("count", 0), g.get("last", "?"), g.get("rule_no") or "?", (" (%s)" % g["rule"]) if g.get("rule") else "",
            g.get("where", "?"), g.get("change") or g.get("note") or "nothing"))
    for f in ff.get("fixes") or []:
        out.append("- what keeps it down: %s - %s" % (f.get("line"), f.get("why", "")))
    for f in fr.get("review") or []:
        out.append("- rules file %s%s: %s - %s" % (f.get("file"), (" line %s" % f["line"]) if f.get("line") else "", f.get("rule") or "", f.get("what", "")))
    for b in (fr.get("by_hand") or []) + (ff.get("by_hand") or []):
        out.append("- for a person: %s" % b)
    if fr.get("containers"):                       # 1.158.0
        out.append("- containers: %s" % fapolicyd_containers_text(fr["containers"]))
    return "\n".join(out)


def fapolicyd_all_report(hostvars_list, names, since="today", title="", check=False, workflow=False, web=False):
    """The fapolicyd job's one report: getting fapolicyd running (the fix's report) and its blocks, trust entries and
    rules (the rules' report), one list of changes to approve, ACT's analysis when it ran (fapolicyd_act); the workflow's
    check (workflow): what Approve makes on each host, and what is held back for a person."""
    fx = fapolicyd_fix_report(hostvars_list, names, "", check)
    ru = fapolicyd_rules_job_report(hostvars_list, names, since, "", check)
    fs = dict((x["title"], x) for x in fx["sections"])
    rs = dict((x["title"], x) for x in ru["sections"])
    order = {"critical": 0, "warning": 1, "ok": 2}
    status = min([fx["status"], ru["status"]], key=lambda x: order.get(x, 2))
    head = []
    for t in (fx["title"], ru["title"]):
        for part in t.split(": ", 1)[-1].split(", "):
            if part not in head and not part.startswith(("nothing to fix", "nothing blocked")):
                head.append(part)
    lines = list((fs.get("Fixes to approve") or {}).get("lines") or []) + list((rs.get("Changes to approve") or {}).get("lines") or [])
    by_label = dict((x["label"], x) for x in ru["summary"])
    summary = [by_label["Blocked"], by_label["Would be blocked (permissive)"],
               {"label": "Changes to approve", "value": len(lines), "status": "warning" if lines else "ok"}]
    summary += [x for x in fx["summary"] if x["label"] in ("fapolicyd not running", "Hosts fixed", "Hosts it would fix", "Not fixed")]
    summary += [x for x in ru["summary"] if x["label"] in ("Hosts changed", "Hosts it would change", "Not changed", "Permissive",
                                                            "For a person", "Hosts read", "Not read")]
    report = {"title": "%s: %s" % (title or "fapolicyd", ", ".join(head) if head else "running, nothing blocked since %s, nothing to change" % since),
              "subtitle": "%s - and what keeps fapolicyd down: its trust files, SELinux labels, db_max_size, the service"
                          % ru["subtitle"],
              "head_scope": ru.get("head_scope"),
              "status": status, "summary": summary, "sections": [], "footer": RNOTE}
    secs = report["sections"]
    for t, new in (("What this run fixed", "Getting fapolicyd running: what this run did"),
                   ("What this run would fix", "Getting fapolicyd running: what this run would do")):
        if t in fs:
            secs.append(dict(fs[t], title=new))
    for t, new in (("What this run changed", "Trust and rules: what this run did"),
                   ("What this run would change", "Trust and rules: what this run would do")):
        if t in rs:
            secs.append(dict(rs[t], title=new))
    # approved lines no part has made: the union of each part's "not here" less what either made or refused
    used, idle = set(), set()
    for n, hv in zip(names, hostvars_list):
        for ap in (_get(hv, "_ff_apply"), _get(hv, "_fr_apply")):
            if hasattr(ap, "keys"):
                used |= set(_norm(c.get("proposed") or c.get("line")) for c in ap.get("applied") or [])
                used |= set(_norm(c.get("line")) for c in ap.get("applied") or [])
                used |= set(_norm(b.get("line")) for b in (ap.get("refused") or []) + (ap.get("bad") or []))
                idle |= set(_norm(x) for x in ap.get("not_here") or [])
    if idle - used:
        secs.append({"title": "Approved, made on no host", "status": "warning",
                     "text": "Lines in fapolicyd_approved that no host of this run has now: made already, for a host outside this "
                             "run's Limit, a file that changed since, or not exactly the report's line. Nothing was changed for them.",
                     "lines": sorted(idle - used)})
    if web:
        # 1.146.0 (R1-R9): Cross-server grouped summaries matching the approved fapolicyd mockup
        w_plan = fapolicyd_workflow(hostvars_list, names)
        held_list = list(w_plan.get("held") or [])
        held_set = set((h, _norm(l)) for h, l, _ in held_list)
        # Group Changes to approve by line (excluding held-back host/rule pairs in both workflow modes)
        chg_groups = {}
        rows_src = ([[r[0], r[1], r[2], "gets fapolicyd running"] for r in (fs.get("Why each fix") or {}).get("rows") or []]
                    + list((rs.get("Why each change") or {}).get("rows") or []))
        for r_row in rows_src:
            hosts_str, line_txt, why_txt, eff_txt = r_row[0], r_row[1], r_row[2], r_row[3]
            h_list = [x.strip() for x in str(hosts_str or "").split(",") if x.strip()]
            h_list = [h for h in h_list if (h, _norm(line_txt)) not in held_set]
            if not h_list:
                continue
            g = chg_groups.setdefault(line_txt, {"code": line_txt, "why": why_txt, "effect": eff_txt, "hosts": []})
            for hn in h_list:
                if hn not in g["hosts"]:
                    g["hosts"].append(hn)
        if chg_groups:
            glist = []
            for idx_g, (line_txt, g) in enumerate(chg_groups.items(), 1):
                glist.append({
                    "id": "chg-%02d" % idx_g,
                    "status": "warning",
                    "chip": "Approve",
                    "code": g.get("code", ""),
                    "why": g["why"],
                    "effect": g["effect"],
                    "workflow": "Approve makes this when approved in fapolicyd_approved." if workflow else "",
                    "hosts": sorted(g["hosts"]),
                })
            n_chg = len(glist)
            secs.append({
                "title": "Changes to approve",
                "status": "warning",
                "role": "summary",
                "primary_open": True,
                "count": n_chg,
                "text": "%d distinct change%s grouped by rule or trust entry; click any change to inspect why, what it does, and its servers." % (n_chg, "" if n_chg == 1 else "s"),
                "text_more": "Approve through security change control (ISSO) before listing exact lines in fapolicyd_approved or approving the workflow gate. Run in Check mode first; any host where fapolicyd stops or a binary fails to launch is rolled back automatically.",
                "grouped_items": glist,
            })

        # Held back for a person (grouped by rule line)
        if held_list:
            h_groups = {}
            effects = dict((_norm(r_row[1]), r_row[3]) for r_row in rows_src if len(r_row) > 3 and r_row[3])
            for hn, line_txt, why_txt in held_list:
                g = h_groups.setdefault(line_txt, {"code": line_txt, "why": why_txt, "hosts": []})
                if effects.get(_norm(line_txt)):    # 1.157.0: what it would do - what the person decides on
                    g["effect"] = effects[_norm(line_txt)]
                if hn not in g["hosts"]:
                    g["hosts"].append(hn)
            hg_items = [{
                "status": "low",
                "chip": "Held back",
                "code": g.get("code", ""),
                "why": g["why"],
                "effect": g.get("effect", ""),
                "hosts": sorted(g["hosts"]),
            } for g in sorted(h_groups.values(), key=lambda x: (-len(x["hosts"]), x.get("code", "")))]
            secs.append({
                "title": "Held back for a person",
                "status": "low",
                "role": "summary",
                "collapsed": True,
                "count": len(held_list),
                "text": "%d host-level rule%s held back from automatic approval because tightening on an enforcing host requires human review." % (len(held_list), "" if len(held_list) == 1 else "s"),
                "text_more": "Stricter rules and permissive: 0 -> 1 are never pushed by the workflow approval gate automatically. Decide per rule with the system owner and ISSO, or stage during a permissive maintenance window.",
                "grouped_items": hg_items,
            })

        # What fapolicyd blocked (table)
        if "What fapolicyd blocked" in rs:
            blk_sec = dict(rs["What fapolicyd blocked"], role="summary", collapsed=True)
            secs.append(blk_sec)

        # ACT analysis cards (if ACT ran)
        ran = [(n, dict(_get(hv, "act_triage_result"))) for n, hv in zip(names, hostvars_list)
               if hasattr(_get(hv, "act_triage_result"), "keys") and _get(hv, "_fa_act_ran")]
        items = _block_items(hostvars_list, names)
        cards = act_cards([{"host": n, "act": a} for n, a in ran], items) if ran and items else None
        if cards:
            for cs in cards["sections"]:
                secs.append(dict(cs, role="summary", collapsed=True))
        for n, a in ran:
            if cards is None or n in cards["left"]:
                for asec in act_sections(n, a):
                    secs.append(dict(asec, role="summary", collapsed=True, rail=False))

        # For a person (grouped by review item)
        person = list((fs.get("For a person") or {}).get("lines") or []) + list((rs.get("For a person") or {}).get("lines") or [])
        for n, hv in zip(names, hostvars_list):
            if _get(hv, "_fa_rules_wait") is True or str(_get(hv, "_fa_rules_wait", "")).strip() == "True":
                person.insert(0, "%s: approved trust/rule changes deferred until fapolicyd runs" % n)
            if _get(hv, "_fa_act_skip"):
                person.append("%s: %s" % (n, _get(hv, "_fa_act_skip")))
        if person:
            p_groups = {}
            for line in person:
                if ": " in line:
                    hn, desc = line.split(": ", 1)
                else:
                    hn, desc = "", line
                g = p_groups.setdefault(desc.strip(), {"title": desc.strip(), "hosts": []})
                if hn.strip() and hn.strip() not in g["hosts"]:
                    g["hosts"].append(hn.strip())
            pg_items = [{
                "status": "info",
                "chip": "Review",
                "title": g["title"],
                "why": "Requires operator confirmation with the workload owner.",
                "hosts": sorted(g["hosts"]),
            } for g in sorted(p_groups.values(), key=lambda x: (-len(x["hosts"]), x["title"]))]
            secs.append({
                "title": "For a person",
                "status": "info",
                "role": "summary",
                "collapsed": True,
                "count": len(person),
                "text": "%d manual operator decision%s grouped into %d item%s." % (
                    len(person), "" if len(person) == 1 else "s", len(pg_items), "" if len(pg_items) == 1 else "s"),
                "grouped_items": pg_items,
            })

        # Kept: needed by Ansible (grouped by rule)
        kept_lines = list((rs.get("Kept: needed by Ansible") or {}).get("lines") or [])
        if kept_lines:
            k_groups = {}
            for line in kept_lines:
                if ": " in line:
                    hn, rule_txt = line.split(": ", 1)
                else:
                    hn, rule_txt = "", line
                g = k_groups.setdefault(rule_txt.strip(), {"code": rule_txt.strip(), "hosts": []})
                if hn.strip() and hn.strip() not in g["hosts"]:
                    g["hosts"].append(hn.strip())
            kg_items = [{
                "status": "info",
                "chip": "Kept",
                "code": g.get("code", ""),
                "why": "Required for Ansible module execution; turn on pipelining = True in ansible.cfg to retire.",
                "hosts": sorted(g["hosts"]),
            } for g in sorted(k_groups.values(), key=lambda x: (-len(x["hosts"]), x.get("code", "")))]
            secs.append({
                "title": "Kept: needed by Ansible",
                "status": "info",
                "role": "summary",
                "collapsed": True,
                "count": len(kept_lines),
                "text": "Rules allowing Ansible remote module directories are kept so future automation jobs can run.",
                "text_more": "Enabling pipelining = True in ansible.cfg removes temporary module files on disk so these allow rules can be retired safely.",
                "grouped_items": kg_items,
            })

        if "Container runtimes" in rs:            # 1.158.0
            secs.append(rs["Container runtimes"])

        # Trust database summary (aggregated across reached hosts — NEVER per-host)
        tdb_buckets = {}
        tdb_total = 0
        tdb_warn = 0
        for n, hv in zip(names, hostvars_list):
            ff_h = _fix_host(n, hv)
            fr_h = _rules_host(n, hv)
            if ff_h.get("state") != "read" or ff_h.get("error"):
                continue
            tdb_total += 1
            act_s = (fr_h.get("active") or ff_h.get("active") or "?").capitalize()
            mode_s = "Permissive" if fr_h.get("permissive") else "Enforcing"
            db_h = ff_h.get("db") or {}
            cur_mb = str(db_h.get("current") or "-")
            need_mb = db_h.get("need_mb")
            rpm_n = int(db_h.get("rpm_files") or 0)
            needs_resize = False
            try:
                if need_mb is not None and cur_mb.isdigit() and float(need_mb) > float(cur_mb):
                    needs_resize = True
            except (TypeError, ValueError):
                pass
            if needs_resize:
                tdb_warn += 1
                st_b = "warning"
                st_txt = "Raise to %d MB" % max(int(float(need_mb) * 1.4), int(cur_mb) + 50)
            elif act_s.lower() != "active" or mode_s == "Permissive":
                st_b = "critical"
                st_txt = "Permissive" if mode_s == "Permissive" else act_s
            else:
                st_b = "ok"
                st_txt = "Healthy"
            bkey = ("%s · %s" % (act_s, mode_s), "%s MB" % cur_mb if cur_mb != "-" else "-", st_b, st_txt)
            bk = tdb_buckets.setdefault(bkey, {"needs": [], "rpms": [], "count": 0})
            bk["count"] += 1
            if need_mb is not None:
                bk["needs"].append(int(round(float(need_mb))))
            if rpm_n:
                bk["rpms"].append(rpm_n)
        if tdb_buckets:
            tdb_rows, tdb_rs = [], []
            for (ms_lbl, db_lbl, st_b, st_txt), bk in sorted(tdb_buckets.items(), key=lambda kv: (0 if kv[0][2] != "ok" else 1, -kv[1]["count"])):
                if bk["needs"]:
                    lo_m, hi_m = min(bk["needs"]), max(bk["needs"])
                    est_m = "%d MB" % lo_m if lo_m == hi_m else "%d–%d MB" % (lo_m, hi_m)
                else:
                    est_m = "-"
                if bk["rpms"]:
                    lo_r, hi_r = min(bk["rpms"]), max(bk["rpms"])
                    est_r = " (%dk RPM)" % round(lo_r / 1000) if lo_r == hi_r else " (%dk–%dk RPM)" % (round(lo_r / 1000), round(hi_r / 1000))
                else:
                    est_r = ""
                tdb_rows.append([ms_lbl, db_lbl, est_m + est_r, bk["count"], st_txt])
                tdb_rs.append(st_b)
            secs.append({
                "title": "Trust database summary",
                "status": "warning" if tdb_warn else "ok",
                "role": "summary",
                "collapsed": True,
                "count": tdb_total,
                "text": "Cross-fleet trust DB sizing across %d reached server%s (per-server values live inside each server row above)." % (tdb_total, "" if tdb_total == 1 else "s"),
                "columns": ["Mode & Service", "db_max_size", "Estimate range", "Servers", "Status"],
                "kinds": ["mid", "nw", "mid", "num", "nw"],
                "rows": tdb_rows,
                "row_status": tdb_rs,
            })

        # Installation exceptions grouped across all affected hosts (never sliced)
        not_inst = sorted(set(
            n for n, hv in zip(names, hostvars_list)
            if _fix_host(n, hv).get("state") == "not installed" or _rules_host(n, hv).get("state") == "not installed"
        ))
        extra_inst_lines = []
        for src_map in (rs, fs):
            if "fapolicyd not installed" in src_map:
                for ln in src_map["fapolicyd not installed"].get("lines") or []:
                    s_ln = str(ln or "").strip()
                    if s_ln and not s_ln.endswith(": " + ", ".join(not_inst)) and s_ln not in extra_inst_lines:
                        if not not_inst or not any(h in s_ln for h in not_inst):
                            extra_inst_lines.append(s_ln)
        if not_inst or extra_inst_lines:
            inst_items = []
            if not_inst:
                inst_items.append({
                    "status": "info",
                    "chip": "Not installed",
                    "title": "fapolicyd is not installed on these hosts",
                    "why": "Skipped from trust and rule checks because the fapolicyd package is absent.",
                    "hosts": not_inst,
                })
            for ln in extra_inst_lines:
                inst_items.append({
                    "status": "info",
                    "chip": "Not installed",
                    "title": ln,
                    "hosts": [],
                })
            secs.append({
                "title": "fapolicyd not installed",
                "status": "info",
                "role": "notes",
                "collapsed": True,
                "count": len(not_inst) + len(extra_inst_lines),
                "text": "%d host%s without fapolicyd installed (not inspected)." % (
                    len(not_inst) or len(extra_inst_lines), "" if (len(not_inst) or len(extra_inst_lines)) == 1 else "s"),
                "grouped_items": inst_items,
            })

        # Notes (role=notes, collapsed, no slicing)
        notes_lines = [
            "Security approval required (ISSO) before applying any line in fapolicyd_approved.",
            "Automatic rollback restores touched trust/rules files if fapolicyd stops or a test binary fails to start.",
            "Audit window: ausearch -m FANOTIFY -ts %s across %d inventory targets." % (since, len(names)),
        ]
        secs.append({
            "title": "Notes",
            "status": "info",
            "role": "notes",
            "collapsed": True,
            "count": len(notes_lines),
            "lines": notes_lines,
        })
        return report

    if lines:
        rows = [[r[0], r[1], r[2], "gets fapolicyd running"] for r in (fs.get("Why each fix") or {}).get("rows") or []] \
            + list((rs.get("Why each change") or {}).get("rows") or [])
        rstat = list((fs.get("Why each fix") or {}).get("row_status") or []) + list((rs.get("Why each change") or {}).get("row_status") or [])
        secs.append({"title": "Changes to approve", "status": "warning",
                     "text": "Each line is a change (its hosts, why and what it does: below). Getting fapolicyd running first - its "
                             "trust files, labels, db_max_size, enabled at boot, started permissive - then trust entries for what it "
                             "blocked, container rules, the rules files' clean-up, and back to enforcing on a quiet day. To make them: "
                             "the workflow's approval step, or by hand - list them in fapolicyd_approved exactly as here and run the "
                             "job again (a Check run first). A db_max_size line may end in your own number.",
                     "lines": lines})
        secs.append({"title": "Why each change", "columns": ["Hosts", "Change", "Why", "What it does"], "rows": rows, "row_status": rstat})
    if workflow:
        w = fapolicyd_workflow(hostvars_list, names)
        if w["plan"]:
            secs.append({"title": "Approve makes these", "status": "warning",
                         "text": "What the workflow's approval step makes on each host - getting fapolicyd running first, then the "
                                 "rest. Deny makes none.",
                         "lines": ["%s: %s" % (h, l) for h in sorted(w["plan"]) for l in w["plan"][h]]})
        if w["held"]:
            secs.append({"title": "Held back for a person", "status": "warning",
                         "text": "Not in the approval: decide these by hand (fapolicyd_approved on a template of this playbook), or "
                                 "wait - enforcing comes on a quiet day by itself.",
                         "lines": ["%s: %s - %s" % x for x in w["held"]]})
    if "What fapolicyd blocked" in rs:
        secs.append(rs["What fapolicyd blocked"])
    if "Container runtimes" in rs:                # 1.158.0
        secs.append(rs["Container runtimes"])
    ran = [(n, dict(_get(hv, "act_triage_result"))) for n, hv in zip(names, hostvars_list)
           if hasattr(_get(hv, "act_triage_result"), "keys") and _get(hv, "_fa_act_ran")]
    items = _block_items(hostvars_list, names)
    cards = act_cards([{"host": n, "act": a} for n, a in ran], items) if ran and items else None
    if cards:                                  # 1.82.0: ACT's answers as cause cards (the email: what to do first and the table); a host whose answer they do not show keeps its text
        secs.extend(cards["sections"] if web else cards["email"])
    for n, a in ran:
        if cards is None or n in cards["left"]:
            secs.extend(act_sections(n, a))
    person = list((fs.get("For a person") or {}).get("lines") or []) + list((rs.get("For a person") or {}).get("lines") or [])
    for n, hv in zip(names, hostvars_list):
        if _get(hv, "_fa_rules_wait") is True or str(_get(hv, "_fa_rules_wait", "")).strip() == "True":
            person.insert(0, "%s: the trust and rules changes approved were not made - getting fapolicyd running failed first "
                             "(above); they come again once it runs" % n)
        if _get(hv, "_fa_act_skip"):
            person.append("%s: %s" % (n, _get(hv, "_fa_act_skip")))
    if person:
        secs.append({"title": "For a person", "status": "warning",
                     "text": "What the job does not change: decide it with the system's owner and your security approval.",
                     "lines": person})
    if "Kept: needed by Ansible" in rs:          # 1.79.15
        secs.append(rs["Kept: needed by Ansible"])
    if "The hosts" in rs:
        secs.append(rs["The hosts"])
    if "The hosts" in fs:
        secs.append(dict(fs["The hosts"], title="The trust database"))
    journal_status = {}
    for section in fx["sections"] + ru["sections"]:
        if section.get("journal_items"):
            journal_status.setdefault(section["title"], section["status"])
            if section["status"] == "critical":
                journal_status[section["title"]] = "critical"
    for h, hv in zip(names, hostvars_list):
        key = "%s: fapolicyd's journal" % h
        if key in journal_status:
            items = journal_items(_get(hv, "_ff", {}), *(_get(hv, k) for k in ("_fr", "_ff_apply", "_fr_apply")))
            secs.append(_journal_section(h, journal_status[key], items))
    seen = set()
    for x in fx["sections"] + ru["sections"]:
        if x["title"] in ("fapolicyd not installed", "Not read"):
            if x["title"] not in seen:
                seen.add(x["title"])
                secs.append(x)
    return report


def _kind(line):
    for k, p in (("access", "trust file access: "), ("label", "SELinux label: "), ("db", "db_max_size: "), ("permissive", "permissive: "),
                 ("enable", "enable "), ("restart", "restart ")):
        if line.startswith(p):
            return k
    return ""


def _guard_unit(folder):
    return "fapolicyd-guard-" + re.sub(r"[^A-Za-z0-9]", "", os.path.basename(str(folder or "")))[:24]


def fapolicyd_guard_arm(script, folder, seconds):
    """1.79.15: the shell text that arms the way back on the host before fapolicyd takes an approved change - script
    (back(), restore(), the restore call) runs after seconds unless the job disarms it (fapolicyd_guard_disarm) once a new
    connection has run a module: when the change keeps Ansible from even logging in, the host puts itself back. A
    systemd timer as root (systemd-run), else a background shell; the script's text in its arguments, never a file
    opened from disk. Prints "GUARD unit <name>" or "GUARD pid <pid>"."""
    armed = str(folder) + "/armed"
    body = "[ -e %s ] || exit 0\nrm -f %s\n%s" % (quote(armed), quote(armed), script)
    unit = _guard_unit(folder)
    n = max(1, int(seconds))
    return ("touch %(a)s\n"
            "if [ \"$(id -u)\" = 0 ] && command -v systemd-run >/dev/null 2>&1 \\\n"
            "    && systemd-run --quiet --collect --unit %(u)s --on-active=%(n)ds /bin/sh -c %(b)s >/dev/null 2>&1; then\n"
            "    echo 'GUARD unit %(u)s'\n"
            "else\n"
            "    ( trap '' HUP; sleep %(n)d && exec /bin/sh -c %(b)s ) </dev/null >/dev/null 2>&1 &\n"
            "    echo \"GUARD pid $!\"\n"
            "fi\n") % {"a": quote(armed), "u": unit, "n": n, "b": quote(body)}


def fapolicyd_guard_disarm(result, folder):
    """1.79.15: the shell text that disarms the guard fapolicyd_guard_arm set (its registered result): the mark gone, the
    timer stopped or the waiting shell ended. Raw-safe."""
    lines = (result or {}).get("stdout_lines") or [] if hasattr(result, "get") else []
    out = ["rm -f %s" % quote(str(folder) + "/armed")]
    for line in lines:
        w = str(line).split()
        if len(w) == 3 and w[:2] == ["GUARD", "unit"] and re.match(r"^fapolicyd-guard-[A-Za-z0-9]*$", w[2]):
            out.append("systemctl stop %s.timer %s.service >/dev/null 2>&1" % (w[2], w[2]))
        elif len(w) == 3 and w[:2] == ["GUARD", "pid"] and w[2].isdigit():
            out.append("pkill -P %s sleep >/dev/null 2>&1; kill %s >/dev/null 2>&1" % (w[2], w[2]))
    return "\n".join(out + ["exit 0"]) + "\n"


class FilterModule(object):
    def filters(self):
        return {"fapolicyd_report": fapolicyd_report, "fapolicyd_denials_report": fapolicyd_denials_report,
                "fapolicyd_denials_sheets": fapolicyd_denials_sheets, "fapolicyd_fix_plan": fapolicyd_fix_plan,
                "fapolicyd_fix_rollback": fapolicyd_fix_rollback, "fapolicyd_fix_report": fapolicyd_fix_report,
                "fapolicyd_rules_job_plan": fapolicyd_rules_job_plan, "fapolicyd_rules_job_edit": fapolicyd_rules_job_edit,
                "fapolicyd_rules_job_file": fapolicyd_rules_job_file, "fapolicyd_rules_job_rollback": fapolicyd_rules_job_rollback,
                "fapolicyd_rules_job_backups": fapolicyd_rules_job_backups, "fapolicyd_rules_job_report": fapolicyd_rules_job_report,
                "fapolicyd_split": fapolicyd_split, "fapolicyd_workflow": fapolicyd_workflow, "fapolicyd_all_report": fapolicyd_all_report,
                "fapolicyd_act_findings": fapolicyd_act_findings, "fapolicyd_act_evidence": fapolicyd_act_evidence,
                "fapolicyd_guard_arm": fapolicyd_guard_arm, "fapolicyd_guard_disarm": fapolicyd_guard_disarm,
                "fapolicyd_containers_text": fapolicyd_containers_text}
