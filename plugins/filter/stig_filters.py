# -*- coding: utf-8 -*-
"""STIG drift (roles/check_stig, playbooks/stig_drift_report.yml): a host's STIG scan (site_stig_scan) compared with
its reviews in STIG Manager (site_stigman_read) and with the host's earlier scans kept on the host.

  drift        the scan fails a rule STIG Manager has as Not a Finding (or Not Applicable), and the rule passed on
               this host in an earlier scan: the host moved away from its checklist - a finding (CAT I critical,
               CAT II / III warning: check_stig_severity), every run until it is fixed or its review changes
  new          the scan fails a rule that passed in an earlier scan (and STIG Manager does not have it as Open, nor
               as Not a Finding - that is drift) - a finding
  disagree     the scan fails a rule STIG Manager has as Not a Finding, and it has failed in every scan of this host:
               nothing moved that this job saw - the host was like this before its first scan, or the scanner checks the
               rule another way than DISA's check text (OpenSCAP has its own checks). Report only (check_stig_disagree_severity)
  fixed_open   the scan passes a rule STIG Manager still has Open: the checklist is behind - report only
  unreviewed   the scan fails a rule STIG Manager has no review for - report only
  ignored      a rule in check_stig_ignore_rules (the scanner is known to get it wrong at this site) that fails: listed,
               never a finding
  by_hand      the rules STIG Manager has a review of that the scan gives no result for (DISA's manual checks)
STIG Manager is never written to here: stig_update_plan only lists what workflow 37 writes after an approval
(playbooks/stigman_update.yml)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import datetime
import os
import re

CAT = {"high": "CAT I", "medium": "CAT II", "low": "CAT III"}
SEV_ORDER = {"high": 0, "medium": 1, "low": 2}
SCAN_WORD = {"pass": "pass", "fail": "FAIL", "notapplicable": "n/a", "notchecked": "not checked", "error": "error",
             "unknown": "unknown", "informational": "info", "fixed": "fixed"}
SM_WORD = {"pass": "Not a Finding", "fail": "Open", "notapplicable": "Not Applicable", "notchecked": "Not Reviewed",
           "informational": "Informational"}
# the chip of a cell: the scan's result, STIG Manager's
SCAN_CHIP = {"pass": "ok", "fail": "critical", "notapplicable": "info", "error": "warning", "unknown": "unknown", "notchecked": "unknown"}
SM_CHIP = {"pass": "ok", "notapplicable": "info", "fail": "warning", "notchecked": "unknown", "informational": "info"}
DEFAULT_SEVERITY = {"high": "critical", "medium": "warning", "low": "warning"}
STIGMAN_ACCEPT = ["saved", "submitted", "accepted"]
CHECKED = ("pass", "fail", "notapplicable")      # a result of the scan's own: the rest is left to a person
RULE_RE = re.compile(r"^S?V-(\d+)", re.I)


# Evaluate-STIG's own lines around what it found: "Evaluate-STIG 1.2607.0 (Scan-RHEL8_Checks) found this to be OPEN on
# 10/30/2026", "ResultHash: <hex>", and rules of ~ or -
_ES_HEAD_RE = re.compile(r"Evaluate-STIG\s+[\d.]+\s*(\([^)]*\))?\s*found this to be\s+\S+(\s+on\s+\S+)?", re.I)
_ES_HASH_RE = re.compile(r"ResultHash:\s*[0-9A-Fa-f]{16,}")
_ES_RULE_RE = re.compile(r"^\s*[~=_*-]{3,}\s*$")
SHORT_DETAILS = 160


def details_text(text):
    """What Evaluate-STIG found, without its own header (version, date, hash) and separator rules."""
    t = _ES_HASH_RE.sub("", _ES_HEAD_RE.sub("", text or ""))
    lines = [ln.rstrip() for ln in t.replace("\r\n", "\n").split("\n")]
    lines = [("" if _ES_RULE_RE.match(ln) else re.sub(r"\s+[~=_-]{5,}$", "", ln)) for ln in lines]
    out = "\n".join(lines)
    out = re.sub(r"[ \t]*~{3,}[ \t]*", " ", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def _details_short(r):
    """The table cell: the first of what was found, and where the rest is."""
    t = details_text(r.get("details"))
    one = re.sub(r"\s+", " ", t)
    if len(one) <= SHORT_DETAILS:
        return one
    return one[:SHORT_DETAILS].rsplit(" ", 1)[0] + " ... (in full: What Evaluate-STIG found, below)"


def _portal():
    """plugins/filter/portal_filters.py, by its path (Ansible loads filter files by path: they cannot import each other)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("portal_filters_for_stig",
                                                  os.path.join(os.path.dirname(os.path.abspath(__file__)), "portal_filters.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _who(c):
    """A result's name in the report: the host, or - a host with several STIGs (Windows) - the host and the STIG."""
    return c.get("label") or c["host"]


def _rule_label(it):
    return it.get("v") or it.get("key", "") if not it.get("stigid") else "%s (%s)" % (it.get("v") or it["key"], it["stigid"])


def _title(it, smr):
    return (smr or {}).get("title") or it.get("title") or it.get("key", "")


def _worst(items, sev_map):
    sevs = [sev_map.get(i.get("severity"), "warning") for i in items]
    return next((level for level in ("critical", "warning", "low", "info") if level in sevs), "warning")


def _short_list(items, n=5):
    xs = ["%s %s" % (i.get("v") or i["key"], CAT.get(i.get("severity"), i.get("severity", ""))) for i in items[:n]]
    return ", ".join(xs) + (" and %d more" % (len(items) - n) if len(items) > n else "")


def _plural(n, one, many):
    return one if n == 1 else many


def ignore_set(rules):
    """check_stig_ignore_rules -> the set to match against: SV-257985, V-257985 or SV-257985r1069364_rule -> SV-257985;
    a STIG id (RHEL-09-255045) or a SCAP rule name (sshd_disable_root_login) in lower case. A text: split on commas."""
    if isinstance(rules, str):
        rules = re.split(r"[,\s]+", rules)
    out = set()
    for x in rules or []:
        t = str(x).strip()
        m = RULE_RE.match(t)
        if m:
            out.add("SV-" + m.group(1))
        elif t:
            out.add(t.lower())
    return out


def _ignored(rec, ign):
    if not ign:
        return False
    return (rec["key"] in ign or rec["key"].lower() in ign or (rec.get("stigid") or "").lower() in ign
            or any(s.lower() in ign for s in rec.get("scap") or []))


def check_command(scan, rec):
    """The command that checks this one rule again on the host, as the scan did (its SCAP rule, profile, datastream).
    Evaluate-STIG: none - what it found is the rule's details."""
    ids = rec.get("scap_ids") or []
    ds = (scan or {}).get("datastream") or ""
    if not ids or not ds:
        return ""
    tail = (" --tailoring-file " + scan["tailoring"]) if scan.get("tailoring") else ""
    return "sudo oscap xccdf eval --profile %s%s --rule %s %s" % (scan.get("profile") or "stig", tail, ids[0], ds)


def answers_why(scanner, answers, read="", rules=None):
    """Whether this run gives Evaluate-STIG the answer files from your share (check_stig_evaluate_answers), and when not,
    why - one line for the job output, whatever the settings (rules: the recheck's rules to check again, None = the
    drift report)."""
    if str(scanner) != "evaluate_stig":
        return ("answer files: NOT USED - the scanner is %s (answer files are Evaluate-STIG's: check_stig_scanner: evaluate_stig)"
                % (scanner or "openscap"))
    if not answers:
        return ("answer files: NOT USED - check_stig_evaluate_answers is not set in this run, so Evaluate-STIG uses its own "
                "AnswerFiles folder on each host. To use your share: set it in this template's Variables (or "
                "playbooks/group_vars/all.yml, then sync the project)")
    if read:
        return ("answer files: NOT USED - check_stig_evaluate_read is set (%s): the job reads the checklist Evaluate-STIG "
                "already wrote on its own schedule, with its own answer files, and runs nothing" % read)
    if rules is not None and not len(rules):
        return "answer files: not needed - no rule to check again on any host"
    return "answer files: USED - read from %s, copied to each host for this run (the next tasks say what was read)" % answers


def answers_used(af, recheck=False):
    """What Evaluate-STIG did with the answer files it was given (site_stig_scan: answers.used, the rules whose
    checklist entry names an answer file) -> a line for the report and the job output (recheck: only some rules were
    checked again - none of them answered can be right)."""
    if not af.get("used") and recheck:
        return "none of the rules checked again was answered from them"
    if not af.get("used"):
        return ("NO rule answered from them - check that each file's STIG name matches the host's STIG and its answer "
                "key (DEFAULT, or the host's own) is in it")
    keys = af.get("keys") or []
    return "%d rule%s answered from them%s" % (af["used"], "" if af["used"] == 1 else "s",
                                               (" (answer key%s %s)" % ("" if len(keys) == 1 else "s", ", ".join(keys))) if keys else "")


def win_stig_version_key(ver):
    """Parse an Evaluate-STIG version string ('1.2604.0') into a comparable tuple ((1, 2604)), or () when unknown."""
    s = str(ver or "").strip().lstrip("vV")
    if not re.match(r"^\d+(?:\.\d+)*$", s):
        return ()
    parts = [int(x) for x in s.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def win_stig_pick_evaluate(candidates, evaluate=""):
    """1.148.4: Pick ONE Evaluate-STIG copy (mirrors Select-EvaluateCandidate in roles/win_check_stig/files/win_stig.ps1).
    If evaluate is explicitly set, returns it directly; else deduplicates candidates by script path, picks the newest
    version (tie-breakers: SYSTEM task > scheduled task > newest mtime > path), and lists all other copies as
    'older copy at <path> (<version>) - not used; remove it' (never deleting them)."""
    if evaluate:
        ev = str(evaluate).strip()
        return {"chosen": {"folder": ev, "script": ev, "version": "", "found_by": "win_check_stig_evaluate"}, "older": []}
    by_key = {}
    order = []
    for c in candidates or []:
        if not isinstance(c, dict) or not c.get("script"):
            continue
        k = str(c["script"]).strip().rstrip("\\/").replace("/", "\\").lower()
        if k in by_key:
            prev = by_key[k]
            if c.get("task_system") and not prev.get("task_system"):
                by_key[k] = c
            elif c.get("from_task") and not prev.get("from_task"):
                by_key[k] = c
            continue
        by_key[k] = c
        order.append(k)
    items = [by_key[k] for k in order]
    if not items:
        return {"chosen": None, "older": []}

    def _rank(c):
        vk = win_stig_version_key(c.get("version"))
        ts = 2 if c.get("task_system") else (1 if c.get("from_task") else 0)
        return (1 if vk else 0, vk, ts, int(c.get("mtime") or 0), "")

    best = items[0]
    for c in items[1:]:
        rb, rc = _rank(best), _rank(c)
        if rc[:4] > rb[:4] or (rc[:4] == rb[:4] and str(c["script"]).lower() < str(best["script"]).lower()):
            best = c
    older = []
    for c in items:
        if c["script"] == best["script"]:
            continue
        folder = str(c.get("folder") or os.path.dirname(str(c["script"])))
        ver = str(c.get("version") or "").strip()
        vl = ver or "unknown version"
        older.append({"path": folder, "script": c["script"], "version": ver,
                      "note": "older copy at %s (%s) - not used; remove it" % (folder, vl)})
    return {"chosen": best, "older": older}


def win_stig_acl_decision(folder, before_safety, fix_acl=True, check_mode=False, after_safety=None, safe_to_fix_error=""):
    """1.148.4: Pure-Python mirror of win_stig.ps1's pre-run ACL decision logic for the chosen Evaluate-STIG folder.
    Returns {action: 'run'|'would_fix'|'refuse', run_as_system: bool, fix_attempted: bool, acl_fixed: bool, acl_fix: dict|None, why: str}."""
    b = before_safety or {}
    if b.get("safe"):
        return {"action": "run", "run_as_system": True, "fix_attempted": False, "acl_fixed": False, "acl_fix": None, "why": ""}
    summary = str(b.get("summary") or b.get("error") or b.get("reparse") or b.get("above") or b.get("inside") or "unsafe permissions")
    no_fix = str(b.get("error") or b.get("reparse") or b.get("above") or safe_to_fix_error or "")
    if no_fix:
        return {"action": "refuse", "run_as_system": False, "fix_attempted": False, "acl_fixed": False,
                "acl_fix": {"status": "refused", "folder": folder, "wrong": summary, "changed": "none (%s)" % no_fix},
                "why": "Evaluate-STIG was found, but it is not run as SYSTEM: %s" % summary}
    inside = str(b.get("inside") or summary)
    if not fix_acl:
        return {"action": "refuse", "run_as_system": False, "fix_attempted": False, "acl_fixed": False,
                "acl_fix": {"status": "refused", "folder": folder, "wrong": inside,
                            "changed": "none (win_check_stig_evaluate_fix_acl is false)"},
                "why": "Evaluate-STIG was found, but it is not run as SYSTEM: %s" % inside}
    if check_mode:
        msg = "would fix the permissions of %s" % folder
        return {"action": "would_fix", "run_as_system": False, "fix_attempted": False, "acl_fixed": False,
                "acl_fix": {"status": "would_fix", "folder": folder, "wrong": inside, "changed": msg},
                "why": "%s (Check mode: nothing changed, Evaluate-STIG not run as SYSTEM; %s)" % (msg, inside)}
    a = after_safety if after_safety is not None else {"safe": False, "summary": inside}
    if not a.get("safe"):
        still = str(a.get("summary") or a.get("inside") or a.get("above") or inside)
        return {"action": "refuse", "run_as_system": False, "fix_attempted": True, "acl_fixed": False,
                "acl_fix": {"status": "failed", "folder": folder, "wrong": inside, "still_wrong": still,
                            "changed": "attempted to fix permissions of %s, still unsafe: %s" % (folder, still)},
                "why": "Evaluate-STIG was found, but it is not run as SYSTEM: permissions of %s are still unsafe after fixing (%s)" % (folder, still)}
    return {"action": "run", "run_as_system": True, "fix_attempted": True, "acl_fixed": True,
            "acl_fix": {"status": "fixed", "folder": folder, "wrong": inside,
                        "changed": "owner set to Administrators (S-1-5-32-544); ACL set to SYSTEM (S-1-5-18) Full, "
                                   "Administrators (S-1-5-32-544) Full, Users (S-1-5-32-545) ReadAndExecute, inheritance off (folder and contents)"},
            "why": ""}


def _older_copy_note(item):
    """Format one unused Evaluate-STIG copy entry as 'older copy at <path> (<version>) - not used; remove it'."""
    if isinstance(item, str):
        return item.strip()
    if not isinstance(item, dict):
        return ""
    if item.get("note"):
        return str(item["note"]).strip()
    path = str(item.get("path") or item.get("folder") or item.get("script") or "").strip()
    if not path:
        return ""
    ver = str(item.get("version") or "").strip() or "unknown version"
    return "older copy at %s (%s) - not used; remove it" % (path, ver)


def stig_evaluate_sections(results):
    """1.148.4: Report sections for Windows Evaluate-STIG folder permission fixes/checks and older unused copies.
    Deduplicated per server (a server with multiple STIG checklists appears once)."""
    acl_rows, acl_status = [], []
    copy_rows = []
    seen_acl = set()
    seen_copy = set()
    for c in results or []:
        if not isinstance(c, dict):
            continue
        h = str(c.get("host") or "").strip() or _who(c)
        hk = h.lower()
        af = c.get("acl_fix")
        if isinstance(af, dict) and af.get("folder") and hk not in seen_acl:
            seen_acl.add(hk)
            st = str(af.get("status") or "").lower()
            acl_rows.append([h, str(af.get("folder") or ""), str(af.get("wrong") or ""), str(af.get("changed") or "")])
            acl_status.append("info" if st == "fixed" else "warning")
        for oc in c.get("older_copies") or []:
            note = _older_copy_note(oc)
            if not note:
                continue
            ck = (hk, note.lower())
            if ck not in seen_copy:
                seen_copy.add(ck)
                copy_rows.append([h, note])
    out = []
    if acl_rows:
        out.append({
            "title": "Evaluate-STIG folder permissions",
            "status": "warning" if "warning" in acl_status else "info",
            "columns": ["Server", "Folder", "What was wrong", "What was changed"],
            "rows": acl_rows,
            "row_status": acl_status,
            "text": "Before running Evaluate-STIG as SYSTEM, the job checks that only SYSTEM and Administrators own and can write to the chosen "
                    "Evaluate-STIG folder. With win_check_stig_evaluate_fix_acl: true, it locks down only that folder (never anything outside it) "
                    "and re-verifies; in Check mode it reports what it would fix without changing permissions or running as SYSTEM.",
        })
    if copy_rows:
        out.append({
            "title": "Evaluate-STIG - older copies found (not used)",
            "status": "info",
            "columns": ["Server", "Older copy"],
            "rows": copy_rows,
            "row_status": ["info"] * len(copy_rows),
            "text": "The newest Evaluate-STIG copy found on each server was used; these older copies were not used and never deleted. Remove them to keep one copy per server.",
        })
    return out


def evaluate_note(scan):
    """How Evaluate-STIG ran, past the usual: with answer files copied down for it (check_stig_evaluate_answers); and what
    went wrong that the job worked around: its checklist read although its own schema check rejected it, its checks that
    failed, folder ACL fixes, or unused older copies ('' = nothing)."""
    out = []
    af = scan.get("answers") or {}
    if af:
        out.append("with %d answer file%s from %s" % (af.get("count", 0), "" if af.get("count") == 1 else "s", af.get("source") or "the share"))
        if "used" in af:
            out.append(answers_used(af, bool(scan.get("vulns_asked"))))
    acl_fix = scan.get("acl_fix")
    if isinstance(acl_fix, dict) and acl_fix.get("folder"):
        out.append("permissions of %s: %s (%s)" % (acl_fix.get("folder"), acl_fix.get("changed") or acl_fix.get("status", ""), acl_fix.get("wrong") or ""))
    for oc in scan.get("older_copies") or []:
        note = _older_copy_note(oc)
        if note:
            out.append(note)
    if scan.get("evaluate_rejected"):
        out.append("its checklist failed Evaluate-STIG's own schema check (moved to %s) - read anyway"
                   % os.path.dirname(scan["evaluate_rejected"][0]))
    if scan.get("evaluate_failed"):
        out.append("its checks that failed: %s%s" % (", ".join(scan["evaluate_failed"]),
                                                                   (" - see " + scan["evaluate_log"]) if scan.get("evaluate_log") else ""))
    return "; ".join(out)


def stig_compare(scan, stigman=None, host="", severity=None, statuses=None, stigman_used=False, missing_severity="warning",
                 ignore=None, disagree_severity="none", scanner="openscap", read_max_days=0, today=None):
    """One host: its scan (site_stig_scan's result), its STIG Manager record (site_stigman_read's hosts[host], {}
    when STIG Manager is not used) -> {host, scanned, ..., drift, new, disagree, fixed_open, unreviewed, ignored,
    by_hand, findings, row}."""
    scan = scan or {}
    sm = stigman or {}
    sev_map = dict(DEFAULT_SEVERITY, **(severity or {}))
    ok_status = statuses if statuses is not None else STIGMAN_ACCEPT
    win = scan.get("platform") == "windows"
    # a host with several checklists (Windows: one per STIG, web site or database instance): each is a result of its own,
    # its findings named for it
    each = scan.get("key") or ""
    tag = (":" + each) if each else ""
    say = (scan["label"] + ": ") if scan.get("label") else ""
    ign = ignore_set(ignore)
    out = {"host": host, "scanned": bool(scan.get("scanned")), "why": scan.get("why", ""), "os": scan.get("os", ""),
           "stig_version": scan.get("stig_version", ""), "ssg_version": scan.get("ssg_version", ""),
           "scanner": scan.get("scanner", "OpenSCAP"), "scanner_before": scan.get("scanner_before", ""),
           "evaluate_note": evaluate_note(scan), "label": ("%s - %s" % (host, scan["label"])) if scan.get("label") else "",
           "acl_fix": scan.get("acl_fix"), "older_copies": list(scan.get("older_copies") or []),
           "evaluate_version": scan.get("evaluate_version", ""),
           "answer_files": scan.get("answer_files") or {},      # 1.77.1: the report's Answer files sections
           "key": each, "benchmark": scan.get("benchmark", ""), "platform": scan.get("platform", ""),
           "checklist_time": scan.get("checklist_time", ""), "found_by": scan.get("found_by", ""),
           "profile": scan.get("profile_title") or scan.get("profile", ""), "counts": scan.get("counts") or {},
           "saved": scan.get("saved") or {}, "stigman": {k: sm.get(k, "") for k in ("status", "why", "collection", "asset", "benchmark", "revision", "fqdn_differs")},
           "previous_time": (scan.get("previous") or {}).get("time", ""),
           "drift": [], "new": [], "disagree": [], "fixed_open": [], "unreviewed": [], "fixed": [], "ignored": [], "by_hand": None,
           "findings": []}
    if not out["scanned"] and win:
        # 1.139.0: include checklist tag so multi-checklist hosts keep distinct not-scanned findings
        out["findings"].append({"check": "stig", "id": "stig:not-scanned" + tag, "severity": "warning",
                                "summary": say + "the STIG scan did not run: " + (out["why"] or "unknown reason"),
                                "hint": (("Get-Content -Tail 40 '%s'" % scan["evaluate_log"]) if scan.get("evaluate_log") else
                                         ("Get-Item '%s'" % scan["evaluate"]) if scan.get("evaluate") else
                                         "Get-ChildItem -Path C:\\ -Filter Evaluate-STIG.ps1 -Recurse -Depth 5 -ErrorAction SilentlyContinue"),
                                "note": "Set win_check_stig_evaluate to Evaluate-STIG's folder on the server, or win_check_stig_evaluate_read to "
                                        "read the checklists it already writes, then run the job again for this server (docs/STIG_DRIFT.md)."})
        out["row"] = stig_host_row(out)
        return out
    if not out["scanned"]:
        es = scanner == "evaluate_stig"
        # 1.139.0: include checklist tag so multi-checklist hosts keep distinct not-scanned findings
        out["findings"].append({"check": "stig", "id": "stig:not-scanned" + tag, "severity": "warning",
                                "summary": say + "the STIG scan did not run: " + (out["why"] or "unknown reason"),
                                "hint": (("less " + scan["evaluate_log"]) if scan.get("evaluate_log") else ("ls -l " + (scan.get("evaluate") or "check_stig_evaluate")))
                                if es else "rpm -q openscap-scanner scap-security-guide",
                                "note": ("Check Evaluate-STIG on the host (check_stig_evaluate, check_stig_evaluate_read; pwsh installed), then run "
                                         "the job again for this host (docs/STIG_DRIFT.md).") if es else
                                        ("Install openscap-scanner and scap-security-guide (or check_stig_install: true), then run the job "
                                         "again for this host (docs/STIG_DRIFT.md).")})
        out["row"] = stig_host_row(out)
        return out
    af = scan.get("answers") or {}
    if af and "used" in af and not af["used"]:
        # given, not used: its rules came out as without them (Open, Not Reviewed) - the drift below is not to be trusted
        out["findings"].append({"check": "stig", "id": "stig:answers-unused" + tag, "severity": "warning",
                                "summary": "%sEvaluate-STIG was given %d answer file%s from %s and answered no rule from them"
                                           % (say, af.get("count", 0), "" if af.get("count") == 1 else "s", af.get("source") or "the share"),
                                "hint": "grep -o '<STIGComments Name=\"[^\"]*\"' *.xml   (in the answer files' folder: the STIG each file answers)",
                                "note": "Each answer file names the STIG it answers (STIGComments Name=, as Evaluate-STIG's own "
                                        "--ListSupportedProducts names it) and holds answer keys: DEFAULT, or a key named for the host "
                                        "(check_stig_evaluate_args: --AnswerKey ...). Fix the file on the share, then run the job again."})
    prev_items = (scan.get("previous") or {}).get("items") or {}
    before = scan.get("passed_before")
    if scan.get("history") == "items":     # Windows: the scan before and when each rule last passed are on the items
        prev_items = dict((it["key"], it["prev"]) for it in scan.get("items") or [] if it.get("prev"))
        before = dict((it["key"], it["passed"]) for it in scan.get("items") or [] if it.get("passed"))
    if not isinstance(before, dict):   # from an older site_stig_scan: the last scan's passes only
        before = dict((k, (scan.get("previous") or {}).get("time", "")) for k, v in prev_items.items() if v == "pass")
    found = sm.get("status") == "found"
    reviews = sm.get("reviews") or {} if found else {}
    checked = set()
    for it in scan.get("items") or []:
        key, now = it["key"], it.get("result")
        if now in CHECKED:
            checked.add(key)
        smr = reviews.get(key)
        sm_res = smr["result"] if smr and smr.get("status") in ok_status else None
        rec = dict(it, sm=sm_res, sm_status=(smr or {}).get("status", ""), sm_ts=(smr or {}).get("ts", ""),
                   prev=prev_items.get(key), passed=before.get(key, ""), title=_title(it, smr),
                   stigid=it.get("stigid") or (smr or {}).get("version", ""), level=sev_map.get(it.get("severity"), "warning"))
        rec["check"] = check_command(scan, rec)
        if _ignored(rec, ign):
            if now == "fail":
                out["ignored"].append(rec)
            continue
        if now == "fail" and sm_res in ("pass", "notapplicable"):
            out["drift" if key in before else "disagree"].append(rec)
        elif now == "fail" and key in before and sm_res != "fail":
            out["new"].append(rec)
        if now == "fail" and found and sm_res is None and key.startswith("SV-"):
            out["unreviewed"].append(rec)
        if now == "pass" and sm_res == "fail":
            out["fixed_open"].append(rec)
        elif now == "pass" and rec["prev"] == "fail":
            out["fixed"].append(rec)
    if found:
        out["by_hand"] = len([k for k, r in reviews.items() if r.get("status") in ok_status and k not in checked])
    by_sev = lambda r: (SEV_ORDER.get(r.get("severity"), 3), r["key"])
    for k in ("drift", "new", "disagree", "fixed_open", "unreviewed", "fixed", "ignored"):
        out[k].sort(key=by_sev)
    report = out["saved"].get("report") or ""
    where = (" Every rule, why it failed and its fix: the scan's report on the host, %s." % report) if report else ""
    if not report and out["saved"].get("results") and out["scanner"] == "Evaluate-STIG":
        report = out["saved"]["results"]
        where = " Evaluate-STIG's checklist is kept on the host, %s (STIG Manager imports it)." % report
    again = " To check the first one again on the host:"
    if out["drift"]:
        d = out["drift"]
        cmd = check_command(scan, d[0])
        out["findings"].append({"check": "stig", "id": "stig:drift" + tag, "severity": _worst(d, sev_map),
                                "summary": say + "%d STIG %s STIG Manager has as Not a Finding or Not Applicable %s now: %s" % (
                                    len(d), _plural(len(d), "rule", "rules"), _plural(len(d), "fails", "fail"), _short_list(d)),
                                "hint": cmd or report,
                                "note": "They passed on this host in an earlier scan: the host moved away from its checklist. Fix the host, or - "
                                        "if the change was approved - update the review in STIG Manager (this job never writes to it)."
                                        + where + (again if cmd else "")})
    if out["new"]:
        n = out["new"]
        cmd = check_command(scan, n[0])
        last = max((r.get("passed") or "")[:10] for r in n) or "-"
        out["findings"].append({"check": "stig", "id": "stig:new" + tag, "severity": _worst(n, sev_map),
                                "summary": say + "%d STIG %s passed in an earlier scan (last %s) and %s now: %s" % (
                                    len(n), _plural(len(n), "rule", "rules"), last, _plural(len(n), "fails", "fail"), _short_list(n)),
                                "hint": cmd or report,
                                "note": "Something changed on the host since they passed (the scans are kept on the host, check_stig_dir). "
                                        "STIG Manager has no Not a Finding for them, so they are not drift from the checklist - but they are new."
                                        + where + (again if cmd else "")})
    if out["disagree"] and disagree_severity in ("warning", "critical", "low"):     # low: listed, no card, not amber (1.56.0)
        g = out["disagree"]
        cmd = check_command(scan, g[0])
        out["findings"].append({"check": "stig", "id": "stig:disagree" + tag, "severity": disagree_severity,
                                "summary": say + "%d STIG %s STIG Manager has as Not a Finding or Not Applicable %s failed in every scan of this host: %s" % (
                                    len(g), _plural(len(g), "rule", "rules"), _plural(len(g), "has", "have"), _short_list(g)),
                                "hint": cmd or report,
                                "note": "The host was like this before its first scan, or the scanner checks the rule another way than DISA's check "
                                        "text. Look at each once: fix the host, set the review to Open, or - the scanner is wrong for your site - add "
                                        "the rule to check_stig_ignore_rules." + where + (again if cmd else "")})
    # Windows: a STIG the asset does not have in STIG Manager is not compared, and no finding (every STIG Evaluate-STIG
    # finds is scanned; the site tracks the ones it assigned); the asset not there at all is one finding for the host
    if stigman_used and not found and missing_severity != "none" and not (win and sm.get("status") == "no_stig"):
        out["findings"].append({"check": "stig", "id": "stig:stigman", "severity": missing_severity,
                                "summary": "not compared with STIG Manager: " + (sm.get("why") or "not read"),
                                "hint": "",
                                "note": "Set the asset's name and collection for this host: check_stig_stigman_asset, check_stig_stigman_collection "
                                        "(docs/STIG_DRIFT.md)."
                                        + (" A web site or database checklist is the asset STIG Manager named <host>-<site>-<instance> "
                                           "when it imported it." if (scan.get("site") or scan.get("instance")) else "")})
    # Windows read mode: warn when the checklist read is older than win_check_stig_read_max_days
    ct = str(out.get("checklist_time") or "").strip()
    if ct and read_max_days and int(read_max_days) > 0:
        try:
            cdate = datetime.datetime.strptime(ct[:10], "%Y-%m-%d").date()
            ref = today if isinstance(today, datetime.date) else datetime.datetime.now(datetime.timezone.utc).date()
            age_days = (ref - cdate).days
            if age_days > int(read_max_days):
                out["findings"].append({"check": "stig", "id": "stig:read-stale" + tag, "severity": "warning",
                                        "summary": say + "the checklist read is %d days old (from %s, limit %d days)" % (
                                            age_days, ct[:10], int(read_max_days)),
                                        "hint": "",
                                        "note": "Evaluate-STIG was not run (win_check_stig_evaluate_read): check that its scheduled task "
                                                "is still running, or raise win_check_stig_read_max_days."})
        except ValueError:
            pass
    out["row"] = stig_host_row(out)
    return out


def stig_host_row(c):
    """The every-host table's row and its status."""
    cnt = c.get("counts") or {}
    sm = c.get("stigman") or {}
    if not c.get("scanned"):
        return {"cells": [_who(c), "not scanned: " + c.get("why", "")] + [""] * 10, "status": "warning"}
    if sm.get("status") == "found":
        smtxt = "%s / %s%s" % (sm.get("collection", ""), sm.get("asset", ""), (" (" + sm["revision"] + ")") if sm.get("revision") else "")
    elif sm.get("status"):
        smtxt = "not compared: " + sm.get("why", "")
    else:
        smtxt = "not used"
    status = "critical" if any(f["severity"] == "critical" for f in c["findings"]) else (
        "warning" if any(f["severity"] != "low" for f in c["findings"]) else "ok")      # a Low finding alone: ok
    tool = ("(SSG " + c["ssg_version"] + ")") if c.get("ssg_version") else ("(Evaluate-STIG)" if c.get("scanner") == "Evaluate-STIG" else "")
    if c.get("scanner_before"):
        tool += " - first scan with it, after %s: not compared with the earlier scans" % c["scanner_before"]
    if c.get("evaluate_note"):
        tool += " - " + c["evaluate_note"]
    if c.get("checklist_time"):
        tool += " - its checklist of %s" % c["checklist_time"][:10]
    return {"cells": [_who(c), "%s %s" % (c.get("stig_version", ""), tool),
                      smtxt, str(cnt.get("pass", 0)), str(cnt.get("fail", 0)), str(len(c["drift"])), str(len(c["new"])),
                      str(len(c.get("disagree") or [])), str(len(c["fixed_open"])), "-" if c.get("by_hand") is None else str(c["by_hand"]),
                      str(len(c.get("ignored") or [])), (c.get("saved") or {}).get("report", "") or (c.get("saved") or {}).get("results", "")
                      or "(not kept: dry run)"],
            "status": status}


def _rows(results, key, cols, chips):
    """The rows of one kind from every host, their status (the rule's CAT) and each cell's chip."""
    rows, rs, cs = [], [], []
    for c in results:
        for r in c.get(key) or []:
            rows.append(cols(c, r))
            rs.append(r.get("level") or {"high": "critical"}.get(r.get("severity"), "warning"))
            cs.append(chips(r))
    return rows, rs, cs


def _sm_cell(r):
    return "%s%s" % (SM_WORD.get(r["sm"], r["sm"]), (" (" + r["sm_status"] + ")") if r.get("sm_status") else "")


def _box(label, n, bad, note):
    return {"label": label, "value": n, "status": bad if n else "ok", "note": note}


def stig_cards(results, max_cards=6):
    """Start here: one card per CAT I rule that drifted or fails new (drifted first, then by host) - the rule, its host,
    when it last passed, STIG Manager's review, and the command that checks it again on the host. CAT II and III,
    and the rest, are in the tables -> (cards, how many CAT I rules were left out)."""
    found = []
    for kind, label in (("drift", "Drifted"), ("new", "New fail")):
        for c in sorted(results, key=_who):
            for r in c.get(kind) or []:
                if r.get("severity") == "high":
                    found.append((label, c, r))
    cards = []
    for label, c, r in found[:int(max_cards)]:
        if (c.get("stigman") or {}).get("status") != "found":      # no STIG Manager to point at
            sm, what = "", "Fix the host."
        else:
            sm = ("STIG Manager: %s. " % _sm_cell(r)) if r.get("sm") else "No review in STIG Manager. "
            what = ("Fix the host, or - if the change was approved - update the review in STIG Manager." if label == "Drifted"
                    else "Fix the host, or set the review to Open.")
        cards.append({"status": r.get("level") or "critical", "chip": "CAT I", "meta": label, "title": r["title"],
                      "subject": "%s - %s" % (_who(c), _rule_label(r)),
                      "next": "Passed %s, fails now. %s%s%s" % ((r.get("passed") or "before")[:10], sm, what,
                                                               " To check it again on the host:" if r.get("check") else
                                                               (" What Evaluate-STIG found:" if r.get("details") else "")),
                      "code": r.get("check") or details_text(r.get("details")) or ""})
    return cards, max(len(found) - int(max_cards), 0)


def stig_details_cards(results, list_max=200):
    """What Evaluate-STIG found, in full, for the drifted, new and disagree rules - one card each (the table cells keep
    the first line) -> (cards, how many there were)."""
    found = []
    for kind, label in (("drift", "Drifted"), ("new", "New fail"), ("disagree", "Disagree")):
        for c in sorted(results, key=_who):
            for r in c.get(kind) or []:
                t = details_text(r.get("details"))
                if t:
                    found.append({"status": r.get("level") or "warning", "chip": CAT.get(r.get("severity"), r.get("severity", "")), "meta": label,
                                  "title": r["title"], "subject": "%s - %s" % (_who(c), _rule_label(r)), "code": t})
    return found[:int(list_max)], len(found)


def stig_report_sections(results, list_max=200, portal_url=""):
    """Every host's stig_compare result -> the report's sections: what moved (drift, new fails), where the scan and the
    checklist disagree, what the checklist is behind on, then every host, the rules left out, and the fails STIG
    Manager has no review for. Each table's CAT, scan and STIG Manager cells carry their status (cell_status): the
    report website (atlas) draws them as chips with icons, the emails in their colours. portal_url (1.67.0,
    report_portal_url; the website's copy only): each host's row of "Every host" gets a Recheck link to the site portal
    (workflow 45)."""
    results = [r for r in (results or []) if r]
    sections = []
    cols = ["Host", "STIG rule", "CAT", "Title"]
    drift_rows, drift_rs, drift_cs = _rows(results, "drift", lambda c, r: [
        _who(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], "FAIL", (r.get("passed") or "-")[:10], _sm_cell(r)],
        lambda r: ["", "", r["level"], "", "critical", "", SM_CHIP.get(r["sm"], "")])
    new_rows, new_rs, new_cs = _rows(results, "new", lambda c, r: [
        _who(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], (r.get("passed") or "-")[:10], "FAIL",
        _sm_cell(r) if r.get("sm") else "no review"],
        lambda r: ["", "", r["level"], "", "", "critical", SM_CHIP.get(r.get("sm"), "unknown")])
    dis_rows, dis_rs, dis_cs = _rows(results, "disagree", lambda c, r: [
        _who(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], "FAIL", _sm_cell(r),
        ", ".join(r.get("scap") or []) or _details_short(r)],
        lambda r: ["", "", r["level"], "", "critical", SM_CHIP.get(r["sm"], ""), ""])
    fo_rows, fo_rs, fo_cs = _rows(results, "fixed_open", lambda c, r: [
        _who(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], "pass",
        "Open (%s%s)" % (r.get("sm_status") or "-", (", " + r["sm_ts"][:10]) if r.get("sm_ts") else "")],
        lambda r: ["", "", r["level"], "", "ok", "warning"])
    ig_rows, ig_rs, ig_cs = _rows(results, "ignored", lambda c, r: [
        _who(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], "FAIL",
        _sm_cell(r) if r.get("sm") else "no review"],
        lambda r: ["", "", r["level"], "", "critical", SM_CHIP.get(r.get("sm"), "unknown")])
    un_rows, un_rs, un_cs = _rows(results, "unreviewed", lambda c, r: [
        _who(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], "FAIL"],
        lambda r: ["", "", r["level"], "", "critical"])
    dsev = [f["severity"] for c in results for f in c.get("findings") or [] if f["id"] == "stig:disagree"]
    disagree_low = bool(dsev) and all(x == "low" for x in dsev)        # check_stig_disagree_severity: low (1.56.0)
    disagree_found = bool(dsev) and not disagree_low
    not_scanned = [c for c in results if not c.get("scanned")]
    worst = lambda rs: "critical" if "critical" in rs else "warning"
    boxes = [_box("Drifted", len(drift_rows), worst(drift_rs), "passed before, now fails its Not a Finding"),
             _box("New fails", len(new_rows), worst(new_rs), "passed in an earlier scan"),
             _box("Disagree", len(dis_rows), "warning" if disagree_found else "low" if disagree_low else "info",
                  ("Low - " if disagree_low else "") + "never passed here, Not a Finding: look once"),
             _box("Fixed, still Open", len(fo_rows), "low", "Low - update STIG Manager"),        # 1.56.0: info -> low
             _box("Not scanned", len(not_scanned), "warning", "no result for these hosts")]
    if drift_rows:
        sections.append({"title": "1. Drifted - the host fails what STIG Manager has as Not a Finding", "columns": cols + ["Scan now", "Last passed", "STIG Manager"],
                         "rows": drift_rows, "row_status": drift_rs, "cell_status": drift_cs, "status": worst(drift_rs),
                         "text": "These rules passed on the host in an earlier scan and fail now, and the checklist has them as Not a Finding: the host "
                                 "moved away from its checklist. Fix the host, or - if the change was approved - update the review in STIG Manager "
                                 "(this job never writes to it). They stay here every run until one of the two is done. CAT I is critical, CAT II "
                                 "and III a warning (check_stig_severity)."})
    if new_rows:
        sections.append({"title": "2. New fails - passed in an earlier scan", "columns": cols + ["Last passed", "Scan now", "STIG Manager"],
                         "rows": new_rows, "row_status": new_rs, "cell_status": new_cs, "status": worst(new_rs),
                         "text": "Something changed on the host since these passed (the scans are kept on the host, check_stig_dir). STIG Manager "
                                 "has no Not a Finding for them, so they are not drift from the checklist - but they are new. Once the review is "
                                 "Open, they leave this table."})
    if dis_rows:
        sections.append({"title": "3. The scan and the checklist disagree - look at each once", "columns": cols + ["Scan now", "STIG Manager", "The scan's check"],
                         "rows": dis_rows, "row_status": dis_rs if disagree_found else ["low" if disagree_low else "info"] * len(dis_rows),
                         "cell_status": dis_cs, "status": worst(dis_rs) if disagree_found else "low" if disagree_low else "info",
                         "text": "The checklist has these as Not a Finding, and they have failed in every scan of the host: nothing moved that "
                                 "this job saw. Either the host was like this before its first scan, or the scanner checks the rule another way "
                                 "than DISA's check text (OpenSCAP's check, or what Evaluate-STIG found, is the last column; the scan's report "
                                 "on the host shows more). For each: fix the host, set the review to Open, or - the scanner is wrong for your "
                                 "site - add the rule to check_stig_ignore_rules. "
                                 + ("They are findings here (check_stig_disagree_severity)." if disagree_found
                                    else "They are Low findings here: listed, nothing fails (check_stig_disagree_severity: low)." if disagree_low
                                    else "Report only (check_stig_disagree_severity: warning makes them findings).")})
    if fo_rows:
        # 1.56.0: Low (was info) - the checklist is behind, the host is fine
        sections.append({"title": "4. Fixed on the host, still Open in STIG Manager - the checklist is behind", "columns": cols + ["Scan now", "STIG Manager"],
                         "rows": fo_rows, "row_status": ["low"] * len(fo_rows), "cell_status": fo_cs, "status": "low",
                         "text": "Low - no finding: the host passes. Update these reviews in STIG Manager (and close their POA&M items)."})
    if not (drift_rows or new_rows) and results:
        gone = (" %d host%s could not be scanned (below)." % (len(not_scanned), "" if len(not_scanned) == 1 else "s") if not_scanned else "")
        if dis_rows:
            # not "every host passes": the scan fails rules the checklist has as Not a Finding - they never passed here, so not drift
            hosts = len(set(c["host"] for c in results if c.get("disagree")))
            line = ("No drift: nothing that passed in an earlier scan fails now. But the scan fails %d STIG rule%s STIG Manager has as Not a "
                    "Finding or Not Applicable, on %d host%s (3. The scan and the checklist disagree): not drift, because %s never "
                    "passed in a scan here - the host's first scan, or its first with this scanner. "
                    % (len(dis_rows), "" if len(dis_rows) == 1 else "s", hosts, "" if hosts == 1 else "s",
                       "it has" if len(dis_rows) == 1 else "they have")
                    + ("They are findings (check_stig_disagree_severity)." if disagree_found
                       else "They are Low findings: listed, nothing fails (check_stig_disagree_severity: low)." if disagree_low
                       else "Report only: check_stig_disagree_severity: warning (or critical) makes them findings that fail the job."))
            sections.append({"title": "No drift - but the scan and the checklist disagree",
                             "status": "warning" if disagree_found else "low" if disagree_low else "info",
                             "lines": [line + gone]})
        else:
            sections.append({"title": "No drift", "status": "ok",
                             "lines": ["Every host scanned passes what STIG Manager has as Not a Finding and passed before, and nothing that passed "
                                       "in an earlier scan fails now." + gone]})
    for s in sections:
        s["top"] = True
    if sections:
        sections[0]["boxes"] = boxes
        cards, more = stig_cards(results)
        sections[0]["start_here"] = cards
        sections[0]["start_here_text"] = ("The CAT I rules that moved: drifted from the checklist, or failing since they passed. CAT II and III "
                                          "are in the tables below%s." % (", with %d more CAT I" % more if more else ""))
    order = {"critical": 0, "warning": 1, "low": 2, "info": 3, "ok": 4}
    hosts = sorted(results, key=lambda c: (order.get(c["row"]["status"], 4), _who(c)))
    hrs = [c["row"]["status"] for c in hosts]
    sections.append({"title": "Every host - the scan, STIG Manager, the counts", "status": "critical" if "critical" in hrs else ("warning" if "warning" in hrs else "ok"),
                     "columns": ["Host", "STIG (scan)", "STIG Manager (collection / asset)", "Pass", "Fail", "Drifted", "New", "Disagree",
                                 "Fixed, open", "By hand", "Left out", "The report on the host"],
                     "rows": [c["row"]["cells"] for c in hosts], "row_status": hrs,
                     "text": "Pass and Fail count STIG rules (several SCAP checks of one rule count once, one SCAP check of several rules "
                             "counts for each); the rest are not applicable or not checked automatically. By hand: the rules the checklist "
                             "has a review of that the scan gives no result for - DISA's manual checks (Evaluate-STIG: Not Reviewed), never "
                             "compared by this job. Left out: fails of the rules in check_stig_ignore_rules. Each scan's report (OpenSCAP), "
                             "results or checklist (Evaluate-STIG) and summary stay on the host."})
    if portal_url:          # no room for a 14th column at 800 px: each host's name opens its Recheck
        pf = _portal()
        pf.add_cell_links(sections[-1], 0, [pf.portal_link(portal_url, "stig_recheck", {"target": c["host"]}) for c in hosts],
                          "Recheck this host: opens the site portal, you check and press Run there",
                          "A host's name opens the site portal's Recheck for it.")
    full = stig_details_cards(results, list_max)
    if full[0]:
        sections.append({"title": "What Evaluate-STIG found - in full", "status": "info", "cards": full[0],
                         "text": "For each rule above that drifted, fails new or disagrees with the checklist: what Evaluate-STIG found on the "
                                 "host, as it wrote it in the checklist (its own header and separators left out)."
                                 + (" The first %d of %d (check_stig_list_max); the rest are in the checklist kept on the host."
                                    % (list_max, full[1]) if full[1] > list_max else "")})
    if ig_rows:
        sections.append({"title": "Left out on purpose - check_stig_ignore_rules", "columns": cols + ["Scan now", "STIG Manager"],
                         "rows": ig_rows[:list_max], "row_status": ["info"] * len(ig_rows[:list_max]), "cell_status": ig_cs[:list_max], "status": "info",
                         "text": "Never a finding: the scan fails these, and check_stig_ignore_rules says the scanner is known to get them "
                                 "wrong here. Take a rule off the list when its check is fixed (a newer scap-security-guide or Evaluate-STIG)."
                                 + (" The first %d of %d (check_stig_list_max)." % (list_max, len(ig_rows)) if len(ig_rows) > list_max else "")})
    if un_rows:
        sections.append({"title": "Fails STIG Manager has no review for", "columns": cols + ["Scan now"], "rows": un_rows[:list_max],
                         "row_status": ["info"] * len(un_rows[:list_max]), "cell_status": un_cs[:list_max], "status": "info",
                         "text": "Report only: the checklist has no result for these rules yet (a rule new in the scan's STIG release, too)."
                                 + (" The first %d of %d (check_stig_list_max)." % (list_max, len(un_rows)) if len(un_rows) > list_max else "")})
    sections.extend(stig_evaluate_sections(results))
    return sections


def stig_lines(c):
    """One host's result in plain lines, for the job's output."""
    if not c.get("scanned"):
        out = ["%s: NOT SCANNED - %s" % (_who(c), c.get("why", ""))]
        if c.get("evaluate_note"):
            out.append("  Evaluate-STIG: " + c["evaluate_note"])
        return out
    cnt = c.get("counts") or {}
    sm = c.get("stigman") or {}
    out = ["%s: %s %s - %d pass, %d fail; drifted %d, new %d, fixed but open %d; STIG Manager: %s; disagree %d, by hand %s, left out %d" % (
        _who(c), c.get("profile", ""), c.get("stig_version", ""), cnt.get("pass", 0), cnt.get("fail", 0), len(c["drift"]), len(c["new"]),
        len(c["fixed_open"]), ("%s / %s%s" % (sm.get("collection"), sm.get("asset"), (" (" + sm["revision"] + ")") if sm.get("revision") else ""))
        if sm.get("status") == "found" else (sm.get("why") or "not used"), len(c.get("disagree") or []),
        "-" if c.get("by_hand") is None else c["by_hand"], len(c.get("ignored") or []))]
    if c.get("evaluate_note"):
        out.append("  Evaluate-STIG: " + c["evaluate_note"])
    if c.get("checklist_time"):
        out.append("  its checklist of %s, read (Evaluate-STIG was not run)" % c["checklist_time"][:10])
    for r in c["drift"]:
        out.append("  DRIFT %s %s %s - STIG Manager: %s" % (_rule_label(r), CAT.get(r.get("severity"), ""), r["title"][:90], SM_WORD.get(r["sm"], r["sm"])))
    for r in c["new"]:
        out.append("  NEW   %s %s %s" % (_rule_label(r), CAT.get(r.get("severity"), ""), r["title"][:90]))
    for r in c.get("disagree") or []:
        # OpenSCAP: its check's name; Evaluate-STIG has none - the start of what it found
        found = re.sub(r"\s+", " ", details_text(r.get("details")))
        why = ("the scan's check: " + ", ".join(r["scap"])) if r.get("scap") else \
            ("Evaluate-STIG found: " + (found[:160].rsplit(" ", 1)[0] + " ..." if len(found) > 160 else found)) if found else "the scan: Open"
        out.append("  DISAGREE %s %s %s - STIG Manager: %s; %s" % (
            _rule_label(r), CAT.get(r.get("severity"), ""), r["title"][:90], SM_WORD.get(r["sm"], r["sm"]), why))
    if (c.get("saved") or {}).get("report"):
        out.append("  report on the host: " + c["saved"]["report"])
    elif not c.get("saved"):
        out.append("  nothing kept on the host (not kept: dry run)")
    return out


def stig_findings(results):
    """One host's findings from its results (Windows: one per checklist): each finding once; "not compared with STIG
    Manager" only when none of the host's checklists was (a web site's asset can be missing while the host's is there)."""
    results = [r for r in (results or []) if r]
    compared = any((r.get("stigman") or {}).get("status") in ("found", "no_stig") for r in results)
    out, seen = [], set()
    for r in results:
        for f in r.get("findings") or []:
            if f["id"] in seen or (compared and f["id"] == "stig:stigman"):
                continue
            seen.add(f["id"])
            out.append(f)
    return out


# ---- The STIG recheck (playbooks/stig_recheck.yml, win_stig_recheck.yml) ----------------------------------------------
# What STIG Manager has Open or Not Reviewed for a host, checked again on the host (only those rules) - nothing kept with
# the drift report's scans:
#   fixed        Open in STIG Manager, the host passes now: set the review to Not a Finding
#   now_na       Open in STIG Manager, Not Applicable now: set it to Not Applicable
#   still_open   Open in STIG Manager, the host still fails it: the review is right
#   answered     Not Reviewed in STIG Manager (no review, or not counted - rejected): the scan has an answer to set
#   by_hand      the scan gave no answer (a manual check, or not in its checklist): a person reviews it
RECHECK_WHICH = ("open", "not_reviewed")


def _as_new(sm):
    """A host with no asset that workflow 37 is to create (site_stigman_read: not_found with create and rules) -> the
    checklist it will have: every rule of the collection's revision, no review; None otherwise."""
    sm = sm or {}
    c = sm.get("create") or {}
    if sm.get("status") != "not_found" or not c or not sm.get("rules"):
        return None
    return {"status": "found", "why": "", "collection": c.get("collection", ""), "collectionId": c.get("collectionId", ""),
            "asset": c.get("name", ""), "assetId": "", "benchmark": c.get("benchmark", ""), "revision": c.get("revision", ""),
            "reviews": {}, "earlier": {}, "rules": sm["rules"], "create": c}


def _sm_checklists(sm):
    """site_stigman_read's answer for a host -> its checklists (Linux: the host's one; Windows, every: true: each STIG of
    the asset and of its web site and database assets)."""
    sm = sm or {}
    if sm.get("status") != "found":
        return []
    return list(sm["checklists"]) if "checklists" in sm else [sm]


def recheck_asked(smc, statuses=None, which=None):
    """One checklist in STIG Manager -> the rules to check again: {SV id: (open | not_reviewed, its review or None)}. Open: a
    review that counts (check_stig_stigman_statuses) of Open; Not Reviewed: a rule of the STIG revision with no review that
    counts, or one of Not Reviewed. 1.69.1, person (with check_stig_update_refresh): a review of Not a Finding or Not
    Applicable that counts, whose comment has our line of Open - a person changed it after our last write; the scan's
    answer is read for it, never written (the report lists it when the scan still says Open)."""
    ok = statuses if statuses is not None else STIGMAN_ACCEPT
    which = list(which) if which is not None else list(RECHECK_WHICH)
    reviews = smc.get("reviews") or {}
    rules = smc.get("rules")
    out = {}
    for k in sorted(rules.keys() if rules else reviews.keys()):
        r = reviews.get(k)
        # 1.69.1c (Codex P1): the person rule first, on the review as it is - whatever its status, so one that does not
        # count (check_stig_stigman_statuses: [accepted], a person's saved Not a Finding) is never taken for Not Reviewed
        # and planned Open over the person's answer
        if r and r.get("result") in ("pass", "notapplicable") and r.get("ours_said") == "fail":
            if "person" in which:
                out[k] = ("person", r)
            continue
        counted = r if r and r.get("status") in ok else None
        if counted and counted.get("result") == "fail":
            if "open" in which:
                out[k] = ("open", counted)
        elif not counted or counted.get("result") in ("notchecked", ""):
            if "not_reviewed" in which:
                out[k] = ("not_reviewed", r)
    return out


def stig_recheck_vulns(sm, statuses=None, which=None):
    """A host's answer from STIG Manager -> the STIG rules to check again on it (V-257985 ...), every checklist's."""
    out = set()
    new = _as_new(sm)
    if new:                     # a new asset: every rule (the scan runs in full)
        sm, which = new, ["not_reviewed"]
    for smc in _sm_checklists(sm):
        rules = smc.get("rules") or {}
        for k in recheck_asked(smc, statuses, which):
            out.add((rules.get(k) or {}).get("v") or ("V-" + k[3:]))
    return sorted(out)


def stig_only_rules(vulns, rules=None):
    """The rules to check again, only those of rules when it names any (1.67.0, check_stig_recheck_rules: the site
    portal's "fix one rule" rechecks that rule alone). A rule named V-257985, SV-257985 or SV-257985r925318_rule."""
    want = set()
    for r in rules or []:
        m = re.search(r"V-(\d+)", str(r).upper())
        if m:
            want.add("V-" + m.group(1))
    if not rules:
        return list(vulns or [])
    return [v for v in vulns or [] if str(v).upper() in want]


def _vnum(x):
    """V-257985, SV-257985, SV-257985r925318_rule -> 257985 ('' when it has no number)."""
    m = re.search(r"V-(\d+)", str(x or "").upper())
    return m.group(1) if m else ""


def stig_only_sm(sm, rules=None):
    """1.68.0 (Codex P1): a host's answer from STIG Manager with only the rules of check_stig_recheck_rules, when it names
    any - in every checklist (its rules, reviews and earlier reviews) and in a new asset's rules. What is compared with the
    scan (stig_recheck) and so what the plan writes (stig_update_plan) is then that rule alone, on every scanner path: a
    scan that read more (Evaluate-STIG without -SelectVuln, a full scan, a full checklist already there) adds nothing. The
    site portal's "fix one rule" (workflow 47) writes its rule's review only. No rules named: the answer as it is."""
    want = set(n for n in (_vnum(r) for r in rules or []) if n)
    if not rules:
        return sm
    if not isinstance(sm, dict):
        return sm

    def one(c):
        if not isinstance(c, dict):
            return c
        rm = c.get("rules") if isinstance(c.get("rules"), dict) else {}

        def keep(k):
            info = rm.get(k)
            return _vnum(k) in want or (isinstance(info, dict) and _vnum(info.get("v")) in want)
        out = dict(c)
        for key in ("rules", "reviews", "earlier"):
            if isinstance(c.get(key), dict):
                out[key] = dict((k, v) for k, v in c[key].items() if keep(k))
        return out
    out = one(sm)
    if isinstance(sm.get("checklists"), list):
        out["checklists"] = [one(c) for c in sm["checklists"]]
    return out


def _scan_for(smc, scans):
    """The scan's checklist of a checklist in STIG Manager: the same STIG, the same web site or database instance (Linux:
    the one scan); else the only one of that STIG."""
    scans = [s for s in scans or [] if s and s.get("scanned")]
    if "checklists" not in smc and len(scans) == 1 and not scans[0].get("key"):
        return scans[0]
    b = (smc.get("benchmark") or "").lower()
    same = [s for s in scans if (s.get("benchmark") or "").lower() == b]
    for s in same:
        if (s.get("site") or "") == (smc.get("site") or "") and (s.get("instance") or "") == (smc.get("instance") or ""):
            return s
    return same[0] if len(same) == 1 else None


def _rev_key(rev):
    """'V2R10' -> (2, 10); None when it is not one."""
    m = re.search(r"V(\d+)R(\d+)", (rev or "").upper())
    return (int(m.group(1)), int(m.group(2))) if m else None


def other_revision(scan_rev, sm_rev):
    """The scan's STIG revision and STIG Manager's differ (both known)."""
    a, b = _rev_key(scan_rev), _rev_key(sm_rev)
    return bool(a and b and a != b)


RULE_REV = re.compile(r"SV-\d+r\d+")


def rule_changed(scan_rule, sm_rule, other):
    """The scan checked another version of the rule than the one STIG Manager reviews: their rule ids differ
    (SV-230223r1017xxx_rule - DISA gives a rule a new one when it changes it; STIG Manager keeps a review of each
    apart). Without both ids: the revisions differ (other). Such an answer is to another check - never written."""
    a, b = RULE_REV.match(scan_rule or ""), RULE_REV.match(sm_rule or "")
    if a and b:
        return a.group(0) != b.group(0)
    return bool(other)


def _recheck_how(scan):
    if scan.get("checklist_time"):
        return "its checklist of %s, read (Evaluate-STIG was not run)" % scan["checklist_time"][:10]
    if scan.get("select_note"):
        return "in full - " + scan["select_note"]
    if scan.get("selected"):
        return "only these rules" + (" (-SelectVuln)" if scan.get("scanner") == "Evaluate-STIG" else " (--rule)")
    if scan.get("vulns_asked"):
        return "in full - this Evaluate-STIG has no -SelectVuln"
    return ""


def _recheck_result(host, smc, sm, scan, asked, ign, sev_map, label, carry=False, statuses=None):
    rules = smc.get("rules") or {}
    col_name = smc.get("collection") or sm.get("collection", "")
    col_id = str(smc.get("collectionId") or sm.get("collectionId") or "")
    asset_name = smc.get("asset", "") or sm.get("asset", "")
    asset_id = str(smc.get("assetId") or sm.get("assetId") or "")
    out = {"host": host, "label": ("%s - %s" % (host, label)) if label else "", "benchmark": smc.get("benchmark", ""),
           "scanned": bool(scan and scan.get("scanned")), "why": (scan or {}).get("why", ""),
           "scanner": (scan or {}).get("scanner", ""), "stig_version": (scan or {}).get("stig_version", ""),
           "how": _recheck_how(scan or {}), "evaluate_note": evaluate_note(scan or {}), "saved": (scan or {}).get("saved") or {},
           "acl_fix": (scan or {}).get("acl_fix"), "older_copies": list((scan or {}).get("older_copies") or []),
           "evaluate_version": (scan or {}).get("evaluate_version", ""),
           "answer_files": (scan or {}).get("answer_files") or {},      # 1.77.1
           "stigman": {"status": sm.get("status", ""), "why": sm.get("why", ""), "collection": col_name,
                       "collectionId": col_id, "asset": asset_name, "revision": smc.get("revision", ""),
                       "fqdn_differs": sm.get("fqdn_differs", "")},
           # what a write needs (playbooks/stigman_update.yml): the collection's and the asset's ids, when the scan answered
           "collectionId": col_id, "assetId": asset_id,
           "scan_time": (scan or {}).get("checklist_time") or (scan or {}).get("time") or "",
           "asked_open": len([1 for w, _ in asked.values() if w == "open"]),
           "asked_not_reviewed": len([1 for w, _ in asked.values() if w == "not_reviewed"]),
           "fixed": [], "now_na": [], "still_open": [], "answered": [], "by_hand": [], "ignored": [], "held": [], "carried": [],
           "person": [], "findings": []}
    items = dict((it["key"], it) for it in (scan or {}).get("items") or [])
    # the scan of another STIG revision than STIG Manager's (V2R8 / V2R9): an answer to a rule that changed between
    # them is to the old check - said, never written (rule_changed); the rules that did not change are as before
    sm_rev = smc.get("revision", "")
    other = other_revision(out["stig_version"], sm_rev)
    out["revision_other"] = ("scanned with %s, STIG Manager has %s" % (out["stig_version"], sm_rev)) if other and out["scanned"] else ""
    earlier = smc.get("earlier") or {}
    counts = statuses if statuses is not None else STIGMAN_ACCEPT
    # not rechecked: its rules are counted (asked), not sorted
    for k, (what, r) in sorted(asked.items()) if out["scanned"] else []:
        info = rules.get(k) or {}
        it = items.get(k) or {}
        sev = info.get("severity") or (r or {}).get("severity") or it.get("severity") or ""
        now = it.get("result") if it else None
        rec = {"key": k, "v": info.get("v") or it.get("v") or ("V-" + k[3:]), "stigid": info.get("version") or (r or {}).get("version") or it.get("stigid", ""),
               "severity": sev, "title": info.get("title") or (r or {}).get("title") or it.get("title") or k, "asked": what,
               "sm": (r or {}).get("result", ""), "sm_status": (r or {}).get("status", ""), "sm_ts": (r or {}).get("ts", ""),
               "sm_comment": bool((r or {}).get("comment")), "sm_revision": sm_rev,
               # 1.69.1: our line in the review's comment (an earlier run's), and the result it gave
               "sm_ours": (r or {}).get("ours") or "", "sm_ours_said": (r or {}).get("ours_said") or "",
               # 1.69.1: why it is never written (RA, Risk Acceptance, POAM, POA&M in its detail or comment), or ''
               "sm_protect": (r or {}).get("protect") or "",
               # a review of the rule in an earlier revision, whose check changed since (STIG Manager keeps it there)
               "sm_earlier": dict((x, (earlier.get(k) or {}).get(x, "")) for x in ("result", "status", "revision")) if earlier.get(k) else {},
               # the review's own rule (it may be of an earlier revision: STIG Manager keeps one review for both), else the asset's
               "rule_id": (r or {}).get("rule") or info.get("rule") or "",
               "now": now or "", "details": it.get("details", ""), "scap": it.get("scap") or [], "level": sev_map.get(sev, "warning")}
        if what == "person":
            # 1.69.1: we wrote it Open, a person set it to Not a Finding / Not Applicable since: never written - listed when
            # the scan still says Open (a false Open, or the person's answer is wrong); the scan agreeing says nothing
            if now == "fail" and not _ignored(rec, ign):
                out["person"].append(rec)
        elif _ignored(rec, ign):
            out["ignored"].append(rec)
        elif (now in ("pass", "notapplicable") or (what == "not_reviewed" and now in CHECKED)) and \
                rule_changed(it.get("rule"), info.get("rule") or (r or {}).get("rule"), other):
            rec["changed"] = True
            rec["no_answer"] = "%s - the scan says %s, not written (update the scan's STIG to %s, or review it)" % (
                "the rule changed - the scan checked %s, STIG Manager has %s" % (it.get("rule"), info.get("rule")) if
                RULE_REV.match(it.get("rule") or "") and RULE_REV.match(info.get("rule") or "") else
                "scanned with %s, STIG Manager has %s" % (out["stig_version"], sm_rev),
                SCAN_WORD.get(now, now), sm_rev or "STIG Manager's revision")
            e = rec["sm_earlier"]
            # check_stig_recheck_carry_forward (0.69.0, opt-in): an earlier revision's counted Not a Finding / Not
            # Applicable that the old scan agrees with is written to the rule of the revision in use, said so
            if carry and what == "not_reviewed" and now in ("pass", "notapplicable") and e.get("result") == now and e.get("status") in counts:
                rec["carried_from"] = e.get("revision") or "an earlier revision"
                out["carried"].append(rec)
            else:
                out["held"].append(rec)
        elif what == "open" and now == "pass":
            out["fixed"].append(rec)
        elif what == "open" and now == "notapplicable":
            out["now_na"].append(rec)
        elif what == "open" and now == "fail":
            out["still_open"].append(rec)
        elif what == "not_reviewed" and now in CHECKED:
            out["answered"].append(rec)
        else:
            if it:
                rec["no_answer"] = "Not Reviewed by the scan"
            elif out["scanner"] == "OpenSCAP":
                rec["no_answer"] = "no SCAP check for it (a manual check)"
            else:
                rec["no_answer"] = "not in the scan's checklist (another STIG revision?)"
            out["by_hand"].append(rec)
    by_sev = lambda r: (SEV_ORDER.get(r.get("severity"), 3), r["key"])
    for k in ("fixed", "now_na", "still_open", "answered", "by_hand", "ignored", "held", "carried", "person"):
        out[k].sort(key=by_sev)
    # held back (0.69.0: a list and a tile of their own, not Manual review - they need a newer scan, not a person): said in
    # the every-host row (a warning), the job's lines and the report - not a finding: the check's job fails only to ask
    # for the approval (workflow 37), and these ask nothing of it
    out["changed"] = len(out["held"])
    return out


def stig_recheck(sm, scans, host="", statuses=None, ignore=None, which=None, severity=None, stigman_used=True, carry_forward=False,
                 new_by_import=False):
    """One host: its answer from STIG Manager (site_stigman_read: rules: true, or every: true on Windows) and its recheck
    scan (site_stig_scan with vulns - or win_facts.stig's scans) -> one result per checklist in STIG Manager:
    {host, label, scanned, how, stigman, asked_open, asked_not_reviewed, fixed, now_na, still_open, answered, by_hand,
    ignored, findings, row}. No finding for what was found: the report says what to update in STIG Manager; a host that
    could not be rechecked is a warning."""
    sm = sm or {}
    new = _as_new(sm)
    if new:                     # no asset: workflow 37 creates it once approved - every rule is Not Reviewed in it
        sm, which = new, ["not_reviewed"]
    sev_map = dict(DEFAULT_SEVERITY, **(severity or {}))
    ign = ignore_set(ignore)
    scans = [s for s in (scans or []) if s]
    win = any(s.get("platform") == "windows" for s in scans)
    empty = {"fixed": [], "now_na": [], "still_open": [], "answered": [], "by_hand": [], "ignored": [], "held": [], "carried": [], "person": [], "asked_open": 0,
             "asked_not_reviewed": 0, "how": "", "evaluate_note": "", "saved": {}, "scanner": "", "stig_version": "", "label": "", "benchmark": ""}
    if sm.get("status") == "not_found" and new_by_import:
        # 1.83.0 (the STIG drift scan, check_stig_update_new_by_import): no asset - scanned in full and planned as a new
        # asset by the checklist import's planner (tasks/full_scan.yml, full_plan.yml): its own report, not a warning here
        out = dict(empty, host=host, scanned=True, why="", new_import=True,
                   stigman={"status": "not_found", "why": sm.get("why", ""), "collection": "", "asset": "", "revision": ""}, findings=[])
        out["row"] = stig_recheck_row(out)
        return [out]
    if sm.get("status") != "found":
        why = sm.get("why") or ("STIG Manager is not set (check_stig_stigman_api)" if not stigman_used else "not read")
        out = dict(empty, host=host, scanned=False, why="nothing to recheck: " + why,
                   stigman={"status": sm.get("status", ""), "why": why, "collection": "", "asset": "", "revision": ""},
                   findings=[{"check": "stig", "id": "stig:stigman", "severity": "warning",
                              "summary": "not rechecked - what to recheck is read from STIG Manager: " + why, "hint": "",
                              "note": "Set the asset's name and collection for this host: check_stig_stigman_asset, check_stig_stigman_collection "
                                      "(docs/STIG_DRIFT.md, The STIG recheck)."}])
        out["row"] = stig_recheck_row(out)
        return [out]
    results = []
    lists = _sm_checklists(sm)
    asked_any = False
    for smc in lists:
        asked = recheck_asked(smc, statuses, which)
        if not asked:
            continue
        asked_any = True
        scan = _scan_for(smc, scans)
        label = ""
        if win:
            label = (scan or {}).get("label") or smc.get("benchmark", "")
            if not scan and (smc.get("site") or smc.get("instance")):
                label += " - " + " / ".join(x for x in (smc.get("site"), smc.get("instance")) if x)
        r = _recheck_result(host, smc, sm, scan, asked, ign, sev_map, label, bool(carry_forward), statuses)
        if new:
            r["create"] = dict(new["create"], host=host)
            r["stigman"]["status"] = "new"
            r["how"] = "in full - a new asset"
        if not scan:
            failed = next((s for s in scans if not s.get("scanned")), None)
            if failed:
                r["acl_fix"] = failed.get("acl_fix")
                r["older_copies"] = list(failed.get("older_copies") or [])
                r["evaluate_version"] = failed.get("evaluate_version", "")
                r["evaluate_note"] = evaluate_note(failed)
            r["why"] = (failed or {}).get("why") or (
                "Evaluate-STIG wrote no checklist of %s%s (it may not apply to this server, or win_check_stig_evaluate_select / "
                "_exclude left it out)" % (smc.get("benchmark", ""), (" for " + smc["site"]) if smc.get("site") else "")
                if scans else "the scan gave no result")
        results.append(r)
    if not asked_any:
        out = dict(empty, host=host, scanned=True, why="",
                   stigman={"status": "found", "why": "", "collection": sm.get("collection", ""), "asset": sm.get("asset", ""),
                            "revision": sm.get("revision", ""), "fqdn_differs": sm.get("fqdn_differs", "")}, findings=[], nothing=True)
        out["row"] = stig_recheck_row(out)
        return [out]
    failed = [s for s in scans if not s.get("scanned")]
    if failed or not scans:
        s = failed[0] if failed else {}
        why = s.get("why") or "the scan gave no result"
        if win:
            hint = (("Get-Content -Tail 40 '%s'" % s["evaluate_log"]) if s.get("evaluate_log") else ("Get-Item '%s'" % s["evaluate"]) if s.get("evaluate")
                    else "Get-ChildItem -Path C:\\ -Filter Evaluate-STIG.ps1 -Recurse -Depth 5 -ErrorAction SilentlyContinue")
        else:
            hint = ("less " + s["evaluate_log"]) if s.get("evaluate_log") else ""
        results[0]["findings"].append({"check": "stig", "id": "stig:not-scanned", "severity": "warning",
                                       "summary": "the STIG recheck did not run: " + why, "hint": hint,
                                       "note": "The same settings as the STIG drift report (docs/STIG_DRIFT.md): Evaluate-STIG or OpenSCAP on the host."})
    for r in results:
        r["row"] = stig_recheck_row(r)
    return results


def stig_recheck_row(c):
    """The every-host table's row of the recheck and its status."""
    sm = c.get("stigman") or {}
    smtxt = ("%s / %s%s" % (sm.get("collection", ""), sm.get("asset", ""), (" (" + sm["revision"] + ")") if sm.get("revision") else "")
             if sm.get("status") in ("found", "new") else "not read: " + sm.get("why", "")) + _fqdn_note(sm)
    if sm.get("status") == "new":
        smtxt = "NEW, created once approved: " + smtxt
    if c.get("nothing"):
        return {"cells": [_who(c), "nothing to recheck: no rule Open or Not Reviewed", smtxt] + ["0"] * 7 + ["", ""], "status": "ok"}
    if c.get("new_import"):
        return {"cells": [_who(c), "no asset in STIG Manager: scanned in full, planned as a new asset (the new assets' report)",
                          "not found: " + sm.get("why", "")] + ["0"] * 7 + ["", ""], "status": "info"}
    if not c.get("scanned"):
        return {"cells": [_who(c), "not rechecked: " + c.get("why", ""), smtxt, "%d / %d" % (c.get("asked_open", 0), c.get("asked_not_reviewed", 0))]
                + [""] * 8, "status": "warning"}
    tool = "%s %s" % (c.get("stig_version", ""), ("(" + c["scanner"] + ")") if c.get("scanner") else "")
    if c.get("evaluate_note"):
        tool += " - " + c["evaluate_note"]
    if c.get("changed"):
        tool += " - %d answer%s held back: the scan's STIG is older" % (c["changed"], "" if c["changed"] == 1 else "s")
    if c.get("carried"):
        tool += " - %d carried forward" % len(c["carried"])
    status = "warning" if c.get("changed") else "info" if (c["fixed"] or c["now_na"] or c["answered"] or c.get("carried")) else "ok"
    return {"cells": [_who(c), tool.strip(), smtxt, "%d / %d" % (c["asked_open"], c["asked_not_reviewed"]), str(len(c["fixed"]) + len(c["now_na"])),
                      str(len(c["answered"]) + len(c.get("carried") or [])), str(len(c["still_open"])), str(len(c["by_hand"])),
                      str(len(c.get("held") or [])), str(len(c["ignored"])), c.get("how", ""),
                      (c.get("saved") or {}).get("results", "") or "(not kept: dry run)"],
            "status": status}


def _no_review(rev, earlier):
    """'no review', and the review of an earlier revision when STIG Manager has one: 'no review in V2R9 - V2R8: Not a
    Finding (accepted)' (the rule's check changed: STIG Manager did not carry it over)."""
    e = earlier or {}
    if not e.get("result"):
        return "no review"
    return "no review%s - %s: %s (%s)" % ((" in " + rev) if rev else "", e.get("revision") or "an earlier revision",
                                          SM_WORD.get(e["result"], e["result"]), e.get("status") or "-")


_NOT_WRITTEN_NOTE = "Not written yet - written after approval in workflow 'STIG - recheck and update STIG Manager'"


def _sm_target(obj):
    """Extract (asset, collection, collectionId) from a recheck result, plan item, or update item."""
    if not isinstance(obj, dict):
        return ("", "", "")
    sm = obj.get("stigman") if isinstance(obj.get("stigman"), dict) else {}
    asset = str(obj.get("asset") or sm.get("asset") or "").strip()
    col = str(obj.get("collection") or sm.get("collection") or "").strip()
    cid = str(obj.get("collectionId") or sm.get("collectionId") or "").strip()
    return (asset, col, cid)


def _sm_target_label(obj):
    asset, col, _ = _sm_target(obj)
    if col and asset:
        return "%s / %s" % (col, asset)
    return col or asset or "-"


def _sm_target_title(obj):
    _, _, cid = _sm_target(obj)
    return ("collectionId: %s" % cid) if cid else ""


def _was_cell(was, rev="", earlier=None):
    """Format a plan/update item's STIG Manager review snapshot: 'Open (submitted, 2026-11-05)' or 'no review'."""
    w = was if isinstance(was, dict) else {}
    if not w.get("result") and not w.get("status"):
        return _no_review(rev, earlier)
    return "%s (%s%s)" % (
        SM_WORD.get(w.get("result"), w.get("result") or "Not Reviewed"),
        w.get("status") or "-",
        (", " + str(w["ts"])[:10]) if w.get("ts") else "",
    )


def _rows_titles(results, key, ncols, col_idx=1):
    """Build per-cell hover titles (collectionId on col_idx) for a recheck table."""
    out = []
    any_t = False
    for c in results:
        t = _sm_target_title(c)
        for _ in c.get(key) or []:
            row = [""] * ncols
            if t:
                row[col_idx] = t
                any_t = True
            out.append(row)
    return out if any_t else None


def _ask_cell(r):
    """STIG Manager's review as it is: Open (accepted, 2026-08-15), Not a Finding (rejected, ...) - one that does not
    count - or no review (and the review of an earlier revision, when there is one)."""
    if not r.get("sm") and not r.get("sm_status"):
        return _no_review(r.get("sm_revision"), r.get("sm_earlier"))
    return "%s (%s%s)" % (SM_WORD.get(r.get("sm"), r.get("sm") or "Not Reviewed"), r.get("sm_status") or "-",
                          (", " + r["sm_ts"][:10]) if r.get("sm_ts") else "")


def stig_recheck_sections(results, list_max=200):
    """Every host's stig_recheck results -> the report's sections: what to update in STIG Manager (fixed, Not Applicable
    now, the Not Reviewed the scan answered), what is still open, what needs a person, and every host."""
    results = [r for r in (results or []) if r]
    # 0.72.0: a new asset's every rule is in its own section (one row per asset, and what fails); the tables are the rest
    new = [c for c in results if c.get("create") and c.get("scanned")]
    old = [c for c in results if not (c.get("create") and c.get("scanned"))]
    cols = ["Host", "Collection / asset", "STIG rule", "CAT", "Title"]
    sections = []
    upd_rows, upd_rs, upd_cs = _rows(old, "fixed", lambda c, r: [
        _who(c), _sm_target_label(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], "pass", _ask_cell(r), "Not a Finding"],
        lambda r: ["", "", "", r["level"], "", "ok", "warning", "ok"])
    upd_ct = _rows_titles(old, "fixed", 8)
    na_rows, na_rs, na_cs = _rows(old, "now_na", lambda c, r: [
        _who(c), _sm_target_label(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], "n/a", _ask_cell(r), "Not Applicable"],
        lambda r: ["", "", "", r["level"], "", "info", "warning", "info"])
    na_ct = _rows_titles(old, "now_na", 8)
    if upd_ct or na_ct:
        upd_ct = (upd_ct or [[""] * 8 for _ in upd_rows]) + (na_ct or [[""] * 8 for _ in na_rows])
    upd_rows, upd_rs, upd_cs = upd_rows + na_rows, upd_rs + na_rs, upd_cs + na_cs
    an_rows, an_rs, an_cs = _rows(old, "answered", lambda c, r: [
        _who(c), _sm_target_label(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], SCAN_WORD.get(r["now"], r["now"]),
        _ask_cell(r), SM_WORD.get(r["now"], r["now"]), _details_short(r) if r["now"] == "fail" else ""],
        lambda r: ["", "", "", r["level"], "", SCAN_CHIP.get(r["now"], ""), "unknown", SM_CHIP.get(r["now"], ""), ""])
    an_ct = _rows_titles(old, "answered", 9)
    so_rows, so_rs, so_cs = _rows(old, "still_open", lambda c, r: [
        _who(c), _sm_target_label(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], "FAIL", _ask_cell(r),
        ", ".join(r.get("scap") or []) or _details_short(r)],
        lambda r: ["", "", "", r["level"], "", "critical", "warning", ""])
    so_ct = _rows_titles(old, "still_open", 8)
    bh_rows, bh_rs, bh_cs = _rows(old, "by_hand", lambda c, r: [
        _who(c), _sm_target_label(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], _ask_cell(r), r.get("no_answer", "")],
        lambda r: ["", "", "", r["level"], "", "warning" if r["asked"] == "open" else "unknown", ""])
    bh_ct = _rows_titles(old, "by_hand", 7)
    # 0.69.0: held back (the scan's STIG older - not Manual review) and carried forward (check_stig_recheck_carry_forward)
    he_rows, he_rs, he_cs = _rows(old, "held", lambda c, r: [
        _who(c), _sm_target_label(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], _ask_cell(r), r.get("no_answer", "")],
        lambda r: ["", "", "", r["level"], "", "unknown", ""])
    he_ct = _rows_titles(old, "held", 7)
    ca_rows, ca_rs, ca_cs = _rows(old, "carried", lambda c, r: [
        _who(c), _sm_target_label(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], SCAN_WORD.get(r["now"], r["now"]),
        _ask_cell(r), SM_WORD.get(r["now"], r["now"])],
        lambda r: ["", "", "", r["level"], "", SCAN_CHIP.get(r["now"], ""), "unknown", SM_CHIP.get(r["now"], "")])
    ca_ct = _rows_titles(old, "carried", 8)
    # 1.69.1: we wrote it Open, a person set it to Not a Finding / Not Applicable since, and the scan still says Open
    pe_rows, pe_rs, pe_cs = _rows(old, "person", lambda c, r: [
        _who(c), _sm_target_label(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], _ask_cell(r), "FAIL",
        r.get("sm_ours") or "-", ", ".join(r.get("scap") or []) or _details_short(r)],
        lambda r: ["", "", "", r["level"], "", "warning", "critical", "", ""])
    pe_ct = _rows_titles(old, "person", 9)
    revs = next((c["revision_other"] for c in old if c.get("held") and c.get("revision_other")), "")
    ig_rows, ig_rs, ig_cs = _rows(old, "ignored", lambda c, r: [
        _who(c), _sm_target_label(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], SCAN_WORD.get(r["now"], r["now"] or "-"), _ask_cell(r)],
        lambda r: ["", "", "", r["level"], "", SCAN_CHIP.get(r["now"], ""), ""])
    ig_ct = _rows_titles(old, "ignored", 7)
    not_done = [c for c in results if not c.get("scanned")]
    head = recheck_headline(results)
    # 0.67.0, in the user's words: the middle tile is STIG Manager's reviews only - it read as changes to the hosts
    answered_fail = len([1 for c in results for r in c.get("answered") or [] if r.get("now") == "fail"])
    boxes = [_box("Open findings", head["open"], head["open_status"], "fail on the host now: fix, or put on the POA&M"),
             _box("Status updates", len(upd_rows) + len(an_rows) + len(ca_rows), "info",
                  "no fix needed: the host passes, no longer applies, or was answered - only STIG Manager's review changes" + (
                      " (%d answered as a fail: also under Open findings)" % answered_fail if answered_fail else "")),
             _box("Manual review", len(bh_rows), "info", "no automatic check: DISA's manual checks, or a rule not in the scan's STIG"),
             _box("Not rechecked", len(not_done), "warning", "no result for these")]
    if new:
        boxes.insert(3, _box("New assets", len(new), "info", "no asset in STIG Manager: created once approved, with the scan's answers"))
    if pe_rows:
        boxes.insert(1, _box("Set by a person, scan says Open", len(pe_rows), "warning",
                             "Not a Finding or Not Applicable by hand since our last write - the scan still fails it: check which is right"))
    if he_rows:
        boxes.insert(3, _box("Held back: scan's STIG older", len(he_rows), "warning",
                             "not written - the rule changed since the scan's STIG%s: update Evaluate-STIG to STIG Manager's revision" % (
                                 (" (" + revs + ")") if revs else "")))
    def _with_ct(sec, ct, cap=None):
        if ct:
            sec["cell_titles"] = ct[:cap] if cap else ct
        return sec
    if upd_rows:
        sections.append(_with_ct({"title": "1. Open in STIG Manager - the host passes now: update the review", "columns": cols + ["Scan now", "STIG Manager", "Set it to"],
                         "rows": upd_rows, "row_status": ["info"] * len(upd_rows), "cell_status": upd_cs, "status": "info",
                         "text": _NOT_WRITTEN_NOTE + ". Checked again on the host just now: these pass (or no longer apply). Set the reviews in STIG Manager as the last "
                                 "column says (this job never writes to it), and close their POA&M items. The checklist kept on the host "
                                 "(the last column of Every host) has these results; STIG Manager can import it."}, upd_ct))
    if an_rows:
        sections.append(_with_ct({"title": "2. Not Reviewed in STIG Manager - the scan has an answer", "columns": cols + ["Scan now", "STIG Manager", "Set it to", "What was found"],
                         "rows": an_rows[:list_max], "row_status": ["info"] * len(an_rows[:list_max]), "cell_status": an_cs[:list_max], "status": "info",
                         "text": _NOT_WRITTEN_NOTE + ". STIG Manager has no review that counts for these (none, Not Reviewed, or one rejected): the scan answered "
                                 "them. A fail is Open - and a finding to fix or put on the POA&M."
                                 + (" The first %d of %d (check_stig_list_max)." % (list_max, len(an_rows)) if len(an_rows) > list_max else "")}, an_ct, list_max))
    if so_rows:
        sections.append(_with_ct({"title": "3. Still open - the scan agrees with STIG Manager", "columns": cols + ["Scan now", "STIG Manager", "What was found"],
                         "rows": so_rows[:list_max], "row_status": ["info"] * len(so_rows[:list_max]), "cell_status": so_cs[:list_max], "status": "info",
                         "text": _NOT_WRITTEN_NOTE + ". Open in STIG Manager and the host still fails them: the review is right. With check_stig_update_refresh "
                                 "(the default) workflow 37's approval writes them again - Open, this scan's detail and today's date - so the "
                                 "review shows when it was last checked (never one that is Accepted)."
                                 + (" The first %d of %d (check_stig_list_max)." % (list_max, len(so_rows)) if len(so_rows) > list_max else "")}, so_ct, list_max))
    if pe_rows:
        sections.append(_with_ct({"title": "Set by a person since our last write - the scan still says Open",
                         "columns": cols + ["STIG Manager now", "Scan now", "Our last line", "What was found"],
                         "rows": pe_rows[:list_max], "row_status": ["warning"] * len(pe_rows[:list_max]), "cell_status": pe_cs[:list_max],
                         "status": "warning",
                         "text": "Not written yet - never overwritten by workflow 'STIG - recheck and update STIG Manager'. Workflow 37 wrote these as Open; a person set them to Not a Finding or Not Applicable after that, and the scan "
                                 "on the host still fails them. Never written by the recheck: the person's answer stays. Check which is "
                                 "right - a false Open (the scan's check is wrong for this host: mark it so, or add the rule to "
                                 "check_stig_ignore_rules) or a finding set aside by mistake."
                                 + (" The first %d of %d (check_stig_list_max)." % (list_max, len(pe_rows)) if len(pe_rows) > list_max else "")}, pe_ct, list_max))
    if ca_rows:
        sections.append(_with_ct({"title": "4. Carried forward from an earlier revision (check_stig_recheck_carry_forward)",
                         "columns": cols + ["Scan now", "STIG Manager", "Set it to"],
                         "rows": ca_rows[:list_max], "row_status": ["info"] * len(ca_rows[:list_max]), "cell_status": ca_cs[:list_max], "status": "info",
                         "text": _NOT_WRITTEN_NOTE + ". DISA changed these rules since the scan's STIG, so STIG Manager has no review of them in its revision; the "
                                 "earlier revision's review counts and the scan (of that revision) agrees with it. Approved, the answer is "
                                 "written to the rule of STIG Manager's revision, with a comment that says it was carried forward - checked "
                                 "against the earlier revision's check, not this one. Update Evaluate-STIG to check them for real."
                                 + (" The first %d of %d (check_stig_list_max)." % (list_max, len(ca_rows)) if len(ca_rows) > list_max else "")}, ca_ct, list_max))
    if new:
        rows, twice = [], _new_twice(new)
        for c in sorted(new, key=_who):
            n = _new_counts(c)
            nc = c.get("create") or {}
            both = twice.get((str(nc.get("collectionId", "")), (nc.get("name") or "").lower()))
            rows.append([_who(c), nc.get("name", "") + (" - NOT CREATED: also the name of %s - set check_stig_stigman_asset for each" % (
                ", ".join(h for h in both if h != c.get("host"))) if both else ""), nc.get("fqdn", "") or "-", nc.get("collection", ""),
                         "%s %s" % (nc.get("benchmark", ""), nc.get("revision", "")), str(n["pass"]), str(n["fail"]), str(n["notapplicable"]),
                         str(len(c.get("by_hand") or [])), str(len(c.get("held") or [])), str(len(c.get("ignored") or []))])
        sections.append({"title": "New in STIG Manager - no asset for these hosts", "status": "info",
                         "columns": ["Host", "Asset name", "FQDN", "Collection", "STIG", "Not a Finding", "Open", "Not Applicable",
                                     "Manual review", "Held back", "Left out"],
                         "rows": rows, "row_status": ["info"] * len(rows),
                         "text": _NOT_WRITTEN_NOTE + ". STIG Manager has no asset for these hosts in their collection (check_stig_stigman_collection), nor in any "
                                 "other collection the job can read. Every rule was checked. Once approved, workflow 37 creates each "
                                 "asset with this name, FQDN and STIG (the collection's revision) and writes the scan's answers as its "
                                 "reviews; manual review, held back and left out stay Not Reviewed. Check the name is the one you "
                                 "want before you approve: check_stig_stigman_asset sets another."})
        nf = sorted([(c, r) for c in new for r in c.get("answered") or [] if r.get("now") == "fail"],
                    key=lambda x: (SEV_ORDER.get(x[1].get("severity"), 3), _who(x[0]), x[1]["key"]))
        if nf:
            sections.append({"title": "New assets - what fails (Open once written)", "status": "warning", "columns": cols + ["What was found"],
                             "rows": [[_who(c), _sm_target_label(c), _rule_label(r), CAT.get(r.get("severity"), r.get("severity", "")), r["title"], _details_short(r)]
                                      for c, r in nf[:list_max]],
                             "row_status": ["info"] * len(nf[:list_max]),
                             "cell_status": [["", "", "", r["level"], "", ""] for _, r in nf[:list_max]],
                             "text": "Open findings of the new assets: fix them, or put them on the POA&M."
                                     + (" The first %d of %d (check_stig_list_max)." % (list_max, len(nf)) if len(nf) > list_max else "")})
    if not (upd_rows or an_rows or ca_rows or new) and results:
        gone = (" %d could not be rechecked (below)." % len(not_done)) if not_done else ""
        sections.append({"title": "Nothing to update in STIG Manager", "status": "ok",
                         "lines": ["No rule STIG Manager has Open passes now, and the scan answered no rule it has Not Reviewed." + gone]})
    for s in sections:
        s["top"] = True
    if sections:
        # the title and status say what is open and what to update - the recheck raises no finding of its own, so
        # "no findings" and a green page would say nothing is open
        sections[0].update(boxes=boxes, headline=head["text"], headline_status=head["status"], summary_only=True)
    order = {"critical": 0, "warning": 1, "info": 2, "ok": 3}
    hosts = sorted(results, key=lambda c: (order.get(c["row"]["status"], 3), _who(c)))
    hrs = [c["row"]["status"] for c in hosts]
    sections.append({"title": "Every host - what STIG Manager has Open / Not Reviewed, and the recheck", "status": "warning" if "warning" in hrs else (
        "info" if "info" in hrs else "ok"),
        "columns": ["Host", "STIG (scan)", "STIG Manager (collection / asset)", "Open / Not Reviewed", "Fixed", "Answered", "Still open",
                    "Manual review", "Held back", "Left out", "Checked", "The checklist on the host"],
        "rows": [c["row"]["cells"] for c in hosts], "row_status": hrs,
        "text": "Only the rules STIG Manager has Open or Not Reviewed (check_stig_recheck) were checked; nothing is kept with the STIG drift "
                "report's scans. Checked: only these rules (Evaluate-STIG's -SelectVuln, or oscap's --rule) - fast - or in full when "
                "this Evaluate-STIG has no -SelectVuln. The STIG drift report checks every rule."})
    full = []
    for kind, lab in (("still_open", "Still open"), ("answered", "Answered: Open")):
        for c in sorted(results, key=_who):
            for r in c.get(kind) or []:
                t = details_text(r.get("details"))
                if t and r.get("now") == "fail":
                    full.append({"status": r.get("level") or "warning", "chip": CAT.get(r.get("severity"), r.get("severity", "")), "meta": lab,
                                 "title": r["title"], "subject": "%s - %s" % (_who(c), _rule_label(r)), "code": t})
    if full:
        sections.append({"title": "What Evaluate-STIG found - in full", "status": "info", "cards": full[:list_max],
                         "text": "For each rule above that fails: what Evaluate-STIG found on the host (its own header and separators left out)."
                                 + (" The first %d of %d (check_stig_list_max)." % (list_max, len(full)) if len(full) > list_max else "")})
    if he_rows:
        sections.append(_with_ct({"title": "Held back - the scan's STIG is older than STIG Manager's", "columns": cols + ["STIG Manager", "Why"],
                         "rows": he_rows[:list_max], "row_status": ["info"] * len(he_rows[:list_max]), "cell_status": he_cs[:list_max], "status": "warning",
                         "text": "Not written yet - update Evaluate-STIG before running workflow 'STIG - recheck and update STIG Manager'. The scan answered these, but DISA changed the rule since the scan's STIG (a new rule id): STIG Manager keeps "
                                 "the review of the old rule apart and has none in its revision, and the scan's answer is to the old check - "
                                 "so it is not written. They need a newer scan, not a person: update Evaluate-STIG to the revision STIG "
                                 "Manager uses and run the recheck again. Or set check_stig_recheck_carry_forward: true to write the earlier "
                                 "revision's answer where the scan agrees with it (said in each review's comment)."
                                 + (" The first %d of %d (check_stig_list_max)." % (list_max, len(he_rows)) if len(he_rows) > list_max else "")}, he_ct, list_max))
    if bh_rows:
        sections.append(_with_ct({"title": "Manual review - the scan gave no answer", "columns": cols + ["STIG Manager", "Why"],
                         "rows": bh_rows[:list_max], "row_status": ["info"] * len(bh_rows[:list_max]), "cell_status": bh_cs[:list_max], "status": "info",
                         "text": "Not written yet. DISA's manual checks (Evaluate-STIG leaves them Not Reviewed unless an answer file covers them), and rules not in the "
                                 "scan's STIG revision: a person reviews these."
                                 + (" The first %d of %d (check_stig_list_max)." % (list_max, len(bh_rows)) if len(bh_rows) > list_max else "")}, bh_ct, list_max))
    if ig_rows:
        sections.append(_with_ct({"title": "Left out on purpose - check_stig_ignore_rules", "columns": cols + ["Scan now", "STIG Manager"],
                         "rows": ig_rows[:list_max], "row_status": ["info"] * len(ig_rows[:list_max]), "cell_status": ig_cs[:list_max], "status": "info",
                         "text": "The scanner is known to get these wrong here: not sorted above."}, ig_ct, list_max))
    sections.extend(stig_evaluate_sections(results))
    return sections


def _new_twice(results):
    """The new assets two hosts would get (the same collection and name, e.g. web01 for web01.example.mil and web01.yoursite.mil):
    {(collectionId, name): [hosts]} - none of them is created (check_stig_stigman_asset names each)."""
    by = {}
    for c in results or []:
        n = (c or {}).get("create") or {}
        if n and c.get("scanned"):
            by.setdefault((str(n.get("collectionId", "")), (n.get("name") or "").lower()), []).append(c.get("host", ""))
    return dict((k, v) for k, v in by.items() if len(v) > 1)


def _new_counts(c):
    """A new asset's answers by result: {pass, fail, notapplicable}."""
    out = {"pass": 0, "fail": 0, "notapplicable": 0}
    for r in c.get("answered") or []:
        if r.get("now") in out:
            out[r["now"]] += 1
    return out


def _new_line(c):
    """'web01 (web01.example.mil) in RHEL Servers, with RHEL_9_STIG V2R8 - created once approved'."""
    n = c.get("create") or {}
    return "%s%s in %s, with %s %s - created once approved" % (n.get("name", ""), (" (" + n["fqdn"] + ")") if n.get("fqdn") else "",
                                                              n.get("collection", ""), n.get("benchmark", ""), n.get("revision", ""))


def recheck_headline(results):
    """The recheck in one line, and its status: what is open now (still open, and Not Reviewed rules the scan fails),
    what to update in STIG Manager, what a person reviews, what could not be rechecked."""
    results = [r for r in (results or []) if r]
    # a new asset (workflow 37 creates it once approved): its fails are open; the rest is counted with the new asset
    new = [c for c in results if c.get("create") and c.get("scanned")]
    old = [c for c in results if not (c.get("create") and c.get("scanned"))]
    opened = [r for c in results for r in (c.get("still_open") or []) + [x for x in c.get("answered") or [] if x.get("now") == "fail"]]
    update = sum(len(c.get(k) or []) for c in old for k in ("fixed", "now_na", "answered", "carried"))
    hand = sum(len(c.get("by_hand") or []) for c in old)
    held = sum(len(c.get("held") or []) for c in old)
    gone = len([c for c in results if not c.get("scanned")])
    cat1 = len([r for r in opened if r.get("severity") == "high"])
    if not opened and not update and not hand and not gone and not held and not new:
        text = "nothing open - STIG Manager has no rule Open or Not Reviewed that the scan fails"
    else:
        text = "%d rule%s open%s" % (len(opened), "" if len(opened) == 1 else "s", (" (CAT I: %d)" % cat1) if cat1 else "")
        text += ", %d status update%s in STIG Manager" % (update, "" if update == 1 else "s")
        if hand:
            text += ", %d for manual review" % hand
        if held:
            text += ", %d held back (the scan's STIG is older)" % held
        if gone:
            text += ", %d not rechecked" % gone
        if new:
            text += ", %d new asset%s for STIG Manager" % (len(new), "" if len(new) == 1 else "s")
    open_status = "critical" if cat1 else ("warning" if opened else "ok")
    status = "critical" if cat1 else ("warning" if opened or gone else ("info" if update or hand or held or new else "ok"))
    return {"text": text, "status": status, "open": len(opened), "open_status": open_status}


def _fqdn_note(sm):
    """1.83.0: the drift scan matched the asset by its short name only, and its FQDN is another - said, so a person sees it."""
    return (" - matched by short name; its FQDN differs: %s" % sm["fqdn_differs"]) if sm.get("fqdn_differs") else ""


def stig_recheck_lines(c):
    """One recheck result in plain lines, for the job's output."""
    sm = c.get("stigman") or {}
    smtxt = ("%s / %s%s" % (sm.get("collection"), sm.get("asset"), (" (" + sm["revision"] + ")") if sm.get("revision") else "")
             if sm.get("status") in ("found", "new") else (sm.get("why") or "not read")) + _fqdn_note(sm)
    if c.get("nothing"):
        return ["%s: nothing to recheck - STIG Manager has no rule Open or Not Reviewed; STIG Manager: %s" % (_who(c), smtxt)]
    if c.get("new_import"):
        return ["%s: NO ASSET in STIG Manager (%s) - scanned in full, planned as a new asset (the new assets' report)" % (_who(c), smtxt)]
    if not c.get("scanned"):
        out = ["%s: NOT RECHECKED - %s" % (_who(c), c.get("why", ""))]
        if c.get("evaluate_note"):
            out.append("  Evaluate-STIG: " + c["evaluate_note"])
        return out
    if c.get("create"):
        n = _new_counts(c)
        out = ["%s: NO ASSET in STIG Manager - %s; every rule checked: Not a Finding %d, Open %d, Not Applicable %d, manual review %d, "
               "held back %d, left out %d" % (_who(c), _new_line(c), n["pass"], n["fail"], n["notapplicable"], len(c["by_hand"]),
                                             len(c.get("held") or []), len(c["ignored"]))]
        if c.get("evaluate_note"):
            out.append("  Evaluate-STIG: " + c["evaluate_note"])
        if c.get("changed"):
            out.append("  REVISION %s%d answer%s held back: the rule changed since the scan's STIG - update it" % (
                (c["revision_other"] + " - ") if c.get("revision_other") else "", c["changed"], "" if c["changed"] == 1 else "s"))
        for r in c["answered"]:
            if r["now"] == "fail":
                out.append("  OPEN   %s %s %s" % (_rule_label(r), CAT.get(r.get("severity"), ""), r["title"][:90]))
        if (c.get("saved") or {}).get("results"):
            out.append("  checklist on the host: " + c["saved"]["results"])
        return out
    more = "".join(", %s %d" % (w, len(c.get(k) or [])) for k, w in (("held", "held back"), ("carried", "carried forward")) if c.get(k))
    out = ["%s: %d Open, %d Not Reviewed in STIG Manager - fixed %d, now n/a %d, answered %d, still open %d, by hand %d, left out %d%s; "
           "STIG Manager: %s; checked: %s" % (
               _who(c), c["asked_open"], c["asked_not_reviewed"], len(c["fixed"]), len(c["now_na"]), len(c["answered"]), len(c["still_open"]),
               len(c["by_hand"]), len(c["ignored"]), more, smtxt, c.get("how") or "-")]
    if c.get("evaluate_note"):
        out.append("  Evaluate-STIG: " + c["evaluate_note"])
    if c.get("changed"):
        out.append("  REVISION %s%d answer%s held back: the rule changed since the scan's STIG - update it" % (
            (c["revision_other"] + " - ") if c.get("revision_other") else "", c["changed"], "" if c["changed"] == 1 else "s"))
    for r in c.get("person") or []:
        out.append("  PERSON %s %s %s - %s by a person since our Open, the scan still says Open" % (
            _rule_label(r), CAT.get(r.get("severity"), ""), r["title"][:90], _ask_cell(r)))
    for r in c["fixed"]:
        out.append("  FIXED  %s %s %s - set Not a Finding" % (_rule_label(r), CAT.get(r.get("severity"), ""), r["title"][:90]))
    for r in c["now_na"]:
        out.append("  N/A    %s %s %s - set Not Applicable" % (_rule_label(r), CAT.get(r.get("severity"), ""), r["title"][:90]))
    for r in c["answered"]:
        out.append("  ANSWER %s %s %s - set %s" % (_rule_label(r), CAT.get(r.get("severity"), ""), r["title"][:90], SM_WORD.get(r["now"], r["now"])))
    for r in c.get("carried") or []:
        out.append("  CARRY  %s %s %s - set %s, carried forward from %s" % (_rule_label(r), CAT.get(r.get("severity"), ""), r["title"][:90],
                                                                          SM_WORD.get(r["now"], r["now"]), r.get("carried_from", "")))
    if (c.get("saved") or {}).get("results"):
        out.append("  checklist on the host: " + c["saved"]["results"])
    elif not c.get("saved"):
        out.append("  nothing kept on the host (not kept: dry run)")
    return out


# ---- the STIG recheck, with an approval: what to write to STIG Manager (playbooks/stigman_update.yml) ------------------
UPDATE_KINDS = ("fixed", "now_na", "answered", "carried")   # carried: only with check_stig_recheck_carry_forward
# 1.69.1: and refresh (still open, written again with a new date) - only with check_stig_update_refresh (the plan's refresh)
UPDATE_STATUS = ("saved", "submitted", "accepted")
ENGINE = {"Evaluate-STIG": "script", "OpenSCAP": "scap"}


def stig_update_plan(results, kinds=None, status="submitted", detail_max=8000, day="", refresh=False, overwrite_accepted=True):
    """The reviews to write (see _update_items) - without the protected ones (stig_update_protected lists those)."""
    return [p for p in _update_items(results, kinds, status, detail_max, day, refresh, overwrite_accepted) if not p.get("protected")]


def stig_update_protected(results, kinds=None, status="submitted", detail_max=8000, day="", refresh=False, overwrite_accepted=True):
    """1.69.1: the reviews the plan leaves as they are (protected), each with why: RA / POA&M words in its detail or comment
    (stigman_protect_words), or Accepted with check_stig_update_overwrite_accepted: false. The same arguments as the plan."""
    return [p for p in _update_items(results, kinds, status, detail_max, day, refresh, overwrite_accepted) if p.get("protected")]


def _protect_why(r, overwrite_accepted):
    """A recheck record -> why its review is never written, or ''."""
    if r.get("sm_protect"):
        return r["sm_protect"]
    if r.get("sm_status") == "accepted" and not overwrite_accepted:
        return "Accepted (check_stig_update_overwrite_accepted: false)"
    return ""


def _update_items(results, kinds=None, status="submitted", detail_max=8000, day="", refresh=False, overwrite_accepted=True):
    """Every host's stig_recheck results -> the reviews to write to STIG Manager once approved, one per rule: [{host, label,
    collection, collectionId, asset, assetId, benchmark, ruleId, v, title, severity, kind, was: {result, status, ts}, result,
    status, detail, comment (None: the review's own kept), engine, line}]. Only what the recheck found and was asked for
    (kinds: fixed -> Not a Finding, now_na -> Not Applicable, answered -> what the scan said); still open, by hand and left
    out are never written. A rule without the ids a write needs is left out (none such from site_stigman_read). A host with no
    asset (0.72.0, check_stig_update_create_assets): first {kind: create, asset, fqdn, collectionId, benchmark, revision,
    reviews: how many}, then its reviews with assetId '' and new_asset: its name - the update creates it, then writes them.
    1.69.1: refresh (check_stig_update_refresh) - a rule still open (Open, the scan still fails it) is written too, kind
    refresh: Open again with this scan's detail and today's line, the status as the others. Every review's comment is our
    line, first (comment_merge: the update keeps a person's comment below it, and drops an earlier line of ours -
    plugins/module_utils/site_stig_comment.py). Protected (any kind): a review whose detail or comment says RA, Risk
    Acceptance, POAM or POA&M (stigman_protect_words), or one that is Accepted with overwrite_accepted false - marked
    protected: why (stig_update_plan leaves it out). Each item: overwrite_accepted, for the update's own guard."""
    kinds = list(kinds) if kinds is not None else list(UPDATE_KINDS)
    out = []
    twice = _new_twice(results)
    for c in results or []:
        if not c or not c.get("scanned") or not c.get("collectionId") or not (c.get("assetId") or c.get("create")):
            continue
        if c.get("create") and (str(c["create"].get("collectionId", "")), (c["create"].get("name") or "").lower()) in twice:
            continue                    # two hosts, one name: neither (the report says so)
        sm = c.get("stigman") or {}
        scanner = c.get("scanner") or "the scan"
        nc = c.get("create") or {}
        if nc:
            mine = [r for r in c.get("answered") or [] if r.get("now") in CHECKED and r.get("rule_id")] if "answered" in kinds else []
            n = dict((k, len([r for r in mine if r["now"] == k])) for k in CHECKED)
            out.append({"kind": "create", "host": c.get("host", ""), "label": _who(c), "collection": nc.get("collection", ""),
                        "collectionId": c["collectionId"], "asset": nc.get("name", ""), "fqdn": nc.get("fqdn", ""), "assetId": "",
                        "benchmark": nc.get("benchmark", ""), "revision": nc.get("revision", ""), "reviews": len(mine), "counts": n,
                        "line": "NEW ASSET %s%s in %s with %s %s - then %d review(s): Not a Finding %d, Open %d, Not Applicable %d" % (
                            nc.get("name", ""), (" (" + nc["fqdn"] + ")") if nc.get("fqdn") else "", nc.get("collection", ""),
                            nc.get("benchmark", ""), nc.get("revision", ""), len(mine), n.get("pass", 0), n.get("fail", 0),
                            n.get("notapplicable", 0))})
        for kind in UPDATE_KINDS + ("refresh",):
            if kind not in kinds and kind not in ("carried", "refresh"):     # carried: check_stig_recheck_carry_forward itself
                continue
            if kind == "refresh" and not refresh:
                continue
            for r in c.get("still_open" if kind == "refresh" else kind) or []:
                to = "pass" if kind == "fixed" else "notapplicable" if kind == "now_na" else "fail" if kind == "refresh" else r.get("now")
                if to not in CHECKED or not r.get("rule_id"):
                    continue
                word = SM_WORD.get(to, to)
                detail = (r.get("details") or "").strip() or "%s on %s%s: %s" % (
                    scanner, c.get("host", ""), (" (" + ", ".join(r.get("scap") or []) + ")") if r.get("scap") else "", SCAN_WORD.get(to, to))
                if len(detail) > detail_max:
                    detail = detail[:detail_max - 40].rstrip() + "\n[... cut at %d characters]" % detail_max
                note = "Set by the STIG recheck (site-automation), approved in AAP: %s checked it %s on %s%s - %s." % (
                    scanner, "with the new asset" if nc else "again", c.get("host", ""), (" on " + day) if day else "",
                    "still Open" if kind == "refresh" else word)
                # 1.69.1: our line, always (today's date - never an older run's beside a new detail); the update puts it
                # first and keeps a person's comment below it (comment_merge)
                comment = note
                if kind == "carried":
                    e = r.get("sm_earlier") or {}
                    comment = ("Carried forward by the STIG recheck (site-automation), approved in AAP: %s (%s) in %s, and %s on %s%s "
                               "checked it against %s - not against %s (check_stig_recheck_carry_forward)." % (
                                   SM_WORD.get(e.get("result"), e.get("result")), e.get("status") or "-", r.get("carried_from", ""), scanner,
                                   c.get("host", ""), (" on " + day) if day else "", c.get("stig_version") or "its own STIG revision",
                                   r.get("sm_revision") or "this revision"))
                engine = {"type": ENGINE.get(c.get("scanner"), "other"), "product": c.get("scanner") or "site-automation"}
                if c.get("scan_time"):
                    engine["time"] = c["scan_time"]
                was = {"result": r.get("sm") or "", "status": r.get("sm_status") or "", "ts": r.get("sm_ts") or ""}
                asset = sm.get("asset") or c.get("host", "")
                item = {"host": c.get("host", ""), "label": _who(c), "collection": sm.get("collection", ""), "collectionId": c["collectionId"],
                        "asset": asset, "assetId": c.get("assetId") or "", "benchmark": c.get("benchmark", ""), "ruleId": r["rule_id"],
                        "v": r.get("v", ""), "title": r.get("title", ""), "severity": r.get("severity", ""), "kind": kind,
                        "was": was, "earlier": r.get("sm_earlier") or {}, "revision": r.get("sm_revision") or "", "result": to, "status": status, "detail": detail, "comment": comment, "engine": engine,
                        "comment_merge": True, "overwrite_accepted": bool(overwrite_accepted),
                        "line": "%s %s %s: %s -> %s (%s%s)" % (asset, c.get("benchmark", ""), r.get("v", ""),
                                                                SM_WORD.get(was["result"], "no review") if was["result"] else "no review", word, status,
                                                                (", carried forward from " + r.get("carried_from", "")) if kind == "carried" else
                                                                ", refreshed: still Open, today's date" if kind == "refresh" else "")}
                if nc:
                    item["new_asset"] = asset          # its id comes from the update, when it creates the asset
                elif _protect_why(r, overwrite_accepted):
                    item["protected"] = _protect_why(r, overwrite_accepted)
                out.append(item)
    return out


def stig_update_sections(plan, list_max=200):
    """The check's section in workflow 37: what Approve writes to STIG Manager, review by review."""
    plan = plan or []
    if not plan:
        return [{"title": "Nothing to write to STIG Manager", "status": "ok", "top": True,
                 "lines": ["No review to change: the approval step is not asked for."]}]
    shown = [p for p in plan if not p.get("new_asset")]
    rows = [[p["label"], "%s / %s" % (p["collection"], p["asset"]), "%s %s" % (p["benchmark"], p.get("revision", "")), "-", "-",
             "NEW ASSET%s, then its %d review(s): Not a Finding %d, Open %d, Not Applicable %d" % (
                 (" - FQDN " + p["fqdn"]) if p.get("fqdn") else "", p["reviews"], p["counts"].get("pass", 0), p["counts"].get("fail", 0),
                 p["counts"].get("notapplicable", 0)), "no asset", "created", "", ""] if p.get("kind") == "create" else
            [p["label"], "%s / %s" % (p["collection"], p["asset"]), p["benchmark"], p["v"], CAT.get(p["severity"], p["severity"]),
             p["title"], _was_cell(p.get("was"), p.get("revision"), p.get("earlier")),
             ("Open - refreshed (still Open)" if p.get("kind") == "refresh" else SM_WORD.get(p["result"], p["result"])), p["status"],
             "kept" if p["comment"] is None else "ours first, a person's kept" if p.get("comment_merge") else "set"]
            for p in shown]
    ct = [["", _sm_target_title(p)] + [""] * 8 for p in shown[:list_max]]
    news = len([p for p in plan if p.get("kind") == "create"])
    fresh = len([p for p in plan if p.get("kind") == "refresh"])
    sec = {"title": "Approve writes these reviews to STIG Manager" + (" and creates %d asset%s" % (news, "" if news == 1 else "s") if news else "")
           + (" (%d refreshed: still Open, a new date)" % fresh if fresh else ""),
           "status": "warning", "top": True,
           "columns": ["Host", "Collection / asset", "STIG", "Rule", "CAT", "Title", "STIG Manager now", "Written as", "Status", "Comment"],
           "rows": rows[:list_max], "row_status": ["info"] * len(rows[:list_max]),
           "text": _NOT_WRITTEN_NOTE + ". The approval step's next job writes exactly these reviews - nothing else: no collection, user or other review "
                   "is changed, and no asset but the new ones (NEW ASSET: created with that name and STIG, then the scan's answers "
                   "written as its reviews - the update does not create one that is there by then). Each review is written only if "
                   "it is still as it was read here (STIG Manager now); one changed since is left, and said. The detail is what the "
                   "scan found. The comment: our line with today's date, first; a person's comment kept below it (an older line of "
                   "ours is the one replaced). Refreshed (check_stig_update_refresh): still Open, written again so the review has "
                   "today's scan and date. Protected reviews are not here: see Protected - left as they are."
                   + (" The first %d of %d (check_stig_list_max)." % (list_max, len(rows)) if len(rows) > list_max else "")}
    if any(r[1] for r in ct):
        sec["cell_titles"] = ct
    return [sec]


UPDATE_BAD = ("rejected", "error", "bad", "not as written", "no grant", "asset not created")

_NOT_WRITTEN_WHY = {
    "would write": "check mode - nothing written",
    "already so": "STIG Manager already holds this result and status",
    "changed since": "review changed in STIG Manager since the check - left as it is",
    "protected": "protected review (RA, POA&M, Accepted, or person override) - left as it is",
    "has attachments": "review has attachments in STIG Manager - left as it is",
    "rejected": "rejected by STIG Manager",
    "no grant": "client lacks write grant in this collection",
    "error": "STIG Manager API request failed",
    "bad": "invalid plan item - not written",
    "not as written": "STIG Manager did not hold the written result and status on read-back",
    "asset not created": "new asset was not created - review not written",
    "asset not moved": "asset was not moved - review not written",
    "STIG not assigned": "STIG was not assigned to asset - review not written",
}

_REASON_CHIPS = (
    ("rejected", "Rejected", "critical"),
    ("no grant", "No grant", "critical"),
    ("changed since", "Changed since", "warning"),
    ("protected", "Protected", "info"),
    ("has attachments", "Has attachments", "info"),
    ("already so", "Already so", "ok"),
    ("error", "Error", "critical"),
    ("not as written", "Not as written", "critical"),
    ("bad", "Invalid", "critical"),
    ("asset not created", "Asset not created", "critical"),
    ("asset not moved", "Asset not moved", "critical"),
    ("STIG not assigned", "STIG not assigned", "critical"),
)


def _is_new(p):
    """A plan item of a new asset: the asset itself (kind create), or one of its reviews (new_asset)."""
    return p.get("kind") == "create" or bool(p.get("new_asset"))


def stig_update_attachments(plan, reviews=None, error=""):
    """Workflow 37's check: the plan without the reviews that have attachments in STIG Manager (site_stigman_attachments:
    reviews, in the plan's order) -> {plan, left: [plan items, with attachments and names], section (for the report) or
    None}. Attachments that could not be read count as attachments; STIG Manager not read at all (error): nothing goes on."""
    plan = list(plan or [])
    if error:
        return {"plan": [], "left": [p for p in plan if not _is_new(p)], "section": {
            "title": "Nothing handed to the approval: attachments not checked", "status": "warning", "top": True,
            "lines": ["STIG Manager could not be read to see which reviews have attachments: %s" % error,
                      "Nothing goes to the approval step. check_stig_update_skip_attachments: false skips this check."]}}
    keep, left = [], []
    i = -1
    for p in plan:
        if _is_new(p):                  # a new asset (and its reviews): nothing attached yet - reviews has only the others
            keep.append(p)
            continue
        i += 1
        r = (reviews or [])[i] if i < len(reviews or []) else {"attachments": -1, "error": "not read"}
        if r.get("attachments"):
            n, names, err = r.get("attachments"), r.get("names") or [], r.get("error") or ""
            # 1.69.1: listed with the other protected reviews (stig_update_protected_section), the reason in its row
            left.append(dict(p, attachments=n, attachment_names=names, attachment_error=err,
                             protected=("attachments: " + (", ".join(names[:5]) or "%d file(s)" % n)) if n > 0
                             else "attachments could not be read: %s" % (err or "-")))
        else:
            keep.append(p)
    return {"plan": keep, "left": left, "section": None}


def stig_update_protected_section(items, list_max=200):
    """1.69.1: workflow 37's check - the reviews left as they are, each with why (stig_update_protected, and the ones with
    attachments): [section] or []."""
    items = [p for p in items or [] if p and p.get("protected")]
    if not items:
        return []
    rows = [[p.get("label", ""), "%s / %s" % (p.get("collection", ""), p.get("asset", "")), p.get("v", ""), p.get("title", ""),
             _was_cell(p.get("was"), p.get("revision"), p.get("earlier")),
             "Open - refreshed (still Open)" if p.get("kind") == "refresh" else SM_WORD.get(p.get("result"), p.get("result")),
             p["protected"]] for p in items]
    ct = [["", _sm_target_title(p)] + [""] * 5 for p in items[:list_max]]
    sec = {"title": "Protected - left as they are (%d)" % len(items), "status": "info", "top": True,
           "columns": ["Host", "Collection / asset", "Rule", "Title", "STIG Manager now", "The scan says", "Why left"],
           "rows": rows[:list_max], "row_status": ["info"] * len(rows[:list_max]),
           "text": "Not written yet - never handed to approval in workflow 'STIG - recheck and update STIG Manager': a review with attachments (evidence a person attached - "
                   "check_stig_update_skip_attachments), one whose detail or comment says RA, Risk Acceptance, POAM or POA&M "
                   "(stigman_protect_words), and one that is Accepted when check_stig_update_overwrite_accepted is false. The "
                   "update checks them again just before it writes. Review them in STIG Manager if the scan's result is right."
                   + (" The first %d of %d (check_stig_list_max)." % (list_max, len(rows)) if len(rows) > list_max else "")}
    if any(r[1] for r in ct):
        sec["cell_titles"] = ct
    return [sec]


def stig_update_lines(plan):
    """The plan in lines, for the job's output and the NEEDS APPROVAL message: a new asset is one line (its reviews are
    counted in it), every other review its own."""
    return [p.get("line", "") for p in plan or [] if not p.get("new_asset")]


def _new_states(items, name):
    """A new asset's reviews by state: 'written 310, rejected 2'."""
    mine = [i for i in items if i.get("new_asset") == name and not i.get("kind")]
    states = sorted(set(i.get("state", "") for i in mine))
    return ", ".join("%s %d" % (st, len([i for i in mine if i.get("state") == st])) for st in states) or "none"


def stig_update_item_lines(items):
    """site_stigman_update's items in lines, for the job's output: a new asset in one line with its reviews counted (and
    each one not written), every other review its own."""
    items = items or []
    out = []
    for i in items:
        if i.get("kind") == "create":
            out.append("%s - %s%s - its reviews: %s" % (i.get("state", ""), i.get("line", ""), (" - " + i["why"]) if i.get("why") else "",
                                                       _new_states(items, i.get("asset"))))
        elif not i.get("new_asset") or i.get("state") in UPDATE_BAD:
            out.append("%s - %s - %s" % (i.get("state", ""), i.get("line", ""), i.get("why", "")))
    return out


def _update_was_now(i):
    """Format 'was (result, status, date) -> now' for a stigman_update row."""
    state = str(i.get("state") or "")
    was_txt = _was_cell(i.get("was") or {})
    want_txt = "%s (%s)" % (SM_WORD.get(i.get("result"), i.get("result") or "-"), i.get("status") or "-")
    after = i.get("after") if isinstance(i.get("after"), dict) and (i["after"].get("result") or i["after"].get("status")) else None
    before = i.get("before") if isinstance(i.get("before"), dict) and (i["before"].get("result") or i["before"].get("status")) else None
    if state == "written":
        return "%s -> %s" % (was_txt, _was_cell(after) if after else want_txt)
    if state == "would write":
        return "%s -> %s (planned)" % (was_txt, want_txt)
    if state == "already so":
        return "%s -> %s (already so)" % (was_txt, _was_cell(before) if before else want_txt)
    cur_txt = _was_cell(after) if after else (_was_cell(before) if before else was_txt)
    return "%s -> %s (wanted %s)" % (was_txt, cur_txt, want_txt)


def _update_why(i):
    """Guarantee every not-written review row carries an explicit reason."""
    state = str(i.get("state") or "")
    why = str(i.get("why") or "").strip()
    if state == "written":
        return why
    if why:
        return why
    return _NOT_WRITTEN_WHY.get(state, "not written (%s)" % (state or "unknown"))


def stig_update_report(items, check=False, error="", planned=0, source=""):
    """playbooks/stigman_update.yml's report: each review of the plan, what became of it in STIG Manager; a new asset in one row.
    source: import - the plan is workflow 40's (the checklist import), not the STIG recheck's."""
    items = items or []
    news = [i for i in items if i.get("kind") == "create"]
    firsts = [i for i in items if i.get("kind") in ("move", "assign")]      # the checklist import's (1.26.0), done before reviews
    revs = [i for i in items if i.get("kind") not in ("create", "move", "assign")]
    n = dict((k, len([i for i in revs if i.get("state") == k])) for k in (
        "written", "would write", "already so", "changed since", "has attachments", "protected", "rejected", "error", "bad", "not as written",
        "no grant", "asset not created", "asset not moved", "STIG not assigned"))
    # a new asset made by someone else since the check is left, and its reviews not written: a failure, as in the job (1.24.0)
    nbad = len([i for i in news if i.get("state") in ("bad", "error", "no grant", "there since the check")])
    # a move or an assignment not done leaves its reviews unwritten: a failure too
    fok = ("moved", "would move", "there from an earlier run", "assigned", "would assign", "already so")
    fbad = len([i for i in firsts if i.get("state") not in fok])
    bad = sum(n[k] for k in UPDATE_BAD) + nbad + fbad + n["asset not moved"] + n["STIG not assigned"]
    status = "critical" if (error or bad) else "warning" if n["changed since"] else "ok"
    chip = {"written": "ok", "would write": "info", "already so": "ok", "changed since": "warning", "has attachments": "info", "protected": "info"}
    shown = [i for i in revs if not i.get("new_asset") or i.get("state") in UPDATE_BAD]
    rows, row_st, cell_st, cell_ti = [], [], [], []
    for i in shown:
        st = str(i.get("state") or "")
        col = str(i.get("collection") or "").strip() or (("collection " + str(i.get("collectionId"))) if i.get("collectionId") else "-")
        cid = str(i.get("collectionId") or "").strip()
        asset = str(i.get("asset") or i.get("host") or "-").strip()
        host = str(i.get("host") or "").strip()
        rule = str(i.get("v") or i.get("ruleId") or "-").strip()
        rst = "critical" if st in UPDATE_BAD or st in ("asset not moved", "STIG not assigned") else chip.get(st, "")
        rows.append([col, asset, rule, _update_was_now(i), st, _update_why(i)])
        row_st.append(rst)
        cell_st.append(["", "", "", "", rst or "info", ""])
        cell_ti.append([("collectionId: %s" % cid) if cid else "", ("host: %s" % host) if host and host != asset else "", "", "", "", ""])
    made = len([i for i in news if i.get("state") in ("created", "would create")])
    title = ("STIG Manager update (Check): %d review(s) would be written" % n["would write"]) if check else (
        "STIG Manager update: %d review(s) written" % n["written"])
    if news:
        title += ", %d asset(s) %s" % (made, "would be created" if check else "created")
    moves = [i for i in firsts if i.get("kind") == "move"]
    if moves:
        title += ", %d asset(s) %s" % (len([i for i in moves if i.get("state") in ("moved", "would move", "there from an earlier run")]),
                                       "would be moved" if check else "moved")
    assigns = [i for i in firsts if i.get("kind") == "assign"]
    if assigns:
        title += ", %d STIG(s) %s" % (len([i for i in assigns if i.get("state") in ("assigned", "would assign", "already so")]),
                                      "would be assigned" if check else "assigned")
    if bad:
        title += ", %d not" % bad
    # the head: each count with its noun (the title's trailing ", 11 not" is no chip), the worst first
    nmoved = len([i for i in moves if i.get("state") in ("moved", "would move", "there from an earlier run")])
    nassigned = len([i for i in assigns if i.get("state") in ("assigned", "would assign", "already so")])
    one = lambda k, a, b: a if k == 1 else b
    w_n = n["would write"] if check else n["written"]
    reason_counts = [(k, lbl, st_c, n[k]) for k, lbl, st_c in _REASON_CHIPS if n.get(k)]
    not_written_revs = sum(cnt for _, _, _, cnt in reason_counts)
    not_written_total = not_written_revs + nbad + fbad
    reason_parts = ["%d %s" % (cnt, k) for k, _, _, cnt in reason_counts]
    if nbad:
        reason_parts.append("%d asset not created" % nbad)
    if fbad:
        reason_parts.append("%d move/assign failed" % fbad)
    h_counts = [[k, w, st] for k, w, st in (
        (bad, "not written", "critical"),
        (n["changed since"], "changed since", "warning"),
        (n["protected"], "protected", "info"),
        (n["has attachments"], "has attachments", "info"),
        (n["already so"], "already so", "ok"),
        (w_n, one(w_n, "review would be written", "reviews would be written") if check else one(w_n, "review written", "reviews written"), "ok"),
        (made if news else 0, one(made, "asset would be created", "assets would be created") if check else one(made, "asset created", "assets created"), "ok"),
        (nmoved, one(nmoved, "asset would be moved", "assets would be moved") if check else one(nmoved, "asset moved", "assets moved"), "ok"),
        (nassigned, one(nassigned, "STIG would be assigned", "STIGs would be assigned") if check else "STIGs assigned", "ok")) if k] or [["no", "reviews written", "ok"]]
    sections = []
    if error:
        sections.append({"title": "Nothing written", "status": "critical", "role": "summary", "collapsed": False, "lines": [error]})
    if news:
        nchip = {"created": "ok", "would create": "info", "there from an earlier run": "ok", "there since the check": "critical",
                 "bad": "critical", "error": "critical", "no grant": "critical"}
        sections.append({"title": "New assets", "status": "critical" if nbad else "ok", "role": "summary",
            "collapsed": bool(rows),
            "columns": ["Host", "Asset", "FQDN", "Collection", "STIG", "Result", "Its reviews", "Why"],
            "rows": [[i.get("host", ""), i.get("asset", ""), i.get("fqdn") or "-", i.get("collection", ""),
                      "%s %s" % (i.get("benchmark", ""), i.get("revision", "")), i.get("state", ""), _new_states(items, i.get("asset")),
                      i.get("why", "")] for i in news],
            "row_status": [nchip.get(i.get("state"), "") for i in news],
            "text": "Hosts with no STIG Manager asset created only if still absent, then their reviews written and read back.",
            "text_more": ("The checklists' host names the check found no asset for: created only if still not there (one made since "
                          "the check is left, nothing is written to it and the job fails; one this plan made on an earlier run is used), with every STIG their checklists matched, then the "
                          "checklists' answers written as its reviews and read back. Its reviews are counted here; one not written is "
                          "also listed below.") if source == "import" else
                         "The hosts the check found no asset for: created only if still not there (an asset of the host's made since "
                         "the check is left, nothing is written to it and the job fails; one this plan made on an earlier run is used), with the host's STIG, then the scan's answers written as "
                         "its reviews and read back. Its reviews are counted here; one not written is also listed below."})
    if firsts:
        sections.append({"title": "Moves and STIG assignments", "status": "critical" if fbad else "ok", "role": "summary",
            "collapsed": bool(rows or news),
            "columns": ["Host", "Asset", "What", "Result", "Why"],
            "rows": [[i.get("host", ""), i.get("asset", ""), ("from %s to %s" % (i.get("from", ""), i.get("collection", ""))) if i.get("kind") == "move"
                      else "%s in %s" % (i.get("benchmark", ""), i.get("collection", "")), i.get("state", ""), i.get("why", "")] for i in firsts],
            "row_status": ["ok" if i.get("state") in fok else "critical" for i in firsts],
            "text": "Asset moves and STIG assignments checked and applied before writing reviews.",
            "text_more": "Done before the reviews, each checked again first. A move keeps the asset's reviews and their history, its STIGs, "
                         "metadata and labels; a Restricted grant in the collection it leaves loses it - an asset such a grant reaches is not "
                         "moved (a person decides). The reviews of an asset not moved, or of a STIG not assigned, are not written."})
    if rows:
        wsec = {
            "title": "Written to STIG Manager", "status": status, "role": "summary", "collapsed": False,
            "columns": ["Collection", "Asset", "Rule", "Was -> now", "State", "Why"],
            "kinds": ["wrap", "wrap", "nw", "wrap", "nw", "wrap"],
            "rows": rows, "row_status": row_st, "cell_status": cell_st,
            "text": "Approved reviews checked against STIG Manager; each was re-read first, written only if unchanged and unprotected, and read back.",
            "text_more": "Only the reviews the approval allowed (the check's plan). Each was read again first: one changed in STIG "
                         "Manager since the check is left as it is, and so is one with attachments (evidence a person "
                         "attached stays with its result) and one protected (RA, Risk Acceptance, POAM or POA&M in its "
                         "detail or comment - stigman_protect_words; Accepted, when the setting does not allow it). A written review was read back. STIG Manager keeps each "
                         "review's history: what it was is there too. No collection, user or other review was changed, nor "
                         "an asset that was there" + ("." if not firsts else
                                                      " - but the moves and STIG assignments above, each as the approval allowed it."),
        }
        if any(any(c for c in r) for r in cell_ti):
            wsec["cell_titles"] = cell_ti
        sections.append(wsec)
    elif not error and not news and not firsts:
        sections.append({"title": "Nothing to write", "status": "ok", "role": "summary", "collapsed": False,
                         "lines": ["The check's plan has no review (%d)." % planned]})
    summary = [{"label": "Written" if not check else "Would write", "value": w_n, "status": "ok"}]
    if news:
        summary.append({"label": "New assets" if not check else "Would create", "value": made, "status": "ok"})
    summary.append({
        "label": "Not written",
        "value": not_written_total,
        "status": "critical" if bad else ("warning" if n["changed since"] else ("info" if not_written_total else "ok")),
        "note": ", ".join(reason_parts) if reason_parts else "none",
    })
    for _, lbl, st_c, cnt in reason_counts:
        summary.append({"label": lbl, "value": cnt, "status": st_c})
    return {"title": title, "head_name": "STIG Manager update", "head_counts": h_counts, "head_scope": ["Check: nothing written"] if check else None,
            "status": status, "subtitle": "The reviews approved in workflow 40 (the checklist import)" if source == "import" else
                                                     "The reviews approved in workflow 'STIG - recheck and update STIG Manager' (workflow 37)",
            "summary": summary,
            "sections": sections,
            "footer": "STIG Manager: GET and POST of these reviews only%s%s%s (playbooks/stigman_update.yml)." % (
                ", and POST /assets for the new assets" if news else "",
                ", PATCH /assets/{id} for the moves (its collection only)" if [i for i in firsts if i.get("kind") == "move"] else "",
                ", PUT /assets/{id}/stigs/{benchmark} for the STIGs assigned" if [i for i in firsts if i.get("kind") == "assign"] else "")}

def stig_fixed_open(results, read_at="", max_rows=500):
    """What the STIG drift report keeps for the STIG compliance scorecard (1.58.0; the job's artifact stig_fixed_open): the
    rules the scan passes and STIG Manager still has Open, and the assets that were scanned and found in STIG Manager -
    so the scorecard also knows which hosts have none. -> {v: 1, read_at, assets: [[collection, asset]], rows: [[host,
    collection, asset, SV-number, category, title, scanned]], more: the rows left out over max_rows}"""
    assets, rows = [], []
    for c in results or []:
        sm = (c.get("stigman") or {}) if isinstance(c, dict) else {}
        if not sm or not c.get("scanned") or sm.get("status") != "found" or not sm.get("collection") or not sm.get("asset"):
            continue
        pair = [str(sm["collection"]), str(sm["asset"])]
        if pair not in assets:
            assets.append(pair)
        when = str(c.get("checklist_time") or read_at or "")
        for r in c.get("fixed_open") or []:
            key = str(r.get("key") or "")
            if key.startswith("SV-"):
                rows.append([str(c.get("host") or ""), pair[0], pair[1], re.sub(r"^(SV-\d+).*$", r"\1", key),
                             CAT.get(r.get("severity"), str(r.get("severity") or "")), " ".join(str(r.get("title") or "").split())[:160], when])
    cap = max(0, int(max_rows))
    return {"v": 1, "read_at": str(read_at or ""), "assets": assets, "rows": rows[:cap], "more": max(0, len(rows) - cap)}


def _group_recheck_rules(items):
    """Group rule-host-asset entries by STIG rule -> list of grouped_items sorted worst/commonest first.
    Preserves one entry per (host, collection, asset) so a host mapped to multiple assets/collections lists each."""
    buckets = {}
    for item in items:
        if len(item) >= 9:
            host, rec, meta_txt, why_txt, sev_in, asset, col, cid, sm_now = item[:9]
        else:
            host, rec, meta_txt, why_txt, sev_in = item[:5]
            asset, col, cid, sm_now = "", "", "", ""
        rkey = str(rec.get("key") or rec.get("v") or rec.get("ruleId") or rec.get("stigid") or "").strip()
        rtitle = str(rec.get("title") or rkey or "").strip()
        raw_s = str(rec.get("severity") or "").strip().lower()
        cat = CAT.get(raw_s, raw_s.upper() if raw_s else "")
        bk = (rkey or rtitle, cat)
        b = buckets.setdefault(bk, {
            "code": rkey or "-",
            "text": rtitle,
            "sev": sev_in,
            "sev_ord": SEV_ORDER.get(raw_s, 3),
            "meta": [],
            "hosts": [],
            "entries": [],
            "_seen": set(),
            "lines": [],
        })
        if SEV_ORDER.get(sev_in, 4) < SEV_ORDER.get(b["sev"], 4):
            b["sev"] = sev_in
        if meta_txt and meta_txt not in b["meta"]:
            b["meta"].append(meta_txt)
        h = str(host or "").strip()
        a_s = str(asset or "").strip()
        c_s = str(col or "").strip()
        cid_s = str(cid or "").strip()
        sm_s = str(sm_now or "").strip()
        if h and h not in b["hosts"]:
            b["hosts"].append(h)
        ek = (h.lower(), (cid_s or c_s).lower(), a_s.lower())
        if ek not in b["_seen"]:
            b["_seen"].add(ek)
            b["entries"].append({
                "host": h,
                "asset": a_s or h,
                "collection": c_s or "-",
                "collection_id": cid_s,
                "sm": sm_s or "-",
                "action": str(meta_txt or "").strip(),
                "why": str(why_txt or "").strip(),
            })
        if why_txt and len(b["lines"]) < 3 and why_txt not in b["lines"]:
            b["lines"].append("%s: %s" % (h, why_txt) if h else why_txt)
    out = []
    for (_, cat), b in sorted(buckets.items(), key=lambda kv: (kv[1]["sev_ord"], -len(kv[1]["entries"]), kv[0][0])):
        meta_parts = [p for p in ([cat] if cat else []) + b["meta"][:2] if p]
        out.append({
            "code": b.get("code", ""),
            "title": b["text"],
            "text": b["text"],
            "meta": " · ".join(meta_parts),
            "count": len(b["entries"]) or len(b["hosts"]),
            "hosts": b["hosts"],
            "entries": b["entries"],
            "status": b["sev"],
            "severity": b["sev"],
            "lines": b["lines"],
        })
    return out


def stig_recheck_web_sections(results, plan=None, protected=None, answer_files=None, list_max=200):
    """1.146.0 (R1-R9): Cross-server rule-grouped summary sections for STIG recheck web reports.
    All per-host detail lives inside expandable Servers rows (stig_recheck_server_view); sections below
    group findings by STIG rule with host/asset/collection/STIG-Manager-state rows and collapse secondary/notes groups."""
    results = [r for r in (results or []) if isinstance(r, dict)]
    new = [c for c in results if c.get("create") and c.get("scanned")]
    old = [c for c in results if not (c.get("create") and c.get("scanned"))]
    cap = max(1, int(list_max or 200))

    # Build Reviews to write pairs (from explicit plan when provided, else non-protected fixed/now_na/answered/carried)
    tw_pairs = []
    if plan is not None:
        for p in plan or []:
            if not isinstance(p, dict) or p.get("kind") == "create":
                continue
            was_r = SM_WORD.get((p.get("was") or {}).get("result"), "no review") if isinstance(p.get("was"), dict) and (p.get("was") or {}).get("result") else "no review"
            to_r = "Open - refreshed" if p.get("kind") == "refresh" else SM_WORD.get(p.get("result"), p.get("result") or "")
            sev = "warning" if p.get("result") == "fail" and str(p.get("severity") or "").lower() in ("high", "critical") else "info"
            rec = {"key": p.get("v") or p.get("ruleId"), "title": p.get("title"), "severity": p.get("severity")}
            asset, col, cid = _sm_target(p)
            sm_now = _was_cell(p.get("was"), p.get("revision"), p.get("earlier"))
            tw_pairs.append((p.get("host") or p.get("label") or "", rec, "%s -> %s" % (was_r, to_r), "", sev, asset, col, cid, sm_now))
    else:
        for c in old:
            h = c.get("host") or _who(c)
            asset, col, cid = _sm_target(c)
            for k, word in (("fixed", "-> Not a Finding"), ("now_na", "-> Not Applicable")):
                for r in c.get(k) or []:
                    if not r.get("sm_protect"):
                        tw_pairs.append((h, r, word, "", "info", asset, col, cid, _ask_cell(r)))
            for k in ("answered", "carried"):
                for r in c.get(k) or []:
                    if not r.get("sm_protect"):
                        now = r.get("now") or ""
                        tw_pairs.append((h, r, "answered " + SM_WORD.get(now, now), "", "warning" if now == "fail" else "info", asset, col, cid, _ask_cell(r)))

    so_pairs, pn_pairs, pr_pairs, pe_pairs, he_pairs, bh_pairs = [], [], [], [], [], []
    for c in old:
        h = c.get("host") or _who(c)
        asset, col, cid = _sm_target(c)
        for r in c.get("still_open") or []:
            det = _details_short(r)
            sev = r.get("level") or ("critical" if r.get("severity") == "high" else "warning")
            sm_now = _ask_cell(r)
            so_pairs.append((h, r, "Open · still fails", det, sev, asset, col, cid, sm_now))
            if r.get("sm_protect") and protected is None:
                pr_pairs.append((h, r, r["sm_protect"], det, "info", asset, col, cid, sm_now))
        for k, lbl in (("fixed", "Not a Finding"), ("now_na", "Not Applicable")):
            for r in c.get(k) or []:
                sm_now = _ask_cell(r)
                pn_pairs.append((h, r, lbl, "", "info", asset, col, cid, sm_now))
                if r.get("sm_protect") and protected is None:
                    pr_pairs.append((h, r, r["sm_protect"], "", "info", asset, col, cid, sm_now))
        for k in ("answered", "carried"):
            for r in c.get(k) or []:
                if r.get("sm_protect") and protected is None:
                    pr_pairs.append((h, r, r["sm_protect"], "", "info", asset, col, cid, _ask_cell(r)))
        for r in c.get("person") or []:
            pe_pairs.append((h, r, "set by person · scan fails", _details_short(r), "warning", asset, col, cid, _ask_cell(r)))
        for r in c.get("held") or []:
            he_pairs.append((h, r, "scan STIG older", r.get("no_answer") or "", "unknown", asset, col, cid, _ask_cell(r)))
        for r in c.get("by_hand") or []:
            bh_pairs.append((h, r, "manual review", r.get("no_answer") or "", "info", asset, col, cid, _ask_cell(r)))

    if protected is not None:
        for p in protected or []:
            if not isinstance(p, dict) or not p.get("protected"):
                continue
            rec = {"key": p.get("v") or p.get("ruleId"), "title": p.get("title"), "severity": p.get("severity")}
            asset, col, cid = _sm_target(p)
            sm_now = _was_cell(p.get("was"), p.get("revision"), p.get("earlier"))
            pr_pairs.append((p.get("host") or p.get("label") or "", rec, str(p["protected"]), "", "info", asset, col, cid, sm_now))

    sections = []
    primary_open = False

    def _add_grp(title, pairs, status, text, text_more="", allow_open=False):
        nonlocal primary_open
        if not pairs:
            return
        g = _group_recheck_rules(pairs)[:cap]
        is_open = bool(allow_open and not primary_open)
        if is_open:
            primary_open = True
        sec = {
            "title": title, "status": status, "role": "summary", "collapsed": not is_open,
            "count": len(g), "grouped_items": g, "text": text,
        }
        if text_more:
            sec["text_more"] = text_more
        sections.append(sec)

    _add_grp("Reviews to write by rule", tw_pairs, "info",
             "%s (%d rule-host changes)." % (_NOT_WRITTEN_NOTE, len(tw_pairs)),
             allow_open=True)
    _add_grp("Still open by rule", so_pairs,
             "critical" if any(x[4] == "critical" for x in so_pairs) else "warning",
             "Open in STIG Manager and still failing. %s." % _NOT_WRITTEN_NOTE,
             allow_open=True)
    _add_grp("Passes now by rule", pn_pairs, "ok",
             "Hosts now pass or mark Not Applicable. %s." % _NOT_WRITTEN_NOTE)
    _add_grp("Protected — left as they are", pr_pairs, "info",
             "Protected reviews (POA&M, RA, Accepted, or attachments) — never overwritten. Not written yet.",
             text_more="Skipped even after approval in workflow 'STIG - recheck and update STIG Manager'.")
    _add_grp("Set by a person — scan says Open", pe_pairs, "warning",
             "Manually marked Not a Finding/N/A after our write while scans fail — never overwritten. Not written yet.",
             text_more="Workflow 'STIG - recheck and update STIG Manager' leaves these untouched.")
    _add_grp("Held back — scan STIG older", he_pairs, "warning",
             "Evaluate-STIG ran an older STIG revision than STIG Manager. %s." % _NOT_WRITTEN_NOTE)
    _add_grp("Manual review", bh_pairs, "info",
             "Rules requiring a manual check or an answer file. Not written yet.")

    if new:
        twice = _new_twice(new)
        rows = []
        for c in sorted(new, key=_who):
            n = _new_counts(c)
            nc = c.get("create") or {}
            both = twice.get((str(nc.get("collectionId", "")), (nc.get("name") or "").lower()))
            rows.append([_who(c), nc.get("name", "") + (" - duplicate asset name" if both else ""),
                         nc.get("fqdn", "") or "-", nc.get("collection", ""),
                         "%s %s" % (nc.get("benchmark", ""), nc.get("revision", "")),
                         str(n["pass"]), str(n["fail"]), str(n["notapplicable"])])
        sections.append({
            "title": "New STIG Manager assets to create", "status": "info", "role": "summary", "collapsed": True,
            "columns": ["Host", "Asset name", "FQDN", "Collection", "STIG", "Not a Finding", "Open", "Not Applicable"],
            "rows": rows, "row_status": ["info"] * len(rows),
            "text": "Hosts with no asset in STIG Manager yet. %s." % _NOT_WRITTEN_NOTE,
        })

    if not sections:
        sections.append({
            "title": "Nothing to update in STIG Manager", "status": "ok", "role": "summary", "collapsed": False,
            "lines": ["Every checked rule matches STIG Manager; no reviews need updating."],
        })

    for sec in stig_evaluate_sections(results):
        sec["role"] = "summary"
        sec["collapsed"] = (sec.get("status") != "warning")
        sections.append(sec)

    not_done = [c for c in results if not c.get("scanned") and not c.get("nothing")]
    notes_lines = [
        "Only rules currently Open or Not Reviewed in STIG Manager were rechecked.",
        "This report never modifies STIG Manager; %s." % _NOT_WRITTEN_NOTE,
        "Expand any server row above for per-host Still open, Reviews to write, Passes now, Protected rules, and answer files.",
    ]
    if not_done:
        notes_lines.append("%d host-checklist check(s) were not rechecked; inspect Why and What to do in their server row." % len(not_done))
    sections.append({"title": "Notes", "status": "info", "role": "notes", "collapsed": True, "lines": notes_lines})

    head = recheck_headline(results)
    sections[0].update(
        top=True, start_here=[], headline=head["text"], headline_status=head["status"], summary_only=True,
    )
    return sections


class FilterModule(object):
    def filters(self):
        return {"stig_compare": stig_compare, "stig_report_sections": stig_report_sections, "stig_lines": stig_lines,
                "stig_findings": stig_findings, "stig_recheck_vulns": stig_recheck_vulns, "stig_only_rules": stig_only_rules, "stig_only_sm": stig_only_sm, "stig_recheck": stig_recheck,
                "stig_recheck_sections": stig_recheck_sections, "stig_recheck_web_sections": stig_recheck_web_sections, "stig_recheck_lines": stig_recheck_lines,
                "stig_update_plan": stig_update_plan, "stig_update_sections": stig_update_sections,
                "stig_update_protected": stig_update_protected, "stig_update_protected_section": stig_update_protected_section, "stig_update_lines": stig_update_lines,
                "stig_update_item_lines": stig_update_item_lines,
                "stig_update_report": stig_update_report, "stig_update_attachments": stig_update_attachments, "stig_recheck_headline": recheck_headline,
                "stig_answers_why": answers_why, "stig_answers_used": answers_used, "stig_fixed_open": stig_fixed_open,
                "stig_evaluate_sections": stig_evaluate_sections}
