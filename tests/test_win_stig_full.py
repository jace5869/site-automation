"""1.83.0 / 1.148.4: Windows STIG scan tests for roles/win_check_stig/files/win_stig.ps1:
- PowerShell-free unit tests of Evaluate-STIG copy selection (newest version wins, older copies listed never deleted)
  and folder ACL decision logic (unsafe folder fixed, check mode reports only, fix_acl false refuses, still-unsafe
  after fix refuses, parent folder / reparse point never touched), report sections across all Windows STIG jobs,
  and script / task / catalog contract checks.
- pwsh tests (no Windows): copy_to 'auto' / remove, plus live win_stig.ps1 execution of the ACL fix and version
  picker scenarios with stubbed Get-Acl / icacls.exe."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
import stig_filters as SF  # noqa: E402

WIN = os.path.join(REPO, "roles", "win_check_stig", "files", "win_stig.ps1")
FAKE = os.path.join(HERE, "windows", "stig", "Evaluate-STIG.ps1")


class WinStigDecisionLogic(unittest.TestCase):
    """PowerShell-free unit tests of the Evaluate-STIG selection, ACL fix decision logic, and report output."""

    def test_unsafe_folder_fixed(self):
        folder = r"C:\ProgramData\Evaluate-STIG"
        before = {"safe": False, "inside": r"C:\ProgramData\Evaluate-STIG\Evaluate-STIG.ps1: BU (DCLCRPCR)",
                  "above": "", "reparse": "", "error": "", "summary": r"C:\ProgramData\Evaluate-STIG\Evaluate-STIG.ps1: BU (DCLCRPCR)"}
        after = {"safe": True, "inside": "", "above": "", "reparse": "", "error": "", "summary": ""}
        d = SF.win_stig_acl_decision(folder, before, fix_acl=True, check_mode=False, after_safety=after)
        self.assertEqual(d["action"], "run")
        self.assertTrue(d["run_as_system"])
        self.assertTrue(d["fix_attempted"])
        self.assertTrue(d["acl_fixed"])
        self.assertEqual(d["acl_fix"]["status"], "fixed")
        self.assertEqual(d["acl_fix"]["folder"], folder)
        self.assertIn("BU (DCLCRPCR)", d["acl_fix"]["wrong"])
        self.assertIn("S-1-5-32-544", d["acl_fix"]["changed"])
        self.assertIn("S-1-5-18", d["acl_fix"]["changed"])
        self.assertIn("S-1-5-32-545", d["acl_fix"]["changed"])
        # Report section lists server, folder, what was wrong, and what was changed (deduplicated per server)
        secs = SF.stig_evaluate_sections([
            {"host": "win01.example.mil", "acl_fix": d["acl_fix"], "older_copies": []},
            {"host": "win01.example.mil", "acl_fix": d["acl_fix"], "older_copies": []},
        ])
        self.assertEqual(len(secs), 1)
        self.assertEqual(secs[0]["title"], "Evaluate-STIG folder permissions")
        self.assertEqual(secs[0]["columns"], ["Server", "Folder", "What was wrong", "What was changed"])
        self.assertEqual(len(secs[0]["rows"]), 1)
        self.assertEqual(secs[0]["rows"][0][0], "win01.example.mil")
        self.assertEqual(secs[0]["rows"][0][1], folder)
        self.assertIn("BU (DCLCRPCR)", secs[0]["rows"][0][2])
        self.assertIn("S-1-5-32-544", secs[0]["rows"][0][3])

    def test_check_mode_reports_only(self):
        folder = r"C:\ProgramData\Evaluate-STIG"
        before = {"safe": False, "inside": r"C:\ProgramData\Evaluate-STIG: BU (DCLCRPCR)",
                  "above": "", "reparse": "", "error": "", "summary": r"C:\ProgramData\Evaluate-STIG: BU (DCLCRPCR)"}
        d = SF.win_stig_acl_decision(folder, before, fix_acl=True, check_mode=True)
        self.assertEqual(d["action"], "would_fix")
        self.assertFalse(d["run_as_system"])
        self.assertFalse(d["fix_attempted"])
        self.assertFalse(d["acl_fixed"])
        self.assertEqual(d["acl_fix"]["status"], "would_fix")
        self.assertIn("would fix the permissions of " + folder, d["why"])
        self.assertEqual(d["acl_fix"]["changed"], "would fix the permissions of " + folder)
        # Drift report & recheck both surface the would-fix section even when scanned=False
        comp = SF.stig_compare({"scanned": False, "platform": "windows", "why": d["why"], "acl_fix": d["acl_fix"]},
                               {}, host="win02.example.mil")
        secs = SF.stig_report_sections([comp])
        perm = [s for s in secs if s["title"] == "Evaluate-STIG folder permissions"]
        self.assertEqual(len(perm), 1)
        self.assertEqual(perm[0]["status"], "warning")
        self.assertEqual(perm[0]["rows"][0][3], "would fix the permissions of " + folder)
        lines = SF.stig_lines(comp)
        self.assertTrue(any("would fix the permissions of " + folder in ln for ln in lines), lines)

    def test_older_copy_listed_not_refused(self):
        cands = [
            {"folder": r"C:\Admin\Evaluate-STIG-Q3-2023", "script": r"C:\Admin\Evaluate-STIG-Q3-2023\Evaluate-STIG.ps1",
             "version": "1.2307.0", "found_by": "a search of the local drives", "from_task": False, "task_system": False, "mtime": 100},
            {"folder": r"C:\ProgramData\Evaluate-STIG", "script": r"C:\ProgramData\Evaluate-STIG\Evaluate-STIG.ps1",
             "version": "1.2604.0", "found_by": "a search of the local drives", "from_task": False, "task_system": False, "mtime": 200},
            # Duplicate from scheduled task pointing to the same newest script: deduplicated, not listed as older copy
            {"folder": r"C:\ProgramData\Evaluate-STIG", "script": r"c:\programdata\evaluate-stig\evaluate-stig.ps1",
             "version": "1.2604.0", "found_by": r"the scheduled task \EvalSTIG", "from_task": True, "task_system": True, "mtime": 200},
        ]
        picked = SF.win_stig_pick_evaluate(cands)
        self.assertIsNotNone(picked["chosen"])
        self.assertEqual(picked["chosen"]["version"], "1.2604.0")
        self.assertEqual(picked["chosen"]["folder"], r"C:\ProgramData\Evaluate-STIG")
        self.assertEqual(len(picked["older"]), 1)
        expected_note = r"older copy at C:\Admin\Evaluate-STIG-Q3-2023 (1.2307.0) - not used; remove it"
        self.assertEqual(picked["older"][0]["note"], expected_note)
        # Report renders older copies across drift report, recheck email, and recheck web sections
        comp = SF.stig_compare({"scanned": True, "platform": "windows", "benchmark": "Windows_Server_2022_STIG",
                                "label": "Microsoft Windows Server 2022", "items": [], "counts": {},
                                "older_copies": picked["older"]}, {}, host="win03.example.mil")
        secs = SF.stig_report_sections([comp])
        oc_sec = [s for s in secs if s["title"] == "Evaluate-STIG - older copies found (not used)"]
        self.assertEqual(len(oc_sec), 1)
        self.assertEqual(oc_sec[0]["rows"], [["win03.example.mil", expected_note]])
        # Explicit win_check_stig_evaluate overrides discovery
        explicit = SF.win_stig_pick_evaluate(cands, evaluate=r"C:\Custom\Evaluate-STIG")
        self.assertEqual(explicit["chosen"]["folder"], r"C:\Custom\Evaluate-STIG")
        self.assertEqual(explicit["older"], [])

    def test_fix_acl_false_refuses(self):
        folder = r"C:\ProgramData\Evaluate-STIG"
        before = {"safe": False, "inside": r"C:\ProgramData\Evaluate-STIG\Evaluate-STIG.ps1: BU (DCLCRPCR)",
                  "above": "", "reparse": "", "error": "", "summary": r"C:\ProgramData\Evaluate-STIG\Evaluate-STIG.ps1: BU (DCLCRPCR)"}
        d = SF.win_stig_acl_decision(folder, before, fix_acl=False, check_mode=False)
        self.assertEqual(d["action"], "refuse")
        self.assertFalse(d["run_as_system"])
        self.assertFalse(d["fix_attempted"])
        self.assertFalse(d["acl_fixed"])
        self.assertEqual(d["acl_fix"]["status"], "refused")
        self.assertIn("not run as SYSTEM", d["why"])
        self.assertIn("win_check_stig_evaluate_fix_acl is false", d["acl_fix"]["changed"])

    def test_still_unsafe_after_fix_refuses(self):
        folder = r"C:\ProgramData\Evaluate-STIG"
        before = {"safe": False, "inside": r"C:\ProgramData\Evaluate-STIG\Evaluate-STIG.ps1: BU (DCLCRPCR)",
                  "above": "", "reparse": "", "error": "", "summary": r"C:\ProgramData\Evaluate-STIG\Evaluate-STIG.ps1: BU (DCLCRPCR)"}
        after = {"safe": False, "inside": r"C:\ProgramData\Evaluate-STIG\locked.ps1: AU (0x1301bf)",
                 "above": "", "reparse": "", "error": "", "summary": r"C:\ProgramData\Evaluate-STIG\locked.ps1: AU (0x1301bf)"}
        d = SF.win_stig_acl_decision(folder, before, fix_acl=True, check_mode=False, after_safety=after)
        self.assertEqual(d["action"], "refuse")
        self.assertFalse(d["run_as_system"])
        self.assertTrue(d["fix_attempted"])
        self.assertFalse(d["acl_fixed"])
        self.assertEqual(d["acl_fix"]["status"], "failed")
        self.assertIn("still unsafe after fixing", d["why"])
        self.assertIn("AU (0x1301bf)", d["acl_fix"]["still_wrong"])

    def test_parent_folder_and_reparse_never_touched(self):
        folder = r"C:\Shared\Evaluate-STIG"
        parent_bad = {"safe": False, "inside": "", "above": r"C:\Shared: BU (0x1301ff)",
                      "reparse": "", "error": "", "summary": r"C:\Shared: BU (0x1301ff)"}
        for check_mode in (False, True):
            d = SF.win_stig_acl_decision(folder, parent_bad, fix_acl=True, check_mode=check_mode)
            self.assertEqual(d["action"], "refuse")
            self.assertFalse(d["fix_attempted"])
            self.assertFalse(d["run_as_system"])
        reparse_bad = {"safe": False, "inside": "", "above": "", "reparse": folder,
                       "error": "", "summary": folder + ": symbolic link or junction (not modified)"}
        d2 = SF.win_stig_acl_decision(folder, reparse_bad, fix_acl=True, check_mode=False)
        self.assertEqual(d2["action"], "refuse")
        self.assertFalse(d2["fix_attempted"])
        self.assertFalse(d2["run_as_system"])

    def test_recheck_and_web_sections_include_acl_and_older_copies(self):
        sm = {"status": "found", "collection": "Windows Servers", "asset": "win04", "revision": "V2R4",
              "benchmark": "Windows_Server_2022_STIG",
              "rules": {"SV-254238": {"v": "V-254238", "result": "fail", "status": "submitted", "severity": "high", "title": "T"}}}
        scan = {"scanned": False, "platform": "windows", "why": r"would fix the permissions of C:\ProgramData\Evaluate-STIG",
                "acl_fix": {"status": "would_fix", "folder": r"C:\ProgramData\Evaluate-STIG",
                            "wrong": r"C:\ProgramData\Evaluate-STIG: BU (DCLCRPCR)",
                            "changed": r"would fix the permissions of C:\ProgramData\Evaluate-STIG"},
                "older_copies": [{"path": r"C:\Admin\Evaluate-STIG-Q3-2023", "version": "1.2307.0",
                                  "note": r"older copy at C:\Admin\Evaluate-STIG-Q3-2023 (1.2307.0) - not used; remove it"}]}
        res = SF.stig_recheck(sm, [scan], host="win04.example.mil")
        email_secs = SF.stig_recheck_sections(res)
        web_secs = SF.stig_recheck_web_sections(res)
        for secs in (email_secs, web_secs):
            titles = [s["title"] for s in secs]
            self.assertIn("Evaluate-STIG folder permissions", titles)
            self.assertIn("Evaluate-STIG - older copies found (not used)", titles)
        lines = SF.stig_recheck_lines(res[0])
        self.assertTrue(any("older copy at" in ln for ln in lines), lines)


class WinStigScriptAndTasksContract(unittest.TestCase):
    """PowerShell-free verification of win_stig.ps1, role defaults/tasks, and AAP catalog supports lines."""

    def _read(self, rel):
        with open(os.path.join(REPO, rel), encoding="utf-8") as fh:
            return fh.read()

    def test_defaults_and_script_sids_and_guards(self):
        defaults = yaml.safe_load(self._read("roles/win_check_stig/defaults/main.yml"))
        self.assertIs(defaults["win_check_stig_evaluate_fix_acl"], True)
        ps = self._read("roles/win_check_stig/files/win_stig.ps1")
        for token in (
            "*S-1-5-32-544", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F", "*S-1-5-32-545:(OI)(CI)RX",
            "/setowner", "/inheritance:r", "/grant:r", "/reset", "/L",
            "Test-SafeToFixFolder", "ReparsePoint", "Repair-EvaluateAcl", "Get-FolderSafety",
            "would fix the permissions of ", "older copy at ",
            "Get-Setting 'fix_acl' $true", "Get-Setting 'check_mode' $false",
        ):
            self.assertIn(token, ps)

    def test_all_windows_stig_tasks_wire_fix_acl_and_check_mode(self):
        for rel in ("roles/win_check_stig/tasks/main.yml",
                    "roles/win_check_stig/tasks/full_scan.yml",
                    "roles/win_check_stig/tasks/recheck.yml"):
            txt = self._read(rel)
            self.assertIn("'fix_acl': win_check_stig_evaluate_fix_acl | bool", txt, rel)
            self.assertIn("'check_mode': ansible_check_mode | bool", txt, rel)
            self.assertIn('"acl_fixed":true', txt, rel)
        self.assertIn("'acl_fix'", self._read("roles/check_stig/tasks/windows.yml"))
        self.assertIn("'older_copies'", self._read("roles/check_stig/tasks/windows.yml"))
        self.assertIn("stig_evaluate_sections", self._read("roles/check_stig/tasks/full_plan.yml"))
        self.assertIn("'fix_acl': false", self._read("roles/check_stig/tasks/answer_keys.yml"))

    def test_catalog_supports_lines_updated(self):
        want = "changes only the permissions of the Evaluate-STIG folder when win_check_stig_evaluate_fix_acl is true"
        descs = yaml.safe_load(self._read("aap/job_descriptions.yml"))
        for name in ("Windows STIG drift report", "Windows STIG recheck",
                     "STIG - full scan - Windows check", "STIG - drift scan - Windows check",
                     "Windows STIG - recheck one finding"):
            sup = descs["templates"][name]["supports"]
            self.assertIn(want, sup, name)
            self.assertLessEqual(len(sup), 160, name)
        cat = yaml.safe_load(self._read("aap/job_templates.yml"))
        by_name = {t["name"]: t for t in cat["job_templates"]}
        for name in ("Windows STIG drift report", "Windows STIG recheck",
                     "STIG - full scan - Windows check", "STIG - drift scan - Windows check",
                     "Windows STIG - recheck one finding"):
            self.assertIn(want, by_name[name]["description"]["supports"], name)


@unittest.skipUnless(shutil.which("pwsh"), "no pwsh here")
class FullScanFolder(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.temp = os.path.join(self.d, "temp")
        os.makedirs(self.temp)
        es = os.path.join(self.d, "es", "Evaluate-STIG")
        os.makedirs(es)
        shutil.copy(FAKE, es)
        r = lambda sv, st: {"sv": sv, "v": "V-" + sv[3:], "stigid": "WN22-00-" + sv[3:], "sev": "medium", "title": sv, "status": st, "details": ""}
        with open(os.path.join(es, "spec.json"), "w") as f:
            json.dump({"host": "WIN01", "exit": 0, "checklists": [
                {"file": "WIN01_WinServer2022_V2R4", "stig_id": "Windows_Server_2022_STIG", "display_name": "Microsoft Windows Server 2022",
                 "version": "2", "release": "Release: 4 Benchmark Date: 02 Jul 2026", "rules": [r("SV-254238", "pass"), r("SV-254239", "fail")]},
                {"file": "WIN01_MSEdge_V2R2", "stig_id": "MS_Edge_STIG", "display_name": "Microsoft Edge", "version": "2",
                 "release": "Release: 2 Benchmark Date: 02 Jul 2026", "rules": [r("SV-235719", "fail")]}]}, f)
        self.es = es

    def run_ps(self, cfg):
        env = dict(os.environ, SITE_CHECK_CONFIG=json.dumps(cfg), TEMP=self.temp, TMPDIR=self.temp, ProgramData=os.path.join(self.d, "pd"))
        p = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-File", WIN], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, env=env, timeout=300, cwd=self.d)
        line = [x for x in p.stdout.decode().splitlines() if x.startswith("###SITE-JSON### ")]
        self.assertTrue(line, p.stdout.decode()[-2000:] + p.stderr.decode()[-2000:])
        return json.loads(line[-1][len("###SITE-JSON### "):])["facts"]

    def test_copy_to_auto_then_remove(self):
        facts = self.run_ps({"evaluate": self.es, "run_as": "direct", "dir": os.path.join(self.d, "kept"), "save": False,
                             "timeout": 120, "vulns": [], "history": False, "copy_to": "auto"})
        self.assertTrue(facts["scanned"], facts)
        folder = facts["copy_dir"]
        self.assertEqual(os.path.dirname(folder), self.temp)
        self.assertTrue(os.path.basename(folder).startswith("site-stig-full-"))
        copied = sorted(s["copied"] for s in facts["scans"])
        self.assertEqual(len(copied), 2, facts["scans"])
        for c in copied:
            self.assertEqual(os.path.dirname(c), folder)
            self.assertTrue(os.path.isfile(c), c)
        self.assertFalse(os.path.exists(os.path.join(self.d, "kept")))          # a dry run (save false): nothing kept beside it
        self.assertRegex(facts["copy_token"], "^[0-9a-f]{32}$")
        kept = self.run_ps({"remove": folder})                                          # no owner mark given: left
        self.assertFalse(kept["removed"], kept)
        kept = self.run_ps({"remove": folder, "remove_token": "0" * 32})                # another run's mark: left
        self.assertFalse(kept["removed"], kept)
        self.assertTrue(os.path.isdir(folder))
        gone = self.run_ps({"remove": folder, "remove_token": facts["copy_token"]})
        self.assertTrue(gone["removed"], gone)
        self.assertFalse(os.path.exists(folder))

    def test_remove_only_its_own_folder(self):
        """Codex (1.83.0): never a file of that name, a folder elsewhere, another name, or a link to a folder."""
        hexname = "site-stig-full-" + "0f" * 16
        target = os.path.join(self.d, "keep-target")
        os.makedirs(target)
        open(os.path.join(target, "precious.txt"), "w").close()
        notes = os.path.join(self.temp, "site-stig-full-notes.txt")
        open(notes, "w").close()
        cases = [os.path.join(self.temp, "keep-me"), os.path.join(self.d, hexname), os.path.join(self.temp, "site-stig-full-abc"), notes]
        for p in cases[:3]:
            os.makedirs(p)
        cases.append(os.path.join(self.temp, "site-stig-full-" + "2d" * 16))      # right name, right place, no owner mark
        os.makedirs(cases[-1])
        link = os.path.join(self.temp, "site-stig-full-" + "1e" * 16)
        os.symlink(target, link)
        for p in cases + [link]:
            with self.subTest(path=p):
                facts = self.run_ps({"remove": p, "remove_token": "ab" * 16})
                self.assertFalse(facts["removed"], facts)
                self.assertIn("is not a folder of the STIG full scan", facts["why"])
                self.assertTrue(os.path.lexists(p))
        self.assertTrue(os.path.isfile(os.path.join(target, "precious.txt")))


@unittest.skipUnless(shutil.which("pwsh"), "no pwsh here")
class WinStigAclAndVersionPwsh(unittest.TestCase):
    """Live pwsh execution of roles/win_check_stig/files/win_stig.ps1 with stubbed Get-Acl & icacls.exe."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.drives = os.path.join(self.d, "drives")
        os.makedirs(self.drives)
        self.harness = os.path.join(self.d, "harness.ps1")
        with open(self.harness, "w", encoding="utf-8") as fh:
            fh.write(
                "param([string] $Script)\n"
                "$global:aclState = @{}\n"
                "if ($env:SA_TEST_ACL) {\n"
                "    foreach ($p in @((ConvertFrom-Json -InputObject $env:SA_TEST_ACL).PSObject.Properties)) {\n"
                "        $global:aclState[$p.Name] = [string]$p.Value\n"
                "    }\n"
                "}\n"
                "$global:icaclsCalls = @()\n"
                "$global:fixSucceeds = ($env:SA_FIX_SUCCEEDS -eq '1')\n"
                "function Get-Acl {\n"
                "    param([string] $LiteralPath, [string] $Path)\n"
                "    $p = if ($LiteralPath) { $LiteralPath } else { $Path }\n"
                "    $s = 'O:BAG:SYD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)'\n"
                "    if ($global:aclState.ContainsKey($p)) { $s = $global:aclState[$p] }\n"
                "    return [pscustomobject]@{ Sddl = $s }\n"
                "}\n"
                "function icacls.exe {\n"
                "    $a = @($args | ForEach-Object { [string]$_ })\n"
                "    $global:icaclsCalls += ,@($a)\n"
                "    if ($global:fixSucceeds -and $a.Count -ge 2) {\n"
                "        $target = $a[0]\n"
                "        if ($a -contains '/inheritance:r' -or $a -contains '/reset') {\n"
                "            $clean = 'O:BAG:SYD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)'\n"
                "            $global:aclState[$target] = $clean\n"
                "            if ($a -contains '/T') {\n"
                "                foreach ($k in @($global:aclState.Keys)) {\n"
                "                    if ($k -eq $target -or $k.StartsWith($target + '/') -or $k.StartsWith($target + '\\')) {\n"
                "                        $global:aclState[$k] = $clean\n"
                "                    }\n"
                "                }\n"
                "            }\n"
                "        }\n"
                "    }\n"
                "    $global:LASTEXITCODE = 0\n"
                "    'processed'\n"
                "}\n"
                "function whoami.exe { $global:LASTEXITCODE = 0; '\"host01\\svc_aap\",\"S-1-5-21-1-2-3-1500\"' }\n"
                "& $Script\n"
                "'###ICACLS### ' + (ConvertTo-Json -InputObject @($global:icaclsCalls) -Depth 4 -Compress)\n"
            )

    def _make_copy(self, name, version):
        folder = os.path.join(self.drives, name)
        os.makedirs(folder, exist_ok=True)
        with open(FAKE, encoding="utf-8") as fh:
            body = fh.read()
        header = ("# # Version:     %s\n" % version) if version else ""
        with open(os.path.join(folder, "Evaluate-STIG.ps1"), "w", encoding="utf-8") as fh:
            fh.write(header + body)
        r = lambda sv, st: {"sv": sv, "v": "V-" + sv[3:], "stigid": "WN22-00-" + sv[3:], "sev": "medium", "title": sv, "status": st, "details": ""}
        with open(os.path.join(folder, "spec.json"), "w", encoding="utf-8") as fh:
            json.dump({"host": "WIN01", "exit": 0, "checklists": [
                {"file": "WIN01_WinServer2022_V2R4", "stig_id": "Windows_Server_2022_STIG",
                 "display_name": "Microsoft Windows Server 2022", "version": "2",
                 "release": "Release: 4 Benchmark Date: 02 Jul 2026", "rules": [r("SV-254238", "pass")]}]}, fh)
        return folder

    def _run(self, cfg, acl_map, fix_succeeds=True):
        env = dict(os.environ, SITE_CHECK_CONFIG=json.dumps(cfg), SA_TEST_ACL=json.dumps(acl_map),
                   SA_FIX_SUCCEEDS="1" if fix_succeeds else "0", TEMP=self.d, TMPDIR=self.d)
        p = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-File", self.harness, "-Script", WIN],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=120, cwd=self.d)
        lines = p.stdout.decode().splitlines()
        res_line = [x for x in lines if x.startswith("###SITE-JSON### ")]
        ic_line = [x for x in lines if x.startswith("###ICACLS### ")]
        self.assertTrue(res_line, p.stdout.decode()[-1500:] + p.stderr.decode()[-1500:])
        facts = json.loads(res_line[-1][len("###SITE-JSON### "):])["facts"]
        icacls = json.loads(ic_line[-1][len("###ICACLS### "):]) if ic_line else []
        return facts, icacls

    def test_live_unsafe_folder_fixed_and_older_copy_listed(self):
        old_dir = self._make_copy("Evaluate-STIG-Q3-2023", "1.2307.0")
        new_dir = self._make_copy("Evaluate-STIG", "1.2604.0")
        unsafe = "O:BAG:SYD:AI(A;OICIID;FA;;;SY)(A;OICIID;FA;;;BA)(A;OICIID;DCLCRPCR;;;BU)"
        acl = {new_dir: unsafe, os.path.join(new_dir, "Evaluate-STIG.ps1"): unsafe}
        facts, icacls = self._run({"evaluate": "", "search": [self.drives], "run_as": "direct", "save": False,
                                   "fix_acl": True, "check_mode": False, "dir": os.path.join(self.d, "k")}, acl, fix_succeeds=True)
        self.assertTrue(facts["scanned"], facts)
        self.assertEqual(facts["evaluate"], os.path.join(new_dir, "Evaluate-STIG.ps1"))
        self.assertEqual(facts["evaluate_version"], "1.2604.0")
        self.assertTrue(facts["acl_fixed"])
        self.assertEqual(facts["acl_fix"]["status"], "fixed")
        self.assertIn("BU (DCLCRPCR)", facts["acl_fix"]["wrong"])
        self.assertEqual(len(facts["older_copies"]), 1)
        self.assertEqual(facts["older_copies"][0]["note"], "older copy at %s (1.2307.0) - not used; remove it" % old_dir)
        self.assertTrue(os.path.isdir(old_dir))
        # icacls only touched new_dir and its direct children, never old_dir or parent
        self.assertTrue(icacls)
        for call in icacls:
            self.assertTrue(call[0] == new_dir or call[0].startswith(new_dir + os.sep), call)
        self.assertTrue(any("/setowner" in c and "*S-1-5-32-544" in c for c in icacls), icacls)
        self.assertTrue(any("/inheritance:r" in c and "*S-1-5-18:(OI)(CI)F" in c and "*S-1-5-32-545:(OI)(CI)RX" in c for c in icacls), icacls)

    def test_live_check_mode_reports_only(self):
        new_dir = self._make_copy("Evaluate-STIG", "1.2604.0")
        unsafe = "O:BAG:SYD:AI(A;OICIID;FA;;;SY)(A;OICIID;FA;;;BA)(A;OICIID;DCLCRPCR;;;BU)"
        facts, icacls = self._run({"evaluate": "", "search": [self.drives], "run_as": "direct", "save": False,
                                   "fix_acl": True, "check_mode": True, "dir": os.path.join(self.d, "k")}, {new_dir: unsafe})
        self.assertFalse(facts["scanned"])
        self.assertFalse(facts["acl_fixed"])
        self.assertEqual(facts["acl_fix"]["status"], "would_fix")
        self.assertIn("would fix the permissions of " + new_dir, facts["why"])
        self.assertEqual(icacls, [])

    def test_live_fix_acl_false_refuses(self):
        new_dir = self._make_copy("Evaluate-STIG", "1.2604.0")
        unsafe = "O:BAG:SYD:AI(A;OICIID;FA;;;SY)(A;OICIID;FA;;;BA)(A;OICIID;DCLCRPCR;;;BU)"
        facts, icacls = self._run({"evaluate": "", "search": [self.drives], "run_as": "direct", "save": False,
                                   "fix_acl": False, "check_mode": False, "dir": os.path.join(self.d, "k")}, {new_dir: unsafe})
        self.assertFalse(facts["scanned"])
        self.assertEqual(facts["acl_fix"]["status"], "refused")
        self.assertIn("not run as SYSTEM", facts["why"])
        self.assertEqual(icacls, [])

    def test_live_still_unsafe_after_fix_refuses(self):
        new_dir = self._make_copy("Evaluate-STIG", "1.2604.0")
        unsafe = "O:BAG:SYD:AI(A;OICIID;FA;;;SY)(A;OICIID;FA;;;BA)(A;OICIID;DCLCRPCR;;;BU)"
        facts, icacls = self._run({"evaluate": "", "search": [self.drives], "run_as": "direct", "save": False,
                                   "fix_acl": True, "check_mode": False, "dir": os.path.join(self.d, "k")},
                                  {new_dir: unsafe}, fix_succeeds=False)
        self.assertFalse(facts["scanned"])
        self.assertFalse(facts["acl_fixed"])
        self.assertEqual(facts["acl_fix"]["status"], "failed")
        self.assertIn("still unsafe after fixing", facts["why"])
        self.assertTrue(icacls)

    def test_live_unsafe_parent_never_calls_icacls(self):
        self._make_copy("Evaluate-STIG", "1.2604.0")
        parent_unsafe = "O:BAG:SYD:AI(A;OICI;FA;;;BA)(A;OICI;0x1301ff;;;BU)"
        facts, icacls = self._run({"evaluate": "", "search": [self.drives], "run_as": "direct", "save": False,
                                   "fix_acl": True, "check_mode": False, "dir": os.path.join(self.d, "k")},
                                  {self.drives: parent_unsafe}, fix_succeeds=True)
        self.assertFalse(facts["scanned"])
        self.assertEqual(facts["acl_fix"]["status"], "refused")
        self.assertEqual(icacls, [])


if __name__ == "__main__":
    unittest.main()
