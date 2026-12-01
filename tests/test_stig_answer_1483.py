"""1.148.3: STIG answer keys - sandbox no-data mounts (nsfs/rpc_pipefs/nfsd), answer_keys_values
normalization ([30] -> 30, explicit [] -> site has none, blank string -> missing), ACT NEEDS-VALUE retry
& message, unused-key report, and exact-rule-bound fixed patterns for max_patch_age_days,
min_audit_storage_gb, temporary_accounts, and ntp_servers (including regression tests for all 9 Codex findings)."""
import base64
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
sys.path.insert(0, os.path.join(REPO, "roles", "check_stig", "library"))
import ansible.module_utils  # noqa: E402
ansible.module_utils.__path__.append(os.path.join(REPO, "plugins", "module_utils"))
import stig_answer_filters as a  # noqa: E402
import stig_answer_cross_filters as cx  # noqa: E402
import site_stig_answer_host as host  # noqa: E402
import site_stig_answer_reads as reads  # noqa: E402

PWSH = shutil.which("pwsh")

# DISA RHEL 8 / 9 / 10 STIG check texts (representative, placeholders only)
T_PATCH_V257778 = """Verify RHEL 9 security patches and updates are installed and up to date. Updates are required to be applied with a frequency determined by organizational policy.

Check that the available package security updates have been installed on the system with the following command:

$ sudo dnf history list | more

     ID | Command line                                    | Date and time    | Action(s)      | Altered
----------------------------------------------------------------------------------------------------------
     70 | update -y                                       | 2026-03-04 14:34 | Update         |   18 EE

If the system is in noncompliance with the organizational patching policy, this is a finding."""

T_PATCH_V230222 = """Verify the operating system security patches and updates are installed and up to date. Updates are required to be applied with a frequency determined by the site or Program Management Office (PMO).

Check that the available package security updates have been installed on the system with the following command:

$ sudo yum history list | more

ID | Command line | Date and time | Action(s) | Altered
-------------------------------------------------------------------------------
69 | update -y | 2020-03-04 14:34 | Update | 18 EE

If package updates have not been performed on the system within the timeframe the site/program documentation requires, this is a finding."""

T_AUDIT_SPACE_V258155 = """Verify RHEL 9 allocates audit record storage capacity to store at least one week of audit records when audit records are not immediately sent to a central audit record storage facility.

Determine which partition the audit records are being written to with the following command:

$ sudo grep -w log_file /etc/audit/auditd.conf
log_file = /var/log/audit/audit.log

Check the size of the partition that audit records are written to with the following command and verify whether it is sufficiently large:

# df -h /var/log/audit/
/dev/sda2 24G 10.4G 13.6G 43% /var/log/audit

If the audit record partition is not allocated for sufficient storage capacity, this is a finding."""

T_AUDIT_SPACE_V230476 = """Verify RHEL 8 allocates audit record storage capacity to store at least one week of audit records when audit records are not immediately sent to a central audit record storage facility.

$ sudo grep -iw log_file /etc/audit/auditd.conf
log_file = /var/log/audit/audit.log

$ sudo df -h /var/log/audit/
/dev/sda2 24G 10.4G 13.6G 43% /var/log/audit

If the audit records are not written to a partition made specifically for audit records (/var/log/audit is a separate partition), determine the amount of space being used by other files in the partition with the following command:

$ sudo du -sh [audit_partition]
1.8G /var/log/audit

If the audit record partition is not allocated for sufficient storage capacity, this is a finding."""

T_TEMP_ACCT_V258047 = """Verify temporary accounts have been provisioned with an expiration date of 72 hours.

For every existing temporary account, run the following command to obtain its account expiration information:

$ sudo chage -l <temporary_account_name> | grep -i "account expires"

Verify each of these accounts has an expiration date set within 72 hours.

If any temporary accounts have no expiration date set or do not expire within 72 hours, this is a finding."""

T_CHRONY_V257945 = """Verify RHEL 9 is securely comparing internal information system clocks at least every 24 hours with an NTP server with the following commands:

$ sudo grep maxpoll /etc/chrony.conf

server de.time.corp.example.mil iburst maxpoll 16

If the "maxpoll" option is set to a number greater than 16 or the line is commented out, this is a finding.

Verify the "chrony.conf" file is configured to an authoritative DoW time source by running the following command:

$ sudo grep -i server /etc/chrony.conf
server de.time.corp.example.mil

If the parameter "server" is not set or is not set to an authoritative DoW time source, this is a finding."""

T_OPENSSL_V288829 = """Verify the RHEL 8 OpenSSL library is configured to use only ciphers employing FIPS 140-3-approved algorithms with the following command:

$ grep -i opensslcnf.config /etc/pki/tls/openssl.cnf
.include = /etc/crypto-policies/back-ends/opensslcnf.config

If the "opensslcnf.config" is not defined in the "/etc/pki/tls/openssl.cnf" file, this is a finding."""

T_OPENSSL_V288833 = T_OPENSSL_V288829.replace("RHEL 8", "RHEL 9")
T_OPENSSL_V288827 = T_OPENSSL_V288829.replace("RHEL 8", "RHEL 10")

# Unrelated DISA rules whose V-IDs were wrongly mapped in the buggy fallback (Codex P1 findings 1-3)
T_V230392_DISK_FULL = """Verify RHEL 8 takes the appropriate action when the audit storage volume is full.

$ sudo grep disk_full_action /etc/audit/auditd.conf
disk_full_action = HALT

If the value of the "disk_full_action" option is not "SYSLOG", "SINGLE", or "HALT", or the line is commented out, ask the system administrator to indicate how the system takes appropriate action when an audit storage volume is full. If there is no evidence of appropriate action, this is a finding."""

T_V230322_HOME_GROUP = """Verify the assigned home directory of all local interactive users is group-owned by that user's primary GID with the following command:

$ sudo ls -ld $(awk -F: '($3>=1000)&&($7 !~ /nologin/){print $6}' /etc/passwd)
drwxr-x--- 2 smithj admin 4096 Jun 5 12:41 smithj

If the user home directory referenced in "/etc/passwd" is not group-owned by that user's primary GID, this is a finding."""

T_V257941_PROMISC = """Verify network interfaces are not in promiscuous mode with the following command:

$ ip link | grep -i promisc

If network interfaces are found on the system in promiscuous mode and their use has not been approved by the ISSO and documented, this is a finding."""

T_ASK_ONLY = "Ask the system administrator if the custom policy applies.\nIf not, this is a finding."

SITE_VALUES = {
    "world_writable_owners": ["root", "sys", "bin"],
    "min_release": ["8.10", "9.4", "10.0"],
    "ntp_servers": ["de.time.corp.example.mil", "it.time.corp.example.mil"],
    "temporary_accounts": [],
    "max_patch_age_days": [30],
    "min_audit_storage_gb": [10],
}


def _run_gate(code):
    d = tempfile.mkdtemp(prefix="sa-1483-gate-")
    try:
        gs = os.path.join(d, "gate.ps1")
        cf = os.path.join(d, "code.ps1")
        with open(gs, "w") as f:
            f.write(host.GATE_PS1)
        with open(cf, "w") as f:
            f.write(code)
        r, err, _ = host.run_ps(PWSH, gs, cf, 60)
        assert r is not None, err
        return r
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _eval_ps(code):
    wrapper = host.TRIAL_PS1.replace("@CODE@", base64.b64encode(code.encode("utf-8")).decode("ascii"))
    enc = base64.b64encode(wrapper.encode("utf-16-le")).decode("ascii")
    p = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=True)
    return json.loads(p.stdout.decode("utf-8").strip().splitlines()[-1])


