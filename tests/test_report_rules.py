# -*- coding: utf-8 -*-
"""1.146.0: Enforcing R1-R9 render test across ALL 127 report_fit fixtures, live web pipelines
(fapolicyd daily, fapolicyd denials, STIG recheck, STIG drift, site_findings, act_old_copies),
both web looks (atlas & brief), and all four email templates.

Placeholders only: SITEA, corp.example.mil, 192.0.2.x.
"""
import glob
import json
import os
import re
import sys
import unittest
from html.parser import HTMLParser

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))

import fapolicyd_filters as fpf
import server_view_filters as svf
import site_filters as sf
import stig_filters as stf

FIX_DIR = os.path.join(REPO, "tests", "fixtures", "report_fit")
_HOST_LINE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,48}:\s+\S")
_DROP_TITLES = {
    "the hosts", "the trust database", "not read", "approve makes these",
    "did not report",
}
_FORBIDDEN_EMPTY = "No findings recorded."


class _Node:
    __slots__ = ("tag", "attrs", "classes", "children", "text")

    def __init__(self, tag, attrs):
        self.tag = tag
        self.attrs = attrs
        self.classes = set((attrs.get("class") or "").split())
        self.children = []
        self.text = []

    def own_text(self):
        return "".join(self.text).strip()

    def full_text(self):
        parts = list(self.text)
        for ch in self.children:
            parts.append(ch.full_text())
        return "".join(parts)

    def walk(self):
        yield self
        for ch in self.children:
            for n in ch.walk():
                yield n

    def find_all(self, tag=None, cls=None):
        out = []
        for n in self.walk():
            if tag and n.tag != tag:
                continue
            if cls and cls not in n.classes:
                continue
            out.append(n)
        return out


class _TreeParser(HTMLParser):
    VOID = {"meta", "link", "br", "hr", "img", "input", "path", "rect", "circle", "line", "polyline", "polygon"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {})
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        ad = {k: ("" if v is None else v) for k, v in attrs}
        node = _Node(tag, ad)
        self.stack[-1].children.append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].text.append(data)


def _parse(html):
    p = _TreeParser()
    p.feed(html)
    p.close()
    return p.root


def _env():
    import jinja2
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(os.path.join(REPO, "roles", "site_email", "templates")),
        autoescape=False,
    )
    env.filters.update(sf.FilterModule().filters())
    env.filters["safe_site_url"] = sf.safe_site_url
    return env


def _render(template_name, doc, web=True, **extra):
    ctx = {
        "_report": doc,
        "_email_footer": "AAP job 42 (SITEA report)",
        "_page_logo_cid": "",
        "_page_template": "SITEA - Report",
        "report_email_header_text": "SITEA automation report",
    }
    if web:
        ctx["_page_runs"] = []
    ctx.update(extra)
    return _env().get_template(template_name).render(**ctx)


def _is_real_host_line(txt):
    m = _HOST_LINE_RE.match(txt)
    if not m:
        return False
    p = m.group(1)
    if p.lower() in ("why", "what", "when", "where", "note", "notes", "trend", "worst", "act", "window", "status", "source", "check"):
        return False
    return "." in p or any(ch.isdigit() for ch in p)


