#!/usr/bin/env python3
"""Tests for 1.148.4 STIG recheck and STIG Manager write report clarity:
- Every rule-host row in recheck sections carries collection + asset (+ collectionId on hover) + current STIG Manager result/status/date.
- Plain "Not written yet - written after approval in workflow 'STIG - recheck and update STIG Manager'" wording.
- One host mapped to multiple assets/collections lists each separately.
- Write report "Written to STIG Manager" table carries Collection | Asset | Rule | Was -> now | State | Why,
  every not-written row has a reason, summary chips break down not-written by reason, and Submitted reviews
  are written directly unless a guard applies (protected, attachments, changed since, rejected, no grant).
- Renders cleanly across email, web, plain text, and Teams share hooks.
"""
import html as html_mod
import importlib.util
import os
import re
import sys
import unittest

from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "plugins", "filter"))
sys.path.insert(0, os.path.join(ROOT, "roles", "stigman_update", "library"))
import ansible.module_utils  # noqa: E402
ansible.module_utils.__path__.append(os.path.join(ROOT, "plugins", "module_utils"))
sys.path.insert(0, os.path.join(ROOT, "plugins", "module_utils"))

import stig_filters as sf
import server_view_filters as svf
import site_filters as sitef
import site_stigman_update as smu


NOT_WRITTEN_EXACT = "Not written yet - written after approval in workflow 'STIG - recheck and update STIG Manager'"


def _make_env():
    tpl_dir = os.path.join(ROOT, "roles", "site_email", "templates")
    env = Environment(loader=FileSystemLoader(tpl_dir), undefined=StrictUndefined)
    for mod in (sitef, sf, svf):
        for k, fn in mod.FilterModule().filters().items():
            env.filters[k] = fn
    # Minimal extra filters referenced by web/email templates if any
    for mod_name in ("report_head_filters", "report_page_filters"):
        p = os.path.join(ROOT, "plugins", "filter", mod_name + ".py")
        if os.path.exists(p):
            spec = importlib.util.spec_from_file_location(mod_name, p)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            for k, fn in m.FilterModule().filters().items():
                env.filters[k] = fn
    return env


def _sm_host(collection, collection_id, asset, asset_id, revision="V2R9", reviews=None, rules=None):
    revs = reviews or {}
    rls = rules or {k: {"v": "V-" + k.split("-")[1], "rule": k + "r1_rule", "severity": "medium", "title": "Rule " + k}
                    for k in revs}
    return {
        "status": "found",
        "why": "",
        "collection": collection,
        "collectionId": str(collection_id),
        "asset": asset,
        "assetId": str(asset_id),
        "benchmark": "RHEL_9_STIG",
        "revision": revision,
        "reviews": revs,
        "rules": rls,
        "earlier": {},
    }


def _scan(findings, revision="V2R9", when="2026-11-20T10:00:00Z"):
    its = [
        {"key": k, "v": "V-" + k.split("-")[1], "rule": k + "r1_rule", "stigid": "", "result": res,
         "severity": "medium", "title": "Rule " + k, "details": "Evaluate-STIG detail for " + k}
        for k, res in sorted(findings.items())
    ]
    return {
        "scanned": True,
        "scanner": "Evaluate-STIG",
        "benchmark": "RHEL_9_STIG",
        "stig_version": revision,
        "time": when,
        "items": its,
        "selected": True,
        "vulns_asked": len(its),
    }


