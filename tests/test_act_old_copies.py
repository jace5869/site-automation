#!/usr/bin/env python3
"""Old copies of ACT (1.53.0): roles/site_act/library/site_act_old_copies.py in a temporary folder - missing, our link,
a link into the install folder, a link elsewhere, an old file, something else; link (the backup, its name and mode),
delete, report, check mode; the installed ACT not there, python3 too old; the users' saved models (reported, never the
key; rewritten only with site_act_fix_user_model, mode kept; not JSON). Every playbook and role that can run ACT on a
host reaches roles/site_act/tasks/old_copies.yml (ACT on or off); the ones that run ACT only on the AAP side are listed.
python3 tests/test_act_old_copies.py"""
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "roles", "site_act", "library"))
import site_act_old_copies as m  # noqa: E402

KEY = "sk-made-up-0123456789abcdef"
NOW = "20261113T120000Z"
OLD = '#!/usr/bin/env python3\nACT_VERSION = "0.4.2"  # old\nprint("old act")\n'
NEW = '#!/usr/bin/env python3\nACT_VERSION = "0.6.25"\nprint("new act")\n'


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.opt = os.path.join(self.d, "opt", "act")
        self.bin = os.path.join(self.d, "usr", "local", "bin")
        os.makedirs(self.opt)
        os.makedirs(self.bin)
        self.target = os.path.join(self.opt, "act")
        self.write(self.target, NEW, 0o755)
        self.act = os.path.join(self.bin, "act")
        self.home = os.path.join(self.d, "home")
        os.makedirs(self.home)

    def write(self, path, text, mode=0o644):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)

    def params(self, **kw):
        p = {"paths": [self.act], "action": "link", "target": self.target, "backup_dir": os.path.join(self.opt, "old"),
             "job_model": "gemini-4-argon-withtools", "fix_user_model": False,
             "homes": [os.path.join(self.home, "*")], "apply": True, "installing": False}
        p.update(kw)
        return p

    def run_it(self, check=False, py=(True, ""), **kw):
        r = m.run(self.params(**kw), check, now=NOW, python_check=lambda: py)
        self.assertNotIn(KEY, json.dumps(r))                                    # never the key
        return r


class Copies(Base):
    def check_installed_path(self, path, **kw):
        r = self.run_it(paths=[path], **kw)
        self.assertFalse(r["changed"])
        self.assertEqual(r["lines"], [
            "%s is the installed ACT: left as it is - take it out of site_act_old_bins." % path])
        self.assertFalse(os.path.lexists(self.params()["backup_dir"]))
        for name in (path, self.target):
            self.assertTrue(stat.S_ISREG(os.lstat(name).st_mode))
            self.assertEqual(text(name), NEW)
        self.assertEqual(self.run_it(paths=[path], **kw), r)

    def test_installed_path_link(self):
        self.check_installed_path(self.target)

    def test_installed_path_delete(self):
        self.check_installed_path(self.target, action="delete")

    def test_installed_path_install_on(self):
        self.check_installed_path(self.target, install=True)

    def test_installed_path_check_mode(self):
        for install in (False, True):
            with self.subTest(install=install):
                self.check_installed_path(self.target, install=install, check=True)

    def test_path_not_written_in_full_is_left_alone(self):
        # "sub/../act" reads as the installed ACT but names a file in another folder: neither is touched.
        other = os.path.join(self.d, "other-bin")
        os.makedirs(other)
        self.write(os.path.join(self.d, "act"), OLD, 0o755)
        os.symlink(other, os.path.join(self.opt, "sub"))
        for path in (os.path.join(self.opt, "sub", "..", "act"), os.path.join(self.opt, ".", "act"),
                     self.opt + os.sep + os.sep + "act", self.target + os.sep, os.sep + self.target,
                     os.path.relpath(self.target)):
            for kw in ({}, {"action": "delete"}, {"install": True}, {"check": True}, {"install": True, "check": True}):
                with self.subTest(path=path, **kw):
                    r = self.run_it(paths=[path], **kw)
                    self.assertFalse(r["changed"])
                    self.assertEqual(r["lines"], [
                        "SA-ACT-02: %s left alone - write the full path, without '.', '..' or extra slashes." % path])
                    self.assertEqual((text(self.target), text(os.path.join(self.d, "act"))), (NEW, OLD))
                    self.assertTrue(stat.S_ISREG(os.lstat(self.target).st_mode))
                    self.assertFalse(os.path.lexists(self.params()["backup_dir"]))

    def test_same_place(self):
        link = os.path.join(self.d, "mnt")
        os.symlink(self.opt, link)
        os.link(self.target, self.act)
        os.link(self.target, os.path.join(self.opt, "act2"))
        # Without link resolving, the folder reached another way is still seen as the same folder.
        with patch.object(m.os.path, "realpath", os.path.abspath):
            self.assertTrue(m.same_place(os.path.join(link, "act"), self.target))
            self.assertFalse(m.same_place(os.path.join(link, "act2"), self.target))      # another name: a hard link
            self.assertFalse(m.same_place(self.act, self.target))                        # another folder: a hard link
            self.assertFalse(m.same_place(os.path.join(self.d, "none", "act"), self.target))
        self.assertTrue(m.same_place(os.path.join(link, "act"), self.target))

    def mounted(self, src, dst, body, params):
        """Runs body (it sees m, p and NOW) with src also mounted at dst; returns what it puts in out."""
        code = ("import json, subprocess, sys\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "import site_act_old_copies as m\n"
                "p, NOW, out = json.loads(sys.argv[2]), sys.argv[5], []\n"
                "try:\n"
                "    bad = subprocess.run(['mount', '--bind', sys.argv[3], sys.argv[4]]).returncode\n"
                "except OSError:\n"
                "    bad = 1\n"
                "if bad:\n"
                "    sys.exit(77)\n" + body + "print(json.dumps(out))\n")
        try:
            done = subprocess.run(["unshare", "-rm", sys.executable, "-c", code, os.path.dirname(m.__file__),
                                   json.dumps(params), src, dst, NOW],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
        except OSError:
            self.skipTest("no unshare here")
        if done.returncode == 77 or (done.returncode and done.stderr.startswith("unshare:")):
            self.skipTest("no own mounts here")
        self.assertEqual(done.returncode, 0, done.stderr[-400:])
        return json.loads(done.stdout)

    def test_installed_path_through_a_second_mount(self):
        # The install folder mounted a second time: the path under it is the installed ACT, not an old copy.
        mnt = os.path.join(self.d, "mnt", "act")
        os.makedirs(mnt)
        listed = os.path.join(mnt, "act")
        body = ("for check in (True, False):\n"
                "    out.append(m.run(p, check, now=NOW, python_check=lambda: (True, '')))\n")
        for kw in ({}, {"action": "delete"}):
            with self.subTest(**kw):
                line = "%s is the installed ACT: left as it is - take it out of site_act_old_bins." % listed
                for r in self.mounted(self.opt, mnt, body, self.params(paths=[listed], **kw)):
                    self.assertFalse(r["changed"])
                    self.assertEqual(r["lines"], [line])
                self.assertTrue(stat.S_ISREG(os.lstat(self.target).st_mode))
                self.assertEqual(text(self.target), NEW)
                self.assertFalse(os.path.lexists(self.params()["backup_dir"]))

    def test_second_mount_on_a_path_folder_is_not_another_act(self):
        # ... and it is not named as "another act" when that mount sits on a folder of the PATH.
        folder = os.path.join(self.d, "usr", "local", "bin")
        other = os.path.join(self.d, "usr", "bin", "act")
        self.write(other, OLD, 0o755)
        body = ("m.ACT_DIRS = (%r, %r)\n"
                "out.extend(m.other_copies(p, []))\n" % (folder, os.path.dirname(other)))
        found = self.mounted(self.opt, folder, body, self.params(paths=[]))
        self.assertEqual([x["path"] for x in found], [other])

    def test_hard_link_to_the_installed_act_is_an_old_copy(self):
        # Another name for the same file is not the install path: it becomes our link, the installed ACT stays a file.
        os.link(self.target, self.act)
        would = self.run_it(check=True)
        r = self.run_it()
        self.assertEqual([c["action"] for c in would["copies"]], [c["action"] for c in r["copies"]])
        self.assertEqual(r["copies"][0]["action"], "link")
        self.assertTrue(stat.S_ISREG(os.lstat(self.target).st_mode))
        self.assertEqual(text(self.target), NEW)
        self.assertEqual(os.readlink(self.act), self.target)

    def test_missing(self):
        r = self.run_it()
        self.assertEqual((r["copies"], r["lines"], r["changed"]), ([], [], False))

    def test_our_link(self):
        os.symlink(self.target, self.act)
        r = self.run_it()
        self.assertEqual(r["copies"][0]["kind"], "ours")
        self.assertEqual((r["lines"], r["changed"]), ([], False))
        self.assertEqual(os.readlink(self.act), self.target)

    def test_a_link_into_the_install_folder_stays(self):
        self.write(os.path.join(self.opt, "act-0.6.20"), NEW, 0o755)
        os.symlink(os.path.join(self.opt, "act-0.6.20"), self.act)
        r = self.run_it()
        self.assertEqual((r["copies"][0]["kind"], r["changed"], r["lines"]), ("ours", False, []))

    def test_an_old_file_is_linked_and_kept(self):
        self.write(self.act, OLD, 0o755)
        r = self.run_it()
        self.assertTrue(r["changed"])
        self.assertEqual(os.readlink(self.act), self.target)
        backups = os.listdir(os.path.join(self.opt, "old"))
        self.assertEqual(len(backups), 1)
        self.assertRegex(backups[0], r"^act\.%s\.[0-9a-f]{8}$" % NOW)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.opt, "old")).st_mode), 0o700)
        with open(os.path.join(self.opt, "old", backups[0])) as f:
            self.assertEqual(f.read(), OLD)
        self.assertIn("was an old copy (ACT 0.4.2): linked to %s (ACT 0.6.25), the old one kept at" % self.target,
                      r["lines"][0])
        # a second run: our link now, nothing more
        r = self.run_it()
        self.assertEqual((r["changed"], r["lines"]), (False, []))

    def test_a_link_elsewhere(self):
        other = os.path.join(self.d, "srv", "act")
        self.write(other, OLD, 0o755)
        os.symlink(other, self.act)
        r = self.run_it()
        self.assertEqual(os.readlink(self.act), self.target)
        kept = os.path.join(self.opt, "old", os.listdir(os.path.join(self.opt, "old"))[0])
        self.assertEqual(os.readlink(kept), other)                              # kept as the link it was
        self.assertIn("was a link to %s (ACT 0.4.2): linked to" % other, r["lines"][0])
        self.assertTrue(os.path.exists(other))                                  # the file it pointed to stays

    def test_check_mode_changes_nothing(self):
        self.write(self.act, OLD, 0o755)
        r = self.run_it(check=True)
        self.assertFalse(r["changed"])
        self.assertFalse(os.path.islink(self.act))
        self.assertFalse(os.path.exists(os.path.join(self.opt, "old")))
        self.assertIn("would be linked to %s (ACT 0.6.25)" % self.target, r["lines"][0])
        r = self.run_it(apply=False)                                            # the look before a run, the same
        self.assertFalse(os.path.islink(self.act))

    def test_delete(self):
        self.write(self.act, OLD, 0o755)
        r = self.run_it(action="delete")
        self.assertFalse(os.path.lexists(self.act))
        self.assertEqual(len(os.listdir(os.path.join(self.opt, "old"))), 1)
        self.assertIn("deleted, the old one kept at", r["lines"][0])

    def test_report(self):
        self.write(self.act, OLD, 0o755)
        r = self.run_it(action="report")
        self.assertFalse(r["changed"])
        self.assertFalse(os.path.islink(self.act))
        self.assertIn("was an old copy (ACT 0.4.2): left as it is (site_act_old_bin: report).", r["lines"][0])

    def test_not_a_file(self):
        os.makedirs(self.act)
        r = self.run_it()
        self.assertTrue(os.path.isdir(self.act))
        self.assertIn("not a file or a link", r["lines"][0])

    def test_the_installed_act_missing(self):
        os.unlink(self.target)
        self.write(self.act, OLD, 0o755)
        r = self.run_it()
        self.assertFalse(os.path.islink(self.act))
        self.assertIn("the installed ACT (%s) is not there: not linked" % self.target, r["lines"][0])
        # in Check, with the install to come: what the run would do
        r = self.run_it(check=True, installing=True)
        self.assertIn("would be linked", r["lines"][0])
        # a real run never links to an ACT that is not there, whatever it was told
        r = self.run_it(installing=True)
        self.assertFalse(os.path.islink(self.act))

    def test_python_too_old(self):
        self.write(self.act, OLD, 0o755)
        r = self.run_it(py=(False, "python3 here is 3.5: not linked, as typing act would fail"))
        self.assertFalse(os.path.islink(self.act))
        self.assertIn("python3 here is 3.5", r["lines"][0])
        r = self.run_it(action="delete", py=(False, "x"))                     # delete does not run it
        self.assertFalse(os.path.lexists(self.act))

    def test_python3_ok_reads_this_python(self):
        ok, why = m.python3_ok()
        self.assertEqual(ok, sys.version_info >= (3, 8), why)