def _check_web_rules(testcase, label, html, raw_doc):
    root = _parse(html)
    # R3: never emit stale "No findings recorded." or .srv-ok inside tr.xr
    testcase.assertNotIn(_FORBIDDEN_EMPTY, html, "%s: forbidden empty text found" % label)

    # R7: Share to Teams standard control on web pages
    testcase.assertIn("share-teams", html, "%s: missing Share to Teams control" % label)

    # R7: never a Copy button inside .srv-fix or .srv-unreached fix prose
    for fix_el in root.find_all(cls="srv-fix"):
        testcase.assertEqual(fix_el.find_all("button", cls="copy"), [], "%s: Copy button inside .srv-fix" % label)
    for copy_btn in root.find_all("button", cls="copy"):
        if "scopy" in copy_btn.classes:
            continue
        # Walk up to verify copy_btn is inside a .code block
        parent_is_code = any(copy_btn in c.children for c in root.find_all(cls="code"))
        testcase.assertTrue(parent_is_code, "%s: row/inline Copy button outside .code hint block" % label)

    # R1: Top KPI tiles present (.srv-glance, .tiles, .dtiles, or [data-cert-rollup]/[data-chrome-bar])
    has_kpi = bool(
        root.find_all(cls="srv-glance")
        or root.find_all(cls="tiles")
        or root.find_all(cls="dtiles")
        or any("data-cert-rollup" in n.attrs or "data-chrome-bar" in n.attrs for n in root.walk())
    )
    secs_in_doc = [s for s in (raw_doc.get("sections") or []) if isinstance(s, dict)]
    if secs_in_doc:
        testcase.assertTrue(has_kpi, "%s: R1 missing At a glance KPI strip at top" % label)

    # Check section order & roles in <main>
    mains = root.find_all("main")
    testcase.assertTrue(mains, "%s: missing <main>" % label)
    main = mains[0]
    role_rank = {"glance": 0, "servers": 1, "summary": 2, "notes": 3}
    seen_ranks = []
    open_summaries = []
    has_srv_tbl = bool(main.find_all("table", cls="srv-tbl"))

    for child in main.children:
        if child.tag == "div" and "tiles" in child.classes:
            seen_ranks.append((0, "tiles"))
            continue
        if child.tag != "details":
            continue
        role = child.attrs.get("data-role")
        if role not in role_rank:
            if "srv-sec" in child.classes:
                role = "servers"
            else:
                role = "summary"
        seen_ranks.append((role_rank[role], role))

        # R4: count pill required on non-glance <details> (both summary/notes and srv-sec)
        if role != "glance":
            summaries = [c for c in child.children if c.tag == "summary"]
            testcase.assertTrue(summaries, "%s: details section missing <summary>" % label)
            h2s = summaries[0].find_all("h2")
            testcase.assertTrue(h2s, "%s: details summary missing <h2>" % label)
            cnt_spans = [sp for sp in h2s[0].find_all("span", cls="count") if re.search(r"\d+", sp.full_text())]
            testcase.assertTrue(cnt_spans, "%s: R4 section missing numeric .count pill in <h2> (%s)" % (label, h2s[0].full_text()))

            h2_clean = re.sub(r"\s+\d+$", "", h2s[0].full_text().strip()).strip().lower()
            if has_srv_tbl and role != "servers":
                testcase.assertNotIn(h2_clean, _DROP_TITLES, "%s: R2 forbidden per-host section %r" % (label, h2_clean))
                testcase.assertFalse(h2_clean.startswith("healthy ("), "%s: R2 Healthy section below servers" % label)
                testcase.assertFalse(h2_clean.endswith(": fapolicyd's journal"), "%s: R2 Journal section below servers" % label)

        # R4: notes always collapsed; at most 1 non-servers summary open by default
        if role == "notes":
            testcase.assertNotIn("open", child.attrs, "%s: R4 notes section started open" % label)
        elif role == "summary" and "open" in child.attrs:
            h2s = child.children[0].find_all("h2") if child.children else []
            open_summaries.append(h2s[0].full_text() if h2s else "summary")

        # R5 & R6 inside .body
        bodies = [c for c in child.children if c.tag == "div" and "body" in c.classes]
        for body in bodies:
            # R5: check every ul.lines directly inside .body (allow notes-list / glance / passed)
            for bch in body.children:
                if bch.tag == "ul" and "lines" in bch.classes and "notes-list" not in bch.classes:
                    lis = [li for li in bch.children if li.tag == "li"]
                    testcase.assertLessEqual(len(lis), 5, "%s: R5 flat ul.lines has %d > 5 items" % (label, len(lis)))
                    if has_srv_tbl and len(lis) >= 2:
                        hp = sum(1 for li in lis if _is_real_host_line(li.full_text().strip()))
                        testcase.assertLess(hp * 2, len(lis), "%s: R2 host-prefixed flat list outside Servers" % label)
                # R6: visible direct lead <p> inside .body <= 160 chars, single line (skip chart hints/legends)
                if bch.tag == "p" and not (bch.classes & {"srv-note", "hint", "legend"}):
                    ptxt = bch.full_text().strip()
                    testcase.assertLessEqual(len(ptxt), 160, "%s: R6 visible paragraph > 160 chars (%d)" % (label, len(ptxt)))
                    testcase.assertNotIn("\n", ptxt, "%s: R6 multi-line visible lead paragraph" % label)
                # R6 / cause_overall: no wall-of-text paragraph inside .cz-ov; <= 4 numbered lines, <= 25 words each, closed details
                if bch.tag == "div" and "cz-ov" in bch.classes:
                    for ov_ch in bch.children:
                        if ov_ch.tag == "p":
                            ptxt = ov_ch.full_text().strip()
                            testcase.assertLessEqual(len(ptxt), 160, "%s: R6 visible .cz-ov paragraph > 160 chars (%d)" % (label, len(ptxt)))
                        elif ov_ch.tag == "ol" and "cz-start" in ov_ch.classes:
                            lis = [li for li in ov_ch.children if li.tag == "li"]
                            testcase.assertLessEqual(len(lis), 4, "%s: .cz-ov Start here has %d > 4 lines" % (label, len(lis)))
                            for li in lis:
                                acts = li.find_all("span", cls="cz-ov-act")
                                atxt = (acts[0].full_text() if acts else li.full_text()).strip()
                                testcase.assertLessEqual(len(atxt.split()), 25, "%s: .cz-ov visible line > 25 words (%d)" % (label, len(atxt.split())))
                        elif ov_ch.tag == "details" and "cz-full" in ov_ch.classes:
                            testcase.assertNotIn("open", ov_ch.attrs, "%s: .cz-ov full summary details started open" % label)

    # Check R1 ordering monotonicity
    ranks_only = [r for r, _ in seen_ranks]
    testcase.assertEqual(ranks_only, sorted(ranks_only), "%s: R1 out-of-order sections %s" % (label, seen_ranks))
    testcase.assertLessEqual(len(open_summaries), 1, "%s: R4 >1 summary sections open by default: %s" % (label, open_summaries))

    # R3 + R9 checks on server_view tables
    ok_hosts = set()
    for tbl in main.find_all("table", cls="srv-tbl"):
        tbodies = [c for c in tbl.children if c.tag == "tbody"]
        if not tbodies:
            continue
        trs = [c for c in tbodies[0].children if c.tag == "tr"]
        i = 0
        while i < len(trs):
            row = trs[i]
            nxt = trs[i + 1] if (i + 1 < len(trs) and "xr" in trs[i + 1].classes) else None
            if "srow" in row.classes:
                sev = row.attrs.get("data-sev", "")
                exp = row.attrs.get("data-expandable", "1")
                host_cells = row.find_all("td", cls="srv-h")
                host_txt = host_cells[0].full_text().strip() if host_cells else ""
                xbs = row.find_all("button", cls="xb")
                if sev == "ok":
                    if host_txt:
                        ok_hosts.add(host_txt.lower())
                    testcase.assertEqual(exp, "0", "%s: R3 clean OK row %r still expandable" % (label, host_txt))
                    testcase.assertEqual(xbs, [], "%s: R3 clean OK row %r has expand arrow .xb" % (label, host_txt))
                    testcase.assertIsNone(nxt, "%s: R3 clean OK row %r has tr.xr sibling" % (label, host_txt))
                elif sev == "unknown":
                    testcase.assertIsNotNone(nxt, "%s: R3 unreached row %r missing tr.xr" % (label, host_txt))
                    testcase.assertTrue(nxt.find_all(cls="srv-ev"), "%s: R3 unreached row %r missing Why (.srv-ev)" % (label, host_txt))
                    testcase.assertTrue(nxt.find_all(cls="srv-fix"), "%s: R3 unreached row %r missing What to do (.srv-fix)" % (label, host_txt))
                if exp == "1":
                    testcase.assertIsNotNone(nxt, "%s: R3 expandable row %r missing tr.xr" % (label, host_txt))
                    testcase.assertEqual(nxt.find_all(cls="srv-ok"), [], "%s: R3 empty .srv-ok inside expand row %r" % (label, host_txt))
            i += 2 if nxt is not None else 1

    # R9: NO clean OK host may appear in any summary section's action items or grouped host pills below Servers
    if ok_hosts:
        for child in main.children:
            if child.tag != "details" or child.attrs.get("data-role") != "summary":
                continue
            for pill in child.find_all(cls="host-pill"):
                ph = pill.full_text().strip().lower()
                testcase.assertNotIn(ph, ok_hosts, "%s: R9 clean OK host %r listed in summary pill" % (label, ph))
            for tbl in child.find_all("table"):
                for tb in tbl.find_all("tbody"):
                    for tr in tb.children:
                        if tr.tag == "tr":
                            tds = [td.full_text().strip() for td in tr.children if td.tag == "td"]
                            if tds and tds[0].lower() in ok_hosts:
                                testcase.fail("%s: R9 clean OK host %r has table row in summary below" % (label, tds[0]))


