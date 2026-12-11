#!/usr/bin/env python3
"""1.166.0 part 1 tests: standalone reports and health reports stay green on findings
and fail red when they could not check (real filter/collector outputs, no synthetic bypasses)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))

import ad_filters
import stig_filters
import trust_filters


def _load_yaml(relpath):
    with open(os.path.join(REPO, relpath), encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _role_default(role, key):
    data = _load_yaml(f"roles/{role}/defaults/main.yml")
    return data[key]


def _run_report_yml(findings, fail_on, fail_on_unread=True, unread_ids=None):
    """Run the real roles/site_findings/tasks/report.yml on localhost with given findings."""
    with tempfile.TemporaryDirectory() as tmp:
        pb = os.path.join(tmp, "pb.yml")
        with open(pb, "w", encoding="utf-8") as fh:
            yaml.safe_dump([{
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "tasks": [{
                    "name": "Report",
                    "ansible.builtin.include_role": {
                        "name": "site_findings",
                        "tasks_from": "report.yml",
                    },
                    "vars": {
                        "site_findings": findings,
                        "site_fail_on": fail_on,
                        "site_fail_on_unread": fail_on_unread,
                        "site_unread_ids": unread_ids or [],
                        "site_checks_run": ["test"],
                        "site_act_result": {},
                        "site_syslog": False,
                    },
                }],
            }], fh)
        env = dict(os.environ,
                   ANSIBLE_ROLES_PATH=os.path.join(REPO, "roles"),
                   ANSIBLE_FILTER_PLUGINS=os.path.join(REPO, "plugins", "filter"),
                   ANSIBLE_LOCALHOST_WARNING="False",
                   ANSIBLE_NOCOLOR="1")
        return subprocess.run(
            ["ansible-playbook", "-i", "localhost,", pb],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
        )


def _run_role_tasks(tasks, extra_vars):
    """Run real tasks sliced from a role with given variables."""
    with tempfile.TemporaryDirectory() as tmp:
        pb = os.path.join(tmp, "pb.yml")
        with open(pb, "w", encoding="utf-8") as fh:
            yaml.safe_dump([{
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": extra_vars,
                "tasks": tasks,
            }], fh)
        env = dict(os.environ,
                   ANSIBLE_ROLES_PATH=os.path.join(REPO, "roles"),
                   ANSIBLE_FILTER_PLUGINS=os.path.join(REPO, "plugins", "filter"),
                   ANSIBLE_LOCALHOST_WARNING="False",
                   ANSIBLE_NOCOLOR="1")
        return subprocess.run(
            ["ansible-playbook", "-i", "localhost,", pb],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
        )


REPORT_PLAYBOOKS = [
    ("playbooks/trust_report.yml", "check_trust", "check_trust_unread_ids"),
    ("playbooks/win_trust_report.yml", "win_check_trust", "win_check_trust_unread_ids"),
    ("playbooks/stig_drift_report.yml", "check_stig", "check_stig_unread_ids"),
    ("playbooks/win_stig_drift_report.yml", "win_check_stig", "win_check_stig_unread_ids"),
    ("playbooks/poam_status.yml", "poam", "poam_unread_ids"),
]

LEGACY_NEVER_FAIL_PLAYBOOKS = [
    "playbooks/troubleshoot.yml",
    "playbooks/win_troubleshoot.yml",
    "playbooks/disk_report.yml",
    "playbooks/tmp_cleanup.yml",
    "playbooks/disk_cleanup.yml",
]


class TestContracts(unittest.TestCase):
    def test_kept_playbooks_opt_in_to_fail_on_unread(self):
        for pb_path, role, unread_var in REPORT_PLAYBOOKS:
            plays = _load_yaml(pb_path)
            report_plays = [p for p in plays if isinstance(p, dict) and "site_fail_on" in (p.get("vars") or {})]
            self.assertTrue(report_plays, f"{pb_path} missing site_fail_on")
            for p in report_plays:
                self.assertEqual(p["vars"]["site_fail_on"], [], f"{pb_path} site_fail_on != []")
                self.assertIs(p["vars"].get("site_fail_on_unread"), True, f"{pb_path} missing site_fail_on_unread: true")
            defaults = _load_yaml(f"roles/{role}/defaults/main.yml")
            self.assertIn(unread_var, defaults, f"roles/{role}/defaults/main.yml missing {unread_var}")
            self.assertIsInstance(defaults[unread_var], list)

        act_plays = _load_yaml("playbooks/act_fix_approved.yml")
        act_vars = [p["vars"] for p in act_plays if isinstance(p, dict) and "site_fail_on" in (p.get("vars") or {})]
        self.assertEqual(len(act_vars), 1)
        self.assertEqual(act_vars[0]["site_fail_on"], [])
        self.assertIs(act_vars[0].get("site_fail_on_unread"), True)

    def test_legacy_never_fail_playbooks_do_not_opt_in(self):
        sf_defaults = _load_yaml("roles/site_findings/defaults/main.yml")
        self.assertIs(sf_defaults["site_fail_on_unread"], False)
        self.assertEqual(sf_defaults["site_unread_ids"], [])
        for pb_path in LEGACY_NEVER_FAIL_PLAYBOOKS:
            plays = _load_yaml(pb_path)
            for p in plays:
                if isinstance(p, dict):
                    self.assertNotIn("site_fail_on_unread", p.get("vars") or {},
                                     f"{pb_path} must not set site_fail_on_unread")

    def test_troubleshoot_and_disk_report_check_error_stays_green(self):
        # Workflow 42 (disk_report) and Troubleshoot ACT route depend on site_fail_on: []
        # with default site_fail_on_unread: false NOT failing on :check-error.
        err = [{"check": "disk", "id": "disk:check-error", "severity": "warning", "summary": "df failed", "hint": ""}]
        r = _run_report_yml(err, fail_on=[], fail_on_unread=False)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_role_fail_defaults(self):
        self.assertIs(_role_default("ad_report", "ad_report_fail"), False)
        self.assertIs(_role_default("vmware_vm", "vm_trust_fail"), False)
        self.assertIs(_role_default("aap_template_audit", "aap_template_audit_fail"), False)


class TestRealFiltersThroughReport(unittest.TestCase):
    def test_stig_real_filter(self):
        uids = _role_default("check_stig", "check_stig_unread_ids")
        # 1. Not scanned (missing oscap) -> stig:not-scanned -> FAIL
        c_noscan = stig_filters.stig_compare({"scanned": False, "why": "oscap is not installed"}, {}, host="h1")
        self.assertEqual(_run_report_yml(c_noscan["findings"], [], True, uids).returncode, 2)
        # 2. STIG Manager 401 -> stig:stigman -> FAIL
        c_sm401 = stig_filters.stig_compare(
            {"scanned": True, "items": []},
            {"status": "error", "why": "HTTP 401"},
            host="h1", stigman_used=True,
        )
        self.assertEqual(_run_report_yml(c_sm401["findings"], [], True, uids).returncode, 2)
        # 3. Drifted CAT I rule -> PASS
        c_drift = stig_filters.stig_compare(
            {"scanned": True, "passed_before": {"SV-1": "2026-01-01"},
             "items": [{"key": "SV-1", "result": "fail", "severity": "high", "stigid": "RHEL-09-1"}]},
            {"status": "found", "reviews": {"SV-1": {"result": "pass", "status": "accepted"}}},
            host="h1", stigman_used=True,
        )
        self.assertTrue(c_drift["findings"])
        self.assertEqual(_run_report_yml(c_drift["findings"], [], True, uids).returncode, 0)

    def test_trust_real_filter(self):
        uids = _role_default("check_trust", "check_trust_unread_ids")
        # 1. No system CA bundle read -> trust:unreadable -> FAIL
        f_unr = trust_filters.trust_findings({"stores": [], "software": []})
        self.assertEqual(_run_report_yml(f_unr, [], True, uids).returncode, 2)
        # 2. Compromised CA found in system bundle -> PASS
        f_hit = trust_filters.trust_findings({
            "stores": [{"kind": "system", "where": "/etc/pki/tls/certs/ca-bundle.crt", "count": 100,
                        "hits": [{"name": "Bad CA", "severity": "critical", "why": "compromised"}]}],
            "software": [],
        })
        self.assertTrue(f_hit)
        self.assertEqual(_run_report_yml(f_hit, [], True, uids).returncode, 0)


class TestADAndVMwareTrustRealTasks(unittest.TestCase):
    def test_ad_reader_total_failure_fails(self):
        # Real ad_reader_report output when ok=False returns dcs: []
        real_ad = ad_filters.ad_reader_report({"ok": False, "domain": "corp.example.mil", "why": "invalidCredentials"})
        self.assertEqual(real_ad["dcs"], [])
        tasks = _load_yaml("roles/ad_report/tasks/main.yml")[-2:]
        r = _run_role_tasks(tasks, {"_ad": real_ad, "ad_report_fail": False})
        self.assertNotEqual(r.returncode, 0, "Total AD read failure (dcs: []) must fail")

    def test_ad_partial_unread_fails_and_findings_stay_green(self):
        tasks = _load_yaml("roles/ad_report/tasks/main.yml")[-2:]
        # One DC unread -> FAIL
        r_unread = _run_role_tasks(tasks, {
            "_ad": {"dcs": [{"name": "DC01", "read": True}, {"name": "DC02", "read": False}], "critical": 1},
            "ad_report_fail": False,
        })
        self.assertNotEqual(r_unread.returncode, 0)
        # All DCs read, critical finding -> PASS when ad_report_fail=false, FAIL when true
        ad_ok = {"dcs": [{"name": "DC01", "read": True}], "critical": 2}
        self.assertEqual(_run_role_tasks(tasks, {"_ad": ad_ok, "ad_report_fail": False}).returncode, 0)
        self.assertNotEqual(_run_role_tasks(tasks, {"_ad": ad_ok, "ad_report_fail": True}).returncode, 0)

    def test_vmware_trust_unread_vcenter_not_read_and_remove_errors_fail(self):
        tasks = _load_yaml("roles/vmware_vm/tasks/trust_report.yml")[-2:]
        # 1. Second vCenter refused even with default vmware_vcenter_fail_unread=false -> FAIL
        vm_vc_err = {
            "vcenters": [{"name": "vc1", "error": ""}, {"name": "vc2", "error": "401 Unauthorized"}],
            "stores": [{"vcenter": "vc1", "kind": "vcenter", "name": "vc1", "count": 5, "hits": []}],
            "not_read": [], "removed": [],
        }
        doc = trust_filters.trust_vmware_doc(vm_vc_err)
        r = _run_role_tasks(tasks, {"_trust_vmware": vm_vc_err, "_trust_vm_doc": doc,
                                    "vm_trust_fail": False, "vmware_vcenter_fail_unread": False})
        self.assertNotEqual(r.returncode, 0, "Unread second vCenter must fail")

        # 2. HTTP 403 on trusted-root-chains (not_read non-empty) -> FAIL
        vm_not_read = {
            "vcenters": [{"name": "vc1", "error": ""}],
            "stores": [{"vcenter": "vc1", "kind": "esxi", "name": "esx01", "count": 5, "hits": []}],
            "not_read": [{"vcenter": "vc1", "kind": "vcenter", "name": "vc1", "why": "HTTP 403"}],
            "removed": [],
        }
        r = _run_role_tasks(tasks, {"_trust_vmware": vm_not_read, "_trust_vm_doc": trust_filters.trust_vmware_doc(vm_not_read),
                                    "vm_trust_fail": False})
        self.assertNotEqual(r.returncode, 0, "not_read non-empty must fail")

        # 3. Failed check_trust_remove -> FAIL
        vm_rm_err = {
            "vcenters": [{"name": "vc1", "error": ""}],
            "stores": [{"vcenter": "vc1", "kind": "vcenter", "name": "vc1", "count": 5, "hits": []}],
            "not_read": [],
            "removed": [{"vcenter": "vc1", "kind": "vcenter", "name": "vc1", "done": False, "error": "permission denied"}],
        }
        r = _run_role_tasks(tasks, {"_trust_vmware": vm_rm_err, "_trust_vm_doc": trust_filters.trust_vmware_doc(vm_rm_err),
                                    "vm_trust_fail": False})
        self.assertNotEqual(r.returncode, 0, "Failed removal must fail")

        # 4. All read, compromised CA found -> PASS with vm_trust_fail=false, FAIL with true
        vm_hit = {
            "vcenters": [{"name": "vc1", "error": ""}],
            "stores": [{"vcenter": "vc1", "kind": "vcenter", "name": "vc1", "count": 5,
                        "hits": [{"name": "Bad CA", "severity": "critical", "why": "compromised"}]}],
            "not_read": [], "removed": [],
        }
        doc_hit = trust_filters.trust_vmware_doc(vm_hit)
        self.assertTrue(doc_hit["bad"])
        self.assertEqual(_run_role_tasks(tasks, {"_trust_vmware": vm_hit, "_trust_vm_doc": doc_hit, "vm_trust_fail": False}).returncode, 0)
        self.assertNotEqual(_run_role_tasks(tasks, {"_trust_vmware": vm_hit, "_trust_vm_doc": doc_hit, "vm_trust_fail": True}).returncode, 0)


if __name__ == "__main__":
    unittest.main()