class Users(Base):
    def config(self, user, model, mode=0o600):
        cfg = os.path.join(self.home, user, ".config", "act", "config.json")
        self.write(cfg, json.dumps({"provider": "genai", "genai": {"key": KEY, "model": model, "url": "https://x"}},
                                   indent=4), mode)
        return cfg

    def test_reported_never_the_key(self):
        cfg = self.config("jdoe", "gemini-4-argon")
        before = open(cfg).read()
        r = self.run_it()
        self.assertEqual(r["lines"], ["user %s's saved model is gemini-4-argon: `act` uses it when typed; "
                                      "the jobs pass their own." % m.user_of(os.path.join(self.home, "jdoe"),
                                                                             os.stat(cfg))])
        self.assertEqual(open(cfg).read(), before)                              # never written
        self.assertFalse(r["changed"])

    def test_the_jobs_model_or_none_is_quiet(self):
        self.config("a", "gemini-4-argon-withtools")
        self.config("b", "")
        self.assertEqual(self.run_it()["lines"], [])

    def test_fixed_only_when_asked(self):
        cfg = self.config("jdoe", "gemini-4-argon", 0o640)
        r = self.run_it(check=True, fix_user_model=True)
        self.assertIn("it would be set to gemini-4-argon-withtools", r["lines"][0])
        self.assertIn('"gemini-4-argon"', open(cfg).read())
        r = self.run_it(fix_user_model=True)
        self.assertTrue(r["changed"])
        data = json.load(open(cfg))
        self.assertEqual(data, {"provider": "genai", "genai": {"key": KEY, "model": "gemini-4-argon-withtools",
                                                                "url": "https://x"}})   # only that key
        self.assertEqual(stat.S_IMODE(os.stat(cfg).st_mode), 0o640)
        bak = cfg + "." + NOW + ".bak"
        self.assertEqual(json.load(open(bak))["genai"]["model"], "gemini-4-argon")
        self.assertEqual(stat.S_IMODE(os.stat(bak).st_mode), 0o640)

    def test_not_json(self):
        cfg = os.path.join(self.home, "x", ".config", "act", "config.json")
        self.write(cfg, "{ key: " + KEY)
        r = self.run_it()
        self.assertIn("are not JSON: not read", r["lines"][0])