class RecheckReportTargetsTest(unittest.TestCase):
    """Recheck report rows show collection + asset + collectionId hover + STIG Manager state + Not written yet."""

    def _build_fixture(self):
        # Host 1: app01.corp.example.mil mapped to TWO collections/assets (multi-asset host)
        ours_open = "Checked by the STIG recheck (site-automation), approved in AAP: Open on 2026-11-01."
        sm_a = _sm_host(
            "SITEA Linux", "11", "app01-os", "101", revision="V2R9",
            reviews={
                "SV-288829": {"result": "fail", "status": "submitted", "ts": "2026-11-05T09:15:00Z", "rule": "SV-288829r1_rule"},
                "SV-288830": {"result": "fail", "status": "submitted", "ts": "2026-11-05T09:15:00Z", "rule": "SV-288830r1_rule"},
                "SV-288831": {"result": "fail", "status": "accepted", "ts": "2026-10-12T08:00:00Z", "rule": "SV-288831r1_rule",
                              "protect": "'POA&M' in its comment"},
                "SV-288832": {"result": "pass", "status": "submitted", "ts": "2026-11-10T12:00:00Z", "rule": "SV-288832r1_rule",
                              "comment": True, "ours": ours_open, "ours_said": "fail"},
            },
        )
        sm_b = _sm_host(
            "SITEA Web", "22", "app01-web", "202", revision="V2R9",
            reviews={
                "SV-288829": {"result": "fail", "status": "submitted", "ts": "2026-11-04T07:00:00Z", "rule": "SV-288829r1_rule"},
                "SV-288830": {"result": "fail", "status": "saved", "ts": "2026-11-03T07:00:00Z", "rule": "SV-288830r1_rule"},
            },
        )
        # Host 2: db01.corp.example.mil scanned with older revision -> Held back
        sm_c = _sm_host(
            "SITEA Database", "33", "db01-pg", "303", revision="V2R9",
            reviews={
                "SV-288833": {"result": "fail", "status": "submitted", "ts": "2026-11-01T00:00:00Z", "rule": "SV-288833r2_rule"},
            },
            rules={"SV-288833": {"v": "V-288833", "rule": "SV-288833r2_rule", "severity": "high", "title": "Rule SV-288833"}},
        )
        res_a = sf.stig_recheck(sm_a, [_scan({"SV-288829": "pass", "SV-288830": "fail", "SV-288831": "pass", "SV-288832": "fail"})],
                                "app01.corp.example.mil", which=["open", "not_reviewed", "person"])[0]
        res_b = sf.stig_recheck(sm_b, [_scan({"SV-288829": "pass", "SV-288830": "fail"})],
                                "app01.corp.example.mil")[0]
        res_c = sf.stig_recheck(sm_c, [_scan({"SV-288833": "pass"}, revision="V2R8")],
                                "db01.corp.example.mil")[0]
        results = [res_a, res_b, res_c]
        plan = sf.stig_update_plan(results, day="2026-11-20")
        prot = sf.stig_update_protected(results, day="2026-11-20")
        return results, plan, prot

    def test_all_six_recheck_sections_have_collection_asset_sm_state_and_not_written_note(self):
        results, plan, prot = self._build_fixture()
        web_secs = sf.stig_recheck_web_sections(results, plan=plan, protected=prot)
        by_prefix = {}
        for s in web_secs:
            for pfx in ("Reviews to write", "Passes now", "Still open", "Protected", "Set by a person", "Held back"):
                if s.get("title", "").startswith(pfx):
                    by_prefix[pfx] = s
        self.assertEqual(set(by_prefix.keys()),
                         {"Reviews to write", "Passes now", "Still open", "Protected", "Set by a person", "Held back"})
        for pfx, sec in by_prefix.items():
            # Plain lead text <= 160 chars (R6) and states nothing was written yet
            self.assertLessEqual(len(sec["text"]), 160, pfx)
            self.assertNotIn("\n", sec["text"], pfx)
            self.assertIn("Not written yet", sec["text"], pfx)
            if pfx in ("Reviews to write", "Passes now", "Still open", "Held back"):
                self.assertIn(NOT_WRITTEN_EXACT, sec["text"], pfx)
            self.assertNotIn("queued for STIG Manager update", (sec["text"] + " " + sec.get("text_more", "")).lower())
            # Every grouped entry carries host, asset, collection, collection_id, and current STIG Manager result/status/date
            self.assertTrue(sec.get("grouped_items"), pfx)
            for g in sec["grouped_items"]:
                self.assertTrue(g.get("entries"), (pfx, g["code"]))
                for e in g["entries"]:
                    self.assertTrue(e["host"], (pfx, e))
                    self.assertTrue(e["asset"], (pfx, e))
                    self.assertNotEqual(e["collection"], "-", (pfx, e))
                    self.assertTrue(e["collection_id"], (pfx, e))
                    self.assertRegex(e["sm"], r"\d{4}-\d{2}-\d{2}", (pfx, e))

        # Multi-asset host (app01.corp.example.mil) lists BOTH SITEA Linux/app01-os (id 11) and SITEA Web/app01-web (id 22)
        for pfx in ("Reviews to write", "Passes now", "Still open"):
            entries = [e for g in by_prefix[pfx]["grouped_items"] for e in g["entries"] if e["host"] == "app01.corp.example.mil"]
            targets = [(e["collection"], e["collection_id"], e["asset"]) for e in entries]
            self.assertIn(("SITEA Linux", "11", "app01-os"), targets, pfx)
            self.assertIn(("SITEA Web", "22", "app01-web"), targets, pfx)

    def test_email_and_server_view_carry_targets_and_hover(self):
        results, plan, prot = self._build_fixture()
        email_secs = sf.stig_update_sections(plan) + sf.stig_update_protected_section(prot) + sf.stig_recheck_sections(results)
        for s in email_secs:
            if s.get("title", "").startswith(("Approve writes", "Open in STIG Manager", "Still Open", "Set by a person", "Held back", "Protected")):
                self.assertIn("Not written yet", s.get("text", ""), s["title"])
                if s.get("rows"):
                    self.assertTrue(s.get("cell_titles"), s["title"])
                    flat_titles = [t for row in s["cell_titles"] for t in row if t]
                    self.assertTrue(any(t.startswith("collectionId: ") for t in flat_titles), s["title"])

        sv = svf.stig_recheck_server_view(results, plan=plan, protected=prot)
        app_row = [r for r in sv["servers"] if r["host"] == "app01.corp.example.mil"][0]
        all_items = [it for sub in app_row["subs"] for it in sub.get("items") or []]
        metas = [it["meta"] for it in all_items]
        self.assertTrue(any("SITEA Linux / app01-os" in m for m in metas))
        self.assertTrue(any("SITEA Web / app01-web" in m for m in metas))
        self.assertTrue(any("2026-11-05" in m for m in metas))
        self.assertTrue(any(it.get("meta_title") == "collectionId: 11" for it in all_items))
        self.assertTrue(any(it.get("meta_title") == "collectionId: 22" for it in all_items))
        for it in all_items:
            self.assertNotIn("Queued for STIG Manager approval", it.get("fix", ""))


