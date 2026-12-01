"""1.148.3: STIG answer keys - sandbox no-data mounts (nsfs/rpc_pipefs/nfsd), answer_keys_values
normalization ([30] -> 30, [] -> site has none), ACT NEEDS-VALUE retry & message, unused-key report,
and fixed patterns for max_patch_age_days, min_audit_storage_gb, temporary_accounts, and ntp_servers."""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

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

# DISA RHEL 9 STIG check texts (representative, placeholders only)
T_PATCH_V257778 = """Verify the operating system security patches and updates are installed and up to date. Updates are required to be applied with a frequency determined by the site or Program Management Office (PMO).

Check that the available package security updates have been installed on the system with the following command:

$ dnf history list | more

     ID | Command line                                    | Date and time    | Action(s)      | Altered
----------------------------------------------------------------------------------------------------------
     70 | update -y                                       | 2026-03-04 14:34 | Update         |   18 EE

If the system is in noncompliance with the organizational patching policy, this is a finding."""

T_AUDIT_SPACE_V258155 = """Verify RHEL 9 allocates audit record storage capacity to store at least one week of audit records when audit records are not immediately sent to a central audit record storage facility.

Determine which partition the audit records are being written to with the following command:

$ sudo grep log_file /etc/audit/auditd.conf
log_file = /var/log/audit/audit.log

Check the size of the partition that audit records are written to (with the example being /var/log/audit/) with the following command:

$ sudo df -h /var/log/audit/
/dev/sda2 24G 10.4G 13.6G 43% /var/log/audit

If the audit records are not written to a partition made specifically for audit records (/var/log/audit is a separate partition), determine the amount of space being used by other files in the partition with the following command:

$ sudo du -sh [audit_partition]
1.8G /var/log/audit

If the audit record partition is not allocated for sufficient storage capacity, this is a finding."""

T_TEMP_ACCT_V258047 = """Verify that temporary accounts have been provisioned with an expiration date of 72 hours.

For every existing temporary account, run the following command to obtain its account expiration information:

$ sudo chage -l system_account_name

Verify each of these accounts has an expiration date set within 72 hours.

If any temporary accounts have no expiration date set or do not expire within 72 hours, this is a finding."""

T_CHRONY_BOTH = """Verify RHEL 9 is securely comparing internal information system clocks at least every 24 hours with an NTP server with the following command:

$ sudo grep maxpoll /etc/chrony.conf

server de.time.corp.example.mil iburst maxpoll 16

If the "maxpoll" option is set to a number greater than 16 or the line is commented out, this is a finding.

Verify that the "chrony.conf" file is configured to an authoritative DoD time source by running the following command:

$ sudo grep -i server /etc/chrony.conf
server de.time.corp.example.mil iburst maxpoll 16

If the parameter "server" is not set or is not set to an authoritative DoD time source, this is a finding."""

