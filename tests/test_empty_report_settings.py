#!/usr/bin/env python3
"""A report setting left empty (report_email_to: with nothing after it is null in YAML) counts as not set (1.194.0): default([])
alone lets null through, and the job stopped at its last step with "object of type 'NoneType' has no len()".
python3 tests/test_empty_report_settings.py"""
import json
import os
import re
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SETTINGS = ("report_email_to", "report_email_also", "report_web_dest")
UNSAFE = re.compile(r"\b(%s) \| default\((\[\]|''|\"\")\)" % "|".join(SETTINGS))
PLAY = """- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role: {name: vmware_vm, tasks_from: report.yml}
      vars:
        _vm_report_subject: "Test report"
        _vm_report_lines: ["one line"]
"""


class EmptyReportSettings(unittest.TestCase):
    def test_no_default_that_lets_null_through(self):
        bad = []
        for top in ("roles", "playbooks"):
            for folder, _, names in os.walk(os.path.join(ROOT, top)):
                for name in names:
                    if name.endswith((".yml", ".j2")):
                        path = os.path.join(folder, name)
                        with open(path, encoding="utf-8") as f:
                            bad += ["%s:%d" % (os.path.relpath(path, ROOT), n) for n, line in enumerate(f, 1) if UNSAFE.search(line)]
        self.assertEqual(bad, [])

    def run_report(self, **settings):
        with tempfile.TemporaryDirectory() as tmp:
            play = os.path.join(tmp, "play.yml")
            with open(play, "w", encoding="utf-8") as f:
                f.write(PLAY)
            if settings.get("report_web_dest") == "folder":
                settings["report_web_dest"] = os.path.join(tmp, "web")
                os.mkdir(settings["report_web_dest"])
            env = dict(os.environ, ANSIBLE_ROLES_PATH=os.path.join(ROOT, "roles"), ANSIBLE_NOCOLOR="1",
                       ANSIBLE_FILTER_PLUGINS=os.path.join(ROOT, "plugins", "filter"), ANSIBLE_LOCALHOST_WARNING="False")
            r = subprocess.run(["ansible-playbook", "-i", "localhost,", play, "-e", json.dumps(settings)],
                               cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            pages = sum(len(names) for _, _, names in os.walk(os.path.join(tmp, "web")))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:])
        return r.stdout, pages

    def test_all_three_empty(self):
        out, _ = self.run_report(report_email_to=None, report_email_also=None, report_web_dest=None)
        self.assertIn("No email: report_email_to is not set", out)

    def test_also_ignores_empty_entries_but_still_checks_addresses(self):
        for also in ([""], [" "], [None], "  "):
            with self.subTest(also=also):
                self.assertIn("No email: report_email_to is not set", self.run_report(report_email_also=also)[0])
        for also in ("ops@example.mil", [None, " ", "ops@example.mil"]):
            with self.subTest(also=also):
                out, _ = self.run_report(report_email_also=also, report_email_also_domains=["corp.example.mil"])
                self.assertIn("ops@example.mil (not in report_email_also_domains", out)

    def test_one_empty_the_others_unset(self):
        for name in SETTINGS:
            with self.subTest(name):
                self.assertIn("No email: report_email_to is not set", self.run_report(**{name: None})[0])

    def test_no_addresses_still_published(self):
        _, pages = self.run_report(report_email_to=None, report_email_also=None, report_web_dest="folder")
        self.assertGreater(pages, 0)


if __name__ == "__main__":
    unittest.main()