class TestSandboxNoDataMounts(unittest.TestCase):
    def with_info(self, data, fn):
        import builtins
        orig = builtins.open

        def fake(path, mode="r", *args, **kw):
            if path == "/proc/self/mountinfo":
                import io
                return io.BytesIO(data) if "b" in mode else io.StringIO(data.decode())
            return orig(path, mode, *args, **kw)

        builtins.open = fake
        try:
            return fn()
        finally:
            builtins.open = orig

    def test_probe_mounts_ignores_nsfs_and_nodata_fs_keeps_real_data(self):
        table = (
            b"39 30 0:4 net:[4026532200] /run/netns/netns-a1b2c3d4 rw shared:19 - nsfs nsfs rw\n"
            b"40 30 0:38 / /var/lib/nfs/rpc_pipefs rw,relatime - rpc_pipefs sunrpc rw\n"
            b"41 30 0:39 / /proc/fs/nfsd rw,relatime - nfsd nfsd rw\n"
            b"42 30 8:1 / /srv/ext4 rw - ext4 /dev/sda1 rw\n"
            b"43 30 8:2 / /srv/xfs rw - xfs /dev/sdb1 rw\n"
            b"44 30 0:45 / /srv/nfs rw - nfs 192.0.2.10:/export rw\n"
            b"45 30 0:46 / /srv/nfs4 rw - nfs4 192.0.2.10:/export4 rw\n"
        )
        got = self.with_info(table, host.probe_mounts)
        self.assertEqual(got, ["/srv/ext4", "/srv/xfs", "/srv/nfs", "/srv/nfs4"])
        self.assertIn("InaccessiblePaths=-/run/netns", host.SANDBOX_COMMON)

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_probe_ps1_fake_mount_table_nsfs_nodata_vs_ext4_xfs_nfs(self):
        d = tempfile.mkdtemp(dir=os.path.expanduser("~"), prefix=".site-ak-1483-")
        try:
            netns_f = os.path.join(d, "netns-a1b2c3d4")
            with open(netns_f, "w"):
                pass
            rpc_d = os.path.join(d, "rpc_pipefs")
            nfsd_d = os.path.join(d, "nfsd")
            ext4_d = os.path.join(d, "ext4")
            xfs_d = os.path.join(d, "xfs")
            nfs_d = os.path.join(d, "nfs")
            for p in (rpc_d, nfsd_d, ext4_d, xfs_d, nfs_d):
                os.makedirs(p)
            lines = [
                "1 0 0:4 net:[4026532200] %s rw shared:19 - nsfs nsfs rw" % netns_f,
                "2 0 0:38 / %s rw,relatime - rpc_pipefs sunrpc rw" % rpc_d,
                "3 0 0:39 / %s rw,relatime - nfsd nfsd rw" % nfsd_d,
                "4 0 8:1 / %s rw - ext4 /dev/sda1 rw" % ext4_d,
                "5 0 8:2 / %s rw - xfs /dev/sdb1 rw" % xfs_d,
                "6 0 0:45 / %s rw - nfs 192.0.2.10:/share rw" % nfs_d,
            ]
            mi = os.path.join(d, "mountinfo")
            with open(mi, "w") as f:
                f.write("\n".join(lines) + "\n")
            script = host.PROBE_PS1.replace("@IPC@", "@()")
            enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                               input=json.dumps({"ro": [], "jobpid": 1, "mountinfo": mi}).encode(),
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=True)
            rwm = json.loads(r.stdout.decode().strip().splitlines()[-1])["rwmounts"]
            rwm = [rwm] if isinstance(rwm, str) else rwm
            self.assertEqual(sorted(rwm), sorted([ext4_d, xfs_d, nfs_d]))
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestValuesAndActRetry(unittest.TestCase):
    def test_one_item_number_list_and_explicit_empty_list(self):
        got = a.stig_answer_values(SITE_VALUES)
        self.assertEqual(got["max_patch_age_days"], "30")
        self.assertEqual(got["min_audit_storage_gb"], "10")
        self.assertEqual(got["temporary_accounts"], [])
        self.assertEqual(got["ntp_servers"], ["de.time.corp.example.mil", "it.time.corp.example.mil"])
        # Scalar & explicit "[]" forms also work
        got2 = a.stig_answer_values({"max_patch_age_days": 30, "min_audit_storage_gb": "10",
                                     "ntp_servers": "de.time.corp.example.mil, it.time.corp.example.mil",
                                     "temporary_accounts": "[]"})
        self.assertEqual(got2["max_patch_age_days"], "30")
        self.assertEqual(got2["min_audit_storage_gb"], "10")
        self.assertEqual(got2["temporary_accounts"], [])
        self.assertEqual(got2["ntp_servers"], ["de.time.corp.example.mil", "it.time.corp.example.mil"])

    def test_regression_p2_blank_list_string_is_missing_not_empty_list(self):
        """Codex P2 (stig_answer_filters.py:259): blank string for a list value = missing (needs value),
        never []; only explicit [] or '[]' means 'site has none'."""
        for raw in ("", "   ", " , ; ", "[,]"):
            vals = a.stig_answer_values({"temporary_accounts": raw, "ntp_servers": raw, "world_writable_owners": raw})
            self.assertEqual(vals["temporary_accounts"], "", raw)
            self.assertEqual(vals["ntp_servers"], "", raw)
            self.assertEqual(vals["world_writable_owners"], "", raw)
            self.assertFalse(a._value_is_set(vals, "temporary_accounts"), raw)
            d = a.stig_answer_draft(T_TEMP_ACCT_V258047, {"temporary_accounts": raw}, rule_id="V-258047")
            self.assertEqual(d["kind"], "needs", (raw, d))
            self.assertEqual(d["needs"], "temporary_accounts")
        # Explicit [] and "[ ]" ARE set as []
        for raw in ([], "[]", " [ ] "):
            vals = a.stig_answer_values({"temporary_accounts": raw})
            self.assertEqual(vals["temporary_accounts"], [], raw)
            self.assertTrue(a._value_is_set(vals, "temporary_accounts"), raw)
            d = a.stig_answer_draft(T_TEMP_ACCT_V258047, {"temporary_accounts": raw}, rule_id="V-258047")
            self.assertEqual(d["kind"], "pattern", (raw, d))

    def test_empty_list_passed_to_act_never_blank(self):
        rule = {"v": "V-999001", "sv": "SV-999001", "title": "Temp", "check_text": T_ASK_ONLY}
        task = a.stig_answer_act_task(rule, SITE_VALUES)
        self.assertIn("max_patch_age_days = 30", task)
        self.assertIn("min_audit_storage_gb = 10", task)
        self.assertIn("temporary_accounts = [] (the site has none)", task)
        self.assertNotIn("temporary_accounts = ;", task)
        # Blank string value must NOT be passed to ACT as set
        task_blank = a.stig_answer_act_task(rule, {"temporary_accounts": ""})
        self.assertNotIn("temporary_accounts =", task_blank)
        # Cross-check task also handles int-in-list and empty list without TypeError
        ctask = cx.stig_answer_cross_act_task(rule, [{"cmd": "/usr/bin/id", "rc": 0, "out": "uid=0"}], SITE_VALUES)
        self.assertIn("max_patch_age_days = 30", ctask)
        self.assertIn("temporary_accounts = [] (the site has none)", ctask)

    def test_regression_p1_no_generic_value_fallback_on_unrelated_rules(self):
        """Codex P1 (stig_answer_filters.py:996-998, 1031):
        - V-230392 (disk_full_action) must NEVER pull in audit storage pattern when ACT fails
        - V-230322 (home dir group ownership) must NEVER pull in temporary_accounts pattern when ACT fails
        - V-257941 (promiscuous mode) must NEVER pull in chrony NTP pattern when ACT fails
        - Unrelated rule where ACT asks NEEDS-VALUE temporary_accounts / max_patch_age_days must NEVER
          pull in a value pattern or produce an unconditional pass."""
        picks = [
            dict(v="V-230392", sv="SV-230392", title="Audit disk full action", ok=True, expected="Not_Reviewed",
                 check_text=T_V230392_DISK_FULL),
            dict(v="V-230322", sv="SV-230322", title="Home dir group ownership", ok=True, expected="Not_Reviewed",
                 check_text=T_V230322_HOME_GROUP),
            dict(v="V-257941", sv="SV-257941", title="Promiscuous interfaces", ok=True, expected="Not_Reviewed",
                 check_text=T_V257941_PROMISC),
            dict(v="V-900004", sv="SV-900004", title="Unrelated rule asking temporary_accounts", ok=True,
                 expected="Not_Reviewed", check_text=T_ASK_ONLY),
            dict(v="V-900005", sv="SV-900005", title="Unrelated rule asking max_patch_age_days", ok=True,
                 expected="Not_Reviewed", check_text=T_ASK_ONLY),
        ]
        # None of these may match a fixed pattern; all must go to ACT
        for_act = a.stig_answer_for_act(picks, SITE_VALUES)
        self.assertEqual([r["v"] for r in for_act], ["V-230392", "V-230322", "V-257941", "V-900004", "V-900005"])

        # ACT fails / gives no code / asks NEEDS-VALUE for keys that ARE set in SITE_VALUES
        act_bad = {
            "V-230392": {"code": "", "needs": [], "why": "gave no ```powershell block"},
            "V-230322": {"code": "", "needs": [], "why": "did not answer: timeout"},
            "V-257941": {"code": "", "needs": [], "why": "gave no ```powershell block"},
            "V-900004": {"code": "", "needs": ["temporary_accounts", "temp accts"], "why": ""},
            "V-900005": {"code": "", "needs": ["max_patch_age_days", "patch age"], "why": ""},
        }
        # Retry list MUST include unrelated rules whose ACT asked for a set value (no pattern fallback skipping)
        retry = a.stig_answer_act_retry_list(for_act, act_bad, SITE_VALUES)
        self.assertEqual([r["v"] for r in retry], ["V-900004", "V-900005"])

        # Even after ACT fails / asks NEEDS-VALUE, NONE of these may be drafted by a value pattern!
        drafts = a.stig_answer_drafts(picks, SITE_VALUES, act_on=True, act=act_bad)
        for v in ("V-230392", "V-230322", "V-257941", "V-900004", "V-900005"):
            self.assertNotIn("code", drafts[v], (v, drafts[v]))
            self.assertIn("why", drafts[v], (v, drafts[v]))
            self.assertTrue(drafts[v]["why"].startswith("Not drafted"), (v, drafts[v]))
        self.assertIn("answer_keys_values.temporary_accounts is set ([]) but ACT did not use it", drafts["V-900004"]["why"])
        self.assertIn("answer_keys_values.max_patch_age_days is set (30) but ACT did not use it", drafts["V-900005"]["why"])

    def test_act_needs_value_when_already_set_retries_then_reports_clearly(self):
        custom_vals = dict(SITE_VALUES, custom_policy_days=[45], custom_exempt_users=[])
        for_act = [
            {"v": "V-900001", "sv": "SV-900001", "ak": "RHEL_9_STIG|V2R10|V-900001", "title": "Policy", "check_text": T_ASK_ONLY},
            {"v": "V-900002", "sv": "SV-900002", "ak": "RHEL_9_STIG|V2R10|V-900002", "title": "Exempt", "check_text": T_ASK_ONLY},
            {"v": "V-900003", "sv": "SV-900003", "ak": "RHEL_9_STIG|V2R10|V-900003", "title": "Unset", "check_text": T_ASK_ONLY},
        ]
        act_pass1 = {
            "RHEL_9_STIG|V2R10|V-900001": {"code": "", "needs": ["custom_policy_days", "policy days"], "uses": {}, "why": ""},
            "RHEL_9_STIG|V2R10|V-900002": {"code": "", "needs": ["custom_exempt_users", "exempt list"], "uses": {}, "why": ""},
            "RHEL_9_STIG|V2R10|V-900003": {"code": "", "needs": ["unknown_site_key", "missing"], "uses": {}, "why": ""},
        }
        retry = a.stig_answer_act_retry_list(for_act, act_pass1, custom_vals)
        self.assertEqual([r["v"] for r in retry], ["V-900001", "V-900002"])
        self.assertEqual(retry[0]["retry_need"], "custom_policy_days")
        self.assertEqual(retry[1]["retry_need"], "custom_exempt_users")

        retry_prompt = a.stig_answer_act_task(retry[0], custom_vals, retry[0]["retry_need"])
        self.assertIn("answer_keys_values.custom_policy_days", retry_prompt)
        self.assertIn("45", retry_prompt)
        self.assertIn("Do NOT answer NEEDS-VALUE", retry_prompt)

        picks = [
            dict(v="V-900001", sv="SV-900001", title="Policy", ok=True, expected="Not_Reviewed", check_text=T_ASK_ONLY),
            dict(v="V-900002", sv="SV-900002", title="Exempt", ok=True, expected="Not_Reviewed", check_text=T_ASK_ONLY),
            dict(v="V-900003", sv="SV-900003", title="Unset", ok=True, expected="Not_Reviewed", check_text=T_ASK_ONLY),
        ]
        act_after = {
            "V-900001": {"code": "", "needs": ["custom_policy_days", "policy days"], "retried_need": "custom_policy_days", "uses": {}, "why": ""},
            "V-900002": {"code": "", "needs": [], "retried_need": "custom_exempt_users", "uses": {}, "why": "gave no ```powershell block"},
            "V-900003": {"code": "", "needs": ["unknown_site_key", "missing"], "uses": {}, "why": ""},
        }
        d = a.stig_answer_drafts(picks, custom_vals, True, act_after)
        self.assertEqual(d["V-900001"]["why"], "Not drafted - answer_keys_values.custom_policy_days is set (45) but ACT did not use it: write this one by hand.")
        self.assertNotIn("Add to the template's Variables", d["V-900001"]["why"])
        self.assertEqual(d["V-900002"]["why"], "Not drafted - answer_keys_values.custom_exempt_users is set ([]) but ACT did not use it: write this one by hand.")
        self.assertNotIn("Add to the template's Variables", d["V-900002"]["why"])
        self.assertIn("needs answer_keys_values.unknown_site_key", d["V-900003"]["why"])

        with open(os.path.join(REPO, "roles", "check_stig", "tasks", "answer_keys_act.yml")) as f:
            act_yml = f.read()
        self.assertIn("stig_answer_act_retry_list", act_yml)

    def test_report_lists_unused_answer_keys_values(self):
        rows = [
            {"v": "V-257777", "sv": "SV-257777", "title": "Release", "cat": "CAT I", "es": "Open", "expected": "Open",
             "by": "pattern", "block": "<AnswerKey Name=\"DEFAULT\"/>", "uses": {"min_release": "9.4"},
             "gate": {"ok": True, "used": ["Get-Content"]}, "trial": {"ok": True, "valid": True, "read": "9.4", "seconds": 0.1}},
        ]
        vals = {"min_release": ["8.10", "9.4"], "extra_unused_key": [42], "temporary_accounts": []}
        doc = a.stig_answer_report(rows, "rhel01.corp.example.mil", "DEFAULT", {"found": True}, values=vals)
        joined_lines = "\n".join(doc["lines"])
        self.assertIn("extra_unused_key", joined_lines)
        self.assertIn("set but not used by any rule", joined_lines)
        self.assertIn("temporary_accounts", joined_lines)
        self.assertNotIn("UNUSED answer_keys_values.min_release", joined_lines)

        g = {"label": "RHEL 9 V2R10", "bench": "RHEL_9_STIG", "rev": "V2R10", "hosts": ["rhel01.corp.example.mil"],
             "rep": "rhel01.corp.example.mil", "rows": rows, "ev": {"found": True}, "names_from": {"from": "documented"}}
        mdoc = a.stig_answer_report_multi([g], "DEFAULT", values=vals)
        web_titles = [s["title"] for s in mdoc["web"]["sections"]]
        mail_titles = [s["title"] for s in mdoc["report"]["sections"]]
        self.assertTrue(any("Unused answer_keys_values" in t for t in web_titles))
        self.assertTrue(any("Unused answer_keys_values" in t for t in mail_titles))
        unused_sec = [s for s in mdoc["web"]["sections"] if "Unused answer_keys_values" in s["title"]][0]
        self.assertEqual(unused_sec["rows"], [
            ["answer_keys_values.extra_unused_key", "set but not used by any rule"],
            ["answer_keys_values.temporary_accounts", "set but not used by any rule"],
        ])
        with open(os.path.join(REPO, "roles", "check_stig", "tasks", "answer_keys_report.yml")) as f:
            report_yml = f.read()
        self.assertIn("answer_keys_values", report_yml)


