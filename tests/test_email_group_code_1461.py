#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.146.1 regression test: safe .code reads across email/web report templates and filters.

Reproduces the 1.146.0 StrictUndefined crash ("'dict object' has no attribute 'code'") when a
grouped_items entry (such as fapolicyd's "For a person" group) or a server_view/card item has no
"code" key. Placeholders only: SITEA, corp.example.mil, 192.0.2.x.

Run:
  TMPDIR=$HOME/.cache/sa-test-tmp PATH=$HOME/.cache/sa-venv222/bin:$PATH \
    python3 tests/test_email_group_code_1461.py
"""
import glob
import os
import re
import sys
import unittest

import jinja2

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))

import fapolicyd_filters as fpf  # noqa: E402
import site_filters as sf  # noqa: E402

TMPL_DIR = os.path.join(REPO, "roles", "site_email", "templates")


def _strict_env():
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(TMPL_DIR),
        autoescape=False,
        undefined=jinja2.StrictUndefined,
    )
    env.filters.update(sf.FilterModule().filters())
    env.filters["safe_site_url"] = sf.safe_site_url
    return env


def _base_ctx(doc, web=True):
    ctx = {
        "_report": doc,
        "_email_footer": "AAP job 42 (SITEA report)",
        "_page_logo_cid": "",
        "_page_template": "SITEA - Report",
        "report_email_header_text": "SITEA automation report",
        "_act_off": False,
        "_act_old": [],
        "_email_notice": "",
        "_email_logo_cid": "",
        "_email_logo_size": [0, 0],
        "_email_web_url": "",
        "_email_runs": [],
    }
    if web:
        ctx["_page_runs"] = []
    return ctx


def _sample_doc(group_item, card_item, sub_item):
    return {
        "title": "SITEA fapolicyd daily check",
        "status": "warning",
        "summary": [{"label": "Hosts", "value": 1, "status": "warning"}],
        "sections": [
            {
                "title": "At a glance",
                "role": "glance",
                "tiles": [{"label": "Hosts", "value": "1", "status": "ok"}],
            },
            {
                "title": "Servers",
                "role": "servers",
                "server_view": True,
                "summary_text": "1 server",
                "servers": [
                    {
                        "host": "app01.corp.example.mil",
                        "status": "warning",
                        "status_label": "Warning",
                        "worst": "Rule review needed",
                        "missing": False,
                        "unchecked": False,
                        "counts": {"critical": 0, "warning": 1, "low": 0, "info": 0, "total": 1},
                        "checked": "2026-11-30 07:00",
                        "checked_iso": "2026-11-30T07:00:00+01:00",
                        "findings": [],
                        "subs": [
                            {
                                "title": "Pending items",
                                "count": 1,
                                "items": [sub_item],
                            }
                        ],
                    }
                ],
            },
            {
                "title": "For a person",
                "status": "info",
                "role": "summary",
                "grouped_items": [group_item],
                "cards": [card_item],
            },
        ],
    }


class TestEmailGroupCode1461(unittest.TestCase):
    def test_email_macro_without_and_with_code(self):
        env = _strict_env()
        mod = env.get_template("report_macros.html.j2").make_module({"r": {}, "has_servers": False})

        sec_no_code = {
            "grouped_items": [
                {
                    "status": "info",
                    "chip": "Review",
                    "title": "Confirm custom binary on app01.corp.example.mil",
                    "why": "Requires operator confirmation.",
                    "hosts": ["app01.corp.example.mil"],
                }
            ]
        }
        html_no_code = mod.email_section_extra(sec_no_code, "#d1d5db", "#b8c3d4", "#111827", "#4b5563")
        self.assertIn("Confirm custom binary on app01.corp.example.mil", html_no_code)

        sec_empty = {"grouped_items": [{"hosts": ["app01.corp.example.mil"]}]}
        html_empty = mod.email_section_extra(sec_empty, "#d1d5db", "#b8c3d4", "#111827", "#4b5563")
        self.assertIn("app01.corp.example.mil", html_empty)

        sec_with_code = {
            "grouped_items": [
                {
                    "status": "warning",
                    "chip": "Approve",
                    "code": "allow perm=execute all : path=/opt/sitea/bin/app",
                    "title": "Fallback title",
                    "why": "Observed execution.",
                    "hosts": ["app01.corp.example.mil"],
                }
            ]
        }
        html_with_code = mod.email_section_extra(sec_with_code, "#d1d5db", "#b8c3d4", "#111827", "#4b5563")
        self.assertIn("allow perm=execute all : path=/opt/sitea/bin/app", html_with_code)
        self.assertNotIn("Fallback title", html_with_code)

    def test_email_template_fapolicyd_for_a_person_strict_undefined(self):
        env = _strict_env()
        hv = {
            "fapolicyd_mode": "enforcing",
            "fapolicyd_service_active": True,
            "_fa_act_skip": "ACT skipped on app01.corp.example.mil (manual check required)",
        }
        doc = fpf.fapolicyd_all_report([hv], ["app01.corp.example.mil"], since="today", title="SITEA fapolicyd", check=True, web=True)
        # Verify "For a person" grouped_items entry has no "code" key
        person_secs = [s for s in doc.get("sections", []) if s.get("title") == "For a person"]
        self.assertTrue(person_secs, "Expected 'For a person' section in fapolicyd_all_report output")
        self.assertTrue(person_secs[0].get("grouped_items"))
        self.assertNotIn("code", person_secs[0]["grouped_items"][0])

        html = env.get_template("report.html.j2").render(**_base_ctx(doc, web=False))
        self.assertIn("ACT skipped on app01.corp.example.mil", html)

    def test_web_and_email_templates_without_and_with_code(self):
        env = _strict_env()
        doc_no_code = _sample_doc(
            group_item={
                "status": "info",
                "chip": "Review",
                "title": "Operator check required",
                "why": "Needs owner sign-off",
                "hosts": ["app01.corp.example.mil"],
            },
            card_item={
                "status": "warning",
                "title": "Review pending rule",
                "subject": "app01.corp.example.mil",
                "next": "Inspect workload",
            },
            sub_item={
                "severity": "warning",
                "chip": "Review",
                "title": "Unapproved binary",
                "why": "Not in trust db",
            },
        )
        doc_with_code = _sample_doc(
            group_item={
                "status": "warning",
                "chip": "Approve",
                "code": "allow perm=open all : path=/opt/sitea/lib/libapp.so",
                "why": "Observed library load",
                "hosts": ["app01.corp.example.mil"],
            },
            card_item={
                "status": "warning",
                "title": "Run check",
                "subject": "app01.corp.example.mil",
                "next": "Verify trust",
                "code": "fapolicyd-cli --check-trustdb",
            },
            sub_item={
                "severity": "warning",
                "chip": "Approve",
                "code": "allow perm=open all : path=/opt/sitea/lib/libapp.so",
                "why": "Observed library load",
            },
        )

        for tmpl_name, is_web in [
            ("report.html.j2", False),
            ("report_atlas.html.j2", True),
            ("report_brief.html.j2", True),
            ("report_ops.html.j2", True),
        ]:
            html_no = env.get_template(tmpl_name).render(**_base_ctx(doc_no_code, web=is_web))
            self.assertIn("Operator check required", html_no, tmpl_name)

            html_yes = env.get_template(tmpl_name).render(**_base_ctx(doc_with_code, web=is_web))
            self.assertIn("allow perm=open all : path=/opt/sitea/lib/libapp.so", html_yes, tmpl_name)
            self.assertIn("fapolicyd-cli --check-trustdb", html_yes, tmpl_name)

    def test_report_cards_html_without_and_with_code(self):
        cards_no_code = [{"status": "warning", "title": "Check host", "subject": "app01.corp.example.mil"}]
        html_no = sf.report_cards_html(cards_no_code)
        self.assertIn("Check host", html_no)

        cards_with_code = [
            {
                "status": "warning",
                "title": "Check host",
                "subject": "app01.corp.example.mil",
                "code": "fapolicyd-cli --list",
            }
        ]
        html_yes = sf.report_cards_html(cards_with_code)
        self.assertIn("fapolicyd-cli --list", html_yes)

    def test_no_direct_dot_code_in_site_email(self):
        bad = []
        for pat in ("roles/site_email/templates/*.j2", "roles/site_email/tasks/*.yml"):
            for path in sorted(glob.glob(os.path.join(REPO, pat))):
                rel = os.path.relpath(path, REPO)
                with open(path, encoding="utf-8") as fh:
                    for lineno, line in enumerate(fh, 1):
                        if "{{" in line or "{%" in line or path.endswith(".yml"):
                            for m in re.finditer(r"(\.code\b|\['code'\]|\[\"code\"\])", line):
                                tail = line[m.end():m.end() + 15]
                                if "| default(" not in tail:
                                    bad.append("%s:%d: %s" % (rel, lineno, line.strip()))
        self.assertEqual(bad, [], "Direct .code reads without default():\n" + "\n".join(bad))


if __name__ == "__main__":
    unittest.main(verbosity=2)
