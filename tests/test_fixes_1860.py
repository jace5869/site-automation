#!/usr/bin/env python3
"""Tests for 1.186.0 part 2 safety fixes (reviews A, B, C, and portal proxy secret S-1)."""
import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
TMP_BASE = os.environ.get("TMPDIR") or tempfile.gettempdir()


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def ansible_bin(core_216=False):
    if core_216:
        p = Path.home() / "sa-lm/ac216/bin/ansible-playbook"
        return str(p) if p.exists() else None
    return shutil.which("ansible-playbook")


class TestApprovedPlanBinding(unittest.TestCase):
    """A-G1 and A-G6: shared approved_plan.yml + every consumer + every producer."""

    CONSUMERS = {
        "playbooks/act_fix_approved.yml": "act_triage",
        "roles/service_watch/tasks/apply.yml": "service_watch_fix",
        "roles/portal_stig/tasks/fix_apply.yml": "stig_fix_plan",
        "roles/check_certs/tasks/install_apply.yml": "cert_install_plan",
        "roles/win_check_certs/tasks/install_apply.yml": "cert_install_plan",
        "roles/stigman_update/tasks/main.yml": "stigman_update_plan",
        "roles/horizon/tasks/image_push.yml": "horizon_push_plan",
        "roles/horizon/tasks/desktops_fix.yml": "horizon_desktops_fix",
        "roles/horizon/tasks/maint_start.yml": "horizon_maint_plan",
        "roles/horizon/tasks/maint_end.yml": "horizon_maint_done",
        "roles/fapolicyd/tasks/main.yml": "fapolicyd_workflow_plan",
        "playbooks/fapolicyd_allow.yml": "fapolicyd_workflow_plan",
        "roles/auditd_tune/tasks/main.yml": "auditd_tuning_workflow_plan",
        "roles/mail_relay/tasks/approved_check.yml": "mail_relay_plan",
    }

    PRODUCERS = {
        "roles/site_act/tasks/run.yml": "act_triage_workflow",
        "roles/service_watch/tasks/watch.yml": "service_watch_fix_workflow",
        "roles/portal_stig/tasks/fix_check.yml": "stig_fix_plan_workflow",
        "roles/servicenow/tasks/cert_install_plan.yml": "cert_install_plan_workflow",
        "playbooks/stig_recheck.yml": "stigman_update_plan_workflow",
        "playbooks/win_stig_recheck.yml": "stigman_update_plan_workflow",
        "roles/stigman_ckl_import/tasks/main.yml": "stigman_update_plan_workflow",
        "roles/stigman_ckl_import/tasks/plan.yml": "stigman_update_plan_workflow",
        "roles/check_stig/tasks/full_plan.yml": "_fp_var ~ '_workflow'",
        "roles/horizon/tasks/image_push_plan.yml": "horizon_push_plan_workflow",
        "roles/horizon/tasks/desktops_check.yml": "horizon_desktops_fix_workflow",
        "roles/horizon/tasks/maint_plan.yml": "horizon_maint_plan_workflow",
        "roles/horizon/tasks/maint_start.yml": "horizon_maint_done_workflow",
        "playbooks/fapolicyd.yml": "fapolicyd_workflow_plan_workflow",
        "playbooks/fapolicyd_allow.yml": "fapolicyd_workflow_plan_workflow",
        "playbooks/auditd_tuning.yml": "auditd_tuning_workflow_plan_workflow",
        "roles/mail_relay/tasks/plan_report.yml": "mail_relay_plan_workflow",
    }

    def test_all_consumers_include_approved_plan(self):
        for rel, var in self.CONSUMERS.items():
            text = (ROOT / rel).read_text()
            self.assertIn("approved_plan.yml", text, f"{rel} missing approved_plan.yml")
            self.assertIn(var, text, f"{rel} missing plan var {var}")

    def test_all_producers_write_workflow_var(self):
        for rel, wvar in self.PRODUCERS.items():
            text = (ROOT / rel).read_text()
            self.assertIn(wvar, text, f"{rel} missing workflow var {wvar}")

    def test_mail_relay_no_empty_workflow_bypass(self):
        text = (ROOT / "roles/mail_relay/tasks/approved_check.yml").read_text()
        self.assertNotIn("awx_workflow_job_id | default('') | string == ''", text)

    def test_stigman_single_run_write_yml_unaffected(self):
        text = (ROOT / "roles/stigman_update/tasks/write.yml").read_text()
        self.assertNotIn("approved_plan.yml", text)

    def test_approved_plan_runtime_both_cores(self):
        with tempfile.TemporaryDirectory(dir=TMP_BASE) as td:
            pb = Path(td) / "pb.yml"
            pb.write_text(yaml.safe_dump([{
                "hosts": "localhost",
                "gather_facts": False,
                "connection": "local",
                "tasks": [{
                    "name": "test approved_plan",
                    "ansible.builtin.include_role": {
                        "name": "site_findings",
                        "tasks_from": "approved_plan.yml",
                    },
                    "vars": {
                        "_ap_var": "demo_plan",
                        "_ap_workflow": "Demo workflow",
                    },
                }],
            }]))
            env = dict(os.environ, ANSIBLE_ROLES_PATH=str(ROOT / "roles"))
            for is_216 in (False, True):
                ab = ansible_bin(is_216)
                if not ab:
                    continue
                tag = "2.16" if is_216 else "2.22"
                # 1. No workflow id -> refused
                r = subprocess.run([ab, "-i", "localhost,", str(pb), "-e", '{"demo_plan": [1]}'],
                                   env=env, capture_output=True, text=True)
                self.assertNotEqual(r.returncode, 0, f"{tag}: missing workflow must fail")
                self.assertIn("SA-PLAN-01", r.stdout + r.stderr)
                self.assertIn("Fix: start the workflow Demo workflow instead.", r.stdout + r.stderr)
                # 2. Missing <plan>_workflow -> refused
                r = subprocess.run([ab, "-i", "localhost,", str(pb),
                                    "-e", '{"demo_plan": [1], "awx_workflow_job_id": "42"}'],
                                   env=env, capture_output=True, text=True)
                self.assertNotEqual(r.returncode, 0, f"{tag}: missing plan_workflow must fail")
                # 3. Mismatched <plan>_workflow -> refused
                r = subprocess.run([ab, "-i", "localhost,", str(pb),
                                    "-e", '{"demo_plan": [1], "demo_plan_workflow": "41", "awx_workflow_job_id": "42"}'],
                                   env=env, capture_output=True, text=True)
                self.assertNotEqual(r.returncode, 0, f"{tag}: mismatched workflow must fail")
                # 4. Matching -> passes
                r = subprocess.run([ab, "-i", "localhost,", str(pb),
                                    "-e", '{"demo_plan": [1], "demo_plan_workflow": "42", "awx_workflow_job_id": "42"}'],
                                   env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f"{tag}: matching workflow failed: {r.stdout}\n{r.stderr}")

    def test_act_fix_approved_repro_blocked(self):
        ab = ansible_bin(False)
        env = dict(os.environ, ANSIBLE_ROLES_PATH=str(ROOT / "roles"),
                   ANSIBLE_FILTER_PLUGINS=str(ROOT / "plugins/filter"))
        ev = json.dumps({"act_triage": {"localhost": {"proposed_commands": ["echo pasted-plan"]}}, "target": "localhost"})
        r = subprocess.run([ab, "-i", "localhost,", "-c", "local", "--check",
                            str(ROOT / "playbooks/act_fix_approved.yml"), "-e", ev],
                           env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("SA-PLAN-01", r.stdout + r.stderr)
        self.assertIn("Fix: start the workflow Fix with approval (ACT) instead.", r.stdout + r.stderr)


class TestPatchAndVmAndGuard(unittest.TestCase):
    """A-G2 untouched, A-G3 vm_names_max, A-G5 snapshot protected, A-G7 _apply_refuse."""

    def test_g2_not_changed(self):
        d = yaml.safe_load((ROOT / "roles/patch/defaults/main.yml").read_text())
        self.assertIs(d["patch_continue_on_failure"], True)
        self.assertNotIn("patch_stop_after_failures", d)

    def test_g3_vm_names_max(self):
        d = yaml.safe_load((ROOT / "roles/vmware_vm/defaults/main.yml").read_text())
        self.assertEqual(d["vm_names_max"], 20)
        prep = (ROOT / "roles/vmware_vm/tasks/prepare.yml").read_text()
        self.assertIn("vm_names_max", prep)

    def test_g5_snapshot_protected_lists(self):
        d = yaml.safe_load((ROOT / "roles/vmware_vm/defaults/main.yml").read_text())
        self.assertIs(d["vm_snapshot_protected_ok"], False)
        for f in ("roles/vmware_vm/tasks/snapshot_delete.yml", "roles/vmware_vm/tasks/snapshot_create.yml"):
            text = (ROOT / f).read_text()
            self.assertIn("protected.yml", text, f)
            self.assertIn("vm_snapshot_protected_ok", text, f)

    def test_g7_apply_refuse(self):
        v = yaml.safe_load((ROOT / "roles/site_findings/vars/main.yml").read_text())
        pat = re.compile(v["_apply_refuse"])
        refused = [
            "setenforce 0",
            "setenforce permissive",
            "systemctl stop sshd",
            "systemctl disable auditd",
            "systemctl stop fapolicyd.service",
            "systemctl mask firewalld",
            "sed -i 's/x/y/' /etc/passwd",
            "sed -i 's/x/y/' /etc/sudoers",
            "sed -i 's/x/y/' /etc/sudoers.d/local",
            "sed -i 's/x/y/' /etc/ssh/sshd_config",
            "crontab -r",
            "firewall-cmd --panic-on",
            "truncate -s0 /var/log/messages",
            "truncate --size=0 /var/log/messages",
            "> /var/log/audit/audit.log",
            "chattr +i /etc/passwd",
            "dnf remove openssl",
            "yum erase httpd",
            "reboot",
        ]
        allowed = [
            "systemctl restart httpd",
            "systemctl start sshd",
            "systemctl enable auditd",
            "systemctl reload firewalld",
            "dnf install -y vim",
            "dnf update -y",
            "sysctl -w net.ipv4.ip_forward=1",
            "augenrules --load",
            "fapolicyd-cli --update",
            "chmod 0640 /etc/myapp.conf",
            "restorecon -Rv /var/www/html",
        ]
        for cmd in refused:
            self.assertIsNotNone(pat.search(cmd), f"should refuse: {cmd}")
        for cmd in allowed:
            self.assertIsNone(pat.search(cmd), f"should allow: {cmd}")


class TestCheckPatchingAndReviewB(unittest.TestCase):
    """B-P2-1 (RHEL 8/9/10 dnf shapes) and B-P3-1..6."""

    def _run_patching_check(self, check_out, sec_out, all_out, sec_rc=0, all_rc=0, pending_warn=0):
        """Render and run the actual shell block and Jinja findings from roles/check_patching/tasks/main.yml."""
        tasks = yaml.safe_load((ROOT / "roles/check_patching/tasks/main.yml").read_text())
        shell_tpl = tasks[0]["ansible.builtin.shell"]
        findings_expr = tasks[1]["ansible.builtin.set_fact"]["_patch_findings"]
        with tempfile.TemporaryDirectory(dir=TMP_BASE) as td:
            bin_dir = Path(td) / "bin"
            bin_dir.mkdir()
            fake_dnf = bin_dir / "dnf"
            fake_dnf.write_text(f"""#!/bin/bash
if [[ "$*" == *"check-update"* ]]; then
  cat <<'END_CU'
{check_out}
END_CU
  exit 100
fi
if [[ "$*" == *"--security"* ]]; then
  cat <<'END_SEC'
{sec_out}
END_SEC
  exit {sec_rc}
fi
if [[ "$*" == *"updateinfo list"* ]]; then
  cat <<'END_ALL'
{all_out}
END_ALL
  exit {all_rc}
fi
exit 0
""")
            fake_dnf.chmod(fake_dnf.stat().st_mode | stat.S_IEXEC)
            fake_rpm = bin_dir / "rpm"
            fake_rpm.write_text("#!/bin/bash\necho 1700000000\n")
            fake_rpm.chmod(fake_rpm.stat().st_mode | stat.S_IEXEC)
            script = shell_tpl.replace("{{ check_patching_timeout | int }}", "10")
            script = script.replace("{% if check_patching_reboot_check | bool %}", "if false; then")
            script = script.replace("{% endif %}", "fi")
            r = subprocess.run(["bash", "-c", script],
                               env=dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}"),
                               capture_output=True, text=True, check=True)
            from jinja2 import Environment
            env = Environment()
            # Minimal Ansible truncate filter stub
            env.filters["truncate"] = lambda s, n=255: str(s)[:n]
            env.filters["bool"] = bool
            env.filters["int"] = int
            tmpl = env.from_string(findings_expr)
            ns = {
                "_patch": type("P", (), {"stdout_lines": r.stdout.splitlines()})(),
                "check_patching_critical_is_critical": True,
                "check_patching_security_warn": 1,
                "check_patching_pending_warn": pending_warn,
                "check_patching_max_age_days": 99999,
            }
            rendered = tmpl.render(**ns)
            return yaml.safe_load(rendered)

    def test_rhel8_pending_no_errata_warns(self):
        cu = "openssl.x86_64 1:1.1.1k-14.el8_10 rhel-8-baseos\nbash.x86_64 4.4.20-5.el8 rhel-8-baseos"
        fs = self._run_patching_check(cu, "", "")
        ids = [f["id"] for f in fs]
        self.assertIn("patch:updateinfo", ids)
        f = next(x for x in fs if x["id"] == "patch:updateinfo")
        self.assertEqual(f["severity"], "warning")
        self.assertIn("2 updates pending; security count unknown", f["summary"])
        self.assertIn("Fix:", f["summary"])

    def test_rhel9_bugfix_only_stays_healthy(self):
        cu = "coreutils.x86_64 8.32-35.el9 rhel-9-baseos"
        all_adv = "RHBA-2026:1234 bugfix coreutils-8.32-35.el9.x86_64"
        fs = self._run_patching_check(cu, "", all_adv, pending_warn=0)
        self.assertEqual(fs, [])

    def test_rhel9_updateinfo_error_warns(self):
        cu = "coreutils.x86_64 8.32-35.el9 rhel-9-baseos"
        fs = self._run_patching_check(cu, "Error: metadata failed", "", sec_rc=1)
        ids = [f["id"] for f in fs]
        self.assertIn("patch:updateinfo", ids)

    def test_rhel10_dnf5_security_critical(self):
        cu = "openssl.x86_64 1:3.2.2-6.el10 rhel-10-baseos"
        sec = "ID Type Severity Package\nRHSA-2026:9001 security Critical openssl-3.2.2-6.el10.x86_64"
        fs = self._run_patching_check(cu, sec, sec)
        self.assertEqual(len(fs), 1)
        self.assertEqual(fs[0]["id"], "patch:security")
        self.assertEqual(fs[0]["severity"], "critical")

    def test_rhel10_dnf5_bugfix_pending_warn(self):
        cu = "coreutils.x86_64 9.5-5.el10 rhel-10-baseos\ngrep.x86_64 3.11-5.el10 rhel-10-baseos"
        all_adv = "ID Type Severity Package\nRHBA-2026:9002 bugfix None coreutils-9.5-5.el10.x86_64"
        self.assertEqual(self._run_patching_check(cu, "", all_adv, pending_warn=0), [])
        fs = self._run_patching_check(cu, "", all_adv, pending_warn=2)
        self.assertEqual(len(fs), 1)
        self.assertEqual(fs[0]["id"], "patch:pending")
        self.assertEqual(fs[0]["severity"], "warning")

    def test_p3_1_eventlog_unreadable(self):
        ps = (ROOT / "roles/win_check_eventlog/files/win_eventlog.ps1").read_text()
        self.assertIn("NoMatchingEventsFound", ps)
        self.assertIn("facts.unreadable", ps)
        self.assertIn("eventlog:unreadable:", ps)
        # a provider this server does not have (mpio) is no unreadable log, and must not lose the other disk errors
        if shutil.which("pwsh"):
            start, end = ps.index("$diskProviders = "), ps.index("if ($disk.Count -gt 0)")
            out = subprocess.run(["pwsh", "-NoProfile", "-Command", '''
function Get-WinEvent { param($ListProvider, $ErrorAction) if ($ListProvider -in @('disk', 'Ntfs')) { return @{ Name = $ListProvider } } }
function Get-Events($Filter) { return ($Filter.ProviderName -join ',') }
''' + ps[start:end] + "$disk"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
            self.assertEqual(out.stdout.strip(), "disk,Ntfs", out.stderr)

    def test_p3_2_win_patching_search_failed(self):
        ps = (ROOT / "roles/win_check_patching/files/win_patching.ps1").read_text()
        self.assertIn("patching:search-failed", ps)

    def test_p3_3_servicenow_mid_parts(self):
        text = (ROOT / "roles/servicenow/tasks/health.yml").read_text()
        self.assertIn("servicenow:queue-unreadable", text)
        self.assertIn("servicenow:issues-unreadable", text)

        # a check that is switched off is not one that could not be read
        self.assertIn("{%-     if servicenow_mid_queue_check | bool and _sn_queue.status", text)
        self.assertIn("{%-     if servicenow_mid_issues_check | bool and _sn_issues.status", text)

    def test_fapolicyd_approved_template_takes_only_its_workflows_plan(self):
        d = yaml.safe_load((ROOT / "aap/job_templates.yml").read_text())
        fixed = {t["name"]: t.get("extra_vars") or {} for t in d["job_templates"]}
        self.assertEqual(fixed["fapolicyd - approved"].get("fapolicyd_plan_only"), "true")
        self.assertNotIn("fapolicyd_plan_only", fixed["fapolicyd"])
        first = yaml.safe_load((ROOT / "roles/fapolicyd/tasks/main.yml").read_text())[0]
        with tempfile.TemporaryDirectory() as tmp:
            play = Path(tmp) / "play.yml"
            play.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": [first]}]))
            base = {"fapolicyd_workflow": False, "fapolicyd_plan_only": False, "fapolicyd_approved": ["permissive: 1 -> 0"]}
            for extra, ok in (({}, True), ({"fapolicyd_plan_only": "true"}, False),
                              ({"fapolicyd_plan_only": "true", "fapolicyd_workflow_plan": {}}, True)):
                with self.subTest(extra=extra):
                    res = subprocess.run([ansible_bin(), "-i", "localhost,", "-c", "local", str(play), "-e", json.dumps(dict(base, **extra))],
                                         capture_output=True, text=True, stdin=subprocess.DEVNULL)
                    self.assertEqual(res.returncode == 0, ok, res.stdout + res.stderr)
                    if not ok:
                        self.assertIn("SA-PLAN-01", res.stdout)

    def test_p3_4_horizon_approval_timeout(self):
        d = yaml.safe_load((ROOT / "aap/job_templates.yml").read_text())
        wf = next(w for w in d["workflows"] if w["name"] == "Horizon - host maintenance (workflow)")
        node = next(n for n in wf["nodes"] if n.get("id") == "back")
        self.assertEqual(node["approval"]["timeout"], 86400)

    def test_p3_5_email_also_domains_default_and_msg(self):
        sf = load_module("sf_1860", ROOT / "plugins/filter/site_filters.py")
        ref = sf.email_also_refused("outsider@other.example", ["corp.example.mil"])
        self.assertEqual(len(ref), 1)
        self.assertIn("report_email_also_domains", ref[0])
        self.assertIn("allow another domain", ref[0])
        text = (ROOT / "roles/site_email/tasks/main.yml").read_text()
        self.assertIn("_email_also_domains", text)
        self.assertIn("report_email_from | default('', true) | email_domains", text)   # no recipient: never any domain
        self.assertEqual(sf.email_domains("Ops@Corp.example.mil; b@corp.example.mil, c@example.com"), ["corp.example.mil", "example.com"])
        self.assertEqual([sf.email_domains(x) for x in ("", None, [], ["root"])], [[], [], [], []])

    def test_p3_6_win_stig_read_max_days(self):
        d = yaml.safe_load((ROOT / "roles/win_check_stig/defaults/main.yml").read_text())
        self.assertEqual(d["win_check_stig_read_max_days"], 45)
        stf = load_module("stf_1860", ROOT / "plugins/filter/stig_filters.py")
        scan_old = {"scanned": True, "platform": "windows", "key": "ws22", "label": "WS2022",
                    "checklist_time": "2026-10-01T00:00:00Z", "counts": {"pass": 1, "fail": 0}}
        res_old = stf.stig_compare(scan_old, host="win01", read_max_days=45, today=datetime.date(2026, 12, 25))
        self.assertTrue(any(f["id"].startswith("stig:read-stale") for f in res_old["findings"]))
        self.assertIn("2026-10-01", res_old["row"]["cells"][1])
        scan_new = dict(scan_old, checklist_time="2026-12-15T00:00:00Z")
        res_new = stf.stig_compare(scan_new, host="win01", read_max_days=45, today=datetime.date(2026, 12, 25))
        self.assertFalse(any(f["id"].startswith("stig:read-stale") for f in res_new["findings"]))


class TestPortalAndProxySecret(unittest.TestCase):
    """C-G1, C-G5, C portal P3s, and S-1 proxy secret."""

    @classmethod
    def setUpClass(cls):
        for rel in ("roles/site_portal_stack/files", "plugins/filter", "plugins/module_utils"):
            d = str(ROOT / rel)
            if d not in sys.path:
                sys.path.insert(0, d)
        cls.sp = load_module("site_portal_1860", ROOT / "roles/site_portal_stack/files/site_portal.py")
        cls.spn = load_module("site_portal_nginx_1860", ROOT / "roles/site_portal_stack/library/site_portal_nginx.py")

    def test_s1_who_requires_proxy_secret(self):
        hdrs = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=DOE.JANE.Q.1234567890"}
        # Without secret configured: unchanged for direct callers
        self.assertEqual(self.sp.who(hdrs)[0], "DOE.JANE.Q.1234567890")
        # With secret configured: missing or wrong rejected
        self.assertIsNone(self.sp.who(hdrs, proxy_secret="s3cr3t")[0])
        bad = dict(hdrs, **{"X-Portal-Proxy-Secret": "wrong"})
        self.assertIsNone(self.sp.who(bad, proxy_secret="s3cr3t")[0])
        good = dict(hdrs, **{"X-Portal-Proxy-Secret": "s3cr3t"})
        self.assertEqual(self.sp.who(good, proxy_secret="s3cr3t")[0], "DOE.JANE.Q.1234567890")

    def test_s1_secret_is_required_once_nginx_has_sent_it(self):
        lines = []

        class Log:
            def add(self, ev):
                lines.append(ev)

        class Cfg:
            proxy_secret = "s3cr3t"
        old = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=DOE.JANE.Q.1234567890", "X-Real-IP": "192.0.2.7"}
        new = dict(old, **{"X-Portal-Proxy-Secret": "s3cr3t"})
        with tempfile.TemporaryDirectory(dir=TMP_BASE) as td:
            Cfg.data = td
            t = self.sp.ProxyTrust(Cfg, Log())
            # an nginx without the new lines: nobody is locked out, the log says it once, a wrong secret is refused
            self.assertEqual([t.needed(old), t.needed(old)], ["", ""])
            self.assertEqual([x["code"] for x in lines], ["SA-PORTAL-PROXY"])
            self.assertEqual(t.needed(dict(old, **{"X-Portal-Proxy-Secret": "wrong"})), "s3cr3t")
            # the deploy's own probe (no X-Real-IP) does not switch it on
            probe = {k: v for k, v in new.items() if k != "X-Real-IP"}
            self.assertEqual(t.needed(probe), "s3cr3t")
            self.assertEqual(t.needed(old), "")
            # nginx sends it: required from now on, also after a restart
            self.assertEqual(t.needed(new), "s3cr3t")
            self.assertEqual(t.needed(old), "s3cr3t")
            self.assertEqual(self.sp.ProxyTrust(Cfg, Log()).needed(old), "s3cr3t")
            self.assertNotIn("s3cr3t", (Path(td) / "proxy-secret-seen").read_text())
            # a new secret starts again
            Cfg.proxy_secret = "another"
            self.assertEqual(self.sp.ProxyTrust(Cfg, Log()).needed(old), "")

    def test_s1_nginx_starts_without_the_file(self):
        import jinja2
        env = jinja2.Environment()
        env.filters["regex_replace"] = lambda s, a, b: re.sub(a, b, s)
        line = [x for x in (ROOT / "roles/site_portal_stack/templates/portal-location.conf.j2").read_text().splitlines()
                if x.strip().startswith("include ")]
        self.assertEqual(len(line), 1)
        self.assertEqual(env.from_string(line[0]).render(_portal_proxy_inc_in_nginx="/etc/nginx/inc/site-portal-proxy.inc").strip(),
                         "include /etc/nginx/inc/site-portal-proxy*.inc;")

    def test_plan_workflow_is_never_added_up(self):
        """set_stats with aggregate adds a second host's text to the first's (4242 -> 42424242): the approved job then refuses."""
        class Loader(yaml.SafeLoader):
            pass
        Loader.add_multi_constructor("!", lambda loader, suffix, node: None)

        def tasks(x):
            if isinstance(x, dict):
                yield x
            for y in (x if isinstance(x, list) else x.values() if isinstance(x, dict) else ()):
                yield from tasks(y)
        bad = []
        for f in list(ROOT.glob("roles/*/tasks/**/*.yml")) + list(ROOT.glob("playbooks/*.yml")):
            for t in tasks(yaml.load(f.read_text(), Loader)):
                st = t.get("ansible.builtin.set_stats")
                if isinstance(st, dict) and "awx_workflow_job_id" in str(st.get("data")) and st.get("aggregate") is True:
                    bad.append("%s: %s" % (f.relative_to(ROOT), t.get("name")))
        self.assertEqual(bad, [])

    def test_s1_templates_and_tasks(self):
        loc = (ROOT / "roles/site_portal_stack/templates/portal-location.conf.j2").read_text()
        self.assertIn("site-portal-proxy.inc", loc)
        app_u = (ROOT / "roles/site_portal_stack/templates/site-portal-app.container.j2").read_text()
        self.assertIn("Secret=site-portal-proxy-secret,type=env,target=PORTAL_PROXY_SECRET", app_u)
        ng_u = (ROOT / "roles/site_portal_stack/templates/site-portal-nginx.container.j2").read_text()
        self.assertIn("site-portal-proxy.inc", ng_u)
        main_yml = (ROOT / "roles/site_portal_stack/tasks/main.yml").read_text()
        self.assertIn("site-portal-proxy-secret", main_yml)
        self.assertIn("_portal_proxy_set is changed", main_yml)
        self.assertIn("_portal_proxy_inc is changed", main_yml)

    def test_s1_nginx_apply_writes_and_rolls_back_proxy_inc(self):
        with tempfile.TemporaryDirectory(dir=TMP_BASE) as td:
            td = Path(td)
            inc_dir = td / "inc"
            bak_dir = td / "bak"
            inc_dir.mkdir()
            bak_dir.mkdir()
            conf = td / "nginx.conf"
            conf.write_text(
                "server {\n"
                "    listen 443 ssl;\n"
                "    server_name portal.corp.example.mil;\n"
                "    ssl_client_certificate /etc/nginx/ca.pem;\n"
                "    ssl_verify_client on;\n"
                "    location / {\n"
                "        proxy_pass http://app;\n"
                "    }\n"
                "}\n"
            )
            secret_inc = 'proxy_set_header X-Portal-Proxy-Secret "0123abcd";\n'
            p = {
                "nginx_container": "",
                "nginx_conf": str(conf),
                "nginx_include_dir": str(inc_dir),
                "container_conf_path": str(conf),
                "container_inc_path": str(inc_dir / "site-portal.inc"),
                "portal_path": "/portal/",
                "backup_dir": str(bak_dir),
                "baseline_url": "",
                "baseline_status": 0,
                "ca_file": "",
                "timeout": 5,
                "inc_content": "# inc\n",
                "proxy_secret_inc_content": secret_inc,
            }
            with patch.object(self.spn, "_run", return_value=(0, "", "")):
                res = self.spn._do_apply(p)
                self.assertTrue(res["way_a_ok"], res)
                self.assertTrue(res["changed"])
                self.assertEqual((inc_dir / "site-portal-proxy.inc").read_text(), secret_inc)
                # Idempotent second run
                res2 = self.spn._do_apply(p)
                self.assertTrue(res2["way_a_ok"])
                self.assertFalse(res2["changed"])
            # Rollback removes newly created proxy inc when nginx -t fails
            (inc_dir / "site-portal-proxy.inc").unlink()
            (inc_dir / "site-portal.inc").unlink()
            with patch.object(self.spn, "_run", side_effect=[(1, "", "syntax error"), (0, "", ""), (0, "", "")]):
                res3 = self.spn._do_apply(p)
                self.assertFalse(res3["way_a_ok"])
                self.assertTrue(res3["rolled_back"])
                self.assertFalse((inc_dir / "site-portal-proxy.inc").exists())

    def test_s1_app_probe_sends_proxy_secret(self):
        script = self.spn._build_app_probe_script(check_wall=False, default_path="/portal/")
        self.assertIn("PORTAL_PROXY_SECRET", script)
        self.assertIn("X-Portal-Proxy-Secret", script)

    def test_c_g1_and_p3_fixes(self):
        sp_text = (ROOT / "roles/site_portal_stack/files/site_portal.py").read_text()
        self.assertIn('if cfg.page_restricted(cn, "snapshots") and not cfg.page_allowed(cn, "snapshots"):', sp_text)
        # Unreachable leftover removed from do_GET
        self.assertEqual(sp_text.count('if path.startswith("/reports/") and path != "/reports/" and method in ("GET", "HEAD"):'), 1)
        # visible_operations hides wall when both wall and ops are not enforced
        class DummyCfg:
            operations = True
            ad = True
            site_map = True
            wall = True
            insights = False
            @staticmethod
            def page_enforced(_key):
                return False
            @staticmethod
            def page_allowed(_u, _k):
                return True
        keys = [k for k, _ in self.sp.visible_operations(DummyCfg(), "USER")]
        self.assertNotIn("wall", keys)
        # Docs / admin wording
        self.assertIn("/data/portal-grants.json", (ROOT / "roles/site_portal_stack/files/portal_admin.py").read_text())
        self.assertIn("starts **Locked**", (ROOT / "docs/PORTAL_INSIGHTS.md").read_text())
        self.assertIn("copy both `/data/access.json` and `/data/portal-grants.json`", (ROOT / "docs/SITE_PORTAL.md").read_text())

    def test_c_g5_ldap_refresh_clears_hold_unchanged(self):
        ll = (ROOT / "roles/site_portal_stack/tasks/ldap_login.yml").read_text()
        self.assertIn("_portal_ldap_hold_cleared", ll)
        self.assertIn("_portal_ldap_hold_present", ll)
        rl = (ROOT / "roles/site_portal_stack/tasks/refresh_ldap.yml").read_text()
        self.assertIn("_portal_ldap_hold_cleared", rl)


if __name__ == "__main__":
    unittest.main()