def _check_email_rules(testcase, label, html):
    root = _parse(html)
    testcase.assertEqual(root.find_all("script"), [], "%s: email template emitted <script>" % label)
    testcase.assertNotIn(_FORBIDDEN_EMPTY, html, "%s: email forbidden text" % label)
    for ul in root.find_all("ul", cls="lines"):
        lis = [li for li in ul.children if li.tag == "li"]
        testcase.assertLessEqual(len(lis), 5, "%s: email flat list > 5 items (%d)" % (label, len(lis)))


def _live_fapolicyd_daily_web():
    hvs = []
    names = ["app01.corp.example.mil", "app02.corp.example.mil", "web01.corp.example.mil", "web02.corp.example.mil", "db01.corp.example.mil"]
    for h in ("app01.corp.example.mil", "app02.corp.example.mil"):
        hvs.append({
            "_ff": {"state": "read", "error": "", "active": "active", "fixes": [], "by_hand": [], "journal": [], "db": {"entries": 412}},
            "_fr": {"state": "read", "error": "", "active": "active", "permissive": False, "changes": [], "blocks": [], "by_hand": [], "kept": []},
            "act_triage_result": {"ran": False},
        })
    for h in ("web01.corp.example.mil", "web02.corp.example.mil"):
        hvs.append({
            "_ff": {
                "state": "read", "error": "", "active": "active",
                "fixes": [{"kind": "access", "line": "chmod 0755 /opt/app", "why": "Path permissions blocked fapolicyd read", "effect": "Allows trusted read"}],
                "by_hand": [], "journal": ["Denied execute for /opt/app/run.py"],
                "db": {"entries": 418, "status": "ok", "source": "lmdb"},
            },
            "_fr": {
                "state": "read", "error": "", "active": "active", "permissive": False,
                "changes": [
                    {"kind": "trust", "line": "trust add /opt/app/run.py", "why": "Denied twice today", "effect": "Permits /opt/app binary"},
                    {"kind": "remove", "line": "allow perm=any all : all", "why": "Too broad — review manually", "effect": "Tightens policy", "stricter": True},
                ],
                "blocks": [{"kind": "denied", "exe": "/usr/bin/python3", "path": "/opt/app/run.py", "perm": "execute", "count": 2, "last": "09:10", "rule_no": "12", "rule": "deny_audit", "where": "10-app.rules"}],
                "by_hand": ["deny_audit perm=any all : ftype=application/x-sharedlib — custom policy"],
                "kept": ["25-remote.rules line 2: allow perm=execute all : path=/usr/bin/python3 - needed by Ansible: kept"],
            },
            "act_triage_result": {"ran": True, "summary": "Allow /opt/app/bin only, do not open /tmp"},
            "site_act_old_copies": [h + ": /usr/local/bin/act was an old copy (ACT 0.4.2): linked to current"],
        })
    hvs.append({"_ff": {"state": "not read", "error": "SSH connection timed out on port 22"},
                "_fr": {"state": "not read", "error": "SSH connection timed out on port 22"}})

    raw = fpf.fapolicyd_all_report(hvs, names, "today", "", check=False, workflow=True, web=True)
    sv = svf.fapolicyd_server_view(hvs, names, {"missing": {"db01.corp.example.mil": "SSH connection timed out on port 22"}, "workflow": True})
    return {
        "title": raw["title"],
        "status": raw["status"],
        "subtitle": "fapolicyd daily check — SITEA",
        "summary": raw.get("summary") or [],
        "sections": [sv] + list(raw.get("sections") or []),
    }