class WriteReportAndSubmittedTest(unittest.TestCase):
    """Write report table, summary chips, reasons on every non-written row, and Submitted review handling."""

    class FakeSM(object):
        def __init__(self, db, files=None, rejected=None, no_grant=None):
            self.db = db
            self.files = files or {}
            self.rejected = rejected or {}
            self.no_grant = set(no_grant or ())
            self.posts = []

        def review(self, c, a, rule):
            return self.db.get((str(c), str(a), rule))

        def attachments(self, c, a, rule):
            return self.files.get((str(c), str(a), rule), (0, []))

        def write(self, c, a, reviews):
            if str(c) in self.no_grant:
                raise RuntimeError("HTTP 403 from /collections/%s/reviews/%s: no grant" % (c, a))
            self.posts.append((str(c), str(a), reviews))
            rej = []
            ok = 0
            for r in reviews:
                if r["ruleId"] in self.rejected:
                    rej.append({"ruleId": r["ruleId"], "reason": self.rejected[r["ruleId"]]})
                    continue
                self.db[(str(c), str(a), r["ruleId"])] = {
                    "result": r["result"], "status": {"label": r["status"]},
                    "ts": "2026-11-20T12:00:00Z", "comment": r["comment"], "detail": r["detail"],
                }
                ok += 1
            return {"affected": {"updated": ok, "inserted": 0}, "rejected": rej}

    def _plan_item(self, col, cid, asset, aid, v, rule, was_res="fail", was_st="submitted", was_ts="2026-11-05T09:15:00Z",
                   want_res="pass", want_st="submitted"):
        return {
            "host": "app01.corp.example.mil",
            "collection": col,
            "collectionId": str(cid),
            "asset": asset,
            "assetId": str(aid),
            "benchmark": "RHEL_9_STIG",
            "revision": "V2R9",
            "v": v,
            "ruleId": rule,
            "result": want_res,
            "status": want_st,
            "detail": "Evaluate-STIG pass on app01.corp.example.mil",
            "comment": "Checked by the STIG recheck (site-automation), approved in AAP.",
            "engine": {"type": "script", "product": "Evaluate-STIG", "version": "1.26"},
            "was": {"result": was_res, "status": was_st, "ts": was_ts},
            "line": "app01.corp.example.mil RHEL_9_STIG %s: Open -> Not a Finding" % v,
        }

    def test_submitted_review_written_and_all_skip_reasons_explained(self):
        plan = [
            # 1) Submitted Open review -> written directly (NOT skipped for being Submitted)
            self._plan_item("SITEA Linux", "11", "app01-os", "101", "V-288829", "SV-288829r1_rule"),
            # 2) Changed since check
            self._plan_item("SITEA Linux", "11", "app01-os", "101", "V-288830", "SV-288830r1_rule"),
            # 3) Protected (POA&M added since check)
            self._plan_item("SITEA Linux", "11", "app01-os", "101", "V-288831", "SV-288831r1_rule"),
            # 4) Has attachments
            self._plan_item("SITEA Linux", "11", "app01-os", "101", "V-288832", "SV-288832r1_rule"),
            # 5) Rejected by STIG Manager API (with reason)
            self._plan_item("SITEA Linux", "11", "app01-os", "101", "V-288833", "SV-288833r1_rule"),
            # 6) Already matching target result/status
            self._plan_item("SITEA Linux", "11", "app01-os", "101", "V-288834", "SV-288834r1_rule"),
            # 7) No grant on collection 22
            self._plan_item("SITEA Web", "22", "app01-web", "202", "V-288829", "SV-288829r1_rule"),
        ]
        db = {
            ("11", "101", "SV-288829r1_rule"): {"result": "fail", "status": {"label": "submitted"}, "ts": "2026-11-05T09:15:00Z", "detail": "Evaluate-STIG", "comment": ""},
            ("11", "101", "SV-288830r1_rule"): {"result": "fail", "status": {"label": "submitted"}, "ts": "2026-11-18T11:00:00Z", "detail": "Updated by reviewer", "comment": ""},
            ("11", "101", "SV-288831r1_rule"): {"result": "fail", "status": {"label": "submitted"}, "ts": "2026-11-05T09:15:00Z", "detail": "Evaluate-STIG", "comment": "Open POA&M 2026-42"},
            ("11", "101", "SV-288832r1_rule"): {"result": "fail", "status": {"label": "submitted"}, "ts": "2026-11-05T09:15:00Z", "detail": "Evaluate-STIG", "comment": ""},
            ("11", "101", "SV-288833r1_rule"): {"result": "fail", "status": {"label": "submitted"}, "ts": "2026-11-05T09:15:00Z", "detail": "Evaluate-STIG", "comment": ""},
            ("11", "101", "SV-288834r1_rule"): {"result": "pass", "status": {"label": "submitted"}, "ts": "2026-11-05T09:15:00Z", "detail": "Evaluate-STIG", "comment": ""},
            ("22", "202", "SV-288829r1_rule"): {"result": "fail", "status": {"label": "submitted"}, "ts": "2026-11-05T09:15:00Z", "detail": "Evaluate-STIG", "comment": ""},
        }
        sm = self.FakeSM(
            db,
            files={("11", "101", "SV-288832r1_rule"): (1, ["evidence.pdf"])},
            rejected={"SV-288833r1_rule": "status is not allowed for the result"},
            no_grant=["22"],
        )
        items = smu.update({"plan": plan}, sm, False)
        self.assertEqual([i["state"] for i in items],
                         ["written", "changed since", "protected", "has attachments", "rejected", "already so", "no grant"])
        # Verify Submitted review V-288829 in SITEA Linux WAS posted directly with status='submitted'
        posted_rules = [(c, a, r["ruleId"], r["status"]) for c, a, rs in sm.posts for r in rs]
        self.assertIn(("11", "101", "SV-288829r1_rule", "submitted"), posted_rules)
        # Verify every item carries collection + collectionId + asset
        for i in items:
            self.assertTrue(i.get("collection"))
            self.assertTrue(i.get("collectionId"))
            self.assertTrue(i.get("asset"))

        rep = sf.stig_update_report(items, check=False, error="", planned=len(plan))
        sec = [s for s in rep["sections"] if s["title"] == "Written to STIG Manager"][0]
        self.assertEqual(sec["columns"], ["Collection", "Asset", "Rule", "Was -> now", "State", "Why"])
        self.assertEqual(len(sec["rows"]), len(plan))
        for idx, row in enumerate(sec["rows"]):
            col, asset, rule, was_now, state, why = row
            self.assertIn(col, ("SITEA Linux", "SITEA Web"))
            self.assertIn(asset, ("app01-os", "app01-web"))
            self.assertIn("2026-11-05", was_now)
            self.assertIn("->", was_now)
            self.assertTrue(sec["cell_titles"][idx][0].startswith("collectionId: "))
            if state != "written":
                self.assertTrue(why.strip(), "Not-written row must have a reason: %r" % (row,))
        # Rejected row preserves STIG Manager's reason
        rej_row = [r for r in sec["rows"] if r[4] == "rejected"][0]
        self.assertIn("status is not allowed for the result", rej_row[5])
        # Summary chips: Written N, Not written N with by-reason note + individual reason chips
        by_lbl = {s["label"]: s for s in rep["summary"]}
        self.assertEqual(by_lbl["Written"]["value"], 1)
        self.assertEqual(by_lbl["Not written"]["value"], 6)
        for reason_kw in ("changed since", "protected", "has attachments", "rejected", "no grant", "already so"):
            self.assertIn(reason_kw, by_lbl["Not written"]["note"])
        self.assertEqual(by_lbl["Changed since"]["value"], 1)
        self.assertEqual(by_lbl["Protected"]["value"], 1)
        self.assertEqual(by_lbl["Has attachments"]["value"], 1)
        self.assertEqual(by_lbl["Rejected"]["value"], 1)
        self.assertEqual(by_lbl["No grant"]["value"], 1)

    def test_render_email_web_text_and_teams_hooks(self):
        env = _make_env()
        # 1) Write report renders cleanly across all email + web templates + plain text
        plan_item = self._plan_item("SITEA Linux", "11", "app01-os", "101", "V-288829", "SV-288829r1_rule")
        items = [
            dict(plan_item, state="written", why="", after={"result": "pass", "status": "submitted", "ts": "2026-11-20T12:00:00Z"}),
            dict(plan_item, collection="SITEA Web", collectionId="22", asset="app01-web", v="V-288833",
                 state="rejected", why="status is not allowed for the result",
                 before={"result": "fail", "status": "submitted", "ts": "2026-11-05T09:15:00Z"}),
        ]
        wrep = sitef.report_tidy(sf.stig_update_report(items, check=False, planned=2))
        txt = sitef.report_text(wrep)
        self.assertIn("Written to STIG Manager", txt)
        self.assertIn("SITEA Linux", txt)
        self.assertIn("app01-web", txt)
        self.assertIn("status is not allowed for the result", txt)

        ctx_base = {
            "_report": wrep,
            "_email_footer": "AAP job 42 (SITEA report)",
            "_page_logo_cid": "",
            "_page_template": "SITEA - STIG Manager update",
            "report_email_header_text": "SITEA automation report",
            "_act_off": False,
            "_act_old": [],
            "_email_notice": "",
            "_email_logo_cid": "",
            "_email_logo_size": [0, 0],
            "_email_web_url": "",
            "_email_runs": [],
            "_page_runs": [],
        }
        for tpl in ("report.html.j2", "report_command.html.j2", "report_portal.html.j2", "report_glass.html.j2"):
            html = env.get_template(tpl).render(**ctx_base)
            self.assertIn("Written to STIG Manager", html, tpl)
            self.assertIn("SITEA Linux", html, tpl)
            self.assertIn('title="collectionId: 11"', html, tpl)
            self.assertIn("status is not allowed for the result", html, tpl)
        for tpl in ("report_atlas.html.j2", "report_brief.html.j2", "report_ops.html.j2"):
            html = env.get_template(tpl).render(**ctx_base)
            self.assertIn("Written to STIG Manager", html, tpl)
            self.assertIn('title="collectionId: 11"', html, tpl)
            self.assertIn('title="collectionId: 22"', html, tpl)
            self.assertIn("share-teams", html, tpl)

        # 2) Recheck web report renders grouped_items entries cleanly in email + web + plain text
        tf = RecheckReportTargetsTest()
        results, plan, prot = tf._build_fixture()
        rrep = sitef.report_tidy({
            "title": "STIG recheck", "status": "warning",
            "sections": sf.stig_recheck_web_sections(results, plan=plan, protected=prot),
        })
        rtxt = sitef.report_text(rrep)
        self.assertIn("SITEA Linux", rtxt)
        self.assertIn("SITEA Web", rtxt)
        self.assertIn("app01-os", rtxt)
        self.assertIn("app01-web", rtxt)
        self.assertIn(NOT_WRITTEN_EXACT, rtxt)
        rctx = dict(ctx_base, _report=rrep, _page_template="SITEA - STIG recheck")
        for tpl in ("report.html.j2", "report_atlas.html.j2", "report_brief.html.j2", "report_ops.html.j2"):
            html = env.get_template(tpl).render(**rctx)
            self.assertIn("SITEA Linux", html, tpl)
            self.assertIn("SITEA Web", html, tpl)
            self.assertIn('title="collectionId: 11"', html, tpl)
            self.assertIn('title="collectionId: 22"', html, tpl)
            self.assertIn(NOT_WRITTEN_EXACT, html_mod.unescape(html), tpl)

        # 3) Teams share JS handles .grp-list and 6-column tables
        with open(os.path.join(ROOT, "roles", "site_email", "templates", "site_report.js")) as f:
            js = f.read()
        self.assertIn("'.grp-list'", js)
        self.assertIn("tView[0].slice(0,6)", js)


if __name__ == "__main__":
    unittest.main()