class TestFixedPatterns1483(unittest.TestCase):
    def test_exact_rule_id_and_check_text_both_required(self):
        # Correct rule IDs + matching DISA check texts -> all drafted by pattern, no ACT needed
        picks = [
            dict(v="V-257778", sv="SV-257778", title="Patches RHEL 9", ok=True, expected="Not_Reviewed", check_text=T_PATCH_V257778),
            dict(v="V-230222", sv="SV-230222", title="Patches RHEL 8", ok=True, expected="Not_Reviewed", check_text=T_PATCH_V230222),
            dict(v="V-258155", sv="SV-258155", title="Audit space RHEL 9", ok=True, expected="Not_Reviewed", check_text=T_AUDIT_SPACE_V258155),
            dict(v="V-230476", sv="SV-230476", title="Audit space RHEL 8", ok=True, expected="Not_Reviewed", check_text=T_AUDIT_SPACE_V230476),
            dict(v="V-281106", sv="SV-281106", title="Audit space RHEL 10", ok=True, expected="Not_Reviewed", check_text=T_AUDIT_SPACE_V258155),
            dict(v="V-258047", sv="SV-258047", title="Temp accts RHEL 9", ok=True, expected="Not_Reviewed", check_text=T_TEMP_ACCT_V258047),
            dict(v="V-230374", sv="SV-230374", title="Temp accts RHEL 8", ok=True, expected="Not_Reviewed", check_text=T_TEMP_ACCT_V258047),
            dict(v="V-281173", sv="SV-281173", title="Temp accts RHEL 10", ok=True, expected="Not_Reviewed", check_text=T_TEMP_ACCT_V258047),
            dict(v="V-257945", sv="SV-257945", title="Chrony NTP RHEL 9", ok=True, expected="Not_Reviewed", check_text=T_CHRONY_V257945),
            dict(v="V-230484", sv="SV-230484", title="Chrony NTP RHEL 8", ok=True, expected="Not_Reviewed", check_text=T_CHRONY_V257945),
            dict(v="V-281336", sv="SV-281336", title="Chrony NTP RHEL 10", ok=True, expected="Not_Reviewed", check_text=T_CHRONY_V257945),
            dict(v="V-288829", sv="SV-288829r1261888_rule", title="OpenSSL RHEL 8", ok=True, expected="Not_Reviewed", check_text=T_OPENSSL_V288829),
            dict(v="V-288833", sv="SV-288833r1268237_rule", title="OpenSSL RHEL 9", ok=True, expected="Not_Reviewed", check_text=T_OPENSSL_V288833),
            dict(v="V-288827", sv="SV-288827r1273576_rule", title="OpenSSL RHEL 10", ok=True, expected="Not_Reviewed", check_text=T_OPENSSL_V288827),
        ]
        self.assertEqual(a.stig_answer_for_act(picks, SITE_VALUES), [])
        drafts = a.stig_answer_drafts(picks, SITE_VALUES, act_on=False)
        for p in picks:
            self.assertEqual(drafts[p["v"]]["by"], "pattern", (p["v"], drafts[p["v"]]))
        # OpenSSL pattern needs NO site values and works with SV-...r..._rule IDs too
        d_sv = a.stig_answer_draft(T_OPENSSL_V288829, {}, rule_id="SV-288829r1261888_rule")
        self.assertEqual(d_sv["kind"], "pattern")
        self.assertEqual(d_sv["uses"], {})
        self.assertTrue(d_sv["code"].startswith("# DISA:"))

        # Matching check text with wrong/missing rule_id -> None
        self.assertIsNone(a.stig_answer_draft(T_PATCH_V257778, SITE_VALUES))
        self.assertIsNone(a.stig_answer_draft(T_PATCH_V257778, SITE_VALUES, rule_id="V-999999"))
        self.assertIsNone(a.stig_answer_draft(T_AUDIT_SPACE_V258155, SITE_VALUES, rule_id="V-230392"))
        self.assertIsNone(a.stig_answer_draft(T_TEMP_ACCT_V258047, SITE_VALUES, rule_id="V-230322"))
        self.assertIsNone(a.stig_answer_draft(T_CHRONY_V257945, SITE_VALUES, rule_id="V-257941"))
        self.assertIsNone(a.stig_answer_draft(T_OPENSSL_V288829, {}, rule_id="V-999999"))
        self.assertIsNone(a.stig_answer_draft(T_OPENSSL_V288833, {}, rule_id="V-257941"))

        # Matching rule_id with wrong check text -> None (even if ACT fails)
        self.assertIsNone(a.stig_answer_draft(T_ASK_ONLY, SITE_VALUES, rule_id="V-257778"))
        self.assertIsNone(a.stig_answer_draft(T_ASK_ONLY, SITE_VALUES, rule_id="V-258155"))
        self.assertIsNone(a.stig_answer_draft(T_ASK_ONLY, SITE_VALUES, rule_id="V-258047"))
        self.assertIsNone(a.stig_answer_draft(T_ASK_ONLY, SITE_VALUES, rule_id="V-257945"))
        self.assertIsNone(a.stig_answer_draft(T_ASK_ONLY, {}, rule_id="V-288829"))
        self.assertIsNone(a.stig_answer_draft(T_ASK_ONLY, {}, rule_id="V-288833"))
        self.assertIsNone(a.stig_answer_draft(T_ASK_ONLY, {}, rule_id="V-288827"))

    def test_missing_values_ask_for_the_right_key(self):
        self.assertEqual(a.stig_answer_draft(T_PATCH_V257778, {}, rule_id="V-257778")["needs"], "max_patch_age_days")
        self.assertEqual(a.stig_answer_draft(T_AUDIT_SPACE_V258155, {}, rule_id="V-258155")["needs"], "min_audit_storage_gb")
        self.assertEqual(a.stig_answer_draft(T_TEMP_ACCT_V258047, {}, rule_id="V-258047")["needs"], "temporary_accounts")
        self.assertEqual(a.stig_answer_draft(T_CHRONY_V257945, {}, rule_id="V-257945")["needs"], "ntp_servers")
        self.assertEqual(a.stig_answer_draft(T_CHRONY_V257945, {"ntp_servers": []}, rule_id="V-257945")["needs"], "ntp_servers")

    def test_replay_and_reads_grammar_for_commands(self):
        # None of chage / df / dnf may be replayed outside the sandbox (dnf writes /var/log/dnf.log on DNF4)
        self.assertFalse(host.replay_ok(["/usr/bin/chage", "-l", "temp_sa1"]))
        self.assertFalse(host.replay_ok(["/usr/bin/chage", "-E", "2030-01-01", "temp_sa1"]))
        self.assertFalse(host.replay_ok(["/usr/bin/df", "-P", "-B1"]))
        self.assertFalse(host.replay_ok(["/usr/bin/df", "-h"]))
        self.assertFalse(host.replay_ok(["/usr/bin/dnf", "history", "list"]))
        self.assertFalse(host.replay_ok(["/usr/bin/dnf", "install", "aide"]))
        self.assertFalse(host.replay_ok(["/usr/bin/dnf", "repolist"]))
        self.assertNotEqual(reads.gram("/usr/bin/dnf", ["history", "list"]), "")
        self.assertNotEqual(reads.gram("/usr/bin/dnf", ["repolist"]), "")
        self.assertEqual(reads.gram("/usr/bin/df", ["-P", "-B1"]), "")
        self.assertEqual(reads.gram("/usr/bin/chage", ["-l", "temp_sa1"]), "")
        self.assertNotEqual(reads.gram("/usr/bin/chage", ["-d", "0", "temp_sa1"]), "")

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_all_four_patterns_pass_read_only_gate_and_refuse_unsafe_variants(self):
        cases = [
            ("V-257778", T_PATCH_V257778, {"max_patch_age_days": [30]}),
            ("V-230222", T_PATCH_V230222, {"max_patch_age_days": [30]}),
            ("V-258155", T_AUDIT_SPACE_V258155, {"min_audit_storage_gb": [10]}),
            ("V-230476", T_AUDIT_SPACE_V230476, {"min_audit_storage_gb": [10]}),
            ("V-258047", T_TEMP_ACCT_V258047, {"temporary_accounts": []}),
            ("V-257945", T_CHRONY_V257945, {"ntp_servers": ["de.time.corp.example.mil", "it.time.corp.example.mil"]}),
            ("V-288829", T_OPENSSL_V288829, {}),
            ("V-288833", T_OPENSSL_V288833, {}),
            ("V-288827", T_OPENSSL_V288827, {}),
        ]
        for rid, text, vals in cases:
            d = a.stig_answer_draft(text, vals, rule_id=rid)
            self.assertEqual(d["kind"], "pattern", (rid, vals, d))
            g = _run_gate(d["code"])
            self.assertTrue(g["ok"], (rid, d["code"], g))
            calls = [[str(x) for x in c] for c in (g.get("calls") or []) if isinstance(c, list)]
            gp = g.get("paths") or []
            self.assertEqual(host.blind(d["code"], calls, [gp] if isinstance(gp, dict) else gp), "", (rid, vals, g))
            self.assertEqual(host.replays_for(calls), [], (rid, calls))
        # Unsafe forms still refused by GATE_PS1
        for bad_code in (
            "& /usr/bin/chage -E 2030-01-01 'temp_sa1'",
            "& /usr/bin/chage -M 999 'temp_sa1'",
            "& /usr/bin/df -h /var",
            "& /usr/bin/dnf install aide",
            "& /usr/bin/dnf repolist",
            "& /usr/bin/rpm -qa --eval '%(touch /tmp/x)'",
            "Get-Date -Date '2026-01-01' -OutVariable global:x",
        ):
            g = _run_gate(bad_code)
            self.assertFalse(g["ok"], (bad_code, g))

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_regression_p1_patch_age_ignores_unrelated_rpm_install_uses_dnf_history(self):
        """Codex P1 (stig_answer_filters.py:788): installing an unrelated RPM today must NEVER pass
        a host whose last dnf history update/upgrade transaction is overdue."""
        td = tempfile.mkdtemp(prefix="sa-1483-patch-")
        try:
            now = datetime.datetime.now()
            today_s = (now - datetime.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
            recent_s = (now - datetime.timedelta(days=5)).strftime("%Y-%m-%d %H:%M")
            stale_s = (now - datetime.timedelta(days=60)).strftime("%Y-%m-%d %H:%M")
            d_pa = a.stig_answer_draft(T_PATCH_V257778, {"max_patch_age_days": [30]}, rule_id="V-257778")
            self.assertIn("/usr/bin/dnf history list", d_pa["code"])
            self.assertNotIn("/usr/bin/rpm", d_pa["code"])

            def run_dnf(lines):
                p = os.path.join(td, "fake-dnf")
                with open(p, "w") as f:
                    f.write("#!/bin/sh\ncat <<'EOF'\n" + "\n".join(lines) + "\nEOF\n")
                os.chmod(p, 0o755)
                return _eval_ps(d_pa["code"].replace("/usr/bin/dnf", p))

            # 1) Unrelated RPM installed today + overdue update 60d ago -> MUST BE FALSE!
            r = run_dnf([
                "ID | Command line | Date and time | Action(s) | Altered",
                "-------------------------------------------------------------------------------",
                "71 | install aide | %s | Install | 1" % today_s,
                "70 | install foo | %s | I, U | 3" % today_s,
                "69 | update -y | %s | Update | 18 EE" % stale_s,
            ])
            self.assertEqual(r["values"], [False], r)

            # 2) Single-package update today + overdue system update -> MUST BE FALSE!
            r = run_dnf([
                "ID | Command line | Date and time | Action(s) | Altered",
                "-------------------------------------------------------------------------------",
                "72 | update htop | %s | Update | 1" % today_s,
                "69 | update -y | %s | Update | 18 EE" % stale_s,
            ])
            self.assertEqual(r["values"], [False], r)

            # 3) Aborted update (*) today + overdue update -> MUST BE FALSE!
            r = run_dnf([
                "ID | Command line | Date and time | Action(s) | Altered",
                "-------------------------------------------------------------------------------",
                "72 | update -y | %s | Update | 18 *" % today_s,
                "69 | update -y | %s | Update | 18 EE" % stale_s,
            ])
            self.assertEqual(r["values"], [False], r)

            # 4) Recent update -y (5d ago) + install today -> TRUE!
            r = run_dnf([
                "ID | Command line | Date and time | Action(s) | Altered",
                "-------------------------------------------------------------------------------",
                "71 | install aide | %s | Install | 1" % today_s,
                "70 | update -y | %s | Update | 18 EE" % recent_s,
            ])
            self.assertEqual(r["values"], [True], r)

            # 5) Recent dnf5 space-delimited upgrade --refresh -y -> TRUE!
            r = run_dnf([
                "ID Command line                      Date and time       Action(s)     Altered",
                "45 dnf upgrade --refresh -y          %s:00 E, I, U           42" % recent_s,
                "44 dnf -y install htop               %s:00 I                   1" % today_s,
            ])
            self.assertEqual(r["values"], [True], r)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_regression_p2_audit_storage_shared_nearly_full_fails(self):
        """Codex P2 (stig_answer_filters.py:836): a shared 100-GiB filesystem with 99 GiB occupied by
        unrelated files MUST FAIL a 10-GiB audit storage requirement."""
        td = tempfile.mkdtemp(prefix="sa-1483-au-")
        try:
            ac = os.path.join(td, "auditd.conf")
            with open(ac, "w") as f:
                f.write("log_file = /var/log/audit/audit.log\n")
            d_au = a.stig_answer_draft(T_AUDIT_SPACE_V258155, {"min_audit_storage_gb": [10]}, rule_id="V-258155")

            def run_df(rows):
                p = os.path.join(td, "fake-df")
                with open(p, "w") as f:
                    f.write("#!/bin/sh\necho 'Filesystem 1-blocks Used Available Capacity Mounted on'\n")
                    for row in rows:
                        f.write("echo '%s'\n" % row)
                os.chmod(p, 0o755)
                code = d_au["code"].replace("'/etc/audit/auditd.conf'", "'%s'" % ac).replace("/usr/bin/df", p)
                return _eval_ps(code)

            # 1) Shared 100-GiB / with 99 GiB occupied, 1 GiB available -> MUST BE FALSE!
            r = run_df(["/dev/sda1 107374182400 106300440576 1073741824 99% /"])
            self.assertEqual(r["values"], [False], r)

            # 2) Shared 100-GiB /var with 20 GiB available -> TRUE
            r = run_df([
                "/dev/sda1 5368709120 100 5000000000 1% /",
                "/dev/sda2 107374182400 85899345920 21474836480 80% /var",
            ])
            self.assertEqual(r["values"], [True], r)

            # 3) Dedicated 10-GiB /var/log/audit with 0.3 GiB audit logs (9.7 GiB avail) -> TRUE (DISA RHEL 10 example)
            r = run_df([
                "/dev/sda1 5368709120 100 5000000000 1% /",
                "/dev/sda2 10737418240 322122547 10415295693 3% /var/log/audit",
            ])
            self.assertEqual(r["values"], [True], r)

            # 4) Dedicated 5-GiB /var/log/audit -> FALSE
            r = run_df([
                "/dev/sda1 107374182400 100 107374182300 1% /",
                "/dev/sda2 5368709120 100 5368709020 1% /var/log/audit",
            ])
            self.assertEqual(r["values"], [False], r)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_regression_p2_temporary_accounts_host_check_and_30d_on_day_29_fails(self):
        """Codex P2 (stig_answer_filters.py:881 + Req 3):
        - temporary_accounts: [] checks /etc/passwd and /etc/shadow on the host and FAILS if a
          temporary or active expiring account exists on the host.
        - A 30-day temporary account checked on day 29 MUST FAIL (expiration > 72h after creation/password change)."""
        td = tempfile.mkdtemp(prefix="sa-1483-ta-")
        try:
            today = datetime.date.today()
            today_days = (today - datetime.date(1970, 1, 1)).days
            pw = os.path.join(td, "passwd")
            sh = os.path.join(td, "shadow")

            def write_host(pw_lines, sh_lines):
                with open(pw, "w") as f:
                    f.write("\n".join(pw_lines) + "\n")
                with open(sh, "w") as f:
                    f.write("\n".join(sh_lines) + "\n")

            # 1) temporary_accounts: [] on clean host -> TRUE
            d_empty = a.stig_answer_draft(T_TEMP_ACCT_V258047, {"temporary_accounts": []}, rule_id="V-258047")
            code_empty = d_empty["code"].replace("'/etc/passwd'", "'%s'" % pw).replace("'/etc/shadow'", "'%s'" % sh)
            write_host(
                ["root:x:0:0:root:/root:/bin/bash", "jdoe:x:1000:1000:Jane Doe:/home/jdoe:/bin/bash"],
                ["root:!:19000:0:99999:7:::", "jdoe:!:19000:0:99999:7:::"],
            )
            r = _eval_ps(code_empty)
            self.assertEqual(r["values"], [True], r)

            # 2) temporary_accounts: [] on host with nonexpiring temp_sa1 -> MUST BE FALSE!
            write_host(
                ["root:x:0:0:root:/root:/bin/bash", "temp_sa1:x:1001:1001:Temp SA:/home/temp_sa1:/bin/bash"],
                ["root:!:19000:0:99999:7:::", "temp_sa1:!:19000:0:99999:7:::"],
            )
            r = _eval_ps(code_empty)
            self.assertEqual(r["values"], [False], r)

            # 3) temporary_accounts: [] on host with expiring account 'vendor01' in /etc/shadow -> MUST BE FALSE!
            write_host(
                ["root:x:0:0:root:/root:/bin/bash", "vendor01:x:1002:1002:Vendor:/home/vendor01:/bin/bash"],
                ["root:!:19000:0:99999:7:::", "vendor01:!:%d:0:99999:7::%d:" % (today_days, today_days + 2)],
            )
            r = _eval_ps(code_empty)
            self.assertEqual(r["values"], [False], r)

            # 4) Non-empty temporary_accounts list -> never drafted (creation date unreadable on Linux)
            d_ta = a.stig_answer_draft(T_TEMP_ACCT_V258047, {"temporary_accounts": ["temp_sa1"]}, rule_id="V-258047")
            self.assertEqual(d_ta, {"kind": "manual", "why": "Not drafted: verify the 72-hour expiry by hand"})
        finally:
            shutil.rmtree(td, ignore_errors=True)

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_regression_p2_chrony_unloaded_dropin_does_not_pass(self):
        """Codex P2 (stig_answer_filters.py:949): an approved server in an unloaded /etc/chrony.d/*.conf
        drop-in MUST NOT pass chrony with no configured source; only loaded confdir/sourcedir/include files count."""
        td = tempfile.mkdtemp(prefix="sa-1483-ch-")
        try:
            cf = os.path.join(td, "chrony.conf")
            cd = os.path.join(td, "chrony.d")
            dhcp = os.path.join(td, "chrony-dhcp")
            os.makedirs(cd)
            os.makedirs(dhcp)
            d_ch = a.stig_answer_draft(T_CHRONY_V257945, {"ntp_servers": ["de.time.corp.example.mil", "it.time.corp.example.mil"]},
                                       rule_id="V-257945")

            def eval_chrony(main_txt):
                with open(cf, "w") as f:
                    f.write(main_txt)
                code = (d_ch["code"]
                        .replace("'/etc/chrony.conf'", "'%s'" % cf)
                        .replace("'/etc/chrony.d/*.conf'", "'%s/*.conf'" % cd)
                        .replace("'/etc/chrony.d/*.sources'", "'%s/*.sources'" % cd)
                        .replace("'/etc/chrony.d'", "'%s'" % cd)
                        .replace("'/run/chrony-dhcp/*.sources'", "'%s/*.sources'" % dhcp)
                        .replace("'/var/run/chrony-dhcp/*.sources'", "'%s/*.sources'" % dhcp)
                        .replace("'/run/chrony-dhcp'", "'%s'" % dhcp)
                        .replace("'/var/run/chrony-dhcp'", "'%s'" % dhcp))
                return _eval_ps(code)

            # Put an approved server in /etc/chrony.d/10-ntp.conf, but DO NOT include it in chrony.conf!
            with open(os.path.join(cd, "10-ntp.conf"), "w") as f:
                f.write("server de.time.corp.example.mil iburst maxpoll 16\n")

            # 1) Unloaded drop-in + no source in chrony.conf -> MUST BE FALSE!
            r = eval_chrony("# no server and no confdir/include\ndriftfile /var/lib/chrony/drift\n")
            self.assertEqual(r["values"], [False], r)

            # 2) Explicit confdir /etc/chrony.d loads 10-ntp.conf -> TRUE!
            r = eval_chrony("confdir /etc/chrony.d\ndriftfile /var/lib/chrony/drift\n")
            self.assertEqual(r["values"], [True], r)

            # 3) Unknown include directive -> unsure -> MUST BE FALSE!
            r = eval_chrony("confdir /etc/chrony.d\ninclude /opt/extra-chrony.conf\n")
            self.assertEqual(r["values"], [False], r)

            # 4) sourcedir /run/chrony-dhcp with unapproved DHCP server -> MUST BE FALSE!
            with open(os.path.join(dhcp, "eth0.sources"), "w") as f:
                f.write("server rogue.dhcp.example.org iburst maxpoll 16\n")
            r = eval_chrony("confdir /etc/chrony.d\nsourcedir /run/chrony-dhcp\n")
            self.assertEqual(r["values"], [False], r)
            os.remove(os.path.join(dhcp, "eth0.sources"))

            # 5) sourcedir /run/chrony-dhcp empty + approved server in main -> TRUE!
            r = eval_chrony("server de.time.corp.example.mil iburst maxpoll 16\nsourcedir /run/chrony-dhcp\n")
            self.assertEqual(r["values"], [True], r)

            # 6) Commented-out inline maxpoll -> MUST BE FALSE!
            r = eval_chrony("server de.time.corp.example.mil iburst # maxpoll 16\n")
            self.assertEqual(r["values"], [False], r)

            # 7) maxpoll 17 -> MUST BE FALSE!
            r = eval_chrony("server de.time.corp.example.mil iburst maxpoll 17\n")
            self.assertEqual(r["values"], [False], r)

            # 8) Unapproved peer -> MUST BE FALSE!
            r = eval_chrony("server de.time.corp.example.mil iburst maxpoll 16\npeer rogue.example.org maxpoll 16\n")
            self.assertEqual(r["values"], [False], r)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_openssl_crypto_policy_forms_comments_missing_and_unreadable(self):
        td = tempfile.mkdtemp(prefix="sa-1483-ossl-")
        try:
            d = a.stig_answer_draft(T_OPENSSL_V288829, {}, rule_id="V-288829")
            self.assertEqual(d["kind"], "pattern")
            self.assertEqual(d["uses"], {})
            self.assertIn("DISA:", d["code"].splitlines()[0])
            self.assertIn("Write-Verbose", d["code"])

            cnf = os.path.join(td, "openssl.cnf")

            def eval_cnf(content):
                if content is None:
                    if os.path.exists(cnf):
                        os.chmod(cnf, 0o600)
                        os.remove(cnf)
                else:
                    if os.path.exists(cnf):
                        os.chmod(cnf, 0o600)
                    with open(cnf, "w") as f:
                        f.write(content)
                return _eval_ps(d["code"].replace("'/etc/pki/tls/openssl.cnf'", "'%s'" % cnf))

            # Both forms pass (with '=' and without '='), optional leading/trailing whitespace only
            for ok_txt in (
                "[openssl_init]\n.include = /etc/crypto-policies/back-ends/opensslcnf.config\n",
                "[openssl_init]\n.include /etc/crypto-policies/back-ends/opensslcnf.config\n",
                "   .include = /etc/crypto-policies/back-ends/opensslcnf.config  \n",
                "\t.include   /etc/crypto-policies/back-ends/opensslcnf.config\n",
                ".include=/etc/crypto-policies/back-ends/opensslcnf.config\n",
            ):
                r = eval_cnf(ok_txt)
                self.assertTrue(r["ok"], (ok_txt, r))
                self.assertEqual(r["values"], [True], (ok_txt, r))
                self.assertIn("read:", r["read"])

            # Commented lines (# or ;), trailing text/comments after path, and path inside another word fail
            for bad_txt in (
                "# .include = /etc/crypto-policies/back-ends/opensslcnf.config\n",
                "  # .include /etc/crypto-policies/back-ends/opensslcnf.config\n",
                "; .include = /etc/crypto-policies/back-ends/opensslcnf.config\n",
                "  ; .include /etc/crypto-policies/back-ends/opensslcnf.config\n",
                ".include = /etc/crypto-policies/back-ends/opensslcnf.config ; FIPS\n",
                ".include = /etc/crypto-policies/back-ends/opensslcnf.config # FIPS\n",
                ".include = /etc/crypto-policies/back-ends/opensslcnf.config.bak\n",
                ".include = /tmp/etc/crypto-policies/back-ends/opensslcnf.config\n",
                ".include/etc/crypto-policies/back-ends/opensslcnf.config\n",
                "foo.include = /etc/crypto-policies/back-ends/opensslcnf.config\n",
                ".include = /etc/crypto-policies/back-ends/opensslcnf.config extra\n",
                "[openssl_init]\n",
            ):
                r = eval_cnf(bad_txt)
                self.assertTrue(r["ok"], (bad_txt, r))
                self.assertEqual(r["values"], [False], (bad_txt, r))
                self.assertIn("read:", r["read"])

            # Missing file -> false (clean boolean, not exception)
            r = eval_cnf(None)
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["values"], [False], r)
            self.assertIn("not found", r["read"])

            # Unreadable file -> false (when non-root)
            if os.geteuid() != 0:
                with open(cnf, "w") as f:
                    f.write(".include = /etc/crypto-policies/back-ends/opensslcnf.config\n")
                os.chmod(cnf, 0o000)
                try:
                    r = _eval_ps(d["code"].replace("'/etc/pki/tls/openssl.cnf'", "'%s'" % cnf))
                    self.assertTrue(r["ok"], r)
                    self.assertEqual(r["values"], [False], r)
                    self.assertIn("could not be read", r["read"])
                finally:
                    os.chmod(cnf, 0o600)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    @unittest.skipUnless(os.path.isdir(os.path.expanduser("~/relpub/disa")), "DISA XCCDF benchmarks not present")
    def test_disa_xccdf_sweep_exact_match_counts(self):
        disa_dir = os.path.expanduser("~/relpub/disa")
        ns = {"x": "http://checklists.nist.gov/xccdf/1.1"}
        expected_total = {
            "U_RHEL_8_STIG_V2R9_Manual-xccdf.xml": (371, 75, {"V-230222", "V-230476", "V-230374", "V-230484", "V-288829"}),
            "U_RHEL_9_STIG_V2R10_Manual-xccdf.xml": (445, 229, {"V-257778", "V-258155", "V-258047", "V-257945", "V-288833"}),
            "U_RHEL_10_STIG_V1R3_Manual-xccdf.xml": (435, 225, {"V-281106", "V-281173", "V-281336", "V-288827"}),
        }
        bound_all = (a.PATCH_AGE_RULES | a.AUDIT_STORAGE_RULES | a.TEMP_ACCOUNTS_RULES |
                     a.CHRONY_NTP_RULES | a.OPENSSL_CRYPTO_POLICY_RULES)
        ossl_hits = set()
        for fn, (exp_rules, exp_matched, exp_bound) in expected_total.items():
            path = os.path.join(disa_dir, fn)
            if not os.path.isfile(path):
                continue
            root = ET.parse(path).getroot()
            total = matched = 0
            bound_hits = set()
            for g in root.findall(".//x:Group", ns):
                gid = g.attrib.get("id", "")
                r = g.find("x:Rule", ns)
                if r is None:
                    continue
                cc = r.findtext(".//x:check-content", "", ns) or ""
                total += 1
                d = a.stig_answer_draft(cc, SITE_VALUES, rule_id=gid)
                if d:
                    matched += 1
                    if gid in bound_all:
                        bound_hits.add(gid)
                    if "opensslcnf.config" in (d.get("code") or ""):
                        ossl_hits.add(gid)
            self.assertEqual(total, exp_rules, fn)
            self.assertEqual(matched, exp_matched, fn)
            self.assertEqual(bound_hits, exp_bound, fn)
        self.assertEqual(ossl_hits, set(a.OPENSSL_CRYPTO_POLICY_RULES))