def _live_stig_recheck_web():
    # Match field scenario: 56 reviews to write, 64 still open, 4 passes now, 12 protected, + clean OK + not rechecked
    hosts = []
    names = ["rhel01.corp.example.mil", "rhel02.corp.example.mil", "rhel03.corp.example.mil", "rhel04.corp.example.mil"]
    plan = []
    prot = []
    # Distribute 56 to_write, 64 still_open, 4 passes_now, 12 protected across rhel01 & rhel02
    for idx, h in enumerate(("rhel01.corp.example.mil", "rhel02.corp.example.mil")):
        so = [{"key": "SV-257%03d" % (100 + r), "v": "V-257%03d" % (100 + r), "title": "System must enforce audit rule %d" % r,
               "severity": "high" if r == 0 else "medium", "level": "critical" if r == 0 else "warning",
               "details": "auditd rule %d missing on %s" % (r, h)} for r in range(32)]
        fx = [{"key": "SV-2580%02d" % r, "v": "V-2580%02d" % r, "title": "Fixed rule %d" % r, "severity": "medium", "sm": "fail"}
              for r in range(2)]
        an = [{"key": "SV-2581%02d" % r, "v": "V-2581%02d" % r, "title": "Answered rule %d" % r, "severity": "medium", "now": "pass"}
              for r in range(26)]
        hosts.append({
            "host": h, "scanned": True, "benchmark": "RHEL_9_STIG",
            "stigman": {"status": "found", "collection": "SITEA RHEL9", "asset": h, "revision": "V2R2"},
            "still_open": so, "fixed": fx, "now_na": [], "answered": an, "carried": [],
            "by_hand": [], "held": [], "person": [], "ignored": [],
            "answer_files": {
                "given": "staged",
                "files": [{"name": "SITEA-RHEL9-AF.xml", "sha256": "abc123def4567890", "stig": "RHEL_9_STIG"}],
                "rules": [{"v": "V-258100", "file": "SITEA-RHEL9-AF.xml", "key": "ssh_banner"}],
            },
        })
        for r in fx + an:
            plan.append({
                "host": h, "label": h, "collection": "SITEA RHEL9", "asset": h, "benchmark": "RHEL_9_STIG",
                "v": r["v"], "ruleId": r["key"], "title": r["title"], "severity": r["severity"],
                "kind": "fixed" if r in fx else "answered", "was": {"result": "fail" if r in fx else "", "status": "saved"},
                "result": "pass", "status": "submitted",
            })
        for p_idx in range(6):
            prot.append({
                "host": h, "label": h, "collection": "SITEA RHEL9", "asset": h, "benchmark": "RHEL_9_STIG",
                "v": "V-2590%02d" % p_idx, "ruleId": "SV-2590%02d" % p_idx,
                "title": "Protected POA&M rule %d" % p_idx, "severity": "medium",
                "result": "fail", "protected": "POA&M / Risk Acceptance",
            })
    # rhel03 is clean OK (nothing to recheck, 0 findings)
    hosts.append({
        "host": "rhel03.corp.example.mil", "scanned": True, "nothing": True, "benchmark": "RHEL_9_STIG",
        "stigman": {"status": "found", "collection": "SITEA RHEL9", "asset": "rhel03.corp.example.mil", "revision": "V2R2"},
        "still_open": [], "fixed": [], "now_na": [], "answered": [], "carried": [], "by_hand": [], "held": [], "person": [], "ignored": [],
    })
    # rhel04 not rechecked
    hosts.append({
        "host": "rhel04.corp.example.mil", "scanned": False, "why": "STIG Manager has no asset for rhel04",
        "stigman": {"status": "not_found", "why": "no asset in SITEA RHEL9"},
        "still_open": [], "fixed": [], "now_na": [], "answered": [], "carried": [], "by_hand": [], "held": [], "person": [], "ignored": [],
        "findings": [{"check": "stig", "id": "stig:stigman", "severity": "warning", "summary": "no asset in STIG Manager"}],
    })

    web_secs = stf.stig_recheck_web_sections(hosts, plan=plan, protected=prot)
    by_host = {h: [] for h in names}
    return sf.findings_report(
        by_host, "STIG recheck — SITEA", checks=["stig"], extra=web_secs,
        servers={
            "enabled": True, "stig_results": hosts, "stig_update_plan": plan,
            "stig_protected": prot, "stig_answer_files": {},
        },
    )


def _live_stig_drift_web():
    res = [
        {"host": "app01.corp.example.mil", "scanned": True, "benchmark": "RHEL_9_STIG",
         "drift": [{"key": "SV-257800", "title": "Firewalld enabled", "severity": "high"}], "new": [], "disagree": [], "fixed_open": []},
        {"host": "app02.corp.example.mil", "scanned": True, "benchmark": "RHEL_9_STIG",
         "drift": [], "new": [], "disagree": [], "fixed_open": []},
    ]
    return sf.findings_report(
        {"app01.corp.example.mil": [], "app02.corp.example.mil": []},
        "STIG drift report",
        missing={"db01.corp.example.mil": "Permission denied (publickey)"},
        checks=["stig"],
        servers={"enabled": True, "stig_results": res},
    )


def _live_fapolicyd_denials_web():
    hvs = [
        {"fapolicyd_facts": {"installed": True, "active": True, "permissive": False, "trust_count": 300, "journal_denials": 0}},
        {"fapolicyd_facts": {"installed": True, "active": True, "permissive": True, "trust_count": 300, "journal_denials": 2,
                             "blocks": [{"comm": "java", "path": "/opt/app/agent.jar", "count": 2}]}},
        {},
    ]
    names = ["app01.corp.example.mil", "web01.corp.example.mil", "db01.corp.example.mil"]
    miss = {"db01.corp.example.mil": "WinRM connection refused"}
    sv = svf.fapolicyd_server_view(hvs, names, {"missing": miss})
    raw = fpf.fapolicyd_denials_report(hvs, names, miss)
    return {
        "title": raw["title"], "status": raw["status"], "summary": [], "sections": [sv] + list(raw.get("sections") or []),
    }


