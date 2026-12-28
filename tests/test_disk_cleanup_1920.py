"""Workflow 49. Check the real assertions, approval artifact and portal result without AAP."""
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/disk_cleanup"
sys.path.insert(0, str(ROOT / "plugins/filter"))
from approval_summary_filters import site_approval_items, site_approval_summary
from disk_cleanup_filters import disk_cleanup_result

HOST = "app01"
FINDING = {"id": "disk_full:app01:/var", "host": HOST, "data": {"mount": "/var", "warn": 85}}
RULES = dict(journal=30, crash=30, rotated=30, audit=7, policy="forwarded")
ROWS = """df 9000 1000 90%
plan 1798000000 /var/log/audit
folder /var/log
folder /var/log/audit
kind tmp 0 0 0 0 0 - - -
kind rotated 1 0 2 800 750 - - -
kind audit 1 0 3 200 200 2026-01-03 2026-02-02 syslog+rsyslog
after 80%
""" + "".join("big %d /var/keep %d\n" % (500-i, i) for i in range(5))


def assertions(task, **values):
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.tests.update(match=lambda s, pat: bool(re.match(pat, s)), search=lambda s, pat: bool(re.search(pat, s)))
    env.filters["difference"] = lambda a, b: list(set(a) - set(b))
    return all(env.compile_expression(expr)(**values) for expr in task["ansible.builtin.assert"]["that"])