class TestCodexReGate1483e(unittest.TestCase):
    """Regression tests for the 5 Codex re-gate findings (must fail before fix, pass after)."""

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_1_audit_storage_shared_var_log_with_var_log_audit_log_fails(self):
        """Finding 1: log_file = /var/log/audit.log on a shared 100 GiB /var/log mount with only
        1 GiB free must use AVAILABLE space (shared), NOT total size -> MUST BE FALSE."""
        td = tempfile.mkdtemp(prefix="sa-1483e-au-")
        try:
            ac = os.path.join(td, "auditd.conf")
            with open(ac, "w") as f:
                f.write("log_file = /var/log/audit.log\n")
            d_au = a.stig_answer_draft(T_AUDIT_SPACE_V258155, {"min_audit_storage_gb": [10]}, rule_id="V-258155")

            def run_df(rows):
                p = os.path.join(td, "fake-df")
                with open(p, "w") as f:
                    f.write("#!/bin/sh\necho 'Filesystem 1-blocks Used Available Capacity Mounted on'\n")
                    for row in rows:
                        f.write("echo '%s'\n" % row)
                os.chmod(p, 0o755)
                code = d_au["code"].replace("'/etc/audit/auditd.conf'", "'%s'" % ac).replace("/usr/bin/df", p)
                return _eval_ps(code)

            # Shared /var/log (100 GiB total, 1 GiB free) with log_file = /var/log/audit.log -> FALSE!
            r = run_df([
                "/dev/sda1 5368709120 100 5000000000 1% /",
                "/dev/sda2 107374182400 106300440576 1073741824 99% /var/log",
            ])
            self.assertEqual(r["values"], [False], r)

            # Shared /var/log (100 GiB total, 20 GiB free) with log_file = /var/log/audit.log -> TRUE!
            r = run_df([
                "/dev/sda1 5368709120 100 5000000000 1% /",
                "/dev/sda2 107374182400 85899345920 21474836480 80% /var/log",
            ])
            self.assertEqual(r["values"], [True], r)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_2_temporary_accounts_nonempty_never_drafted_empty_has_attestation_note(self):
        """Finding 2: account creation date is not reliably readable on Linux (a 30-day account whose
        password changed on day 29 falsely passed chage -l). Non-empty list -> Not drafted (no pattern,
        no ACT, never pass). Empty [] -> passes clean host with site-attestation note."""
        # Non-empty list -> never a pattern, never sent to ACT, Not drafted by hand
        d_nonempty = a.stig_answer_draft(T_TEMP_ACCT_V258047, {"temporary_accounts": ["temp_sa1"]}, rule_id="V-258047")
        self.assertIsNotNone(d_nonempty)
        self.assertNotEqual(d_nonempty.get("kind"), "pattern", d_nonempty)
        self.assertNotIn("code", d_nonempty, d_nonempty)
        pick = dict(v="V-258047", sv="SV-258047", title="Temp accts", ok=True, expected="Not_Reviewed",
                    check_text=T_TEMP_ACCT_V258047)
        self.assertEqual(a.stig_answer_for_act([pick], {"temporary_accounts": ["temp_sa1"]}), [])
        drafts = a.stig_answer_drafts([pick], {"temporary_accounts": ["temp_sa1"]}, act_on=True,
                                      act={"V-258047": {"code": "return $true"}})
        self.assertNotIn("code", drafts["V-258047"], drafts["V-258047"])
        self.assertIn("Not drafted: verify the 72-hour expiry by hand", drafts["V-258047"]["why"])

        # Empty list [] -> passes on clean host with explicit site attestation note
        d_empty = a.stig_answer_draft(T_TEMP_ACCT_V258047, {"temporary_accounts": []}, rule_id="V-258047")
        self.assertEqual(d_empty["kind"], "pattern", d_empty)
        note = "site attests no temporary accounts (answer_keys_values.temporary_accounts: [])"
        self.assertIn(note, d_empty["true"])
        td = tempfile.mkdtemp(prefix="sa-1483e-ta-")
        try:
            pw = os.path.join(td, "passwd")
            sh = os.path.join(td, "shadow")
            with open(pw, "w") as f:
                f.write("root:x:0:0:root:/root:/bin/bash\njdoe:x:1000:1000:Jane Doe:/home/jdoe:/bin/bash\n")
            with open(sh, "w") as f:
                f.write("root:!:19000:0:99999:7:::\njdoe:!:19000:0:99999:7:::\n")
            code = d_empty["code"].replace("'/etc/passwd'", "'%s'" % pw).replace("'/etc/shadow'", "'%s'" % sh)
            r = _eval_ps(code)
            self.assertEqual(r["values"], [True], r)
            self.assertIn(note, r["read"])
        finally:
            shutil.rmtree(td, ignore_errors=True)

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_3_chrony_case_sensitive_paths_and_exact_include_rules(self):
        """Finding 3: chrony include/confdir/sourcedir path matching MUST be case-sensitive;
        confdir /etc/CHRONY.d must NOT load /etc/chrony.d, and uppercase .CONF files must NOT be loaded."""
        td = tempfile.mkdtemp(prefix="sa-1483e-ch-")
        try:
            cf = os.path.join(td, "chrony.conf")
            cd = os.path.join(td, "chrony.d")
            dhcp = os.path.join(td, "chrony-dhcp")
            os.makedirs(cd)
            os.makedirs(dhcp)
            d_ch = a.stig_answer_draft(
                T_CHRONY_V257945,
                {"ntp_servers": ["de.time.corp.example.mil", "it.time.corp.example.mil"]},
                rule_id="V-257945",
            )

            def eval_chrony(main_txt):
                with open(cf, "w") as f:
                    f.write(main_txt)
                code = (d_ch["code"]
                        .replace("'/etc/chrony.conf'", "'%s'" % cf)
                        .replace("'/etc/chrony.d/*.conf'", "'%s/*.conf'" % cd)
                        .replace("'/etc/chrony.d/*.sources'", "'%s/*.sources'" % cd)
                        .replace("'/etc/chrony.d'", "'%s'" % cd)
                        .replace("'/run/chrony-dhcp/*.sources'", "'%s/*.sources'" % dhcp)
                        .replace("'/var/run/chrony-dhcp/*.sources'", "'%s/*.sources'" % dhcp)
                        .replace("'/run/chrony-dhcp'", "'%s'" % dhcp)
                        .replace("'/var/run/chrony-dhcp'", "'%s'" % dhcp))
                return _eval_ps(code)

            # Approved server sitting in /etc/chrony.d/10-ntp.conf
            with open(os.path.join(cd, "10-ntp.conf"), "w") as f:
                f.write("server de.time.corp.example.mil iburst maxpoll 16\n")

            # 1) confdir /etc/CHRONY.d (wrong case) must NOT load /etc/chrony.d -> MUST BE FALSE!
            r = eval_chrony("confdir /etc/CHRONY.d\ndriftfile /var/lib/chrony/drift\n")
            self.assertEqual(r["values"], [False], r)

            # 2) include /etc/CHRONY.d/*.conf (wrong case) -> MUST BE FALSE!
            r = eval_chrony("include /etc/CHRONY.d/*.conf\n")
            self.assertEqual(r["values"], [False], r)

            # 3) sourcedir /etc/chrony.d does NOT load *.conf -> MUST BE FALSE!
            r = eval_chrony("sourcedir /etc/chrony.d\n")
            self.assertEqual(r["values"], [False], r)

            # 4) Uppercase extension .CONF is NOT loaded by chrony confdir on Linux -> MUST BE FALSE!
            os.remove(os.path.join(cd, "10-ntp.conf"))
            with open(os.path.join(cd, "10-ntp.CONF"), "w") as f:
                f.write("server de.time.corp.example.mil iburst maxpoll 16\n")
            r = eval_chrony("confdir /etc/chrony.d\n")
            self.assertEqual(r["values"], [False], r)
            r = eval_chrony("include /etc/chrony.d/*.conf\n")
            self.assertEqual(r["values"], [False], r)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_4_patch_age_rejects_excludes_and_readonly_failure_returns_false(self):
        """Finding 4: upgrade --exclude=kernel* / -x kernel* / partial updates must be ignored so overdue
        patches fail; if dnf history list fails (cannot run read-only), return False (Open)."""
        td = tempfile.mkdtemp(prefix="sa-1483e-pa-")
        try:
            now = datetime.datetime.now()
            today_s = (now - datetime.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
            stale_s = (now - datetime.timedelta(days=60)).strftime("%Y-%m-%d %H:%M")
            d_pa = a.stig_answer_draft(T_PATCH_V257778, {"max_patch_age_days": [30]}, rule_id="V-257778")

            def run_dnf(lines, rc=0):
                p = os.path.join(td, "fake-dnf")
                with open(p, "w") as f:
                    f.write("#!/bin/sh\ncat <<'EOF'\n" + "\n".join(lines) + "\nEOF\nexit %d\n" % rc)
                os.chmod(p, 0o755)
                return _eval_ps(d_pa["code"].replace("/usr/bin/dnf", p))

            for excluded_cmd in (
                "upgrade --exclude=kernel*",
                "upgrade --exclude kernel* -y",
                "upgrade -x kernel* -y",
                "upgrade -xkernel*",
                "upgrade -yx kernel*",
                "upgrade --excludepkgs=kernel*",
                "upgrade --setopt=exclude=kernel* -y",
                "update --advisory=RHSA-2026:0001 -y",
                "upgrade --disablerepo=* --enablerepo=epel -y",
                "upgrade kernel*",
            ):
                r = run_dnf([
                    "ID | Command line | Date and time | Action(s) | Altered",
                    "-------------------------------------------------------------------------------",
                    "75 | %s | %s | Upgrade | 12" % (excluded_cmd, today_s),
                    "69 | update -y | %s | Update | 18 EE" % stale_s,
                ])
                self.assertEqual(r["values"], [False], (excluded_cmd, r))

            # If dnf history list fails inside the read-only sandbox -> False (Open), never True
            r = run_dnf(["PermissionError: /var/log/dnf.log is read-only"], rc=1)
            self.assertEqual(r["values"], [False], r)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_5_no_pattern_command_runs_outside_sandbox(self):
        """Finding 5: dnf history list (and every 1.148.3 pattern command) must run INSIDE the read-only
        sandbox via the sandbox runner - NEVER replayed outside the sandbox via host.capture."""
        self.assertNotIn("/usr/bin/dnf", host.REPLAY_ALWAYS)
        self.assertNotIn("/usr/bin/df", host.REPLAY_ALWAYS)
        self.assertNotIn("/usr/bin/chage", host.REPLAY_ALWAYS)
        self.assertFalse(host.replay_ok(["/usr/bin/dnf", "history", "list"]))
        self.assertFalse(host.replay_ok(["/usr/bin/df", "-P", "-B1"]))
        self.assertFalse(host.replay_ok(["/usr/bin/chage", "-l", "temp_sa1"]))
        # Cross-check reads module also must not run dnf outside a sandbox
        self.assertNotEqual(reads.gram("/usr/bin/dnf", ["history", "list"]), "")

        cases = [
            ("V-257778", T_PATCH_V257778, {"max_patch_age_days": [30]}),
            ("V-230222", T_PATCH_V230222, {"max_patch_age_days": [30]}),
            ("V-258155", T_AUDIT_SPACE_V258155, {"min_audit_storage_gb": [10]}),
            ("V-230476", T_AUDIT_SPACE_V230476, {"min_audit_storage_gb": [10]}),
            ("V-258047", T_TEMP_ACCT_V258047, {"temporary_accounts": []}),
            ("V-257945", T_CHRONY_V257945, {"ntp_servers": ["de.time.corp.example.mil"]}),
            ("V-288829", T_OPENSSL_V288829, {}),
        ]
        for rid, text, vals in cases:
            d = a.stig_answer_draft(text, vals, rule_id=rid)
            self.assertEqual(d["kind"], "pattern", (rid, d))
            g = _run_gate(d["code"])
            self.assertTrue(g["ok"], (rid, g))
            calls = [[str(x) for x in c] for c in (g.get("calls") or []) if isinstance(c, list)]
            # Zero outside-sandbox replays for every pattern command
            self.assertEqual(host.replays_for(calls), [], (rid, calls))
            for argv in calls:
                self.assertFalse(host.replay_ok(argv), (rid, argv))
            # Verify sandbox_cmd wraps the trial command through the sandbox runner (systemd-run)
            cmd = host.sandbox_cmd("/usr/bin/systemd-run", 30, binds={}, version=255) + host.trial_command(PWSH, d["code"])
            self.assertEqual(cmd[0], "/usr/bin/systemd-run")
            self.assertIn("ProtectSystem=strict", cmd)
            self.assertIn("ReadOnlyPaths=/", cmd)

        # End-to-end check on run_trial: every pattern command passes through the sandbox runner, never host.capture
        orig_capture = host.capture
        orig_run = host.subprocess.run
        sandbox_invocations = []

        def forbid_capture(*args, **kwargs):
            raise AssertionError("capture() must never be called for pattern commands: %r" % (args,))

        def fake_run(argv, *args, **kwargs):
            sandbox_invocations.append(list(argv))

            class _FakeProc:
                returncode = 0
                stdout = json.dumps({"ok": True, "values": [False], "kinds": ["Boolean"], "read": "read: mock"}).encode()
                stderr = b""

            return _FakeProc()

        host.capture = forbid_capture
        host.subprocess.run = fake_run
        try:
            for rid, text, vals in cases:
                d = a.stig_answer_draft(text, vals, rule_id=rid)
                r, err, _ = host.run_trial(PWSH, "/usr/bin/systemd-run", d["code"], 30, binds={}, version=255)
                self.assertEqual(err, "", (rid, err))
                self.assertIsInstance(r, dict, (rid, r))
            self.assertEqual(len(sandbox_invocations), len(cases))
            for argv in sandbox_invocations:
                self.assertEqual(argv[0], "/usr/bin/systemd-run")
                self.assertIn("ProtectSystem=strict", argv)
                self.assertIn("ReadOnlyPaths=/", argv)
        finally:
            host.capture = orig_capture
            host.subprocess.run = orig_run


class TestCodexFinal1483f(unittest.TestCase):
    """Regression tests for the two final false passes (must fail before fix, pass after)."""

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_1_openssl_rejects_anything_after_path(self):
        """OpenSSL .include accepts only optional leading whitespace, .include, optional '=' with optional
        spaces, exact path, and optional trailing whitespace; anything after the path (e.g. '; FIPS', '# FIPS') = False."""
        td = tempfile.mkdtemp(prefix="sa-1483f-ossl-")
        try:
            d = a.stig_answer_draft(T_OPENSSL_V288829, {}, rule_id="V-288829")
            cnf = os.path.join(td, "openssl.cnf")

            def eval_cnf(content):
                with open(cnf, "w") as f:
                    f.write(content)
                return _eval_ps(d["code"].replace("'/etc/pki/tls/openssl.cnf'", "'%s'" % cnf))

            for bad_txt in (
                ".include = /etc/crypto-policies/back-ends/opensslcnf.config ; FIPS\n",
                ".include = /etc/crypto-policies/back-ends/opensslcnf.config # FIPS\n",
                ".include /etc/crypto-policies/back-ends/opensslcnf.config ; FIPS\n",
                ".include /etc/crypto-policies/back-ends/opensslcnf.config # FIPS\n",
                ".include = /etc/crypto-policies/back-ends/opensslcnf.config;FIPS\n",
                ".include = /etc/crypto-policies/back-ends/opensslcnf.config extra\n",
                ".include = /etc/crypto-policies/back-ends/opensslcnf.config\u00a0\n",   # gate 4: a non-breaking space - OpenSSL does not load it
                "\u00a0.include = /etc/crypto-policies/back-ends/opensslcnf.config\n",
            ):
                r = eval_cnf(bad_txt)
                self.assertTrue(r["ok"], (bad_txt, r))
                self.assertEqual(r["values"], [False], (bad_txt, r))

            for ok_txt in (
                ".include = /etc/crypto-policies/back-ends/opensslcnf.config\n",
                "   .include = /etc/crypto-policies/back-ends/opensslcnf.config   \n",
                ".include=/etc/crypto-policies/back-ends/opensslcnf.config\n",
                ".include /etc/crypto-policies/back-ends/opensslcnf.config\n",
                "\t.include   /etc/crypto-policies/back-ends/opensslcnf.config\t\n",
            ):
                r = eval_cnf(ok_txt)
                self.assertTrue(r["ok"], (ok_txt, r))
                self.assertEqual(r["values"], [True], (ok_txt, r))
        finally:
            shutil.rmtree(td, ignore_errors=True)

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_2_patch_age_strict_allowlist_rejects_cacheonly_and_partial_options(self):
        """Patch age counts only exact update/upgrade with options from (-y, --assumeyes, --refresh,
        --best, --allowerasing, -q, --quiet); --cacheonly, -C, --security, --bugfix, --exclude, -x, etc. = False."""
        td = tempfile.mkdtemp(prefix="sa-1483f-pa-")
        try:
            now = datetime.datetime.now()
            today_s = (now - datetime.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
            recent_s = (now - datetime.timedelta(days=5)).strftime("%Y-%m-%d %H:%M")
            stale_s = (now - datetime.timedelta(days=60)).strftime("%Y-%m-%d %H:%M")
            d_pa = a.stig_answer_draft(T_PATCH_V257778, {"max_patch_age_days": [30]}, rule_id="V-257778")

            def run_dnf(lines):
                p = os.path.join(td, "fake-dnf")
                with open(p, "w") as f:
                    f.write("#!/bin/sh\ncat <<'EOF'\n" + "\n".join(lines) + "\nEOF\n")
                os.chmod(p, 0o755)
                return _eval_ps(d_pa["code"].replace("/usr/bin/dnf", p))

            for bad_cmd in (
                "upgrade --cacheonly",
                "upgrade --cacheonly -y",
                "upgrade -C",
                "upgrade -C -y",
                "upgrade -yC",
                "update --security -y",
                "upgrade --bugfix -y",
                "upgrade --exclude=kernel*",
                "upgrade -x kernel*",
                "upgrade -v -y",
                "upgrade --verbose -y",
                "upgrade --nobest -y",
                "upgrade --nodocs -y",
                "upgrade -b -y",
                "distro-sync -y",
                "upgrade bash -y",
                "upgrade -Y",
            ):
                r = run_dnf([
                    "ID | Command line | Date and time | Action(s) | Altered",
                    "-------------------------------------------------------------------------------",
                    "75 | %s | %s | Upgrade | 12" % (bad_cmd, today_s),
                    "69 | update -y | %s | Update | 18 EE" % stale_s,
                ])
                self.assertEqual(r["values"], [False], (bad_cmd, r))

            for ok_cmd in (
                "update",
                "upgrade",
                "update -y",
                "upgrade --assumeyes --refresh --best --allowerasing --quiet",
                "upgrade -y -q --refresh",
            ):
                r = run_dnf([
                    "ID | Command line | Date and time | Action(s) | Altered",
                    "-------------------------------------------------------------------------------",
                    "75 | %s | %s | Upgrade | 12" % (ok_cmd, recent_s),
                ])
                self.assertEqual(r["values"], [True], (ok_cmd, r))

            # dnf5 space-delimited with allowlisted options -> TRUE
            r = run_dnf([
                "ID Command line                      Date and time       Action(s)     Altered",
                "45 dnf upgrade --refresh -y          %s:00 E, I, U           42" % recent_s,
            ])
            self.assertEqual(r["values"], [True], r)
        finally:
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