def _live_site_findings_web():
    by_host = {
        "app01.corp.example.mil": [{"check": "certs", "id": "cert:exp", "severity": "critical", "summary": "TLS cert expires in 3 days",
                                    "fix": "Renew certificate on app01", "hint": "openssl x509 -enddate -noout -in /etc/pki/tls/certs/app.crt"}],
        "app02.corp.example.mil": [],
    }
    return sf.findings_report(by_host, "Daily health check", missing={"db01.corp.example.mil": "No route to host"},
                              checks=["certs", "stig"], servers={"enabled": True})


def _live_act_old_copies():
    base = _live_site_findings_web()
    return sf.report_act_old(base, [
        "app01.corp.example.mil: /usr/local/bin/act was an old copy (ACT 0.4.2): linked to current",
        "web02.corp.example.mil: /opt/bin/act was an old copy (ACT 0.4.1): linked to current",
    ])


class ReportRulesAllFixturesTest(unittest.TestCase):
    def test_all_127_fixtures_atlas_and_brief(self):
        paths = sorted(glob.glob(os.path.join(FIX_DIR, "*.json")))
        self.assertGreaterEqual(len(paths), 120, "Expected >=120 report_fit fixtures")
        for p in paths:
            name = os.path.basename(p)[:-5]
            with open(p, encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, list):
                doc = {"title": name, "status": "info", "sections": raw}
            elif isinstance(raw, dict) and isinstance(raw.get("doc"), dict):
                doc = raw["doc"]
            else:
                doc = raw
            if not isinstance(doc, dict) or "sections" not in doc:
                continue
            for tpl in ("report_atlas.html.j2", "report_brief.html.j2"):
                with self.subTest(fixture=name, template=tpl):
                    html = _render(tpl, doc, web=True)
                    _check_web_rules(self, "%s[%s]" % (name, tpl), html, doc)

    def test_live_pipelines_r1_to_r9(self):
        live = {
            "live_fapolicyd_daily_web": _live_fapolicyd_daily_web(),
            "live_stig_recheck_web": _live_stig_recheck_web(),
            "live_stig_drift_web": _live_stig_drift_web(),
            "live_fapolicyd_denials_web": _live_fapolicyd_denials_web(),
            "live_site_findings_web": _live_site_findings_web(),
            "live_act_old_copies": _live_act_old_copies(),
        }
        for name, doc in live.items():
            for tpl in ("report_atlas.html.j2", "report_brief.html.j2"):
                with self.subTest(live=name, template=tpl):
                    html = _render(tpl, doc, web=True)
                    _check_web_rules(self, "%s[%s]" % (name, tpl), html, doc)

                    if name == "live_fapolicyd_daily_web":
                        for heading in ("Changes to approve", "Held back for a person", "Kept: needed by Ansible",
                                        "Trust database &amp; service state", "ACT old copies"):
                            self.assertIn(heading, html)
                        self.assertIn("grp-item", html)
                        self.assertIn("2 servers", html)

                    if name == "live_stig_recheck_web":
                        self.assertIn("32 still open · 28 to write · 2 passes now · 6 protected", html)
                        for subh in ("Still open", "Reviews to write", "Passes now", "Protected", "Answer file used"):
                            self.assertIn(subh, html)
                        self.assertIn("rhel03.corp.example.mil", html)

    def test_email_templates_no_js_and_rules(self):
        docs = [
            ("fapolicyd", _live_fapolicyd_daily_web()),
            ("stig_recheck", _live_stig_recheck_web()),
            ("site_findings", _live_site_findings_web()),
        ]
        for tpl in ("report.html.j2", "report_command.html.j2", "report_portal.html.j2", "report_glass.html.j2"):
            for name, doc in docs:
                with self.subTest(email=tpl, doc=name):
                    html = _render(tpl, doc, web=False)
                    _check_email_rules(self, "%s[%s]" % (name, tpl), html)