class Update(Base):
    """1.70.1: the installed ACT is older than the jobs' one - kept in old/, the new one in its place."""
    JOBS = '#!/usr/bin/env python3\nACT_VERSION = "0.6.27"\nprint("jobs act")\n'

    def setUp(self):
        super().setUp()
        self.staged = os.path.join(self.opt, ".act.new")
        self.write(self.staged, self.JOBS, 0o600)
        self.sha = m.sha256(self.staged)

    def up(self, check=False, **kw):
        kw.setdefault("staged", self.staged)
        return self.run_it(check=check, source_sha256=self.sha, source_version="0.6.27", **kw)

    def test_an_older_installed_act_is_updated_and_kept(self):
        r = self.up()
        self.assertTrue(r["changed"])
        self.assertEqual(open(self.target).read(), self.JOBS)
        self.assertEqual(stat.S_IMODE(os.stat(self.target).st_mode), 0o755)
        back = os.path.join(self.opt, "old")
        self.assertEqual(stat.S_IMODE(os.stat(back).st_mode), 0o700)
        names = os.listdir(back)
        self.assertEqual(len(names), 1)
        self.assertTrue(re.match(r"^act\.%s\.[0-9a-f]{8}$" % NOW, names[0]))
        self.assertEqual(open(os.path.join(back, names[0])).read(), NEW)
        self.assertIn("updated %s 0.6.25 -> 0.6.27, the old one kept at %s." % (self.target, os.path.join(back, names[0])),
                      r["lines"])
        self.assertFalse(os.path.exists(self.staged))

    def test_the_same_one_is_untouched(self):
        self.write(self.target, self.JOBS, 0o755)
        r = self.up()
        self.assertFalse(r["changed"])
        self.assertEqual(r["lines"], [])
        self.assertIsNone(r["update"])
        self.assertFalse(os.path.exists(os.path.join(self.opt, "old")))

    def test_the_same_version_but_another_file_is_updated(self):
        self.write(self.target, self.JOBS + "# edited\n", 0o755)
        r = self.up()
        self.assertTrue(r["changed"])
        self.assertIn("0.6.27 -> 0.6.27", " ".join(r["lines"]))

    def test_check_mode_only_says(self):
        r = self.up(check=True)
        self.assertFalse(r["changed"])
        self.assertEqual(open(self.target).read(), NEW)
        self.assertFalse(os.path.exists(os.path.join(self.opt, "old")))
        self.assertEqual(r["lines"], ["would update %s 0.6.25 -> 0.6.27 (the old one kept in %s)."
                                      % (self.target, os.path.join(self.opt, "old"))])

    def test_no_source_given_nothing_compared(self):
        r = self.run_it()
        self.assertFalse(r["changed"])
        self.assertEqual(open(self.target).read(), NEW)

    def test_the_update_comes_before_the_link(self):
        self.write(self.act, OLD, 0o755)
        r = self.up()
        self.assertEqual(os.readlink(self.act), self.target)
        self.assertEqual(open(self.target).read(), self.JOBS)
        self.assertEqual(len(os.listdir(os.path.join(self.opt, "old"))), 2)
        self.assertIn("(ACT 0.6.27)", " ".join(r["lines"]))

    def test_python_too_old_still_updates_and_says_the_installed_version(self):
        self.write(self.act, OLD, 0o755)
        r = self.up(py=(False, "python3 here is 3.5: not linked, as typing act would fail"))
        self.assertEqual(open(self.target).read(), self.JOBS)
        self.assertFalse(os.path.islink(self.act))
        self.assertTrue(any("not linked" in x and "the installed ACT is 0.6.27" in x for x in r["lines"]))

    def test_a_link_as_the_installed_one_is_left_alone(self):
        other = os.path.join(self.d, "elsewhere")
        self.write(other, OLD, 0o755)
        os.unlink(self.target)
        os.symlink(other, self.target)
        r = self.up()
        self.assertFalse(r["changed"])
        self.assertEqual(open(other).read(), OLD)

    def test_not_staged_does_nothing_and_says_so(self):
        os.unlink(self.staged)
        r = self.up()
        self.assertFalse(r["changed"])
        self.assertEqual(open(self.target).read(), NEW)
        self.assertIn("could not be updated", " ".join(r["lines"]))

    # --- sa-1701b: nothing written through a link, a backup never over a file, report mode says only
    def test_a_linked_backup_folder_is_refused(self):
        elsewhere = os.path.join(self.d, "elsewhere")
        os.makedirs(elsewhere, 0o755)
        os.symlink(elsewhere, os.path.join(self.opt, "old"))
        r = self.up()
        self.assertFalse(r["changed"])
        self.assertFalse(r["updating"])
        self.assertEqual(open(self.target).read(), NEW)
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertEqual(stat.S_IMODE(os.stat(elsewhere).st_mode), 0o755)       # never chmod-ed
        self.assertTrue(any("is a link: nothing was changed there" in x and "not updated" in x for x in r["lines"]))

    def test_a_linked_install_folder_is_refused(self):
        lnk = os.path.join(self.d, "optlink")
        os.symlink(self.opt, lnk)
        r = self.up(target=os.path.join(lnk, "act"), backup_dir=os.path.join(lnk, "old"))
        self.assertFalse(r["changed"])
        self.assertEqual(open(self.target).read(), NEW)
        self.assertFalse(os.path.exists(os.path.join(self.opt, "old")))
        self.assertTrue(any("is a link" in x for x in r["lines"]))

    def test_a_linked_backup_folder_stops_a_link_or_delete_too(self):
        elsewhere = os.path.join(self.d, "elsewhere")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(self.opt, "old"))
        self.write(self.act, OLD, 0o755)
        for action in ("link", "delete"):
            r = self.run_it(action=action)
            self.assertFalse(r["changed"])
            self.assertEqual(open(self.act).read(), OLD)
            self.assertEqual(os.listdir(elsewhere), [])
            self.assertTrue(any("is a link" in x for x in r["lines"]))

    def test_a_backup_name_that_is_taken_is_never_written_over(self):
        back = os.path.join(self.opt, "old")
        os.makedirs(back, 0o700)
        taken = os.path.join(back, "act.%s.%s" % (NOW, m.sha256(self.target)[:8]))
        os.symlink(self.target, taken)                        # a link to the installed ACT, as the review found
        r = self.up()
        self.assertTrue(r["changed"])
        self.assertTrue(os.path.islink(taken))                # untouched
        kept = r["update"]["backup"]
        self.assertEqual(kept, taken + ".1")
        self.assertEqual(open(kept).read(), NEW)               # the old one really is kept
        self.assertEqual(open(self.target).read(), self.JOBS)
        self.assertIn("kept at %s." % kept, " ".join(r["lines"]))

    def test_a_backup_that_differs_stops_the_update_and_fails(self):
        real = m.shutil.copyfileobj
        m.shutil.copyfileobj = lambda src, out, *a: out.write(b"garbage")
        self.addCleanup(setattr, m.shutil, "copyfileobj", real)
        with self.assertRaises(OSError) as c:
            self.up()
        self.assertIn("differs", str(c.exception))
        self.assertEqual(open(self.target).read(), NEW)
        self.assertEqual(os.listdir(os.path.join(self.opt, "old")), [])        # the bad copy is removed

    def test_report_mode_changes_and_stages_nothing(self):
        r = self.up(action="report")
        self.assertFalse(r["changed"])
        self.assertFalse(r["updating"])
        self.assertEqual(open(self.target).read(), NEW)
        self.assertFalse(os.path.exists(os.path.join(self.opt, "old")))
        self.assertIn("would update %s 0.6.25 -> 0.6.27 (report only)." % self.target, r["lines"])

    def test_report_mode_when_asked_to_only_look(self):
        r = self.up(apply=False, action="report")
        self.assertFalse(r["updating"])
        self.assertIn("(report only)", " ".join(r["lines"]))

    def test_check_mode_says_updating_so_the_task_stages(self):
        self.assertTrue(self.up(check=True)["updating"])

    def test_a_staged_file_that_is_not_the_jobs_one_is_refused(self):
        self.write(self.staged, "#!/bin/sh\necho other\n", 0o755)
        r = self.up()
        self.assertFalse(r["changed"])
        self.assertEqual(open(self.target).read(), NEW)

    def test_the_new_one_replaces_the_old_in_one_step_and_nothing_is_left(self):
        inode = os.stat(self.target).st_ino
        self.up()
        self.assertNotEqual(os.stat(self.target).st_ino, inode)               # replaced, not written in place
        self.assertEqual(sorted(os.listdir(self.opt)), ["act", "old"])         # no staged file, no temporary file

    # --- sa-1701c: the folders opened once; a swap for a link afterwards leads nowhere
    def _outside(self):
        out = os.path.join(self.d, "outside")
        os.makedirs(out, 0o755)
        return out

    def _swap_old_for_a_link(self, outside):
        """Move the real old folder away and put a link to outside in its place (as an attacker would)."""
        old = os.path.join(self.opt, "old")
        os.rename(old, old + ".real")
        os.symlink(outside, old)

    def test_a_folder_swapped_for_a_link_after_the_check_is_not_followed(self):
        outside = self._outside()
        real_unsafe = m.unsafe

        def swapping(target, backup_dir):
            r = real_unsafe(target, backup_dir)        # the check passes ...
            os.makedirs(backup_dir, 0o700, exist_ok=True)
            self._swap_old_for_a_link(outside)         # ... and then the folder is swapped
            return r
        m.unsafe = swapping
        self.addCleanup(setattr, m, "unsafe", real_unsafe)
        r = self.up()
        self.assertFalse(r["changed"])
        self.assertEqual(open(self.target).read(), NEW)
        self.assertEqual(os.listdir(outside), [])
        self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o755)
        self.assertTrue(any("link" in x and "not updated" in x for x in r["lines"]))

    def test_a_folder_swapped_for_a_link_between_the_open_and_the_write_is_not_followed(self):
        outside = self._outside()
        os.makedirs(os.path.join(self.opt, "old"), 0o700)
        real_fsync, done = os.fsync, []

        def swapping(fd):
            if not done:                               # the backup is being written: the name is swapped now
                done.append(1)
                self._swap_old_for_a_link(outside)
            return real_fsync(fd)
        m.os.fsync = swapping
        self.addCleanup(setattr, m.os, "fsync", real_fsync)
        r = self.up()
        self.assertTrue(r["changed"])
        self.assertEqual(os.listdir(outside), [])                               # nothing through the link
        self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o755)         # never chmod-ed
        kept = os.listdir(os.path.join(self.opt, "old.real"))                  # the backup went into the folder opened
        self.assertEqual(len(kept), 1)
        self.assertEqual(open(os.path.join(self.opt, "old.real", kept[0])).read(), NEW)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.opt, "old.real")).st_mode), 0o700)

    def test_the_install_folder_swapped_after_the_open_is_not_followed(self):
        outside = self._outside()
        real_backup, done = m.backup, []

        def swapping(*a, **k):
            if not done:
                done.append(1)
                os.rename(self.opt, self.opt + ".real")
                os.symlink(outside, self.opt)
            return real_backup(*a, **k)
        m.backup = swapping
        self.addCleanup(setattr, m, "backup", real_backup)
        r = self.up()
        self.assertEqual(os.listdir(outside), [])                               # nothing through the link
        self.assertFalse(r["changed"])                                          # the backup's folder is refused: no update
        self.assertEqual(open(os.path.join(self.opt + ".real", "act")).read(), NEW)
        self.assertTrue(any("not updated" in x and "link" in x for x in r["lines"]))

    def test_a_failed_replace_leaves_no_temporary_file_and_a_retry_works(self):
        real = m.os.replace

        def boom(*a, **k):
            raise OSError("disk full")
        m.os.replace = boom
        try:
            with self.assertRaises(OSError):
                self.up()
        finally:
            m.os.replace = real
        self.assertEqual(open(self.target).read(), NEW)
        self.assertEqual(sorted(x for x in os.listdir(self.opt) if "site-act-new" in x), [])
        self.assertTrue(os.path.exists(self.staged))                            # kept: a retry in this process works
        r = self.up()
        self.assertTrue(r["changed"])
        self.assertEqual(open(self.target).read(), self.JOBS)

    def test_a_failed_copy_leaves_no_temporary_file(self):
        real = m.shutil.copyfileobj
        calls = []

        def boom(src, out, *a):
            calls.append(1)
            if len(calls) == 2:                        # the first is the backup, the second the new ACT
                out.write(b"partial")
                raise OSError("read error")
            return real(src, out, *a)
        m.shutil.copyfileobj = boom
        self.addCleanup(setattr, m.shutil, "copyfileobj", real)
        with self.assertRaises(OSError):
            self.up()
        self.assertEqual(open(self.target).read(), NEW)
        self.assertEqual(sorted(x for x in os.listdir(self.opt) if "site-act-new" in x), [])

    # --- sa-1701d
    def test_delete_with_no_install_folder_makes_the_backup_folder(self):
        shutil.rmtree(self.opt)
        self.write(self.act, OLD, 0o755)
        r = self.run_it(action="delete")
        self.assertTrue(r["changed"])
        self.assertFalse(os.path.exists(self.act))
        back = os.path.join(self.opt, "old")
        self.assertEqual(stat.S_IMODE(os.stat(back).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.opt).st_mode), 0o755)
        kept = os.listdir(back)
        self.assertEqual(len(kept), 1)
        self.assertEqual(open(os.path.join(back, kept[0])).read(), OLD)

    def test_a_missing_chain_of_folders_is_made(self):
        shutil.rmtree(self.opt)
        self.write(self.act, OLD, 0o755)
        deep = os.path.join(self.d, "a", "b", "old")
        r = self.run_it(action="delete", backup_dir=deep)
        self.assertTrue(r["changed"])
        self.assertEqual(len(os.listdir(deep)), 1)

    def test_a_disk_error_on_the_backup_fails_the_module(self):
        self.write(self.act, OLD, 0o755)
        real = m.shutil.copyfileobj

        def boom(*a, **k):
            raise OSError(errno.ENOSPC, "No space left on device")
        m.shutil.copyfileobj = boom
        self.addCleanup(setattr, m.shutil, "copyfileobj", real)
        for action in ("link", "delete"):
            with self.assertRaises(OSError) as c:
                self.run_it(action=action)
            self.assertEqual(c.exception.errno, errno.ENOSPC)
            self.assertEqual(open(self.act).read(), OLD)                        # nothing was changed

    def test_a_refused_folder_is_a_line_not_a_failure_even_past_the_first_check(self):
        elsewhere = os.path.join(self.d, "elsewhere")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(self.opt, "old"))
        self.write(self.act, OLD, 0o755)
        real = m.unsafe
        m.unsafe = lambda *a: ""
        self.addCleanup(setattr, m, "unsafe", real)
        r = self.run_it(action="delete")
        self.assertFalse(r["changed"])
        self.assertTrue(os.path.exists(self.act))
        self.assertTrue(any("not changed" in x and "is a link" in x for x in r["lines"]))
        self.assertEqual(os.listdir(elsewhere), [])

    def test_a_folder_that_cannot_be_made_is_named_whatever_the_error(self):
        """The runner's /dev/mqueue (root, takes no new folder) says EPERM for the name alone: the line names the folder."""
        self.write(self.act, OLD, 0o755)
        real = m.os.mkdir

        def refuse(name, mode=0o777, dir_fd=None):
            if name == "old":
                raise OSError(errno.EPERM, "Operation not permitted")
            return real(name, mode, dir_fd=dir_fd)
        m.os.mkdir = refuse
        self.addCleanup(setattr, m.os, "mkdir", real)
        back = os.path.join(self.opt, "old")
        with self.assertRaises(OSError) as c:
            self.run_it(action="delete")
        self.assertEqual(c.exception.errno, errno.EPERM)
        self.assertIn("cannot make the folder %s: Operation not permitted" % back, str(c.exception))
        self.assertTrue(os.path.exists(self.act))

    def test_a_backup_folder_that_cannot_be_opened_is_named(self):
        os.makedirs(os.path.join(self.opt, "old"), 0o700)
        self.write(self.act, OLD, 0o755)
        real = m.open_dir

        def refuse(path, dir_fd=None):
            if path == "old":
                raise OSError(errno.EACCES, "Permission denied")
            return real(path, dir_fd)
        m.open_dir = refuse
        self.addCleanup(setattr, m, "open_dir", real)
        with self.assertRaises(OSError) as c:
            self.run_it(action="delete")
        self.assertIn("cannot open the folder %s: Permission denied" % os.path.join(self.opt, "old"), str(c.exception))

    def test_open_dir_closes_its_fd_when_the_check_fails(self):
        before = set(os.listdir("/proc/self/fd"))
        real = m.os.fstat

        def boom(fd):
            raise OSError("fstat failed")
        m.os.fstat = boom
        try:
            with self.assertRaises(OSError):
                m.open_dir(self.opt)
        finally:
            m.os.fstat = real
        self.assertEqual(set(os.listdir("/proc/self/fd")) - before, set())

    # --- sa-1701e: the chain of folders walked from / by fds
    def test_a_link_as_an_ancestor_is_refused_and_nothing_is_made_outside(self):
        outside = self._outside()
        os.symlink(outside, os.path.join(self.d, "linkdir"))
        self.write(self.act, OLD, 0o755)
        r = self.run_it(action="delete", backup_dir=os.path.join(self.d, "linkdir", "x", "old"))
        self.assertFalse(r["changed"])
        self.assertTrue(os.path.exists(self.act))
        self.assertEqual(os.listdir(outside), [])
        self.assertTrue(any("not changed" in x and "is a link" in x for x in r["lines"]))

    def test_a_folder_made_and_swapped_for_a_link_between_steps_is_refused(self):
        outside = self._outside()
        real = m.os.mkdir

        def swapping(name, mode=0o777, dir_fd=None):
            real(name, mode, dir_fd=dir_fd)
            if name == "mid":                          # made, and at once replaced by a link to outside
                os.rmdir(name, dir_fd=dir_fd)
                os.symlink(outside, name, dir_fd=dir_fd)
        m.os.mkdir = swapping
        self.addCleanup(setattr, m.os, "mkdir", real)
        self.write(self.act, OLD, 0o755)
        r = self.run_it(action="delete", backup_dir=os.path.join(self.d, "fresh", "mid", "old"))
        self.assertFalse(r["changed"])
        self.assertTrue(os.path.exists(self.act))
        self.assertEqual(os.listdir(outside), [])
        self.assertTrue(any("not changed" in x for x in r["lines"]))

    def test_no_fd_is_left_open_by_the_walk(self):
        before = set(os.listdir("/proc/self/fd"))
        fd = m.open_or_make_dir(os.path.join(self.d, "p", "q"))
        os.close(fd)
        self.assertTrue(os.path.isdir(os.path.join(self.d, "p", "q")))
        outside = self._outside()
        os.symlink(outside, os.path.join(self.d, "lk"))
        with self.assertRaises(m.RefusedFolder):
            m.open_or_make_dir(os.path.join(self.d, "lk", "z"))
        self.assertEqual(set(os.listdir("/proc/self/fd")) - before, set())

    def test_the_task_and_the_job_show_a_real_failure(self):
        t = open(os.path.join(REPO, "roles", "site_act", "tasks", "old_copies.yml")).read()
        self.assertIn("'failed: ' ~ _old_err", t)
        pb = open(os.path.join(REPO, "playbooks", "act_old_copies.yml")).read()
        self.assertIn("a real error on a host fails the job", pb)

    def test_open_dir_closes_its_fd_for_a_folder_that_is_not_ours(self):
        before = set(os.listdir("/proc/self/fd"))
        real = m.os.geteuid
        m.os.geteuid = lambda: os.stat(self.opt).st_uid + 1
        try:
            with self.assertRaises(m.RefusedFolder):
                m.open_dir(self.opt)
        finally:
            m.os.geteuid = real
        self.assertEqual(set(os.listdir("/proc/self/fd")) - before, set())

    # --- sa-1701f: the stage is the job's private folder, never the install folder
    def _stage_elsewhere(self):
        d = os.path.join(self.d, "stage")
        os.makedirs(d, 0o700)
        st = os.path.join(d, "act.new")
        self.write(st, self.JOBS, 0o600)
        return st

    def test_a_stage_in_a_private_folder_is_used_and_nothing_is_written_beside_the_target(self):
        st = self._stage_elsewhere()
        os.unlink(self.staged)
        r = self.up(staged=st)
        self.assertTrue(r["changed"])
        self.assertEqual(open(self.target).read(), self.JOBS)
        self.assertEqual(sorted(os.listdir(self.opt)), ["act", "old"])         # no .act.new, no temporary file
        self.assertTrue(os.path.exists(st))                                    # the task removes its folder

    def test_a_stage_that_is_not_there_is_the_only_one_tolerated(self):
        r = self.up(staged=os.path.join(self.d, "nowhere", "act.new"))
        self.assertFalse(r["changed"])
        self.assertIn("could not be updated", " ".join(r["lines"]))

    @unittest.skipIf(os.geteuid() == 0, "root reads any file")
    def test_an_unreadable_stage_is_a_failure_not_a_normal_result(self):
        st = self._stage_elsewhere()
        os.chmod(st, 0)
        self.addCleanup(os.chmod, st, 0o600)
        with self.assertRaises(OSError) as c:
            self.up(staged=st)
        self.assertEqual(c.exception.errno, errno.EACCES)
        self.assertEqual(open(self.target).read(), NEW)

    def test_a_stage_that_is_a_link_is_a_failure(self):
        st = self._stage_elsewhere()
        lnk = os.path.join(self.d, "stage", "lnk")
        os.symlink(st, lnk)
        with self.assertRaises(OSError):
            self.up(staged=lnk)
        self.assertEqual(open(self.target).read(), NEW)

    def test_an_io_error_on_the_stage_is_a_failure(self):
        st = self._stage_elsewhere()
        real = m.os.open

        def boom(path, *a, **k):
            if path == st:
                raise OSError(errno.EIO, "Input/output error")
            return real(path, *a, **k)
        m.os.open = boom
        self.addCleanup(setattr, m.os, "open", real)
        with self.assertRaises(OSError) as c:
            self.up(staged=st)
        self.assertEqual(c.exception.errno, errno.EIO)

    def test_the_task_wires_it(self):
        t = open(os.path.join(REPO, "roles", "site_act", "tasks", "old_copies.yml")).read()
        self.assertIn("source_sha256", t)
        self.assertIn("staged", t)
        self.assertIn("ansible.builtin.tempfile", t)                           # a private folder of the job's own
        self.assertIn("rescue:", t)                                            # a failed stage is the host's "failed:" line
        self.assertIn("always:", t)                                            # the folder is removed whatever happens
        self.assertNotIn("/.act.new", t)                                       # never the install folder