T_CHRONY_SERVER_ONLY = """Verify that the "chrony.conf" file is configured to an authoritative DoD time source by running the following command:

$ sudo grep -i server /etc/chrony.conf
server de.time.corp.example.mil iburst maxpoll 16

If the parameter "server" is not set or is not set to an authoritative DoD time source, this is a finding."""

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
        real_open = host.open if hasattr(host, "open") else open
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
    def test_one_item_number_list_and_empty_list(self):
        got = a.stig_answer_values(SITE_VALUES)
        self.assertEqual(got["max_patch_age_days"], "30")
        self.assertEqual(got["min_audit_storage_gb"], "10")
        self.assertEqual(got["temporary_accounts"], [])
        self.assertEqual(got["ntp_servers"], ["de.time.corp.example.mil", "it.time.corp.example.mil"])
        # Scalar forms also work identically
        got2 = a.stig_answer_values({"max_patch_age_days": 30, "min_audit_storage_gb": "10",
                                     "ntp_servers": "de.time.corp.example.mil, it.time.corp.example.mil",
                                     "temporary_accounts": "[]"})
        self.assertEqual(got2["max_patch_age_days"], "30")
        self.assertEqual(got2["min_audit_storage_gb"], "10")
        self.assertEqual(got2["temporary_accounts"], [])
        self.assertEqual(got2["ntp_servers"], ["de.time.corp.example.mil", "it.time.corp.example.mil"])

    def test_empty_list_passed_to_act_never_blank(self):
        rule = {"v": "V-999001", "sv": "SV-999001", "title": "Temp", "check_text": T_ASK_ONLY}
        task = a.stig_answer_act_task(rule, SITE_VALUES)
        self.assertIn("max_patch_age_days = 30", task)
        self.assertIn("min_audit_storage_gb = 10", task)
        self.assertIn("temporary_accounts = [] (the site has none)", task)
        self.assertNotIn("temporary_accounts = ;", task)
        # Cross-check task also handles int-in-list and empty list without TypeError
        ctask = cx.stig_answer_cross_act_task(rule, [{"cmd": "/usr/bin/id", "rc": 0, "out": "uid=0"}], SITE_VALUES)
        self.assertIn("max_patch_age_days = 30", ctask)
        self.assertIn("temporary_accounts = [] (the site has none)", ctask)

    def test_act_needs_value_when_already_set_retries_then_reports_clearly(self):
        custom_vals = dict(SITE_VALUES, custom_policy_days=[45], custom_exempt_users=[])
        for_act = [
            {"v": "V-900001", "sv": "SV-900001", "ak": "RHEL_9_STIG|V2R10|V-900001", "title": "Policy", "check_text": T_ASK_ONLY},
            {"v": "V-900002", "sv": "SV-900002", "ak": "RHEL_9_STIG|V2R10|V-900002", "title": "Exempt", "check_text": T_ASK_ONLY},
            {"v": "V-900003", "sv": "SV-900003", "ak": "RHEL_9_STIG|V2R10|V-900003", "title": "Unset", "check_text": T_ASK_ONLY},
            {"v": "V-900004", "sv": "SV-900004", "ak": "RHEL_9_STIG|V2R10|V-900004", "title": "PatVal", "check_text": T_ASK_ONLY},
        ]
        act_pass1 = {
            "RHEL_9_STIG|V2R10|V-900001": {"code": "", "needs": ["custom_policy_days", "policy days"], "uses": {}, "why": ""},
            "RHEL_9_STIG|V2R10|V-900002": {"code": "", "needs": ["custom_exempt_users", "exempt list"], "uses": {}, "why": ""},
            "RHEL_9_STIG|V2R10|V-900003": {"code": "", "needs": ["unknown_site_key", "missing"], "uses": {}, "why": ""},
            # Value with a fixed pattern does not need ACT retry (step 3 uses the pattern directly)
            "RHEL_9_STIG|V2R10|V-900004": {"code": "", "needs": ["max_patch_age_days", "max age"], "uses": {}, "why": ""},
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
            dict(v="V-900004", sv="SV-900004", title="PatVal", ok=True, expected="Not_Reviewed", check_text=T_ASK_ONLY),
        ]
        # Still NEEDS-VALUE after retry for V-900001, no code (with retried_need) for V-900002,
        # and V-900004 has a value pattern so step 3 drafts it by pattern instead of "Not drafted".
        act_after = {
            "V-900001": {"code": "", "needs": ["custom_policy_days", "policy days"], "retried_need": "custom_policy_days", "uses": {}, "why": ""},
            "V-900002": {"code": "", "needs": [], "retried_need": "custom_exempt_users", "uses": {}, "why": "gave no ```powershell block"},
            "V-900003": {"code": "", "needs": ["unknown_site_key", "missing"], "uses": {}, "why": ""},
            "V-900004": {"code": "", "needs": ["max_patch_age_days", "max age"], "uses": {}, "why": ""},
        }
        d = a.stig_answer_drafts(picks, custom_vals, True, act_after)
        self.assertEqual(d["V-900001"]["why"], "Not drafted - answer_keys_values.custom_policy_days is set (45) but ACT did not use it: write this one by hand.")
        self.assertNotIn("Add to the template's Variables", d["V-900001"]["why"])
        self.assertEqual(d["V-900002"]["why"], "Not drafted - answer_keys_values.custom_exempt_users is set ([]) but ACT did not use it: write this one by hand.")
        self.assertNotIn("Add to the template's Variables", d["V-900002"]["why"])
        self.assertIn("needs answer_keys_values.unknown_site_key", d["V-900003"]["why"])
        self.assertEqual(d["V-900004"]["by"], "pattern")
        self.assertEqual(d["V-900004"]["uses"], {"max_patch_age_days": "30"})

        # Playbook task file wires the retry pass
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
    def test_field_report_four_rules_drafted_without_act(self):
        picks = [
            dict(v="V-257778", sv="SV-257778", title="Patches", ok=True, expected="Not_Reviewed", check_text=T_PATCH_V257778),
            dict(v="V-258155", sv="SV-258155", title="Audit space", ok=True, expected="Not_Reviewed", check_text=T_AUDIT_SPACE_V258155),
            dict(v="V-258047", sv="SV-258047", title="Temp accts", ok=True, expected="Not_Reviewed", check_text=T_TEMP_ACCT_V258047),
            dict(v="V-257941", sv="SV-257941", title="Chrony NTP", ok=True, expected="Not_Reviewed", check_text=T_CHRONY_BOTH),
        ]
        # None of them should need ACT!
        self.assertEqual(a.stig_answer_for_act(picks, SITE_VALUES), [])
        drafts = a.stig_answer_drafts(picks, SITE_VALUES, act_on=False)
        for v in ("V-257778", "V-258155", "V-258047", "V-257941"):
            self.assertEqual(drafts[v]["by"], "pattern", (v, drafts[v]))
        self.assertEqual(drafts["V-257778"]["uses"], {"max_patch_age_days": "30"})
        self.assertEqual(drafts["V-258155"]["uses"], {"min_audit_storage_gb": "10"})
        self.assertEqual(drafts["V-258047"]["uses"], {"temporary_accounts": "[] (site has none)"})
        self.assertEqual(drafts["V-257941"]["uses"], {"ntp_servers": "de.time.corp.example.mil, it.time.corp.example.mil"})

    def test_addendum_act_garbage_needs_value_empty_still_drafts_by_pattern(self):
        """1.148.3 addendum (12/01): ACT returning garbage, NEEDS-VALUE, or empty for V-257778, V-258155, V-258047
        with values set MUST still draft all three by pattern (step 1 first, and step 3 fallback if step 1 misses)."""
        # 1) Standard DISA check texts (plus SA-ask wording): step 1 drafts by pattern regardless of bad ACT answers
        picks_std = [
            dict(v="V-257778", sv="SV-257778", title="Patches", ok=True, expected="Not_Reviewed",
                 check_text=T_PATCH_V257778 + "\nAsk the system administrator about patching cadence."),
            dict(v="V-258155", sv="SV-258155", title="Audit space", ok=True, expected="Not_Reviewed",
                 check_text=T_AUDIT_SPACE_V258155 + "\nAsk the system administrator to verify partition size."),
            dict(v="V-258047", sv="SV-258047", title="Temp accts", ok=True, expected="Not_Reviewed",
                 check_text=T_TEMP_ACCT_V258047),
        ]
        self.assertEqual(a.stig_answer_for_act(picks_std, SITE_VALUES), [])
        bad_act_cases = [
            # garbage (no powershell block / random text)
            {
                "V-257778": {"code": "", "needs": [], "why": "gave no ```powershell block"},
                "V-258155": {"code": "", "needs": [], "why": "did not answer: garbage response"},
                "V-258047": {"code": "", "needs": [], "why": "gave no ```powershell block"},
            },
            # NEEDS-VALUE even though site values are set
            {
                "V-257778": {"code": "", "needs": ["max_patch_age_days", "max age"], "why": ""},
                "V-258155": {"code": "", "needs": ["min_audit_storage_gb", "audit gb"], "why": ""},
                "V-258047": {"code": "", "needs": ["temporary_accounts", "temp accts"], "why": ""},
            },
            # empty / ACT failed completely
            {},
        ]
        for bad_act in bad_act_cases:
            drafts = a.stig_answer_drafts(picks_std, SITE_VALUES, act_on=True, act=bad_act)
            for v, exp_key in (("V-257778", "max_patch_age_days"),
                               ("V-258155", "min_audit_storage_gb"),
                               ("V-258047", "temporary_accounts")):
                self.assertEqual(drafts[v]["by"], "pattern", (v, bad_act, drafts[v]))
                self.assertIn(exp_key, drafts[v]["uses"])
                self.assertNotIn("why", drafts[v])

        # 2) Non-matching check text (step 1 returns None -> goes to ACT -> step 3 fallback catches garbage/NEEDS-VALUE/empty)
        picks_alt = [
            dict(v="V-257778", sv="SV-257778", title="Patches", ok=True, expected="Not_Reviewed", check_text=T_ASK_ONLY),
            dict(v="V-258155", sv="SV-258155", title="Audit space", ok=True, expected="Not_Reviewed", check_text=T_ASK_ONLY),
            dict(v="V-258047", sv="SV-258047", title="Temp accts", ok=True, expected="Not_Reviewed", check_text=T_ASK_ONLY),
        ]
        for bad_act in bad_act_cases:
            drafts = a.stig_answer_drafts(picks_alt, SITE_VALUES, act_on=True, act=bad_act)
            for v, exp_key in (("V-257778", "max_patch_age_days"),
                               ("V-258155", "min_audit_storage_gb"),
                               ("V-258047", "temporary_accounts")):
                self.assertEqual(drafts[v]["by"], "pattern", (v, bad_act, drafts[v]))
                self.assertIn(exp_key, drafts[v]["uses"])
                self.assertNotIn("why", drafts[v])

        # 3) Mixed garbage / NEEDS-VALUE / empty in a single run
        mixed_act = {
            "V-257778": {"code": a.stig_answer_act_code("sorry I cannot help with that"), "needs": [], "why": "gave no ```powershell block"},
            "V-258155": {"code": "", "needs": a.stig_answer_act_needs("NEEDS-VALUE min_audit_storage_gb - size in GB"), "why": ""},
            "V-258047": {"code": "", "needs": [], "why": ""},
        }
        drafts_mix = a.stig_answer_drafts(picks_alt, SITE_VALUES, act_on=True, act=mixed_act)
        self.assertEqual(drafts_mix["V-257778"]["by"], "pattern")
        self.assertEqual(drafts_mix["V-258155"]["by"], "pattern")
        self.assertEqual(drafts_mix["V-258047"]["by"], "pattern")

    def test_missing_values_ask_for_the_right_key(self):
        self.assertEqual(a.stig_answer_draft(T_PATCH_V257778, {})["needs"], "max_patch_age_days")
        self.assertEqual(a.stig_answer_draft(T_AUDIT_SPACE_V258155, {})["needs"], "min_audit_storage_gb")
        self.assertEqual(a.stig_answer_draft(T_TEMP_ACCT_V258047, {})["needs"], "temporary_accounts")
        self.assertEqual(a.stig_answer_draft(T_CHRONY_BOTH, {})["needs"], "ntp_servers")
        self.assertEqual(a.stig_answer_draft(T_CHRONY_SERVER_ONLY, {"ntp_servers": []})["needs"], "ntp_servers")

    def test_temporary_accounts_listed(self):
        d = a.stig_answer_draft(T_TEMP_ACCT_V258047, {"temporary_accounts": ["temp_sa1", "temp_sa2"]})
        self.assertEqual(d["kind"], "pattern")
        self.assertIn("/usr/bin/chage -l 'temp_sa1'", d["code"])
        self.assertIn("/usr/bin/chage -l 'temp_sa2'", d["code"])
        self.assertEqual(d["uses"], {"temporary_accounts": "temp_sa1, temp_sa2"})

    def test_replay_and_reads_grammar_for_new_commands(self):
        self.assertTrue(host.replay_ok(["/usr/bin/chage", "-l", "temp_sa1"]))
        self.assertFalse(host.replay_ok(["/usr/bin/chage", "-E", "2030-01-01", "temp_sa1"]))
        self.assertTrue(host.replay_ok(["/usr/bin/df", "-P", "-B1"]))
        self.assertFalse(host.replay_ok(["/usr/bin/df", "-h"]))
        self.assertEqual(reads.gram("/usr/bin/rpm", ["-qa", "--qf", "%{INSTALLTIME}\\n"]), "")
        self.assertEqual(reads.gram("/usr/bin/rpm", ["-qa", "--last"]), "")
        self.assertNotEqual(reads.gram("/usr/bin/rpm", ["-qa"]), "")
        self.assertEqual(reads.gram("/usr/bin/df", ["-P", "-B1"]), "")
        self.assertEqual(reads.gram("/usr/bin/chage", ["-l", "temp_sa1"]), "")
        self.assertNotEqual(reads.gram("/usr/bin/chage", ["-d", "0", "temp_sa1"]), "")

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_all_four_patterns_pass_read_only_gate_and_refuse_unsafe_variants(self):
        cases = [
            (T_PATCH_V257778, {"max_patch_age_days": [30]}),
            (T_AUDIT_SPACE_V258155, {"min_audit_storage_gb": [10]}),
            (T_TEMP_ACCT_V258047, {"temporary_accounts": []}),
            (T_TEMP_ACCT_V258047, {"temporary_accounts": ["temp_sa1"]}),
            (T_CHRONY_BOTH, {"ntp_servers": ["de.time.corp.example.mil", "it.time.corp.example.mil"]}),
            (T_CHRONY_SERVER_ONLY, {"ntp_servers": ["de.time.corp.example.mil"]}),
        ]
        for text, vals in cases:
            d = a.stig_answer_draft(text, vals)
            self.assertEqual(d["kind"], "pattern", (vals, d))
            g = _run_gate(d["code"])
            self.assertTrue(g["ok"], (d["code"], g))
            calls = [[str(x) for x in c] for c in (g.get("calls") or []) if isinstance(c, list)]
            gp = g.get("paths") or []
            self.assertEqual(host.blind(d["code"], calls, [gp] if isinstance(gp, dict) else gp), "", (vals, g))
            for argv in host.replays_for(calls):
                self.assertTrue(host.replay_ok(argv), argv)
        # Unsafe forms still refused by GATE_PS1
        for bad_code in (
            "& /usr/bin/chage -E 2030-01-01 'temp_sa1'",
            "& /usr/bin/chage -M 999 'temp_sa1'",
            "& /usr/bin/df -h /var",
            "& /usr/bin/rpm -qa --eval '%(touch /tmp/x)'",
            "Get-Date -Date '2026-01-01' -OutVariable global:x",
        ):
            g = _run_gate(bad_code)
            self.assertFalse(g["ok"], (bad_code, g))

    @unittest.skipUnless(PWSH, "pwsh is not here")
    def test_patterns_behavior_in_pwsh(self):
        # 1) temporary_accounts: [] -> passes with "site has none"
        d_empty = a.stig_answer_draft(T_TEMP_ACCT_V258047, {"temporary_accounts": []})
        r = _eval_ps(d_empty["code"])
        self.assertTrue(r["ok"])
        self.assertEqual(r["values"], [True])
        self.assertIn("site has none", r["read"].lower())

        # 2) chrony: good servers + maxpoll 16 -> true; bad server or maxpoll 17 -> false
        d_ch = a.stig_answer_draft(T_CHRONY_BOTH, {"ntp_servers": ["de.time.corp.example.mil", "it.time.corp.example.mil"]})
        td = tempfile.mkdtemp(prefix="sa-1483-ch-")
        try:
            cf = os.path.join(td, "chrony.conf")
            with open(cf, "w") as f:
                f.write("server de.time.corp.example.mil iburst maxpoll 16\nserver it.time.corp.example.mil iburst maxpoll 12\n")
            code_test = d_ch["code"].replace("'/etc/chrony.conf'", "'%s'" % cf).replace("'/etc/chrony.d/*.conf'", "'%s/none/*.conf'" % td)
            self.assertEqual(_eval_ps(code_test)["values"], [True])

            with open(cf, "w") as f:
                f.write("server de.time.corp.example.mil iburst maxpoll 16\npool rogue.ntp.example.org iburst\n")
            self.assertEqual(_eval_ps(code_test)["values"], [False])

            with open(cf, "w") as f:
                f.write("server de.time.corp.example.mil iburst maxpoll 17\n")
            self.assertEqual(_eval_ps(code_test)["values"], [False])

            # 3) audit storage: auditd.conf + fake df executable
            ac = os.path.join(td, "auditd.conf")
            with open(ac, "w") as f:
                f.write("log_file = /var/log/audit/audit.log\n")
            df_ok = os.path.join(td, "df-ok")
            with open(df_ok, "w") as f:
                f.write("#!/bin/sh\necho 'Filesystem 1-blocks Used Available Capacity Mounted on'\n"
                        "echo '/dev/sda1 5368709120 100 5000000000 1% /'\n"
                        "echo '/dev/sda2 12884901888 100 12000000000 1% /var/log/audit'\n")
            os.chmod(df_ok, 0o755)
            df_small = os.path.join(td, "df-small")
            with open(df_small, "w") as f:
                f.write("#!/bin/sh\necho 'Filesystem 1-blocks Used Available Capacity Mounted on'\n"
                        "echo '/dev/sda1 53687091200 100 50000000000 1% /'\n"
                        "echo '/dev/sda2 5368709120 100 5000000000 1% /var/log/audit'\n")
            os.chmod(df_small, 0o755)
            d_au = a.stig_answer_draft(T_AUDIT_SPACE_V258155, {"min_audit_storage_gb": [10]})
            c_ok = d_au["code"].replace("'/etc/audit/auditd.conf'", "'%s'" % ac).replace("/usr/bin/df", df_ok)
            c_sm = d_au["code"].replace("'/etc/audit/auditd.conf'", "'%s'" % ac).replace("/usr/bin/df", df_small)
            self.assertEqual(_eval_ps(c_ok)["values"], [True])
            self.assertEqual(_eval_ps(c_sm)["values"], [False])

            # 4) max_patch_age_days: fake rpm executable
            import time
            now = int(time.time())
            rpm_fresh = os.path.join(td, "rpm-fresh")
            with open(rpm_fresh, "w") as f:
                f.write("#!/bin/sh\necho %d\necho %d\n" % (now - 86400 * 60, now - 86400 * 5))
            os.chmod(rpm_fresh, 0o755)
            rpm_stale = os.path.join(td, "rpm-stale")
            with open(rpm_stale, "w") as f:
                f.write("#!/bin/sh\necho %d\necho %d\n" % (now - 86400 * 60, now - 86400 * 45))
            os.chmod(rpm_stale, 0o755)
            d_pa = a.stig_answer_draft(T_PATCH_V257778, {"max_patch_age_days": [30]})
            self.assertEqual(_eval_ps(d_pa["code"].replace("/usr/bin/rpm", rpm_fresh))["values"], [True])
            self.assertEqual(_eval_ps(d_pa["code"].replace("/usr/bin/rpm", rpm_stale))["values"], [False])

            # 5) temporary_accounts listed: fake chage executable
            import datetime
            soon = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=24)).strftime("%b %d, %Y")
            late = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=10)).strftime("%b %d, %Y")
            ch_ok = os.path.join(td, "chage-ok")
            with open(ch_ok, "w") as f:
                f.write("#!/bin/sh\necho 'Account expires                                         : %s'\n" % soon)
            os.chmod(ch_ok, 0o755)
            ch_never = os.path.join(td, "chage-never")
            with open(ch_never, "w") as f:
                f.write("#!/bin/sh\necho 'Account expires                                         : never'\n")
            os.chmod(ch_never, 0o755)
            ch_late = os.path.join(td, "chage-late")
            with open(ch_late, "w") as f:
                f.write("#!/bin/sh\necho 'Account expires                                         : %s'\n" % late)
            os.chmod(ch_late, 0o755)
            d_ta = a.stig_answer_draft(T_TEMP_ACCT_V258047, {"temporary_accounts": ["temp_sa1"]})
            self.assertEqual(_eval_ps(d_ta["code"].replace("/usr/bin/chage", ch_ok))["values"], [True])
            self.assertEqual(_eval_ps(d_ta["code"].replace("/usr/bin/chage", ch_never))["values"], [False])
            self.assertEqual(_eval_ps(d_ta["code"].replace("/usr/bin/chage", ch_late))["values"], [False])
        finally:
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
