#!/usr/bin/env python3
"""Old copies of ACT (1.53.0) in the email: roles/site_email's four HTML looks (standard, command, portal, glass) and the
plain text show the "ACT old copies" section - each host's line, once, last; nothing when no host had anything to say; the
same section a report already carries is not added again. Skipped where 1.53.0 is not merged (no report_act_old).
python3 tests/test_act_old_email.py"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "plugins", "filter"))
import site_filters  # noqa: E402

LINES = ["web01.example.mil: /usr/local/bin/act was an old copy (ACT 0.4.2): linked to /opt/act/act (ACT 0.6.25), the old one kept at "
         "/opt/act/old/act.20261113T070000Z.1a2b3c4d.",
         "web01.example.mil: user jdoe's saved model is gemini-4-argon: `act` uses it when typed; the jobs pass their own."]
REPORT = {"title": "Health check: 1 host", "status": "ok", "summary": [{"label": "Hosts", "value": 1}],
          "sections": [{"title": "Findings", "columns": ["Host", "Check"], "rows": [["web01.example.mil", "ok"]]}]}
LOOKS = ("report.html.j2", "report_command.html.j2", "report_portal.html.j2", "report_glass.html.j2")


@unittest.skipUnless(hasattr(site_filters, "report_act_old"), "1.53.0 (the old copies of ACT) is not in this tree")
class OldCopiesInTheEmail(unittest.TestCase):
    def render(self, tpl, act_old, report=REPORT):
        import jinja2
        env = jinja2.Environment(loader=jinja2.FileSystemLoader(os.path.join(HERE, "..", "roles", "site_email", "templates")), autoescape=False)
        env.filters["report_cell_html"] = site_filters.report_cell_html
        env.filters.update(safe_link=site_filters.safe_link, report_tidy=site_filters.report_tidy, report_head=site_filters.report_head, safe_ref=site_filters.safe_ref, safe_site_url=site_filters.safe_site_url, safe_data=site_filters.safe_data)
        return env.get_template(tpl).render(_report=report, _act_old=act_old, _email_footer="AAP job 9", _email_logo_cid="",
                                            _email_runs=[], report_email_header_text="Site automation report")

    def test_every_html_look(self):
        for tpl in LOOKS:
            h = self.render(tpl, LINES)
            self.assertEqual(h.count("ACT old copies"), 1, tpl)
            self.assertIn("was an old copy (ACT 0.4.2): linked to /opt/act/act (ACT 0.6.25)", h, tpl)
            self.assertIn("user jdoe&#39;s saved model" if "&#39;" in h else "user jdoe's saved model", h, tpl)
            self.assertLess(h.index("Findings"), h.index("ACT old copies"), tpl)      # last
            self.assertNotIn("ACT old copies", self.render(tpl, []), tpl)

    def test_not_twice(self):
        carried = site_filters.report_act_old(REPORT, LINES)
        for tpl in LOOKS:
            self.assertEqual(self.render(tpl, LINES, carried).count("ACT old copies"), 1, tpl)

    def test_the_plain_text(self):
        text = site_filters.report_text(site_filters.report_act_old(REPORT, LINES))
        self.assertEqual(text.count("ACT old copies"), 1)
        self.assertIn("- " + LINES[0], text)
        self.assertIn("- " + LINES[1], text)
        self.assertLess(text.index("Findings"), text.index("ACT old copies"))
        self.assertNotIn("ACT old copies", site_filters.report_text(site_filters.report_act_old(REPORT, [])))


class FindAndReplaceReport(unittest.TestCase):
    def report(self, check=True):
        hosts = {"app%03d.corp.example.mil" % n: {"site_act_old_copies": {"state": "up to date", "version": "0.7.5"}}
                 for n in range(212)}
        hosts["db01"] = {"site_act_old_copies": {"state": "would update" if check else "updated",
                                                "version": "0.7.2" if check else "0.7.5", "from": "0.7.2", "to": "0.7.5"}}
        hosts["db02"] = {"site_act_old_copies": {"state": "not updated", "version": "0.7.3",
                                                "reason": "site_act_old_bin is report", "fix": "Set site_act_old_bin to link."}}
        hosts["web01"] = {"site_act_old_copies": {"state": "up to date", "version": "0.7.5",
                                                 "others": [{"path": "/usr/bin/act", "version": "0.7.2"}],
                                                 "lines": ["another act at /usr/bin/act (ACT 0.7.2): add it to site_act_old_bins to have it replaced"]}}
        hosts["web02"] = {"site_act_old_copies": {"state": "link", "reason": "/opt/act/act is a link to /srv/act (left alone)",
                                                 "fix": "Check the link."}}
        hosts["web03"] = {"site_act_old_copies": {"state": "failed", "version": "0.7.3", "reason": "disk full"}}
        hosts["web04"] = {"site_host_unreached": "login refused"}
        return site_filters.act_old_report(list(hosts), hosts, "0.7.5", check)

    def test_check_headline_group_and_versions_in_job_and_mail(self):
        import test_report_rules as rules
        doc = self.report()
        self.assertEqual(doc["status"], "critical")
        self.assertEqual(doc["sections"][-1]["rows"], [["0.7.2", 1], ["0.7.3", 2], ["0.7.5", 213]])
        for body in ("\n".join(doc["output"]), site_filters.report_text(doc)):
            self.assertIn("The project carries ACT 0.7.5. Check run: nothing was changed", body)
            self.assertEqual(body.count("212 servers are on ACT 0.7.5"), 1)
            self.assertNotIn("app000", body)
            self.assertIn("0.7.2 -> 0.7.5", body)
            self.assertIn("ACT version", body)
            self.assertIn("site_act_old_bins", body)
        for tpl in LOOKS:
            html = rules._render(tpl, doc, web=False, _act_old=LINES)
            rules._check_email_rules(self, tpl, html)
            self.assertIn("Check run: nothing was changed", html)
            self.assertIn("The project carries ACT 0.7.5", html)
            self.assertIn("Number of servers", html)
            self.assertIn("site_act_old_bins", html)
            self.assertNotIn("gemini-4-argon", html)
            self.assertRegex(html, r'<details><summary[^>]*>212 servers are on ACT 0.7.5</summary>')
            self.assertIn("app211.corp.example.mil", html)

    def test_web_group_is_closed_and_details_stay_in_the_server_row(self):
        import test_report_rules as rules
        doc = self.report()
        sec = doc["sections"][0]
        self.assertEqual(len(sec["rows"]), 6)
        self.assertEqual(sec["servers"][0]["host"], "web03")
        for tpl in ("report_atlas.html.j2", "report_brief.html.j2", "report_ops.html.j2", "report_glass.html.j2"):
            html = rules._render(tpl, doc)
            rules._check_web_rules(self, tpl, html, doc)
            root = rules._parse(html)
            group, = root.find_all("details", "grp-item")
            self.assertNotIn("open", group.attrs)
            self.assertIn("212 servers are on ACT 0.7.5", group.full_text())
            self.assertEqual(len(group.find_all(cls="host-pill")), 212)
            self.assertIn("Check run: nothing was changed", html)
            self.assertIn("The project carries ACT 0.7.5", html)
            self.assertIn("Number of servers", html)
            rows = root.find_all("td", "srv-xd")
            self.assertEqual(sum("site_act_old_bins" in row.full_text() for row in rows), 1)

    def test_real_run_counts_the_version_left_and_omits_a_single_version_table(self):
        doc = self.report(False)
        self.assertNotIn("Check run", doc["head_scope"])
        self.assertEqual(doc["sections"][-1]["rows"], [["0.7.3", 2], ["0.7.5", 214]])
        doc = site_filters.act_old_report(["db01"], {"db01": {"site_act_old_copies": {
            "state": "up to date", "version": "0.7.5"}}}, "0.7.5")
        self.assertEqual(doc["output"], ["The project carries ACT 0.7.5", "1 server is on ACT 0.7.5"])
        self.assertEqual(len(doc["sections"]), 1)
        self.assertEqual(doc["status"], "ok")

    def test_install_states_in_job_mail_and_web(self):
        import test_report_rules as rules
        hosts = {
            "app01": {"site_act_old_copies": {"state": "installed", "version": "0.7.5",
                                              "transition": "ACT 0.7.5 installed in /opt/act.",
                                              "lines": ["/usr/local/bin/act linked to /opt/act/act."]}},
            "app02": {"site_act_old_copies": {"state": "would install", "version": "",
                                              "transition": "ACT 0.7.5 would be installed in /opt/act.",
                                              "lines": ["/usr/local/bin/act would be linked to /opt/act/act."]}},
            "app03": {"site_act_old_copies": {"state": "not installed", "version": "",
                                              "reason": "/opt/act is a link: nothing was changed there",
                                              "fix": "Check the install folder, then run again."}},
        }
        doc = site_filters.act_old_report(list(hosts), hosts, "0.7.5", check=False)
        body = "\n".join(doc["output"])
        self.assertIn("ACT 0.7.5 installed in /opt/act.", body)
        self.assertIn("/usr/local/bin/act linked to /opt/act/act.", body)
        self.assertIn("ACT 0.7.5 would be installed in /opt/act.", body)
        self.assertIn("ACT not installed.", body)
        for tpl in LOOKS:
            html = rules._render(tpl, doc, web=False, _act_old=[])
            rules._check_email_rules(self, tpl, html)
        for tpl in ("report_atlas.html.j2", "report_brief.html.j2", "report_ops.html.j2", "report_glass.html.j2"):
            html = rules._render(tpl, doc)
            rules._check_web_rules(self, tpl, html, doc)

    def test_web_fits_1280_and_800(self):
        import tempfile
        import test_report_fit as fit
        import test_report_rules as rules
        browser = fit._browser()
        if not browser:
            self.skipTest("no headless browser")
        with tempfile.TemporaryDirectory() as folder:
            pages = []
            for look in ("atlas", "brief", "ops", "glass"):
                name = "report_%s.html" % look
                pages.append(name)
                with open(os.path.join(folder, name), "w") as page:
                    page.write(rules._render(name + ".j2", self.report()))
            for width in (1280, 800):
                measurements = fit.measure(browser, folder, pages, width)
                self.assertEqual(len(measurements), len(pages) * 2)
                for key, result in measurements.items():
                    self.assertEqual((result["page"], result["inner"], result["last"]), (0, [], []), (width, key))


if __name__ == "__main__":
    unittest.main()