class ServerState(Base):
    def setUp(self):
        super().setUp()
        self.staged = os.path.join(self.d, "stage", "act.new")
        self.write(self.staged, NEW)
        self.sha = m.sha256(self.staged)
        self.addCleanup(setattr, m, "ACT_DIRS", m.ACT_DIRS)
        m.ACT_DIRS = tuple(self.d + path for path in m.ACT_DIRS)
        self.other = os.path.join(self.d, "usr", "bin", "act")

    def report(self, **kw):
        kw.setdefault("staged", self.staged)
        return self.run_it(detail=True, source_sha256=self.sha, source_version="0.6.25", **kw)

    def test_matching_server_has_a_version(self):
        r = self.report()
        self.assertEqual((r["state"], r["version"]), ("up to date", "0.6.25"))
        self.assertFalse(r["changed"])

    def test_updated_from_and_to(self):
        self.write(self.target, OLD)
        r = self.report()
        self.assertEqual((r["state"], r["from"], r["to"], r["version"]), ("updated", "0.4.2", "0.6.25", "0.6.25"))
        self.assertEqual(m.sha256(self.target), self.sha)

    def test_would_update_check_keeps_the_old_version(self):
        self.write(self.target, OLD)
        r = self.report(check=True)
        self.assertEqual((r["state"], r["version"], r["to"]), ("would update", "0.4.2", "0.6.25"))
        self.assertEqual(m.act_version(self.target), "0.4.2")

    def test_not_updated_gives_the_reason(self):
        self.write(self.target, OLD)
        r = self.report(action="report")
        self.assertEqual(r["state"], "not updated")
        self.assertIn("site_act_old_bin", r["reason"])
        os.symlink(self.home, os.path.join(self.opt, "old"))
        self.assertIn("link", self.report()["reason"])

    def test_missing_and_first_install(self):
        os.unlink(self.target)
        self.assertEqual(self.report()["state"], "no ACT on this server")
        self.assertEqual(self.report(installing=True, check=True)["state"], "would update")
        self.write(self.target, NEW)
        self.assertEqual(self.report(installing=True)["state"], "updated")

    def test_installed_act_is_a_link_even_if_dangling(self):
        os.unlink(self.target)
        os.symlink(self.staged, self.target)
        for _ in range(2):
            r = self.report()
            self.assertEqual(r["state"], "link")
            self.assertTrue(r["target_present"])
            self.assertIn("is a link to %s (left alone)" % self.staged, r["reason"])
            self.assertFalse(r["changed"])
            if os.path.exists(self.staged):
                os.unlink(self.staged)

    def test_failed_has_the_error(self):
        self.write(self.target, OLD)
        bad = self.staged + ".link"
        os.symlink(self.staged, bad)
        r = self.report(staged=bad)
        self.assertEqual(r["state"], "failed")
        self.assertIn(bad, r["reason"])
        self.assertEqual(m.act_version(self.target), "0.4.2")

    def test_path_not_written_in_full_does_not_hide_another_act(self):
        self.write(self.other, OLD, 0o755)
        listed = os.path.join(os.path.dirname(self.other), "..", "bin", "act")
        r = self.report(paths=[listed])
        self.assertEqual([x["path"] for x in r["others"]], [self.other])
        self.assertEqual(m.act_version(self.other), "0.4.2")

    def test_another_act_on_path_or_in_home_is_only_reported(self):
        paths = [self.other, os.path.join(self.home, "app01", "bin", "act"),
                 os.path.join(self.home, "app02", ".local", "bin", "act")]
        for path in paths:
            self.write(path, OLD, 0o755)
        r = self.report()
        self.assertFalse(r["changed"])
        self.assertEqual([x["path"] for x in r["others"]], paths)
        for path in paths:
            self.assertIn("another act at %s (ACT 0.4.2): add it to site_act_old_bins to have it replaced" % path, r["lines"])
            self.assertEqual(m.act_version(path), "0.4.2")
        self.assertEqual(self.run_it()["lines"], [])

    def test_managed_path_not_reported_twice(self):
        self.write(self.act, OLD, 0o755)
        self.assertEqual(self.report()["others"], [])
        self.assertEqual(os.readlink(self.act), self.target)

    def test_another_link_into_install_folder_is_ignored(self):
        os.makedirs(os.path.dirname(self.other))
        os.symlink(os.path.relpath(self.target, os.path.dirname(self.other)), self.other)
        self.assertEqual(self.report()["others"], [])

    def test_link_out_of_folder_is_never_read(self):
        os.makedirs(os.path.dirname(self.other))
        os.symlink(self.staged, self.other)
        os.makedirs(os.path.join(self.home, "app01"))
        os.symlink(self.opt, os.path.join(self.home, "app01", "bin"))
        self.assertEqual(self.report()["others"], [{"path": self.other, "version": "unknown"}])
        self.assertEqual(os.readlink(self.other), self.staged)

    def test_a_folder_named_act_is_not_a_copy(self):
        os.makedirs(self.other)
        self.assertEqual(self.report()["others"], [])

    def test_unreadable_home_does_not_hide_other_copies(self):
        for name in ("app01", "app02"):
            self.write(os.path.join(self.home, name, "bin", "act"), OLD, 0o755)
        real_open = m.os.open

        def denied(name, *args, **kwargs):
            if name == "app01":
                raise OSError(errno.EACCES, "Permission denied")
            return real_open(name, *args, **kwargs)
        self.addCleanup(setattr, m.os, "open", real_open)
        m.os.open = denied
        self.assertEqual([x["path"] for x in self.report()["others"]], [os.path.join(self.home, "app02", "bin", "act")])

    def test_home_scan_is_bounded(self):
        self.addCleanup(setattr, m, "MAX_ACT_HOMES", m.MAX_ACT_HOMES)
        m.MAX_ACT_HOMES = 1
        for name in ("app01", "app02"):
            self.write(os.path.join(self.home, name, "bin", "act"), OLD, 0o755)
        self.assertEqual(len(self.report()["others"]), 1)