class ReportRulesCodexRegressions1460Test(unittest.TestCase):
    """1.146.0: Regression tests for every P2 finding from Codex's 1.146.0 review."""

    def test_1460_stig_recheck_partial_coverage_unknown_and_preserves_each_failure(self):
        # 1.146.0 P2: One clean checklist must not mask another checklist's scan failure; preserve each failure.
        hosts = [
            {
                "host": "app01.corp.example.mil", "scanned": True, "nothing": True, "benchmark": "RHEL_9_STIG",
                "still_open": [], "fixed": [], "now_na": [], "answered": [], "carried": [],
                "by_hand": [], "held": [], "person": [], "ignored": [],
            },
            {
                "host": "app01.corp.example.mil", "scanned": False, "benchmark": "Apache_STIG",
                "why": "Evaluate-STIG timed out on Apache checklist",
                "still_open": [], "fixed": [], "now_na": [], "answered": [], "carried": [],
                "by_hand": [], "held": [], "person": [], "ignored": [],
            },
            {
                "host": "app01.corp.example.mil", "scanned": False, "benchmark": "PostgreSQL_STIG",
                "still_open": [], "fixed": [], "now_na": [], "answered": [], "carried": [],
                "by_hand": [], "held": [], "person": [], "ignored": [],
                "findings": [{"check": "stig", "id": "stig:stigman", "severity": "warning",
                              "summary": "No PostgreSQL asset in STIG Manager"}],
            },
        ]
        sv = svf.stig_recheck_server_view(hosts, plan=[], protected=[])
        srv = sv["servers"][0]
        self.assertEqual(srv["status"], "unknown")
        self.assertTrue(srv["expandable"])
        doc = {"title": "STIG recheck — SITEA", "status": "unknown", "sections": [sv]}
        for tpl in ("report_atlas.html.j2", "report_brief.html.j2"):
            html = _render(tpl, doc, web=True)
            _check_web_rules(self, "partial_stig[%s]" % tpl, html, doc)
            self.assertIn("Evaluate-STIG timed out on Apache checklist", html)
            self.assertIn("No PostgreSQL asset in STIG Manager", html)

    def test_1460_stig_recheck_low_and_info_retained_findings_not_ok(self):
        # 1.146.0 P2: Low/info/critical retained findings alone must never produce an OK host.
        hosts = [
            {
                "host": "low01.corp.example.mil", "scanned": True, "benchmark": "RHEL_9_STIG",
                "still_open": [], "fixed": [], "now_na": [], "answered": [], "carried": [],
                "by_hand": [], "held": [], "person": [], "ignored": [],
                "findings": [{"check": "stig", "id": "stig:answers-unused", "severity": "low",
                              "summary": "Answer file staged but unused on low01"}],
            },
            {
                "host": "info01.corp.example.mil", "scanned": True, "benchmark": "RHEL_9_STIG",
                "still_open": [], "fixed": [], "now_na": [], "answered": [], "carried": [],
                "by_hand": [], "held": [], "person": [], "ignored": [],
            },
            {
                "host": "crit01.corp.example.mil", "scanned": True, "benchmark": "RHEL_9_STIG",
                "still_open": [], "fixed": [], "now_na": [], "answered": [], "carried": [],
                "by_hand": [], "held": [], "person": [], "ignored": [],
            },
        ]
        fbh = {
            "info01.corp.example.mil": [{"check": "certs", "id": "cert:soon", "severity": "info",
                                         "summary": "TLS cert expires in 45 days"}],
            "crit01.corp.example.mil": [{"check": "certs", "id": "cert:exp", "severity": "critical",
                                         "summary": "TLS cert expired yesterday"}],
        }
        sv = svf.stig_recheck_server_view(hosts, plan=[], protected=[], findings_by_host=fbh)
        by_h = {s["host"]: s for s in sv["servers"]}
        self.assertEqual(by_h["low01.corp.example.mil"]["status"], "low")
        self.assertEqual(by_h["info01.corp.example.mil"]["status"], "info")
        self.assertEqual(by_h["crit01.corp.example.mil"]["status"], "critical")
        for s in by_h.values():
            self.assertTrue(s["expandable"])
        doc = {"title": "STIG recheck — SITEA", "status": "critical", "sections": [sv]}
        for tpl in ("report_atlas.html.j2", "report_brief.html.j2"):
            html = _render(tpl, doc, web=True)
            _check_web_rules(self, "retained_stig[%s]" % tpl, html, doc)
            self.assertIn("Answer file staged but unused on low01", html)
            self.assertIn("TLS cert expires in 45 days", html)
            self.assertIn("TLS cert expired yesterday", html)

    def test_1460_findings_render_alongside_subsections_cert_and_act(self):
        # 1.146.0 P2: Subsections (e.g. ACT old copies) must never hide ordinary srv.findings (e.g. cert alert).
        doc = _live_act_old_copies()
        for tpl in ("report_atlas.html.j2", "report_brief.html.j2"):
            html = _render(tpl, doc, web=True)
            _check_web_rules(self, "cert_and_act[%s]" % tpl, html, doc)
            self.assertIn("TLS cert expires in 3 days", html)
            self.assertIn("Renew certificate on app01", html)
            self.assertIn("/usr/local/bin/act was an old copy", html)

    def test_1460_not_read_moves_entries_and_preserves_ad_source_computers(self):
        # 1.146.0 P2: Removing 'Not read' by title must preserve AD source-computer errors and move DC errors.
        ad_res = {
            "dcs": [
                {"host": "dc01.corp.example.mil", "dc": "DC01", "domain": "corp.example.mil", "read": True},
                {"host": "dc02.corp.example.mil", "dc": "DC02", "domain": "corp.example.mil", "read": False, "error": "WinRM failed"},
            ],
            "problems": [],
            "low_problems": [],
        }
        doc = {
            "title": "AD lockout check — SITEA",
            "status": "warning",
            "sections": svf.ad_server_view(ad_res) + [
                {
                    "title": "Not read",
                    "status": "warning",
                    "text": "What could not be read:",
                    "lines": [
                        "dc02: UNREACHABLE - WinRM failed",
                        "dc01 (accounts): access denied reading Security log",
                        "ws01 (source computer): UNREACHABLE - WinRM connection timed out",
                        "ws02 (source computer): Access is denied",
                    ],
                },
            ],
        }
        tidied = sf.report_tidy(doc)
        sv = next(s for s in tidied["sections"] if s.get("server_view"))
        by_h = {s["host"]: s for s in sv["servers"]}
        self.assertEqual(by_h["dc01.corp.example.mil"]["status"], "unknown")
        self.assertTrue(by_h["dc01.corp.example.mil"]["expandable"])
        for tpl in ("report_atlas.html.j2", "report_brief.html.j2"):
            html = _render(tpl, doc, web=True)
            _check_web_rules(self, "ad_not_read[%s]" % tpl, html, doc)
            self.assertIn("access denied reading Security log", html)
            self.assertIn("ws01 (source computer): UNREACHABLE - WinRM connection timed out", html)
            self.assertIn("ws02 (source computer): Access is denied", html)

    def test_1460_fapolicyd_collection_journal_makes_host_not_ok(self):
        # A collection journal makes a journal-only host non-OK, with repeated entries folded into samples.
        jlines = ["fapolicyd[%d]: TrustDB warning item %d" % (1000 + i, i) for i in range(12)]
        hvs = [
            {
                "_ff": {"state": "read", "error": "", "active": "active", "fixes": [], "by_hand": [], "journal": jlines, "db": {}},
                "_fr": {"state": "read", "error": "", "active": "active", "permissive": False, "changes": [], "blocks": [], "by_hand": [], "kept": []},
            },
            {
                "_ff": {"state": "read", "error": "", "active": "active", "fixes": [], "by_hand": [], "journal": [], "db": {}},
                "_fr": {"state": "read", "error": "", "active": "active", "permissive": False, "changes": [], "blocks": [], "by_hand": [], "kept": []},
            },
        ]
        names = ["jhost01.corp.example.mil", "clean01.corp.example.mil"]
        sv = svf.fapolicyd_server_view(hvs, names, {"workflow": False})
        by_h = {s["host"]: s for s in sv["servers"]}
        self.assertEqual(by_h["jhost01.corp.example.mil"]["status"], "low")
        self.assertTrue(by_h["jhost01.corp.example.mil"]["expandable"])
        self.assertNotIn("clean", by_h["jhost01.corp.example.mil"]["worst"].lower())
        self.assertEqual(by_h["clean01.corp.example.mil"]["status"], "ok")
        ok_tile = next(t for t in sv["tiles"] if t["label"] == "fapolicyd OK")
        self.assertEqual(ok_tile["value"], 1)
        doc = {"title": "fapolicyd — SITEA", "status": "low", "sections": [sv]}
        for tpl in ("report_atlas.html.j2", "report_brief.html.j2"):
            html = _render(tpl, doc, web=True)
            _check_web_rules(self, "fap_journal[%s]" % tpl, html, doc)
            plain = re.sub(r"<[^>]+>", "", html)
            self.assertIn("fapolicyd[...]: TrustDB warning item ... x12", plain)
            for jl in jlines[:2]:
                self.assertIn(jl, plain)
            for jl in jlines[2:]:
                self.assertNotIn(jl, plain)

    def test_1460_fapolicyd_workflow_off_excludes_held_from_approvable(self):
        # 1.146.0 P2: Workflow-off reports must exclude held host/rule pairs from Changes to approve.
        hvs = [{
            "_ff": {"state": "read", "error": "", "active": "active", "fixes": [], "by_hand": [], "journal": [], "db": {}},
            "_fr": {
                "state": "read", "error": "", "active": "active", "permissive": False,
                "changes": [
                    {"kind": "trust", "line": "trust add /opt/app/run.py", "why": "Denied today", "effect": "Allows binary"},
                    {"kind": "remove", "line": "allow perm=any all : all", "why": "Too broad", "effect": "Tightens rules", "stricter": True},
                    {"kind": "mode", "line": "permissive: 0 -> 1", "why": "Disable enforcing", "effect": "Switches to permissive"},
                ],
                "blocks": [], "by_hand": [], "kept": [],
            },
        }]
        names = ["web01.corp.example.mil"]
        for wf in (False, True):
            rep = fpf.fapolicyd_all_report(hvs, names, "today", "", check=False, workflow=wf, web=True)
            secs = {s["title"]: s for s in rep["sections"]}
            chg_codes = [g["code"] for g in secs["Changes to approve"]["grouped_items"]]
            held_codes = [g["code"] for g in secs["Held back for a person"]["grouped_items"]]
            self.assertEqual(chg_codes, ["trust add /opt/app/run.py"])
            self.assertIn("allow perm=any all : all", held_codes)
            self.assertIn("permissive: 0 -> 1", held_codes)

    def test_1460_fapolicyd_not_installed_grouped_never_sliced(self):
        # 1.146.0 P2: Installation exceptions must be grouped across all affected hosts, never dropped by [:5].
        ni_names = ["ni%02d.corp.example.mil" % i for i in range(1, 7)]
        names = ["ok01.corp.example.mil"] + ni_names
        hvs = [{
            "_ff": {"state": "read", "error": "", "active": "active", "fixes": [], "by_hand": [], "journal": [], "db": {}},
            "_fr": {"state": "read", "error": "", "active": "active", "permissive": False, "changes": [], "blocks": [], "by_hand": [], "kept": []},
        }] + [
            {"_ff": {"state": "not installed"}, "_fr": {"state": "not installed"}} for _ in ni_names
        ]
        rep = fpf.fapolicyd_all_report(hvs, names, "today", "", check=False, workflow=True, web=True)
        sv = svf.fapolicyd_server_view(hvs, names, {"workflow": True})
        by_h = {s["host"]: s for s in sv["servers"]}
        for h in ni_names:
            self.assertNotEqual(by_h[h]["status"], "ok")
        doc = {"title": rep["title"], "status": rep["status"], "sections": [sv] + list(rep["sections"])}
        for tpl in ("report_atlas.html.j2", "report_brief.html.j2"):
            html = _render(tpl, doc, web=True)
            _check_web_rules(self, "fap_not_installed[%s]" % tpl, html, doc)
            self.assertIn("fapolicyd not installed", html)
            for h in ni_names:
                self.assertIn(h, html)

    def test_1460_fapolicyd_ok_tile_counts_final_ok_rows_only(self):
        # 1.146.0 P2: The fapolicyd OK tile must count only final OK rows, never permissive hosts with denials.
        names = [
            "ok01.corp.example.mil", "perm01.corp.example.mil", "chg01.corp.example.mil",
            "held01.corp.example.mil", "down01.corp.example.mil", "miss01.corp.example.mil",
        ]
        hvs = [
            {
                "_ff": {"state": "read", "active": "active", "fixes": [], "by_hand": [], "journal": [], "db": {}},
                "_fr": {"state": "read", "active": "active", "permissive": False, "changes": [], "blocks": [], "by_hand": [], "kept": []},
            },
            {
                "_ff": {"state": "read", "active": "active", "fixes": [], "by_hand": [], "journal": [], "db": {}},
                "_fr": {
                    "state": "read", "active": "active", "permissive": True, "changes": [],
                    "blocks": [{"kind": "would deny", "exe": "/usr/bin/python3", "path": "/opt/app/x.py", "perm": "execute", "count": 3}],
                    "by_hand": [], "kept": [],
                },
            },
            {
                "_ff": {"state": "read", "active": "active", "fixes": [], "by_hand": [], "journal": [], "db": {}},
                "_fr": {
                    "state": "read", "active": "active", "permissive": False,
                    "changes": [{"kind": "trust", "line": "trust add /opt/app/y.py", "why": "Denied", "effect": "Allow"}],
                    "blocks": [], "by_hand": [], "kept": [],
                },
            },
            {
                "_ff": {"state": "read", "active": "active", "fixes": [], "by_hand": [], "journal": [], "db": {}},
                "_fr": {
                    "state": "read", "active": "active", "permissive": False,
                    "changes": [{"kind": "remove", "line": "allow perm=any all : all", "why": "Broad", "effect": "Tighten", "stricter": True}],
                    "blocks": [], "by_hand": [], "kept": [],
                },
            },
            {
                "_ff": {"state": "read", "active": "inactive", "fixes": [], "by_hand": [], "journal": [], "db": {}},
                "_fr": {"state": "read", "active": "inactive", "permissive": False, "changes": [], "blocks": [], "by_hand": [], "kept": []},
            },
            {"_ff": {"state": "not read", "error": "SSH timeout"}, "_fr": {"state": "not read", "error": "SSH timeout"}},
        ]
        sv = svf.fapolicyd_server_view(hvs, names, {"workflow": True})
        ok_rows = [s["host"] for s in sv["servers"] if s["status"] == "ok"]
        self.assertEqual(ok_rows, ["ok01.corp.example.mil"])
        ok_tile = next(t for t in sv["tiles"] if t["label"] == "fapolicyd OK")
        self.assertEqual(ok_tile["value"], 1)

        # Permissive-only fleet must show 0 on fapolicyd OK tile
        sv_perm = svf.fapolicyd_server_view([hvs[1]], ["perm01.corp.example.mil"], {"workflow": True})
        ok_tile_perm = next(t for t in sv_perm["tiles"] if t["label"] == "fapolicyd OK")
        self.assertEqual(ok_tile_perm["value"], 0)

    def test_1484_cause_overall_long_prose_renders_concise_start_here_and_closed_details(self):
        # 1.148.4: What to do first (cause_overall) never renders a ~150-word wall of text; max 4 numbered lines + chips + closed details.
        prose = (
            "First, repair the Kerberos SPN mismatch and time drift (P1, P2) on win-dc01.corp.example.mil and "
            "win-dc02.corp.example.mil because repeated ticket rejections are blocking downstream Windows services "
            "across SITEA and causing cascading authentication timeouts for every dependent application pool. "
            "Second, clear full disk space on the system volume of win-app01.corp.example.mil (P3) before restarting "
            "the application service so event log rotation can resume cleanly without dropping records. "
            "Third, renew the expired TLS binding on win-web01.corp.example.mil (P4) which is triggering schannel "
            "handshake failures every minute. "
            "Fourth, check DNS forwarder reachability from win-db01.corp.example.mil (P5) toward 192.0.2.53. "
            "Fifth, review harmless startup chatter on win-util01.corp.example.mil (P6) during the next window."
        )
        items = [
            {"id": "P%d" % i, "level": "critical" if i <= 2 else "warning", "title": "Event %d" % i,
             "hosts": ["win-dc01.corp.example.mil", "win-dc02.corp.example.mil"] if i <= 2 else ["win-app01.corp.example.mil"],
             "count": 10 * i, "examples": [{"time": "08:10", "host": "win-dc01", "message": "Kerberos error %d" % i}]}
            for i in range(1, 6)
        ]
        parsed = sf.act_causes.parse({
            "overall": prose,
            "causes": [{"key": "kerb-spn", "title": "Kerberos SPN mismatch", "patterns": ["P1", "P2"],
                        "hosts": ["win-dc01.corp.example.mil"], "confidence": 85,
                        "steps": [{"do": "Check SPN.", "cmd": "setspn -L win-dc01", "why": "Confirm registration."}]}],
            "noise": [],
        }, [i["id"] for i in items])
        cc = sf.report_cause_cards(parsed, items, {"noun": "pattern", "overall": prose})
        web_doc = {
            "title": "Windows log analysis — SITEA", "status": "critical",
            "summary": [{"label": "Patterns", "value": 5, "status": "critical"}],
            "sections": cc["web"],
        }
        for tpl in ("report_atlas.html.j2", "report_brief.html.j2"):
            html = _render(tpl, web_doc, web=True)
            _check_web_rules(self, "cause_overall[%s]" % tpl, html, web_doc)
            root = _parse(html)
            ols = root.find_all("ol", cls="cz-start")
            self.assertEqual(len(ols), 1, tpl)
            lis = [li for li in ols[0].children if li.tag == "li"]
            self.assertEqual(len(lis), 4, tpl)
            self.assertIn("P1", html)
            self.assertIn('title="win-dc01.corp.example.mil"', html)
            dets = root.find_all("details", cls="cz-full")
            self.assertEqual(len(dets), 1, tpl)
            self.assertNotIn("open", dets[0].attrs, tpl)
            self.assertIn("ACT's full summary", dets[0].full_text(), tpl)

        email_doc = {
            "title": "Windows log analysis — SITEA", "status": "critical",
            "summary": [{"label": "Patterns", "value": 5, "status": "critical"}],
            "sections": cc["email"],
        }
        for tpl in ("report.html.j2", "report_command.html.j2", "report_portal.html.j2", "report_glass.html.j2"):
            html = _render(tpl, email_doc, web=False)
            _check_email_rules(self, "cause_overall_email[%s]" % tpl, html)
            self.assertIn("Start here", html, tpl)
            self.assertIn("ACT&#39;s full summary", html, tpl)
            self.assertIn('title="win-dc01.corp.example.mil"', html, tpl)


if __name__ == "__main__":
    unittest.main()