class Disk(unittest.TestCase):
    def result(self, lines=ROWS, policy="forwarded", phase="plan", check=False):
        return disk_cleanup_result(lines, dict(RULES, policy=policy), FINDING, 4711, phase, check)

    def test_plan_and_approval(self):
        result = self.result()
        self.assertEqual(result["plan"]["now"], 1798000000)
        self.assertEqual(result["plan"]["audit_dir"], "/var/log/audit")
        self.assertEqual(result["plan"]["folders"], ["/var/log", "/var/log/audit"])
        self.assertEqual(result["plan"]["kinds"], ["rotated", "audit"])
        summary = site_approval_summary(site_approval_items({HOST: result["items"]}), result["title"])
        self.assertIn("estimated 80%", summary["title"])
        self.assertIn("warning at 85%", summary["title"])
        rows = summary["items"]
        self.assertEqual((summary["counts"]["changes"], summary["counts"]["hosts"], len(rows)), (2, 1, 7))   # the biggest files left are no change
        self.assertEqual({k for r in rows for k in r}, {"host", "what", "level"})
        self.assertEqual(len(rows), 7)
        self.assertIn("Rotated logs in /var/log, 2 files, 800 B, older than 30 days", rows[0]["what"])
        self.assertEqual(rows[1]["level"], "critical")
        for text in ("2026-01-03 to 2026-02-02", "syslog+rsyslog", "sending is set up, not that every record arrived"):
            self.assertIn(text, rows[1]["what"])
        self.assertIn("496 B /var/keep 4", rows[-1]["what"])

    def test_audit_modes(self):
        always = self.result(policy="always")
        self.assertIn("These records exist nowhere else and will be lost", always["items"][1]["what"])
        empty = ROWS.replace("1 0 3 200", "1 0 0 0")
        self.assertEqual(self.result(empty, "never")["plan"]["kinds"], ["rotated"])
        self.assertIn("Audit kept", self.result(empty + "blocked\n")["title"])

    def test_stops(self):
        empty = ROWS.replace("1 0 2 800", "1 0 0 0").replace("1 0 3 200", "1 0 0 0")
        for code, lines in (("01", empty), ("02", empty + "blocked\n"), ("03", empty.replace("1 0 0 0", "0 0 0 0"))):
            result = self.result(lines)
            self.assertFalse(result["plan"]["kinds"])
            self.assertTrue(result["stop"].startswith("SA-DISK-" + code))
            self.assertIn("Grow a Linux volume", result["stop"])
            self.assertEqual(result["stop"].count("/var/keep"), 5)
            self.assertNotIn("\n", result["stop"])

    def test_guard(self):
        guard = yaml.safe_load((ROLE / "tasks/guard.yml").read_text())[2]
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        defaults.update(yaml.safe_load((ROOT / "roles/tmp_cleanup/defaults/main.yml").read_text()))

        def ok(**changes):
            d = dict(defaults, **changes)
            return assertions(guard, _ages=[d[k] for k in d if k.endswith("_days")],
                              _names=d["disk_cleanup_keep"] + d["tmp_cleanup_keep"], **d)
        for mode in ("never", "always", "forwarded"):
            self.assertTrue(ok(disk_cleanup_audit=mode))
        self.assertFalse(ok(disk_cleanup_audit="yes"))
        for k in defaults:
            if k.endswith("_days"):
                for bad in (0, -1, 0.5, "1; true", True):
                    self.assertFalse(ok(**{k: bad}))
        self.assertFalse(ok(disk_cleanup_keep=["/etc"]))
        self.assertFalse(ok(disk_cleanup_keep=["--test-root\n"]))

    def test_own_plan_only(self):
        task = yaml.safe_load((ROLE / "tasks/main.yml").read_text())[1]
        plan = self.result()["plan"]
        args = dict(awx_workflow_job_id=17, disk_cleanup_plan_workflow="17", inventory_hostname=HOST,
                    finding=FINDING, finding_job={"id": 4711}, _dc_rules=RULES, disk_cleanup_plan={HOST: plan},
                    _approved=plan)
        self.assertTrue(assertions(task, **args))
        for change in (dict(awx_workflow_job_id=18), dict(disk_cleanup_plan={"app02": plan}),
                       dict(disk_cleanup_plan={HOST: plan, "app02": plan}), dict(_approved=dict(plan, mount="/")),
                       dict(_approved=dict(plan, kinds=["other"])), dict(_dc_rules=dict(RULES, policy="always")),
                       dict(_approved=dict(plan, now=True)), dict(_approved=dict(plan, now=1.5)),
                       dict(_approved=dict(plan, folders=[])), dict(_approved=dict(plan, audit_dir=None)),
                       dict(finding_job={"id": 42})):
            self.assertFalse(assertions(task, **dict(args, **change)))

    @unittest.skipUnless(os.environ.get("DISK_TEST_GUARD"), "run by tests/disk/run_disk_cleanup_test.sh")
    def test_real_extra_vars(self):
        guard = yaml.safe_load((ROLE / "tasks/guard.yml").read_text())[0]
        names = set(re.findall(r"\w+", re.search(r"\^\((.*?)\)\$", guard["when"], re.S)[1])) | {"_target_in_inventory", "_target_in_limit"}
        self.assertTrue({"_script", "_approved", "_kinds", "_ages", "_names", "_dc_rules",
                         "_dc", "_dc_run", "_dc_phase", "_tmp_dirs", "_target_pattern"} <= names)
        for book in ("disk_cleanup_plan", "disk_cleanup"):
            for check in ([], ["--check"]):
                for name in sorted(names):
                    with self.subTest(book=book, check=check, name=name):
                        cmd = [os.environ.get("ANSIBLE_PLAYBOOK", "ansible-playbook"), "-i", "app01,",
                               "-e", "target=app01", "-e", name + "=apply", "-e", "_pattern=^$", *check, "playbooks/" + book + ".yml"]
                        run = subprocess.run(cmd, cwd=ROOT, text=True, stdout=subprocess.PIPE,
                                             stderr=subprocess.STDOUT, timeout=30)
                        self.assertNotEqual(run.returncode, 0)
                        self.assertIn("SA-DISK-04:", run.stdout, run.stdout[-1200:])
                        self.assertNotIn("check mount, age and open files", run.stdout)

    def test_partial_result(self):
        result = self.result(ROWS.replace("kind tmp 0 0 0 0 0 - - -\n", "").replace("rotated 1 0", "rotated 1 1"), phase="apply")
        self.assertEqual((result["before"], result["after"]), (90, 80))
        self.assertIn("Failed: rotated", result["summary"])
        tasks = yaml.safe_load((ROOT / "playbooks/disk_cleanup.yml").read_text())[-1]["tasks"]
        fixed = next(t["vars"]["portal_result_fixed"] for t in tasks if "portal_result_fixed" in t.get("vars", {}))
        expr = jinja2.Environment().compile_expression(fixed[2:-2].strip())
        self.assertFalse(expr(_dc=result, ansible_check_mode=False))
        self.assertTrue(expr(_dc=dict(result, errors=[]), ansible_check_mode=False))
        self.assertEqual(expr(_dc=result, ansible_check_mode=True), "unknown")
        self.assertIn("audit 200 B", result["summary"])
        self.assertIn("Nothing deleted", self.result(phase="apply", check=True)["summary"])


if __name__ == "__main__":
    unittest.main()