class Install(Base):
    """site_act_install: install missing ACT in /opt/act and link missing or dangling site_act_old_bins paths."""
    JOBS = '#!/usr/bin/env python3\nACT_VERSION = "0.7.5"\nprint("jobs act")\n'

    def setUp(self):
        super().setUp()
        self.stage_dir = os.path.join(self.d, "stage")
        os.makedirs(self.stage_dir, 0o700)
        self.staged = os.path.join(self.stage_dir, "act.new")
        self.write(self.staged, self.JOBS, 0o600)
        self.sha = m.sha256(self.staged)

    def inst(self, check=False, py=(True, ""), **kw):
        kw.setdefault("staged", self.staged)
        kw.setdefault("source_sha256", self.sha)
        kw.setdefault("source_version", "0.7.5")
        kw.setdefault("install", True)
        return self.run_it(check=check, py=py, **kw)

    def test_link_missing_act_present(self):
        self.write(self.target, self.JOBS, 0o755)
        r = self.inst(detail=True)
        self.assertTrue(r["changed"])
        self.assertEqual(os.readlink(self.act), self.target)
        self.assertEqual(r["state"], "up to date")
        self.assertEqual(r["lines"], ["%s linked to %s." % (self.act, self.target)])
        self.assertFalse(os.path.exists(os.path.join(self.opt, "old")))

    def test_install_preserves_unrelated_files_and_live_links(self):
        self.write(self.target, self.JOBS)
        other = os.path.join(self.d, "other")
        self.write(other, "unrelated")
        for action in ("link", "delete"):
            for kind in ("file", "link"):
                with self.subTest(action=action, kind=kind):
                    if os.path.lexists(self.act):
                        os.unlink(self.act)
                    if kind == "file":
                        self.write(self.act, "unrelated")
                    else:
                        os.symlink(other, self.act)
                    before = os.lstat(self.act)
                    r = self.inst(action=action, detail=True)
                    self.assertFalse(r["changed"])
                    self.assertEqual(os.lstat(self.act), before)
                    self.assertEqual(text(self.act), "unrelated")
                    self.assertTrue(r["needs_look"])
                    self.assertRegex(r["lines"][0], "^SA-ACT-")
                    self.assertFalse(os.path.exists(os.path.join(self.opt, "old")))

    def test_install_leaves_link_loop(self):
        self.write(self.target, self.JOBS)
        os.symlink("act", self.act)
        r = self.inst()
        self.assertEqual(os.readlink(self.act), "act")
        self.assertFalse(r["changed"])
        self.assertRegex(r["lines"][0], "^SA-ACT-")

    def test_install_never_updates_or_links_to_an_unrelated_target(self):
        self.write(self.target, "unrelated")
        for check in (True, False):
            r = self.inst(check=check, detail=True)
            self.assertEqual(text(self.target), "unrelated")
            self.assertFalse(os.path.lexists(self.act))
            self.assertFalse(r["changed"] or r["updating"])
            self.assertIn("SA-ACT-", r["reason"])
            self.assertEqual(r["lines"], [])  # detail shows the refusal once in the server reason
            self.assertEqual(self.inst(check=check)["lines"], [r["reason"]])

    def test_repair_does_not_remove_someone_elses_temp(self):
        self.write(self.target, self.JOBS)
        os.symlink("gone", self.act)
        tmp = "%s.site-act-%d" % (self.act, os.getpid())
        self.write(tmp, "unrelated")
        self.inst()
        self.assertTrue(os.path.isfile(tmp))
        self.assertEqual(text(tmp), "unrelated")
        self.assertEqual(os.readlink(self.act), self.target)

    def test_temp_collision_during_repair(self):
        self.write(self.target, self.JOBS)
        os.symlink("gone", self.act)
        original = os.symlink

        def collide(src, dst, **kw):
            self.write(os.path.join(self.bin, dst), "unrelated")
            original(src, dst, **kw)

        with patch.object(os, "symlink", collide):
            r = self.inst(detail=True)
        self.assertEqual(os.readlink(self.act), "gone")
        tmp, = set(os.listdir(self.bin)) - {"act"}
        self.assertEqual(text(os.path.join(self.bin, tmp)), "unrelated")
        self.assertFalse(r["changed"])
        self.assertRegex(r["lines"][0], "^SA-ACT-")

    def test_dangling_link_rechecked_before_repair(self):
        self.write(self.target, self.JOBS)
        os.symlink("gone", self.act)
        original = os.symlink

        def revive(src, dst, **kw):
            original(src, dst, **kw)
            self.write(os.path.join(self.bin, "gone"), "arrived")

        with patch.object(os, "symlink", revive):
            r = self.inst()
        self.assertEqual(os.readlink(self.act), "gone")
        self.assertFalse(r["changed"])
        self.assertRegex(r["lines"][0], "^SA-ACT-")
        self.assertEqual(sorted(os.listdir(self.bin)), ["act", "gone"])

    def test_missing_link_race_preserves_arrival(self):
        self.write(self.target, self.JOBS)
        original = m.open_existing_dir

        def arrive(parent):
            self.write(self.act, "arrived")
            return original(parent)

        with patch.object(m, "open_existing_dir", arrive):
            r = self.inst()
        self.assertEqual(text(self.act), "arrived")
        self.assertFalse(r["changed"])
        self.assertRegex(r["lines"][0], "^SA-ACT-")

    def test_missing_install_race_preserves_arrival(self):
        os.unlink(self.target)
        original = shutil.copyfileobj

        def arrive(src, dst):
            original(src, dst)
            self.write(self.target, "arrived")

        with patch.object(shutil, "copyfileobj", arrive):
            r = self.inst(detail=True)
        self.assertEqual(text(self.target), "arrived")
        self.assertFalse(r["changed"])
        self.assertEqual(os.listdir(self.opt), ["act"])
        self.assertFalse(os.path.lexists(self.act))
        self.assertEqual(r["state"], "not installed")
        self.assertIn("SA-ACT-", r["reason"])

    def test_install_rechecks_old_act_after_backup(self):
        original = m.backup

        def swap(*args, **kw):
            kept = original(*args, **kw)
            os.unlink(path)
            self.write(path, "arrived")
            return kept

        for path in (self.act, self.target):
            with self.subTest(path=path), patch.object(m, "backup", swap):
                self.write(self.target, self.JOBS)
                self.write(path, OLD)
                r = self.inst(paths=[] if path == self.target else [path], detail=True)
                self.assertEqual(text(path), "arrived")
                self.assertIn("SA-ACT-", r.get("reason") or r["lines"][0])

    def test_install_delete_links_old_act_once(self):
        self.write(self.target, self.JOBS)
        self.write(self.act, OLD)
        first = self.inst(action="delete")
        second = self.inst(action="delete")
        self.assertTrue(first["changed"])
        self.assertFalse(second["changed"])
        self.assertEqual(os.readlink(self.act), self.target)
        self.assertEqual(text(first["copies"][0]["backup"]), OLD)

    def test_new_install_dir_ignores_umask(self):
        shutil.rmtree(self.opt)
        old = os.umask(0o077)
        try:
            self.inst()
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(os.stat(self.opt).st_mode), 0o755)
        os.chmod(self.opt, 0o700)
        os.unlink(self.target)
        self.inst()
        self.assertEqual(stat.S_IMODE(os.stat(self.opt).st_mode), 0o700)

    def test_act_folder_missing_dangling_link_to_target(self):
        shutil.rmtree(self.opt)
        os.symlink(self.target, self.act)
        r = self.inst(detail=True)
        self.assertTrue(r["changed"])
        self.assertEqual(open(self.target).read(), self.JOBS)
        self.assertEqual(stat.S_IMODE(os.stat(self.target).st_mode), 0o755)
        self.assertEqual(os.readlink(self.act), self.target)
        self.assertTrue(os.path.isfile(self.act))
        self.assertEqual(r["state"], "installed")
        self.assertEqual(r["version"], "0.7.5")
        self.assertEqual(r["transition"], "ACT 0.7.5 installed in %s." % self.opt)
        self.assertEqual(r["lines"], [])

    def test_dangling_link_elsewhere_and_old_subdir_relinked(self):
        self.write(self.target, self.JOBS, 0o755)
        for dead in (os.path.join(self.d, "srv", "gone"), os.path.join(self.opt, "gone-sub")):
            if os.path.lexists(self.act):
                os.unlink(self.act)
            os.symlink(dead, self.act)
            r = self.inst()
            self.assertTrue(r["changed"])
            self.assertEqual(os.readlink(self.act), self.target)
            self.assertIn("%s linked to %s." % (self.act, self.target), r["lines"])
            self.assertFalse(os.path.exists(os.path.join(self.opt, "old")))

    def test_both_missing(self):
        shutil.rmtree(self.opt)
        r = self.inst(detail=True)
        self.assertTrue(r["changed"])
        self.assertEqual(open(self.target).read(), self.JOBS)
        self.assertEqual(stat.S_IMODE(os.stat(self.target).st_mode), 0o755)
        self.assertEqual(os.readlink(self.act), self.target)
        self.assertEqual(r["state"], "installed")
        self.assertEqual(r["transition"], "ACT 0.7.5 installed in %s." % self.opt)
        self.assertEqual(r["lines"], ["%s linked to %s." % (self.act, self.target)])
        # second run is idempotent
        r2 = self.inst(detail=True)
        self.assertFalse(r2["changed"])
        self.assertEqual(r2["lines"], [])
        self.assertEqual(r2["state"], "up to date")

    def test_install_off_unchanged(self):
        # 1) link missing, ACT there
        self.write(self.target, self.JOBS, 0o755)
        r = self.inst(install=False, detail=True)
        self.assertEqual((r["changed"], r["lines"], r["state"]), (False, [], "up to date"))
        self.assertFalse(os.path.lexists(self.act))
        # 2) /opt/act missing, dangling link
        shutil.rmtree(self.opt)
        os.symlink(self.target, self.act)
        r = self.inst(install=False, detail=True)
        self.assertEqual((r["changed"], r["lines"], r["state"]), (False, [], "no ACT on this server"))
        self.assertFalse(os.path.exists(self.opt))
        # 3) both missing
        os.unlink(self.act)
        r = self.inst(install=False, detail=True)
        self.assertEqual((r["changed"], r["lines"], r["state"]), (False, [], "no ACT on this server"))
        self.assertFalse(os.path.exists(self.opt))
        self.assertFalse(os.path.lexists(self.act))

    def test_check_mode_changes_nothing(self):
        shutil.rmtree(self.opt)
        r = self.inst(check=True, detail=True)
        self.assertFalse(r["changed"])
        self.assertTrue(r["needs_install"])
        self.assertEqual(r["state"], "would install")
        self.assertEqual(r["version"], "")
        self.assertEqual(r["transition"], "ACT 0.7.5 would be installed in %s." % self.opt)
        self.assertEqual(r["lines"], ["%s would be linked to %s." % (self.act, self.target)])
        self.assertFalse(os.path.exists(self.opt))
        self.assertFalse(os.path.lexists(self.act))

    def test_install_parent_file_or_loop(self):
        for name in ("file", "loop"):
            with self.subTest(parent=name):
                os.unlink(self.target)
                parent = os.path.join(self.d, name)
                if name == "file":
                    self.write(parent, "not a folder")
                else:
                    os.symlink(parent, parent)
                path = os.path.join(parent, "act")
                r = self.inst(paths=[path], detail=True)
                self.assertEqual(text(self.target), self.JOBS)
                self.assertEqual(r["state"], "installed")
                self.assertEqual(r["lines"], [
                    "%s not linked: %s is a link or not a folder: nothing was changed there." % (path, name)])

    def test_install_path_listed_while_act_is_missing(self):
        # Check and the real run say the same about the install path given as an "old copy".
        os.unlink(self.target)
        would = self.inst(paths=[self.target], check=True)
        self.assertFalse(os.path.lexists(self.target))
        r = self.inst(paths=[self.target])
        line = "%s is the installed ACT: left as it is - take it out of site_act_old_bins." % self.target
        self.assertIn(line, would["lines"])
        self.assertIn(line, r["lines"])
        self.assertTrue(stat.S_ISREG(os.lstat(self.target).st_mode))
        self.assertEqual(text(self.target), self.JOBS)

    def test_parent_folder_missing_or_symlink(self):
        self.write(self.target, self.JOBS, 0o755)
        missing_parent = os.path.join(self.d, "nope", "bin")
        missing_act = os.path.join(missing_parent, "act")
        r = self.inst(paths=[missing_act])
        self.assertFalse(r["changed"])
        self.assertFalse(os.path.exists(missing_parent))
        self.assertIn("does not exist", r["lines"][0])
        real_parent = os.path.join(self.d, "real-bin")
        os.makedirs(real_parent)
        sym_parent = os.path.join(self.d, "sym-bin")
        os.symlink(real_parent, sym_parent)
        r = self.inst(paths=[os.path.join(sym_parent, "act")])
        self.assertFalse(r["changed"])
        self.assertEqual(os.listdir(real_parent), [])
        self.assertIn("link", r["lines"][0])

    def test_install_folder_symlink_ancestor_or_target_dir_refused(self):
        real_opt = os.path.join(self.d, "real-opt")
        os.makedirs(real_opt)
        sym_opt = os.path.join(self.d, "sym-opt")
        os.symlink(real_opt, sym_opt)
        # install folder itself is a link
        r = self.inst(target=os.path.join(sym_opt, "act"), backup_dir=os.path.join(sym_opt, "old"), detail=True)
        self.assertFalse(r["changed"])
        self.assertEqual(r["state"], "not installed")
        self.assertEqual(os.listdir(real_opt), [])
        self.assertIn("link", r["reason"])
        # ancestor folder is a link
        r = self.inst(target=os.path.join(sym_opt, "sub", "act"), backup_dir=os.path.join(sym_opt, "sub", "old"), detail=True)
        self.assertFalse(r["changed"])
        self.assertEqual(r["state"], "not installed")
        self.assertEqual(os.listdir(real_opt), [])
        # target is a directory
        os.unlink(self.target)
        os.makedirs(self.target)
        r = self.inst(detail=True)
        self.assertFalse(r["changed"])
        self.assertEqual(r["state"], "not installed")
        self.assertIn("not a regular file", r["reason"])

    def test_real_old_file_plus_missing_act(self):
        shutil.rmtree(self.opt)
        self.write(self.act, OLD, 0o755)
        # install off: legacy path sees "the installed ACT (...) is not there" so task installs before linking
        seen = self.inst(install=False, apply=False, detail=True)
        self.assertFalse(seen["target_present"])
        self.assertIn("the installed ACT", seen["copies"][0]["why"])
        # install on: installs via stage, backs up old file, links it
        r = self.inst(detail=True)
        self.assertTrue(r["changed"])
        self.assertEqual(open(self.target).read(), self.JOBS)
        self.assertEqual(os.readlink(self.act), self.target)
        self.assertEqual(len(os.listdir(os.path.join(self.opt, "old"))), 1)
        self.assertEqual(r["state"], "installed")

    def test_python_too_old_still_installs(self):
        shutil.rmtree(self.opt)
        r = self.inst(detail=True, py=(False, "python3 here is 3.5: not linked, as typing act would fail"))
        self.assertTrue(r["changed"])
        self.assertEqual(open(self.target).read(), self.JOBS)
        self.assertFalse(os.path.lexists(self.act))
        self.assertEqual(r["state"], "installed")
        self.assertTrue(any("not linked" in x and "0.7.5" in x for x in r["lines"]))

    def test_bad_staged_file_refused(self):
        shutil.rmtree(self.opt)
        self.write(self.staged, "#!/bin/sh\necho bad\n", 0o600)
        r = self.inst(detail=True)
        self.assertFalse(r["changed"])
        self.assertEqual(r["state"], "not installed")
        self.assertFalse(os.path.exists(self.opt))


