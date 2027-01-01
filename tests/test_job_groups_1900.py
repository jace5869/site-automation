#!/usr/bin/env python3
"""1.190.0: the same job groups and scheduled runs on every page."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
import test_portal_admin as fixture
import job_groups as groups

sp = fixture.sp
ROOT = Path(__file__).resolve().parents[1]


class Groups(unittest.TestCase):
    def test_entire_catalog(self):
        catalog = yaml.safe_load((ROOT / "aap/job_templates.yml").read_text())
        rows = catalog["job_templates"] + catalog["workflows"]
        self.assertEqual(len(rows), 284)        # 1.210.0: Linux - before and after; 1.209.0: Linux - join IdM; 1.208.0: VM - resize, a workflow and its two jobs
        self.assertEqual(list(groups.LABELS), "linux windows stig storage certs network tickets act admin other".split())
        for row in rows:
            area, source = sp.rules.area_for(row["name"], name_areas={row["name"].casefold(): row["area"]})
            group = groups.group(row["name"], area, source)
            self.assertNotEqual(group["key"], "other", row["name"])
            self.assertEqual(group["from"], "catalog")
        self.assertEqual(groups.group("Local", "Local checks", "label")["sub"], "Local checks")
        self.assertEqual(groups.group("Local")["from"], "none")
        self.assertEqual(groups.group("Disk check", "Linux")["sub"], "Disks")
        self.assertEqual(groups.group("AD", "Active Directory")["key"], "windows")
        self.assertEqual(groups.group("VMware - certificate renewal", "Certificates")["sub"], "VMware")

    def test_precedence(self):
        for label, pb, rule, name, key, src in [
                ("ACT", "a.yml", True, "Windows - test", "act", "label"),
                ("", "a.yml", True, "Windows - test", "stig", "playbook"),
                ("", "", True, "Workflow", "admin", "catalog"),
                ("", "", True, "Windows - test", "network", "your rule"),
                ("", "", False, "Windows - test", "windows", "name"),
                ("", "", False, "Local", "storage", "credential")]:
            area, source = sp.rules.area_for(name, pb, label, {"a.yml": "STIG"},
                                             [("*", "Network")] if rule else [], {"workflow": "Admin"})
            g = groups.group(name, area, source, [{"kind": "vmware"}])
            self.assertEqual((g["key"], g["from"]), (key, src))
        self.assertEqual(groups.credential_area([{"kind": "ssh", "name": "WinRM Kerberos"}]), "Windows")
        self.assertEqual(groups.credential_area([{"kind": "ssh", "name": "machine"}]), "")

    def test_scheduled_late(self):
        now = groups.timestamp("2026-12-27T06:00:00Z")
        a = dict(id=11, enabled=True, unified_job_template=1, summary_fields={"unified_job_template": {"name": "Daily"}})
        allowed = {(1, "Daily"): dict(group=groups.group("Daily"), run="")}
        def result(row, expected=False, jobs=()):
            return groups.scheduled([row], jobs, allowed, {"Daily": dict(expected=expected)}, now, str)["items"][0]
        self.assertFalse(result(dict(a, next_run=now-1800))["late"])
        self.assertTrue(result(dict(a, next_run=now-1801))["late"])
        self.assertFalse(result(dict(a, enabled=False, next_run=now-1801))["late"])
        self.assertTrue(result(dict(a, enabled=False), True)["late"])
        row = dict(a, next_run="2026-12-28T05:10:00Z", rrule="DTSTART;TZID=Europe/Berlin:20261220T061000 RRULE:FREQ=DAILY")
        self.assertTrue(result(row)["late"])
        self.assertEqual(result(row)["plan"], "daily at 06:10")
        self.assertFalse(result(row, jobs=[dict(id=4, name="Daily", schedule=11, launch_type="scheduled", started=now-1250)])["late"])
        for rule, step in (("FREQ=MINUTELY;INTERVAL=15", 900), ("FREQ=HOURLY", 3600)):
            row = dict(a, next_run=now + 300, rrule="DTSTART:20261220T000500Z RRULE:" + rule)
            def ran(ago, row=row):
                return [dict(id=4, name="Daily", schedule=11, launch_type="scheduled", started=now - ago)]
            self.assertTrue(result(row)["late"], rule)
            self.assertFalse(result(row, jobs=ran(step - 300))["late"], rule)
            self.assertTrue(result(row, jobs=ran(3 * 3600))["late"], rule)
            self.assertFalse(result(dict(row, created=now - 600))["late"], rule)


class Routes(unittest.TestCase):
    setUp = fixture.Admin.setUp
    http = fixture.Admin.http

    def test_view_and_run_not_approval(self):
        rows = [dict(id=i, enabled=True, unified_job_template=i, summary_fields={"unified_job_template": {"name": n}})
                for i, n in [(1, fixture.JOB), (2, fixture.FLOW), (3, "Private")]]
        with patch.object(sp.host_sheet, "schedule_data", return_value=(rows, [], None)) as read:
            def items(person):
                code, text, _ = self.http("/api/jobs/scheduled", person)
                self.assertEqual(code, 200)
                return json.loads(text)["items"]
            self.assertTrue(all(x["run"] for x in items("DEFAULT")))
            self.assertEqual(len(items("DEFAULT")), 2)
            self.assertEqual(items("DECIDER"), [])
            with patch.object(self.cfg, "template_grant_keys", side_effect=lambda cn, role: {"jt_1": fixture.JOB} if role == "view" else {}):
                visible = items("READER")
                self.assertEqual([(x["template"], x["run"]) for x in visible], [(fixture.JOB, "")])
            read.assert_called_once()

    def test_scheduled_page_with_view_only(self):
        def member(cn, *roles):
            return not roles or "view_groups" in roles
        self.cfg.reader_groups = ["Readers"]                 # "View" is not open to every card
        with patch.object(self.cfg, "viewer_133", return_value=False), patch.object(self.cfg, "template_member", side_effect=member):
            code, body, _ = self.http("/jobs?scope=scheduled", "DEFAULT")
            self.assertEqual(code, 200)
            self.assertNotIn(">My jobs<", body)
            code, _body, headers = self.http("/jobs", "DEFAULT")                 # the Jobs link of the bar
            self.assertEqual(code, 303)
            self.assertIn("Location: %sjobs?scope=scheduled\r\n" % self.cfg.path, headers + "\r\n")
            self.assertEqual(self.http("/jobs?scope=all", "DEFAULT")[0], 403)
        with patch.object(self.cfg, "viewer_133", return_value=False), patch.object(self.cfg, "template_member", return_value=False):
            self.assertEqual(self.http("/jobs", "DEFAULT")[0], 403)

    def test_start_switch(self):
        self.portal.last_at = sp.time.time()
        self.portal.refresh_soon = lambda: None
        self.assertFalse(self.cfg.start_page)
        for enabled in (False, True, False):
            state, warning = self.cfg.look_store.read()
            fields = {"op": "start-page", "first": "start" if enabled else "actions",
                      "look_revision": self.cfg.look_store.revision(state, warning)}
            self.assertEqual(self.http("/admin", "DEFAULT", form=fields)[0], 403)
            self.assertEqual(self.http("/admin", form=fields)[0], 303)
            self.assertEqual(self.cfg.start_page, enabled)
            for path in ("/", "/actions"):
                code, body, _ = self.http(path, "DEFAULT")
                self.assertEqual(code, 200)
                self.assertEqual("tofix-start" in body, enabled and path == "/")
        self.assertEqual(len(self.portal.log.read("start_changed")), 2)


if __name__ == "__main__":
    unittest.main()