class InstallSurvey(Base):
    """Survey pick-list choices in aap/job_templates.yml and their mapping in roles/site_act/tasks/old_copies.yml."""

    def test_container_survey_args_are_full_json_choices(self):
        script = text(os.path.join(HERE, "act", "run_act_old_copies_test.sh"))
        args = re.findall(r"-e '([^']*site_act_install[^']*)'", script)
        self.assertEqual(len(args), 4)
        self.assertEqual([json.loads(arg)["site_act_install"] for arg in args],
                         ["No - only replace what is there"] + ["Yes - install and link it"] * 3)

    def test_survey_question_and_choices(self):
        with open(os.path.join(REPO, "aap", "job_templates.yml")) as f:
            doc = yaml.safe_load(f)
        tpl = next(e for e in doc["job_templates"] if e["name"] == "ACT - find and replace old copies")
        q, = tpl["survey"]
        self.assertEqual(q["question_name"], "Install ACT where it is missing?")
        self.assertEqual(q["variable"], "site_act_install")
        self.assertEqual(q["type"], "multiplechoice")
        self.assertEqual(q["choices"], ["No - only replace what is there", "Yes - install and link it"])
        self.assertEqual(q["default"], "No - only replace what is there")

    def test_survey_choice_texts_mapped_in_role(self):
        role = os.path.join(self.d, "roles", "site_act")
        for path in ("tasks/old_copies.yml", "defaults/main.yml", "library/site_act_old_copies.py"):
            dest = os.path.join(role, path)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(os.path.join(REPO, "roles", "site_act", path), dest)
        vendor = os.path.join(self.d, "vendor")
        self.write(os.path.join(vendor, "act", "act"), NEW)
        self.write(os.path.join(vendor, "act", "VERSION"), "0.6.25")
        sha = hashlib.sha256(NEW.encode()).hexdigest()
        self.write(os.path.join(vendor, "CHECKSUMS"), sha + "  vendor/act/act\n")
        self.write(os.path.join(self.d, "map.yml"), """---
- hosts: localhost
  gather_facts: false
  connection: local
  tasks:
    - ansible.builtin.include_role:
        name: site_act
        tasks_from: old_copies.yml
    - ansible.builtin.debug:
        msg: "mapped={{ _site_act_install_enabled | bool }}"
""")
        env = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_STDOUT_CALLBACK="default",
                   ANSIBLE_LOCAL_TEMP=os.path.join(self.d, "local"), ANSIBLE_REMOTE_TEMP=os.path.join(self.d, "remote"))
        omitted = object()
        cases = [
            (omitted, True, "mapped=False"),
            ("", True, "mapped=False"),
            (None, True, "mapped=False"),
            ("No - only replace what is there", True, "mapped=False"),
            ("Yes - install and link it", True, "mapped=True"),
            ("true", True, "mapped=True"),
            ("false", True, "mapped=False"),
            ("maybe", False, "site_act_install"),
        ]
        for val, ok, want in cases:
            cmd = ["ansible-playbook", "-i", "localhost,", "map.yml"]
            if val is not omitted:
                cmd += ["-e", json.dumps({"site_act_install": val})]
            proc = subprocess.run(cmd, cwd=self.d, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if ok:
                self.assertEqual(proc.returncode, 0, "%r: %s" % (val, proc.stdout))
                self.assertIn(want, proc.stdout, "%r: %s" % (val, proc.stdout))
            else:
                self.assertNotEqual(proc.returncode, 0, "%r: %s" % (val, proc.stdout))
                self.assertIn(want, proc.stdout, "%r: %s" % (val, proc.stdout))


class ProjectCheck(Base):
    """Run the actual role on the controller. A local connection must never run the host steps."""

    def project(self, act=NEW, line=True, eol="\n", version="0.6.25", detail=True, check=False):
        role = os.path.join(self.d, "roles", "site_act")
        for path in ("tasks/old_copies.yml", "defaults/main.yml", "library/site_act_old_copies.py"):
            dest = os.path.join(role, path)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(os.path.join(REPO, "roles", "site_act", path), dest)
        vendor = os.path.join(self.d, "vendor")
        self.write(os.path.join(vendor, "act", "act"), act)
        self.write(os.path.join(vendor, "act", "VERSION"), version)
        sha = hashlib.sha256(NEW.encode()).hexdigest()
        self.write(os.path.join(vendor, "CHECKSUMS"), (sha + "  vendor/act/act" + eol if line else "") +
                   sha + "  another/file" + eol)
        self.write(os.path.join(self.d, "check.yml"), """---
- hosts: all
  gather_facts: false
  connection: local
  tasks:
    - ansible.builtin.include_role:
        name: site_act
        tasks_from: old_copies.yml
    - ansible.builtin.include_role:
        name: site_act
        tasks_from: old_copies.yml
    - ansible.builtin.debug:
        msg: "job continued, project ok {{ hostvars['localhost']._site_act_project.ok | bool }}"
""")
        env = dict(os.environ, ANSIBLE_CONFIG=os.path.join(self.d, "ansible.cfg"), ANSIBLE_NOCOLOR="1", ANSIBLE_STDOUT_CALLBACK="default",
                   ANSIBLE_LOCAL_TEMP=os.path.join(self.d, "local"), ANSIBLE_REMOTE_TEMP=os.path.join(self.d, "remote"))
        args = ["ansible-playbook", "-i", "app01,app02,", "check.yml"]
        if detail:
            args += ["-e", "_site_act_detail=true"]
        if check:
            args.append("--check")
        proc = subprocess.run(args, cwd=self.d, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        out = proc.stdout
        if not detail:
            self.assertEqual(proc.returncode, 0, out)
            self.assertEqual(out.count("SA-ACT-01:"), 1, out)
            self.assertIn("job continued, project ok False", out)
        elif act == NEW and version.strip() and line:
            self.assertEqual(proc.returncode, 0, out)
            self.assertIn("job continued, project ok True", out)
            self.assertNotIn("SA-ACT-01:", out)
        else:
            self.assertNotEqual(proc.returncode, 0, out)
            self.assertIn("SA-ACT-01:", out)
            self.assertIn("vendor/act/act, vendor/act/VERSION and vendor/CHECKSUMS together from the release zip", out)
            self.assertNotIn("job continued", out)
            self.assertNotIn("what is there", out)

    def test_matching_files(self):
        self.project()

    def test_act_replaced_without_checksums_stops_the_job(self):
        self.project(act=OLD)

    def test_act_replaced_without_checksums_other_job_warns_once(self):
        self.project(act=OLD, detail=False)

    def test_checksums_with_crlf(self):
        self.project(eol="\r\n", check=True)

    def test_checksums_without_the_line(self):
        self.project(line=False)

    def test_empty_version(self):
        self.project(version="   \n", check=True)


class Python36(unittest.TestCase):
    def test_no_newer_syntax(self):
        src = open(os.path.join(REPO, "roles", "site_act", "library", "site_act_old_copies.py")).read()
        self.assertNotRegex(src, r"""\bf["']""")                                # f-strings: 3.6 has them, kept out anyway
        self.assertNotIn(":=", src)
        self.assertNotIn("capture_output", src)                                 # 3.7
        self.assertNotIn("text=True", src)                                      # 3.7


# The playbooks that run ACT only on the AAP side (the execution environment has no /usr/local/bin/act), and why
AAP_SIDE = {
    "playbooks/log_analysis.yml": "the analysis runs on localhost (delegate_to, run_once)",
    "playbooks/stig_answer_keys.yml": "ACT drafts on localhost (delegate_to, run_once), evidence mode - nothing on the trial host",
    "playbooks/vm_log_analysis.yml": "on localhost",
    "playbooks/act_triage_finding.yml": "ACT runs on localhost (roles/portal_triage/tasks/side.yml: delegate_to, run_once), evidence mode",
    "playbooks/servicenow_demand_sync.yml": "the demand ACT review runs on localhost (connection local), evidence mode",
}
# Roles that call ACT only on the AAP side, only name settings, or deploy an isolated container with its own ACT.
AAP_SIDE_ROLES = {"vmware_vm", "servicenow_insights", "servicenow_war", "incident_docs", "log_analysis",
                  "aap_template_audit", "patch", "site_email", "site_findings", "vmware_ask_stack", "site_portal_stack", "site_act"}
ACT_WORDS = re.compile(r"\b(site_act|act_triage|use_act)\b")


def load(path):
    with open(path) as f:
        return yaml.safe_load(f) or []


def text(path):
    with open(path) as f:
        return f.read()


def walk(node, out):
    """Every include_role / import_role (name, tasks_from), include_tasks / import_tasks and import_playbook below node."""
    if isinstance(node, dict):
        for k, v in node.items():
            short = k.split(".")[-1]
            if short in ("include_role", "import_role") and isinstance(v, dict):
                out.append(("role", v.get("name"), v.get("tasks_from") or "main"))
            elif short in ("include_tasks", "import_tasks"):
                out.append(("tasks", v if isinstance(v, str) else (v or {}).get("file"), None))
            elif short == "import_playbook":
                out.append(("playbook", v, None))
            elif k == "roles" and isinstance(v, list):
                for r in v:
                    out.append(("role", r if isinstance(r, str) else r.get("role") or r.get("name"), "main"))
            walk(v, out)
    elif isinstance(node, list):
        for v in node:
            walk(v, out)


def task_file(role, name):
    base = os.path.join(REPO, "roles", role, "tasks", name if name.endswith(".yml") else name + ".yml")
    if not os.path.exists(base):
        base = os.path.join(REPO, "vendor", "act", "ansible", "roles", role, "tasks", name + ".yml")
    return base


def reach(path, seen):
    """Every file a playbook or task file reaches (roles' tasks files, included task files, imported playbooks)."""
    if path in seen or not os.path.exists(path):
        return
    seen.add(path)
    out = []
    walk(load(path), out)
    for kind, name, tasks_from in out:
        if not name or "{{" in str(name):
            continue
        if kind == "role":
            reach(task_file(name, tasks_from), seen)
        elif kind == "tasks":
            reach(os.path.normpath(os.path.join(os.path.dirname(path), name)), seen)
        else:
            reach(os.path.normpath(os.path.join(os.path.dirname(path), name)), seen)


class EveryActJob(unittest.TestCase):
    OLD = os.path.join(REPO, "roles", "site_act", "tasks", "old_copies.yml")

    def act_playbooks(self):
        out = {}
        for f in sorted(os.listdir(os.path.join(REPO, "playbooks"))):
            if not f.endswith(".yml"):
                continue
            p = os.path.join(REPO, "playbooks", f)
            seen = set()
            reach(p, seen)
            uses = [s for s in seen if ACT_WORDS.search(text(s))]
            if uses:
                out["playbooks/" + f] = seen
        return out

    def test_every_host_act_job_reaches_the_check(self):
        missing = []
        for pb, seen in self.act_playbooks().items():
            if pb in AAP_SIDE:
                continue
            host_side = [s for s in seen if ACT_WORDS.search(text(s))
                         and not any("/roles/%s/" % r in s for r in AAP_SIDE_ROLES)
                         and "/vendor/act/ansible/roles/" not in s]       # act_triage: reached from both sides
            if host_side and self.OLD not in seen:
                missing.append("%s (%s)" % (pb, ", ".join(os.path.relpath(s, REPO) for s in sorted(host_side))))
        self.maxDiff = None
        self.assertEqual(missing, [], "these can run ACT on a host but never reach roles/site_act/tasks/old_copies.yml")

    def test_the_known_ones(self):
        jobs = self.act_playbooks()
        for pb in ("health_check", "database_health", "troubleshoot", "service_watch", "fapolicyd", "fapolicyd_denials",
                   "act_fix_approved", "act_old_copies"):
            self.assertIn(self.OLD, jobs.get("playbooks/%s.yml" % pb, set()), pb)

    def test_aap_side_list_is_true(self):
        for pb in AAP_SIDE:
            self.assertTrue(os.path.exists(os.path.join(REPO, pb)), pb)

    def test_act_on_or_off(self):
        # the check is never behind use_act or site_act_enabled
        for pb, seen in self.act_playbooks().items():
            for s in seen:
                for t in self.tasks_including_old(s):
                    when = json.dumps(t.get("when", ""))
                    self.assertNotRegex(when, r"use_act|site_act_enabled|_site_act_off", "%s: %s" % (s, when))

    def tasks_including_old(self, path):
        found = []

        def go(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k.split(".")[-1] in ("include_role", "import_role") and isinstance(v, dict) \
                            and v.get("name") == "site_act" and v.get("tasks_from") in ("old_copies", "old_copies.yml"):
                        found.append(node)
                    go(v)
            elif isinstance(node, list):
                for v in node:
                    go(v)
        go(load(path))
        return found


if __name__ == "__main__":
    unittest.main()
