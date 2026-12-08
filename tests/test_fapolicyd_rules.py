#!/usr/bin/env python3
"""Unit tests for fapolicyd's blocks and rules (playbooks/fapolicyd.yml, roles/fapolicyd_rules), the workflow's plan,
the line split and the one report: a block told apart from an audited allow
(plugins/module_utils/site_fapolicyd.py), the clean-up each review finding becomes and the file's new name
(roles/fapolicyd_rules/library/site_fapolicyd_rules.py), the plan from the approved lines, the rules file edit, the way
back and the report (plugins/filter/fapolicyd_filters.py).
    python3 tests/test_fapolicyd_rules.py"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("ansible.module_utils.site_fapolicyd",
                                               os.path.join(HERE, "..", "plugins", "module_utils", "site_fapolicyd.py"))
sf = importlib.util.module_from_spec(_spec)
sys.modules["ansible.module_utils.site_fapolicyd"] = sf
_spec.loader.exec_module(sf)
sys.path.insert(0, os.path.join(HERE, "..", "plugins", "filter"))
sys.path.insert(0, os.path.join(HERE, "..", "roles", "fapolicyd_rules", "library"))
import fapolicyd_filters as ff  # noqa: E402
import site_fapolicyd_rules as fr  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import head_of  # noqa: E402

RULES = {"5": "deny_audit perm=any pattern=ld_so : all", "13": "deny_audit perm=execute all : all",
         "20": "allow_audit perm=open all : dir=/srv/audited/"}


def ev(resp, fan_info="13", fan_type="rule_info"):
    return {"fan": {"resp": resp, "fan_type": fan_type, "fan_info": fan_info}}


class BlockTest(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(sf.block_kind(ev("deny"), RULES, False), "denied")
        self.assertEqual(sf.block_kind(ev("2"), RULES, False), "denied")                        # raw, not ausearch -i
        # permissive: fapolicyd answers allow and keeps the audit bit - a deny rule's number makes it a would-be block
        self.assertEqual(sf.block_kind(ev("allow", "13"), RULES, True), "would deny")
        self.assertEqual(sf.block_kind(ev("1", "13"), RULES, True), "would deny")
        self.assertEqual(sf.block_kind(ev("allow", "20"), RULES, True), "")                     # an allow_audit rule's allow
        self.assertEqual(sf.block_kind(ev("allow", "20"), RULES, False), "")
        # no rule info (a RHEL 8 kernel): any audited allow while permissive, none while enforcing
        self.assertEqual(sf.block_kind(ev("allow", "", ""), RULES, True), "would deny")
        self.assertEqual(sf.block_kind(ev("allow", "", ""), RULES, False), "")
        # a number the rules no longer have (they changed since): as without rule info
        self.assertEqual(sf.block_kind(ev("allow", "99"), RULES, True), "would deny")

    def test_rule_number_hex_or_decimal(self):
        # the kernel writes fan_info in hex; ausearch -i of audit 3.1+ writes it in decimal (fan_type=rule_info), older leaves both
        self.assertEqual(sf.fan_rule({"fan_type": "rule_info", "fan_info": "16"}), "16")
        self.assertEqual(sf.fan_rule({"fan_type": "1", "fan_info": "10"}), "16")
        self.assertEqual(sf.fan_rule({"fan_type": "0", "fan_info": "0"}), "")
        self.assertEqual(sf.block_kind({"fan": {"resp": "allow", "fan_type": "1", "fan_info": "D"}}, RULES, True), "would deny")   # 0xD = 13

    def test_rule_list(self):
        out = "-> %languages=application/x-bytecode.python\n1. allow perm=any uid=0 : dir=/var/tmp/\n13. deny_audit perm=execute all : all\n"
        self.assertEqual(sf.rule_list(out), {"1": "allow perm=any uid=0 : dir=/var/tmp/", "13": "deny_audit perm=execute all : all"})

    def test_event_time(self):
        self.assertIsNotNone(fr.event_epoch("10/30/2026 08:00:01"))
        self.assertIsNone(fr.event_epoch("yesterday"))


class CleanupTest(unittest.TestCase):
    def test_what_each_finding_becomes(self):
        files = [("50-local.rules", "allow perm=open all : dir=/srv/data/\nallow perm=open all : dir=/srv/data/\n"
                                    "allow perm=execute all : dir=/home/*/bin/\nallow perm=execute all : path=/usr/bin/ls\n"
                                    "allow perm=any all : dir=/usr/lib/\nallow perm=any all : all\nallow perm=execute all : dir=/home/\n"
                                    "allow perm=any exe=/usr/bin/java : dir=/usr/lib/\n")]
        out = sf.review_rules(files, lambda p: "coreutils-8.32" if p == "/usr/bin/ls" else "")
        got = dict(((f["line"], f["rule"]), fr.cleanup_of(f)) for f in out)
        self.assertEqual(got[(2, "allow perm=open all : dir=/srv/data/")], ("remove", fr.SAME))           # the later repeat
        self.assertEqual(got[(3, "allow perm=execute all : dir=/home/*/bin/")], ("remove", fr.SAME))      # matches nothing
        # 1.158.0 gate: RPM-owned, but "all" also matches an untrusted root program - never proposed for removal
        self.assertNotIn((4, "allow perm=execute all : path=/usr/bin/ls"), got)
        # a system folder for any program: its text names RPM-owned files too - it blocks more, not the same
        self.assertEqual(got[(5, "allow perm=any all : dir=/usr/lib/")], ("remove", fr.STRICTER))
        self.assertEqual(got[(6, "allow perm=any all : all")], ("remove", fr.STRICTER))
        self.assertEqual(got[(7, "allow perm=execute all : dir=/home/")], ("remove", fr.STRICTER))
        self.assertIsNone(got[(8, "allow perm=any exe=/usr/bin/java : dir=/usr/lib/")])                   # a person decides
        self.assertEqual(got[(0, "")], ("rename", fr.LOOSER))                                              # sorts after 41

    def test_rename_with_deny_rules_blocks_more(self):
        d = tempfile.mkdtemp()
        try:
            for x in ("rules.d", "trust.d"):
                os.mkdir(os.path.join(d, x))
            with open(os.path.join(d, "rules.d", "50-mixed.rules"), "w") as f:
                f.write("allow perm=open all : dir=/srv/x/\ndeny_audit perm=execute all : dir=/srv/y/\n")
            with open(os.path.join(d, "rules.d", "51-allow.rules"), "w") as f:
                f.write("allow perm=open all : dir=/srv/z/\n")
            got = dict((c["file"], (c["effect"], c["stricter"])) for c in self.read_changes(d) if c["kind"] == "rename")
            self.assertEqual(got["50-mixed.rules"], (fr.RENAMED_DENY, True))
            self.assertEqual(got["51-allow.rules"], (fr.LOOSER, False))
        finally:
            import shutil
            shutil.rmtree(d)

    @staticmethod
    def read_changes(d):
        class M(object):
            params = {"since": "today", "dir": d, "own_rules": "36-site-approved.rules", "own_trust": "site-approved", "never_edit": [],
                      "labels": "", "programs": [], "paths": [], "user_dirs": ["/home/"], "hash_max_mb": 1, "max_groups": 10, "timeout": 5,
                      "offer": [], "storage_conf": os.path.join(d, "no-storage.conf")}

            @staticmethod
            def get_bin_path(name):
                return None
        with open(os.path.join(d, "fapolicyd.conf"), "w") as f:
            f.write("permissive = 0\n")
        saved = fr.run
        fr.run = lambda args, t: ((0, "fapolicyd-1.4.5", "") if args[:2] == ["rpm", "-q"] and args[-1] == "fapolicyd" and len(args) == 3
                                  else (0, "active", "") if args[0] == "systemctl" else (1, "", "<no matches>"))
        try:
            return fr.Reader(M()).read()["changes"]
        finally:
            fr.run = saved

    def test_renamed(self):
        self.assertEqual(fr.renamed("99-local.rules", set()), "39-local.rules")
        self.assertEqual(fr.renamed("local.rules", set(["39-local.rules"])), "38-local.rules")

    def test_trusted_lines(self):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "trust.d"))
            with open(os.path.join(d, "fapolicyd.trust"), "w") as f:
                f.write("# AUTOGENERATED FILE VERSION 3\n# /home/user/my-ls 1 ab\n/opt/a 10 aa\n")
            with open(os.path.join(d, "trust.d", "app"), "w") as f:
                f.write("/opt/b 20 bb\n")
            t = fr.trusted_lines(d)
        self.assertEqual((t["/opt/a"][:2], t["/opt/b"][:2]), (("10", "aa"), ("20", "bb")))
        self.assertNotIn("/home/user/my-ls", t)


SHA = "a" * 64


def host(**kw):
    h = {"state": "read", "error": "", "active": "active", "permissive": False, "version": "fapolicyd-1.4.5", "by_hand": [], "blocks": [],
         "own_rules": "/etc/fapolicyd/rules.d/36-site-approved.rules", "own_rules_exists": False,
         "own_trust": "/etc/fapolicyd/trust.d/site-approved", "own_trust_exists": True,
         "changes": [{"kind": "trust", "path": "/opt/app/tool", "size": 51, "sha256": SHA, "line": "trust file: /opt/app/tool size 51 sha256 " + SHA},
                     {"kind": "rule", "rule": "allow perm=any all : dir=/var/lib/containers/storage/overlay/",
                      "line": "allow rule: allow perm=any all : dir=/var/lib/containers/storage/overlay/"},
                     {"kind": "remove", "file": "50-local.rules", "rule": "allow perm=open all : dir=/srv/data/", "stricter": False,
                      "line": "remove rule: 50-local.rules: allow perm=open all : dir=/srv/data/", "effect": fr.SAME},
                     {"kind": "remove", "file": "50-local.rules", "rule": "allow perm=any all : dir=/usr/lib/", "stricter": True,
                      "line": "remove rule: 50-local.rules: allow perm=any all : dir=/usr/lib/", "effect": fr.STRICTER},
                     {"kind": "rename", "file": "50-local.rules", "to": "39-local.rules", "line": "rename rules file: 50-local.rules -> 39-local.rules"},
                     {"kind": "permissive", "from": "0", "to": "1", "line": "permissive: 0 -> 1"}]}
    h.update(kw)
    return h


class AnsibleTmpTest(unittest.TestCase):
    """1.79.15: a rule that lets Ansible's module files run from its remote tmp is never proposed for removal."""
    HOMES = {"ansible-sa": "/home/ansible-sa", "root": "/root", "svc": "/home/svc"}

    def dirs(self, users=("ansible-sa", "root"), tmps=("~/.ansible/tmp",)):
        return fr.ansible_dirs(list(users), list(tmps), self.HOMES.get)

    def test_dirs(self):
        self.assertEqual(self.dirs(), ["/home/ansible-sa/.ansible/tmp", "/root/.ansible/tmp"])
        self.assertEqual(self.dirs(tmps=("/srv/ans/tmp/", "~/.ansible/tmp")),
                         ["/home/ansible-sa/.ansible/tmp", "/root/.ansible/tmp", "/srv/ans/tmp"])
        self.assertEqual(self.dirs(users=("nobody-here",)), [])                 # no home: ~ is nothing
        self.assertEqual(fr.ansible_dirs([], ["~/.ansible/tmp"], self.HOMES.get), [])
        self.assertEqual(fr.ansible_dirs([], ["~svc/jobtmp", "~nobody/x", "rel/tmp"], self.HOMES.get), ["/home/svc/jobtmp"])

    def test_needed(self):
        d = self.dirs()
        need = fr.needed_by_ansible
        self.assertEqual(need("allow perm=any all : ftype=text/plain dir=/home/ansible-sa/.ansible/tmp/", d), "/home/ansible-sa/.ansible/tmp")
        self.assertEqual(need("allow perm=any all : dir=/home/ansible-sa/.ansible/tmp/ansible-tmp-1/", d), "/home/ansible-sa/.ansible/tmp")
        self.assertEqual(need("allow perm=any all : dir=/home/ansible-sa/", d), "/home/ansible-sa/.ansible/tmp")   # a parent
        self.assertEqual(need("allow perm=any all : dir=/root/.ansible/tmp/", d), "/root/.ansible/tmp")
        self.assertEqual(need("allow perm=any all : ftype=text/plain dir=/var/tmp/.ansible-ansible-sa/", d), "/var/tmp/.ansible-ansible-sa")
        self.assertEqual(need("allow perm=any all : dir=/root/", d), "/root/.ansible/tmp")                      # root's home
        # a comma list: each value on its own
        self.assertEqual(need("allow perm=any all : dir=/home/shared/,/home/svc/.ansible/tmp/", d), "/home/svc/.ansible/tmp")
        # any .ansible folder, whoever logs in (the login user may be one the host cannot tell)
        self.assertEqual(need("allow perm=any all : dir=/home/other/.ansible/tmp/", d), "/home/other/.ansible/tmp")
        self.assertEqual(need("allow perm=any all : dir=/home/svc/jobtmp/", fr.ansible_dirs([], ["~svc/jobtmp"], self.HOMES.get)),
                         "/home/svc/jobtmp")
        # generic folders and others: reviewed as before (the user's /var/tmp/ rule went, and that was fine)
        for rule in ("allow perm=any all : ftype=text/plain dir=/var/tmp/", "allow perm=any all : dir=/home/",
                     "allow perm=any all : dir=/tmp/", "allow perm=execute all : dir=/home/other/bin/",
                     "allow perm=any all : dir=/home/shared/,/srv/app/", "allow perm=any all : all"):
            self.assertEqual(need(rule, d), "", rule)

    def test_review_keeps_it(self):
        home = "/home/ansible-sa"
        text = ("allow perm=any all : ftype=text/plain dir=/var/tmp/\n"
                "allow perm=any all : ftype=text/plain dir=%s/.ansible/tmp/\n" % home)
        found = sf.review_rules([("25-remote.rules", text)], lambda p: "")
        removable = [f for f in found if fr.cleanup_of(f) and fr.cleanup_of(f)[0] == "remove"]
        self.assertEqual(sorted(set(f["line"] for f in removable)), [1, 2])     # both flagged by the review ...
        kept = [f for f in removable if fr.needed_by_ansible(f["rule"], self.dirs())]
        self.assertEqual([f["line"] for f in kept], [2])                         # ... the Ansible one never proposed

    def test_report_section(self):
        h = {"_fr": {"state": "read", "error": "", "active": "active", "changes": [], "blocks": [], "by_hand": [], "review": [],
                     "kept": ["25-remote.rules line 2: allow perm=any all : dir=/home/x/.ansible/tmp/ - needed by Ansible: kept"]}}
        rep = ff.fapolicyd_rules_job_report([h], ["ra01.example.mil"])
        rep = rep.get("report", rep)
        s = {x["title"]: x for x in rep["sections"]}
        self.assertIn("Kept: needed by Ansible", s)
        self.assertIn("pipelining = True", s["Kept: needed by Ansible"]["text"])
        self.assertTrue(s["Kept: needed by Ansible"]["lines"][0].startswith("ra01.example.mil: 25-remote.rules line 2"))


class GuardTest(unittest.TestCase):
    """1.79.15: the way back armed on the host - it puts everything back by itself unless disarmed - and restore()."""
    RESTORE = open(os.path.join(HERE, "..", "roles", "fapolicyd_fix", "files", "fapolicyd_restore.sh")).read()

    def setUp(self):
        import subprocess
        self.sp = subprocess
        self.d = tempfile.mkdtemp()
        self.bin = os.path.join(self.d, "bin")
        os.mkdir(self.bin)
        # a fake systemctl: the state in a file; restart -> active, stop -> inactive
        st = os.path.join(self.d, "state")
        with open(os.path.join(self.bin, "systemctl"), "w") as f:
            f.write("#!/bin/sh\nst=%s\ncase $1 in restart) echo active > $st ;; stop) echo inactive > $st ;; "
                    "is-active) cat $st; [ \"$(cat $st)\" = active ] ;; esac\n" % st)
        os.chmod(os.path.join(self.bin, "systemctl"), 0o755)
        with open(st, "w") as f:
            f.write("active\n")
        self.st = st
        self.folder = os.path.join(self.d, "x.fapolicyd-rules")
        os.mkdir(self.folder)
        self.target = os.path.join(self.d, "25-remote.rules")
        with open(self.target, "w") as f:
            f.write("changed\n")
        with open(os.path.join(self.folder, "rules.25-remote.rules"), "w") as f:
            f.write("as it was\n")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, ignore_errors=True)

    def script(self, was):
        back = "back() {\n    cp %s %s\n}\n" % (os.path.join(self.folder, "rules.25-remote.rules"), self.target)
        return back + self.RESTORE + "\nrestore %s\n" % was

    def sh(self, text):
        env = dict(os.environ, PATH=self.bin + ":" + os.environ["PATH"])
        return self.sp.run(["/bin/sh", "-c", text], env=env, stdout=self.sp.PIPE, stderr=self.sp.STDOUT, universal_newlines=True)

    def test_restore(self):
        with open(self.st, "w") as f:
            f.write("active\n")
        r = self.sh(self.script("inactive"))                                   # the change started it: stopped again
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("STATE inactive", r.stdout)
        self.assertEqual(open(self.target).read(), "as it was\n")
        r = self.sh(self.script("active"))
        self.assertEqual((r.returncode, r.stdout.split()[-1]), (0, "active"))

    def test_restore_says_when_it_is_not_as_it_was(self):
        with open(os.path.join(self.bin, "systemctl"), "a") as f:
            f.write("exit 1\n")                                                # restart does nothing, is-active fails
        with open(self.st, "w") as f:
            f.write("failed\n")
        r = self.sh(self.script("active"))
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_guard_fires(self):
        import time
        r = self.sh(ff.fapolicyd_guard_arm(self.script("active"), self.folder, 1))
        self.assertTrue(r.stdout.startswith("GUARD pid "), r.stdout)               # not root here: a background shell
        for _ in range(40):
            if open(self.target).read() == "as it was\n":
                break
            time.sleep(0.25)
        self.assertEqual(open(self.target).read(), "as it was\n")
        self.assertFalse(os.path.exists(os.path.join(self.folder, "armed")))

    def test_guard_disarmed(self):
        import time
        r = self.sh(ff.fapolicyd_guard_arm(self.script("active"), self.folder, 2))
        d = self.sh(ff.fapolicyd_guard_disarm({"stdout_lines": r.stdout.splitlines()}, self.folder))
        self.assertEqual(d.returncode, 0)
        time.sleep(3)
        self.assertEqual(open(self.target).read(), "changed\n")

    def test_disarm_text(self):
        t = ff.fapolicyd_guard_disarm({"stdout_lines": ["GUARD unit fapolicyd-guard-ansibleab12", "GUARD pid 12; rm -rf /"]}, "/tmp/a")
        self.assertIn("systemctl stop fapolicyd-guard-ansibleab12.timer", t)
        self.assertNotIn("rm -rf", t)
        self.assertIn("rm -f /tmp/a/armed", t)


class PodmanTest(unittest.TestCase):
    """podman's storage before anything of it is blocked (fapolicyd_rules_offer: podman)"""
    DIRS = {"/var/lib/containers/storage/overlay": ["l", "a1", "b2"], "/home/ann/.local/share/containers/storage/overlay": ["l", "c3"],
            "/home/bob/.local/share/containers/storage/overlay": ["l"], "/srv/c/joe/overlay": ["d4"]}
    USERS = [{"name": "ann", "uid": 1001, "home": "/home/ann"}, {"name": "bob", "uid": 1002, "home": "/home/bob"},
             {"name": "svc", "uid": 999, "home": "/home/svc"}]

    def test_root_and_users_with_images(self):
        got = sf.podman_storage_rules("/var/lib/containers/storage", "", self.USERS, self.DIRS.get)
        self.assertEqual([(x["user"], x["rule"]) for x in got],
                         [("root", "allow perm=any all : dir=/var/lib/containers/storage/overlay/"),
                          ("ann", "allow perm=any all : dir=/home/ann/.local/share/containers/storage/overlay/")])   # bob: no image
        self.assertIn("root's storage /var/lib/containers/storage has 2 image layer(s)", got[0]["why"])
        self.assertNotIn("own storage", got[0]["note"])
        self.assertIn("ann's own storage: anything they put there may then run", got[1]["note"])

    def test_storage_conf_paths_and_none(self):
        got = sf.podman_storage_rules("/srv/graph", "/srv/c/$USER", [{"name": "joe", "uid": 1003, "home": "/home/joe"}], self.DIRS.get)
        self.assertEqual([x["rule"] for x in got], ["allow perm=any all : dir=/srv/c/joe/overlay/"])
        self.assertEqual(sf.podman_storage_rules("/var/lib/containers/storage", "", [], lambda d: None), [])
        self.assertEqual(sf.podman_storage_rules("/srv/my graph", "", [], lambda d: ["x"]), [])          # a space: no rule

    def test_storage_rule_unchanged(self):
        self.assertEqual(sf.user_storage({"name": "ann", "uid": 1001, "home": "/home/ann/"}, ""), "/home/ann/.local/share/containers/storage")
        self.assertEqual(sf.user_storage({"name": "ann", "uid": 1001, "home": "/home/ann"}, "$HOME/ct/$UID"), "/home/ann/ct/1001")


class PlanTest(unittest.TestCase):
    def test_order_and_action(self):
        h = host()
        p = ff.fapolicyd_rules_job_plan(h, [c["line"] for c in h["changes"] if c["kind"] != "permissive"])
        self.assertEqual([c["kind"] for c in p["apply"]], ["trust", "rule", "remove", "rename"])
        self.assertEqual(p["action"], "rules")
        self.assertEqual(p["remove"], {"50-local.rules": ["allow perm=open all : dir=/srv/data/"]})
        self.assertEqual(p["refused"][0]["line"], "remove rule: 50-local.rules: allow perm=any all : dir=/usr/lib/")   # enforcing
        self.assertEqual(p["trust_lines"], ["/opt/app/tool 51 " + SHA])
        self.assertEqual(ff.fapolicyd_rules_job_plan(h, [h["changes"][0]["line"]])["action"], "update")
        self.assertEqual(ff.fapolicyd_rules_job_plan(h, [h["changes"][0]["line"], "permissive: 0 -> 1"])["action"], "restart")

    def test_stricter_not_with_enforcing_in_the_same_run(self):
        line = "remove rule: 50-local.rules: allow perm=any all : dir=/usr/lib/"
        h = host(permissive=True)
        h["changes"].append({"kind": "permissive", "from": "1", "to": "0", "line": "permissive: 1 -> 0"})
        p = ff.fapolicyd_rules_job_plan(h, [line, "permissive: 1 -> 0"])
        self.assertEqual(([c["kind"] for c in p["apply"]], p["refused"][0]["line"]), (["permissive"], line))
        self.assertIn("enforce in a later run", p["refused"][0]["why"])

    def test_stricter_while_permissive_or_asked(self):
        line = "remove rule: 50-local.rules: allow perm=any all : dir=/usr/lib/"
        self.assertEqual(len(ff.fapolicyd_rules_job_plan(host(permissive=True), [line])["apply"]), 1)
        self.assertEqual(len(ff.fapolicyd_rules_job_plan(host(), [line], True)["apply"]), 1)

    def test_bad_and_not_here(self):
        h = host()
        for line in ("rm -rf /", h["changes"][0]["line"] + " (web01)", "trust file: /opt/app/tool", "remove rule: 50-local.rules:"):
            self.assertEqual(len(ff.fapolicyd_rules_job_plan(h, [line])["bad"]), 1, line)
        p = ff.fapolicyd_rules_job_plan(h, ["trust file: /opt/app/tool size 52 sha256 " + SHA])      # the file changed since
        self.assertEqual((p["apply"], p["not_here"]), ([], ["trust file: /opt/app/tool size 52 sha256 " + SHA]))

    def test_edit(self):
        text = "# site\nallow  perm=open all : dir=/srv/data/\nallow perm=open all : dir=/srv/data/\nallow perm=any all : all\n"
        out = ff.fapolicyd_rules_job_edit(text, ["allow perm=open all : dir=/srv/data/"], "approved 2026-10-30")
        self.assertEqual(out.splitlines(), ["# site", "allow  perm=open all : dir=/srv/data/",
                                            "# removed by site-automation (fapolicyd rules job, approved 2026-10-30): allow perm=open all : dir=/srv/data/",
                                            "allow perm=any all : all"])

    def test_new_file(self):
        out = ff.fapolicyd_rules_job_file(["allow perm=open all : dir=/srv/a/"], ["allow perm=open all : dir=/srv/a/", "allow perm=any all : dir=/x/"])
        self.assertEqual([x for x in out.splitlines() if not x.startswith("#")], ["allow perm=open all : dir=/srv/a/", "allow perm=any all : dir=/x/"])

    def test_backups_and_way_back_agree(self):
        h = host(permissive=True)
        p = ff.fapolicyd_rules_job_plan(h, [c["line"] for c in h["changes"] if c["kind"] != "permissive"] + ["permissive: 0 -> 1"])
        names = [n for _, n in ff.fapolicyd_rules_job_backups(p, h)]
        self.assertEqual(names, ["own.trust", "rules.50-local.rules", "fapolicyd.conf"])     # own.rules did not exist
        back = ff.fapolicyd_rules_job_rollback(p, h, "/tmp/x")
        for n in names:
            self.assertIn("/tmp/x/" + n, back)
        self.assertIn("rm -f /etc/fapolicyd/rules.d/36-site-approved.rules || rc=1", back)    # it did not exist: taken out
        self.assertIn("mv -f /etc/fapolicyd/rules.d/39-local.rules /etc/fapolicyd/rules.d/50-local.rules", back)
        self.assertLess(back.index("mv -f"), back.index("cp -p /tmp/x/rules.50-local.rules"))   # renamed back before restored

    def test_lines_for_what_was_for_a_person(self):
        h = host(changes=[
            {"kind": "reinstall", "package": "coreutils-8.32-35.el9.x86_64", "path": "/usr/bin/ls",
             "line": "reinstall package: coreutils-8.32-35.el9.x86_64 (/usr/bin/ls does not match it)"},
            {"kind": "update", "path": "/opt/v/tool", "size": 9, "sha256": SHA, "file": "/etc/fapolicyd/trust.d/vendor",
             "line": "trust update: /opt/v/tool size 9 sha256 " + SHA},
            {"kind": "reload", "path": "/opt/v/x", "line": fr.RELOAD_LINE}])
        p = ff.fapolicyd_rules_job_plan(h, [fr.RELOAD_LINE, h["changes"][1]["line"], h["changes"][0]["line"]])
        self.assertEqual(([c["kind"] for c in p["apply"]], p["action"], p["bad"]), (["reinstall", "update", "reload"], "update", []))
        self.assertEqual(p["reinstall"], [{"package": "coreutils-8.32-35.el9.x86_64", "path": "/usr/bin/ls"}])
        self.assertEqual(p["trust_update"], [{"path": "/opt/v/tool", "file": "/etc/fapolicyd/trust.d/vendor", "entry": "/opt/v/tool 9 " + SHA}])
        self.assertEqual(ff.fapolicyd_split([fr.RELOAD_LINE, h["changes"][0]["line"]])["fix"], [])    # the rules part's
        names = [n for _, n in ff.fapolicyd_rules_job_backups(p, h)]
        self.assertEqual(names, ["upd._etc_fapolicyd_trust.d_vendor"])      # the vendor's trust file kept, put back
        self.assertIn("cp -p /tmp/x/upd._etc_fapolicyd_trust.d_vendor /etc/fapolicyd/trust.d/vendor", ff.fapolicyd_rules_job_rollback(p, h, "/tmp/x"))
        self.assertEqual(len(ff.fapolicyd_rules_job_plan(h, ["reinstall package: coreutils; rm -rf / (/usr/bin/ls does not match it)"])["bad"]), 1)

    def test_rpm_verify(self):
        class M(object):
            params = {"offer": ["update", "reload", "reinstall", "large"]}
        r = fr.Reader(M())
        out = "S.5....T.  c /etc/x.conf\n.......T.    /usr/bin/ls\nS.5....T.    /usr/bin/cat\nmissing     /usr/bin/gone\n"
        orig = fr.run
        fr.run = lambda argv, t: (1, out, "")
        try:
            self.assertEqual((r.rpm_changed("coreutils", "/usr/bin/cat"), r.rpm_changed("coreutils", "/usr/bin/ls"),
                              r.rpm_changed("coreutils", "/usr/bin/true")), (True, False, False))
            fr.run = lambda argv, t: (2, "", "error")
            self.assertIsNone(r.rpm_changed("other", "/usr/bin/x"))       # rpm cannot say: for a person, as before
        finally:
            fr.run = orig


RUNTIME_I = """----
type=PROCTITLE msg=audit(12/03/2026 10:15:01.120:701) : proctitle=/usr/bin/conmon --api-version 1 -c 0123456789ab
type=PATH msg=audit(12/03/2026 10:15:01.120:701) : item=0 name=/lib64/libsystemd.so.0 inode=1 dev=fd:00 obj=system_u:object_r:lib_t:s0 nametype=NORMAL
type=SYSCALL msg=audit(12/03/2026 10:15:01.120:701) : arch=x86_64 syscall=openat success=no exit=EPERM ppid=99030 pid=99031 uid=root comm=3 exe=/ subj=system_u:system_r:container_runtime_t:s0
type=FANOTIFY msg=audit(12/03/2026 10:15:01.120:701) : resp=deny fan_type=rule_info fan_info=17 subj_trust=no obj_trust=yes
"""
# 1.158.0: as the lab's real records are - items=0, no PATH record (the 1.157.0 offer needed one and never fired)
CRUN_NOPATH = """----
type=PROCTITLE msg=audit(12/04/2026 09:46:13.768:11047) : proctitle=/usr/bin/crun --systemd-cgroup --log-format=json
type=SYSCALL msg=audit(12/04/2026 09:46:13.768:11047) : arch=x86_64 syscall=openat success=no exit=EPERM items=0 ppid=26124 pid=26125 uid=root comm=3 exe=/ subj=unconfined_u:unconfined_r:container_runtime_t:s0
type=FANOTIFY msg=audit(12/04/2026 09:46:13.768:11047) : resp=deny fan_type=rule_info fan_info=5 subj_trust=no obj_trust=yes
"""
RUNC_NOPATH = """----
type=SYSCALL msg=audit(12/04/2026 09:50:03.171:13466) : arch=x86_64 syscall=openat success=no exit=EPERM items=0 ppid=31497 pid=31505 uid=root comm=6 exe=/runc subj=system_u:system_r:container_runtime_t:s0
type=FANOTIFY msg=audit(12/04/2026 09:50:03.171:13466) : resp=deny fan_type=rule_info fan_info=5 subj_trust=no obj_trust=yes
"""
FIELD_RULE = "allow perm=open uid=0 trust=0 comm=3 : ftype=application/x-sharedlib trust=1"
CRUN8 = ["allow perm=open uid=0 exe=/ comm=3 trust=0 : " + o for o in (
    "ftype=application/x-sharedlib trust=1", "path=/etc/ld.so.cache", "path=/etc/passwd", "path=/etc/nsswitch.conf",
    "dir=/usr/share/zoneinfo/", "dir=/run/crun/", "dir=/run/containers/", "dir=/var/lib/containers/")]
RUNC2 = ["allow perm=open uid=0 exe=/runc trust=0 : ftype=application/x-sharedlib trust=1",
         "allow perm=open uid=0 exe=/runc trust=0 : path=/etc/ld.so.cache"]


class ProfileTest(unittest.TestCase):
    """1.158.0: the container profile - what runs containers on the host (rootful podman with crun or runc and its
    storage, docker / containerd as root; rootless only: nothing), the runtimes' own denials over a wider window, one
    line to approve, its own 04-site-container-profile.rules written. Never exe=/ from the generic rule maker."""

    def read(self, d, audit, ctr=None, info=None, units=None, wide=None, users=None, journal=""):
        ctr = ctr or {}

        class M(object):
            params = {"since": "today", "dir": d, "own_rules": "36-site-approved.rules", "own_trust": "site-approved", "never_edit": [],
                      "labels": r"(^|:)(container_[a-z0-9_]*_t|spc_t)(:|$)", "programs": ["podman", "crun", "runc", "conmon"],
                      "paths": [], "user_dirs": ["/home/"], "hash_max_mb": 1, "max_groups": 10, "timeout": 5,
                      "offer": [], "storage_conf": ctr.get("storage_conf", os.path.join(d, "no-storage.conf")),
                      "ctr_path": ctr.get("path", ""), "ctr_since": "week-ago", "ctr_journal_days": 7,
                      "ctr_containers_conf": ctr.get("conf", []), "ctr_quadlet_dirs": ctr.get("quadlet", [])}

            @staticmethod
            def get_bin_path(name):
                return None
        with open(os.path.join(d, "fapolicyd.conf"), "w") as f:
            f.write("permissive = 0\n")
        saved, saved_users = fr.run, fr.Reader.users
        calls = []

        def run(args, t):
            calls.append(args)
            if args[:2] == ["rpm", "-q"] and args[-1] == "fapolicyd" and len(args) == 3:
                return 0, "fapolicyd-1.4.5", ""
            if args[0] == "systemctl":
                if args[-1] in ("docker", "docker.socket", "containerd"):
                    return (0, (units or {}).get(args[-1], "inactive"), "") if args[1] == "is-active" else (0, "disabled", "")
                return 0, "active", ""
            if args[0] == "ausearch":
                if "week-ago" in args and wide == "TIMEOUT":
                    return 124, "", "timed out after 5 seconds"
                if "week-ago" in args and wide is not None:
                    return 0, wide, ""
                return (0, audit, "") if audit else (1, "", "<no matches>")
            if args[0].endswith("podman") and args[1:2] == ["info"]:
                return (0, json.dumps(info), "") if info else (125, "", "error")
            if args[0] == "journalctl":
                calls.append(["journal-args"] + args)
                return (0, journal, "") if journal else (1, "", "")
            return 1, "", "<no matches>"
        fr.run = run
        fr.Reader.users = lambda self: list(users or [])
        try:
            r = fr.Reader(M()).read()
            r["_calls"] = calls
            return r
        finally:
            fr.run, fr.Reader.users = saved, saved_users

    def dirs(self, d):
        for x in ("rules.d", "trust.d"):
            os.makedirs(os.path.join(d, x), exist_ok=True)

    def tool(self, d, name):
        b = os.path.join(d, "bin")
        os.makedirs(b, exist_ok=True)
        p = os.path.join(b, name)
        with open(p, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(p, 0o755)
        return b

    def test_profile_is_the_lab_file(self):
        lab = sf.profile_rules(sf.container_profile({"crun", "runc"}, "/data/containers/storage"))
        self.assertEqual(lab, CRUN8 + ["allow perm=open uid=0 exe=/ comm=3 trust=0 : dir=/data/containers/"] + RUNC2)
        self.assertEqual(sf.profile_rules(sf.container_profile({"crun"}, "/var/lib/containers/storage")), CRUN8)
        self.assertEqual(sf.profile_rules(sf.container_profile({"runc"})), RUNC2)
        podman_runc = sf.profile_rules(sf.container_profile({"runc"}, "/var/lib/containers/storage", "", True))
        self.assertIn("allow perm=open uid=0 exe=/runc trust=0 : dir=/run/runc/", podman_runc)
        self.assertIn("allow perm=open uid=0 exe=/runc trust=0 : dir=/var/lib/containers/", podman_runc)
        self.assertFalse([r for r in lab + podman_runc if "perm=open" not in r or "execute" in r])

    def test_storage_folders(self):
        self.assertEqual(sf.storage_dir("/var/lib/containers/storage"), "dir=/var/lib/containers/")
        self.assertEqual(sf.storage_dir("/data/containers/storage/"), "dir=/data/containers/")
        self.assertEqual(sf.storage_dir("/storage"), "dir=/storage/")            # its parent is / - the graphroot itself
        self.assertEqual(sf.storage_dir("/srv/pods"), "dir=/srv/pods/")
        self.assertEqual(sf.storage_dir("/usr"), "")                              # a system folder: never
        self.assertEqual(sf.storage_dir("/data/my storage"), "")
        self.assertEqual(sf.run_dir("/run/containers/storage"), "")
        self.assertEqual(sf.run_dir("/var/run/podman-root"), "dir=/run/podman-root/")
        self.assertEqual(sf.containers_conf_runtime(['[engine]\nruntime = "runc"\n', '[engine]\n# runtime = "crun"\n']), "runc")
        self.assertEqual(sf.containers_conf_runtime(['[containers]\nruntime = "runc"\n']), "")
        self.assertEqual(sf.storage_runroot('runroot = "/run/x/storage"\n'), "/run/x/storage")

    def test_runtime_of(self):
        e = sf.parse_events(CRUN_NOPATH)[0]
        self.assertEqual((sf.runtime_of(e), sf.event_path(e)[0]), ("crun", ""))
        self.assertEqual(sf.runtime_of(sf.parse_events(RUNC_NOPATH)[0]), "runc")
        self.assertEqual(sf.runtime_of({"syscall": {"exe": "/usr/bin/bash", "comm": "3"}}), "")

    def test_denied_crun_no_path_gets_the_profile(self):
        # the field case: no podman found by its file, but crun run from memory denied (items=0, no PATH)
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            r = self.read(d, CRUN_NOPATH)
            prof = [c for c in r["changes"] if c["kind"] == "profile"]
            self.assertEqual(len(prof), 1, r["changes"])
            self.assertEqual(prof[0]["line"], "container profile: 04-site-container-profile.rules - crun seen denied - 8 rules")
            self.assertTrue(sf.PROFILE_FORM.match(prof[0]["line"]))
            self.assertEqual(prof[0]["rules"], CRUN8)
            self.assertTrue(all(x in prof[0]["content"] for x in CRUN8))
            self.assertEqual(r["blocks"][0]["where"], "container runtime run from memory")
            self.assertEqual(r["blocks"][0]["change"], prof[0]["line"])
            self.assertFalse([c for c in r["changes"] if c["kind"] == "rule"])        # never an exe=/ allow rule
            self.assertTrue(any(a[:2] == ["ausearch", "--input-logs"] for a in r["_calls"]))
            self.assertTrue(all("--input-logs" in a for a in r["_calls"] if a[0] == "ausearch"))
            # the plan: the whole file, its way back (it did not exist: taken out again)
            plan = ff.fapolicyd_rules_job_plan(r, [prof[0]["line"]])
            self.assertEqual((plan["profile"]["rules"], plan["action"], plan["add_runtime"]), (CRUN8, "rules", []))
            self.assertEqual(ff.fapolicyd_rules_job_backups(plan, r), [])
            self.assertIn("rm -f %s/rules.d/04-site-container-profile.rules || rc=1" % d, ff.fapolicyd_rules_job_rollback(plan, r, "/tmp/b"))
            self.assertEqual(ff.fapolicyd_split([prof[0]["line"]]), {"fix": [], "rules": [prof[0]["line"]]})

    def test_wider_window_and_journal(self):
        # nothing denied today (the job's window): the week's runc denial and crun's error in the journal still count
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            r = self.read(d, "", wide=RUNC_NOPATH,
                          journal="2026-12-03T10:00:00+0100 h conmon[1]: crun: error while loading shared libraries: libsystemd.so.0: "
                                  "cannot open shared object file: Operation not permitted\n")
            c = r["containers"]
            self.assertEqual((c["denials"]["runc"], c["denials"]["journal"], c["seen"]), (1, 1, ["crun", "runc"]))
            prof = [x for x in r["changes"] if x["kind"] == "profile"]
            self.assertEqual(prof[0]["rules"], CRUN8 + RUNC2)
            self.assertIn("runtime denial(s) since week-ago", prof[0]["why"])

    def test_rootful_podman_detected_without_a_denial(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            b = self.tool(d, "podman")
            g = os.path.join(d, "data", "containers", "storage")
            os.makedirs(os.path.join(g, "overlay", "abc"))
            os.makedirs(os.path.join(g, "overlay", "l"))
            with open(os.path.join(d, "storage.conf"), "w") as f:
                f.write('[storage]\ngraphroot = "%s"\n' % g)
            info = {"store": {"graphRoot": g, "runRoot": "/run/containers/storage"}, "host": {"ociRuntime": {"name": "crun"}}}
            r = self.read(d, "", ctr={"path": b, "storage_conf": os.path.join(d, "storage.conf")}, info=info)
            pod = r["containers"]["podman"]
            self.assertTrue(pod["rootful"] and pod["info"])
            self.assertEqual((pod["runtime"], pod["graphroot"]), ("crun", os.path.realpath(g)))
            self.assertIn("1 image layer(s)", pod["why"])
            prof = [x for x in r["changes"] if x["kind"] == "profile"][0]
            self.assertIn("allow perm=open uid=0 exe=/ comm=3 trust=0 : dir=%s/data/containers/" % os.path.realpath(d), prof["rules"])
            self.assertIn("podman crun - folders %s/data/containers/ - 9 rules" % os.path.realpath(d), prof["line"])
            self.assertEqual(r["containers"]["profile"]["state"], "missing 9 of 9 rules")
            # in place: in a file before 30-patterns.rules and loaded - nothing offered, run again
            with open(os.path.join(d, "rules.d", "04-site-container-profile.rules"), "w") as f:
                f.write(prof["content"])
            r2 = self.read(d, "", ctr={"path": b, "storage_conf": os.path.join(d, "storage.conf")}, info=info)
            self.assertFalse([x for x in r2["changes"] if x["kind"] == "profile"])
            self.assertEqual(r2["containers"]["profile"]["state"], "in place (9 rules)")

    def test_podman_runc_from_containers_conf(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            b = self.tool(d, "podman")
            q = os.path.join(d, "quadlet")
            os.makedirs(q)
            open(os.path.join(q, "db.container"), "w").close()
            conf = os.path.join(d, "containers.conf")
            with open(conf, "w") as f:
                f.write('[engine]\nruntime = "runc"\n')
            r = self.read(d, "", ctr={"path": b, "conf": [conf], "quadlet": [q]})
            pod = r["containers"]["podman"]
            self.assertEqual((pod["rootful"], pod["runtime"], pod.get("info")), (True, "runc", None))   # gate: quadlet only, no podman info
            self.assertIn("quadlet unit(s): db.container", pod["why"])
            prof = [x for x in r["changes"] if x["kind"] == "profile"][0]
            self.assertTrue(all(x.startswith("allow perm=open uid=0 exe=/runc trust=0 : ") for x in prof["rules"]))
            self.assertIn("allow perm=open uid=0 exe=/runc trust=0 : dir=/run/runc/", prof["rules"])

    def test_unused_podman_no_podman_info(self):
        # installed, nobody uses it: the profile offered, but podman info never runs (it would set up root's storage)
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            b = self.tool(d, "podman")
            self.tool(d, "crun")
            r = self.read(d, "", ctr={"path": b}, info={"store": {"graphRoot": "/x/storage"}})
            pod = r["containers"]["podman"]
            self.assertTrue(pod["rootful"])
            self.assertIn("no containers yet", pod["why"])
            self.assertFalse([a for a in r["_calls"] if a[0].endswith("podman")])
            self.assertEqual([x for x in r["changes"] if x["kind"] == "profile"][0]["rules"], CRUN8)

    def test_review_never_calls_profile_lines_rpm_owned(self):
        # /etc/passwd is RPM-owned (setup): the profile's path= lines are still needed (untrusted subject) - never "adds nothing"
        owned = lambda p: "setup-2.13" if p in ("/etc/passwd", "/etc/nsswitch.conf", "/etc/ld.so.cache") else ""
        text = "\n".join(CRUN8 + RUNC2) + "\n"
        self.assertEqual(sf.review_rules([("05-site-containers.rules", text)], owned), [])
        self.assertTrue(any(x["what"].startswith("RPM-owned") for x in sf.review_rules([("50-x.rules", "allow perm=open uid=0 trust=1 : path=/etc/passwd\n")], owned)))

    def test_rootless_only_needs_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            b = self.tool(d, "podman")
            os.makedirs(os.path.join(d, "home", "u1", ".local", "share", "containers", "storage", "overlay", "abc"))
            users = [{"name": "u1", "uid": 1001, "home": os.path.join(d, "home", "u1")}]
            r = self.read(d, "", ctr={"path": b}, users=users)
            self.assertFalse(r["containers"]["podman"]["rootful"])
            self.assertEqual(r["containers"]["rootless"], ["u1 (podman)"])
            self.assertEqual(r["containers"]["profile"]["state"], "not needed (rootless only)")
            self.assertFalse([x for x in r["changes"] if x["kind"] == "profile"])
            self.assertFalse([a for a in r["_calls"] if a[0].endswith("podman")])       # podman info only once rootful

    def test_docker_as_root(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            b = self.tool(d, "dockerd")
            self.tool(d, "containerd")
            r = self.read(d, "", ctr={"path": b}, units={"docker": "active"})
            dk = r["containers"]["docker"]
            self.assertEqual((dk["rootful"], dk["units"]), (True, {"docker": "active"}))
            prof = [x for x in r["changes"] if x["kind"] == "profile"][0]
            self.assertEqual((prof["rules"], prof["line"]),
                             (RUNC2, "container profile: 04-site-container-profile.rules - docker runc - 2 rules"))
            # docker installed but not running as root: nothing
            r = self.read(d, "", ctr={"path": b}, units={})
            self.assertFalse(r["containers"]["docker"]["rootful"])
            self.assertFalse([x for x in r["changes"] if x["kind"] == "profile"])

    def test_lab_file_counts_not_loaded_does_not(self):
        # the lab's hand-made 05-site-containers.rules has the lines: in place; fapolicyd that has not loaded them: missing
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            with open(os.path.join(d, "rules.d", "05-site-containers.rules"), "w") as f:
                f.write("\n".join(CRUN8) + "\n")
            with open(os.path.join(d, "compiled.rules"), "w") as f:
                f.write("")
            r = self.read(d, CRUN_NOPATH)            # fapolicyd-cli --list says nothing here (rc 1): files alone decide
            self.assertFalse([x for x in r["changes"] if x["kind"] == "profile"])
            self.assertIn("in place", r["blocks"][0]["note"])

    def test_not_a_runtime_is_by_hand(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            text = RUNTIME_I.replace("comm=3", "comm=foo").replace("/usr/bin/conmon", "/usr/bin/foo")
            r = self.read(d, text)
            self.assertFalse([c for c in r["changes"] if c["kind"] in ("rule", "trust", "reload", "profile")])
            self.assertTrue(any("runs from memory" in x for x in r["by_hand"]), r["by_hand"])

    def test_report_section(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            r = self.read(d, CRUN_NOPATH)
            hv = {"_fr": r}
            rep = ff.fapolicyd_rules_job_report([hv], ["h1"])
            sec = [s for s in rep["sections"] if s["title"] == "Container runtimes"][0]
            self.assertEqual(sec["rows"][0][0], "h1")
            self.assertIn("missing 8 of 8 rules", sec["rows"][0][5])
            for web in (False, True):
                allr = ff.fapolicyd_all_report([hv], ["h1"], web=web)
                self.assertIn("Container runtimes", [s["title"] for s in allr["sections"]])
            self.assertIn("profile missing 8 of 8", ff.fapolicyd_containers_text(r["containers"]))



class GateTest(unittest.TestCase):
    """1.158.0 gate (review-1580): each finding red before its fix, green after."""
    read = ProfileTest.read
    dirs = ProfileTest.dirs
    tool = ProfileTest.tool

    def test_g2_no_removal_for_a_subject_that_matches_untrusted_root(self):
        owned = lambda p: "setup-2.13" if p == "/etc/passwd" else ""
        for rule in ("allow perm=open uid=0 : path=/etc/passwd", "allow perm=open all : path=/etc/passwd",
                     "allow perm=open exe=/usr/local/bin/x : path=/etc/passwd"):
            self.assertFalse([x for x in sf.review_rules([("10-x.rules", rule + "\n")], owned) if x["what"].startswith("RPM-owned")], rule)
        self.assertTrue([x for x in sf.review_rules([("10-x.rules", "allow perm=open uid=0 trust=1 : path=/etc/passwd\n")], owned)
                         if x["what"].startswith("RPM-owned")])

    def test_g7_node_prefixed_lines(self):
        text = "\n".join("node=rhel9 " + x if x.startswith("type=") else x for x in CRUN_NOPATH.splitlines())
        ev = sf.parse_events(text)
        self.assertEqual((len(ev), sf.runtime_of(ev[0])), (1, "crun"))
        hv = {"_fa_rpm": {"rc": 0}, "_fa_active": {"stdout": "active"}, "_fa_auditd": {"stdout": "active"}, "_fa_count": "1",
              "_fa_denials_site": {"rc": 0, "stdout": text}}
        self.assertEqual(ff.host_result("h1", hv)["count"], 1)

    def test_g8_reread_rc2_is_not_read(self):
        hv = {"_fa_rpm": {"rc": 0}, "_fa_active": {"stdout": "active"}, "_fa_auditd": {"stdout": "active"}, "_fa_count": "0",
              "_fa_denials": {"rc": 1, "stdout": ""}, "_fa_denials_site": {"rc": 2, "stdout": "", "stderr": "Error opening"}}
        titles = [x["title"] for x in ff.fapolicyd_denials_report([hv], ["h1"], web=True)["sections"]]
        self.assertNotIn("No denials", titles)
        self.assertIn("Denials not read", titles)

    def test_g9_week_timeout_is_not_read(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            r = self.read(d, "", wide="TIMEOUT")
            dn = r["containers"]["denials"]
            self.assertTrue(dn.get("wide_error"))
            self.assertNotEqual(dn["since"], "week-ago")
            self.assertIn("not read", ff.fapolicyd_containers_text(r["containers"]))

    def test_g10_journal_root_only(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            r = self.read(d, "")
            j = [a for a in r["_calls"] if a[0] == "journal-args"]
            self.assertTrue(j and "_UID=0" in j[0])

    def test_g11_rootless_vfs(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            b = self.tool(d, "podman")
            os.makedirs(os.path.join(d, "home", "u1", ".local", "share", "containers", "storage", "vfs", "dir", "abc"))
            users = [{"name": "u1", "uid": 1001, "home": os.path.join(d, "home", "u1")}]
            r = self.read(d, "", ctr={"path": b}, users=users)
            self.assertFalse(r["containers"]["podman"]["rootful"])
            self.assertFalse([x for x in r["changes"] if x["kind"] == "profile"])

    def test_g12_folders_in_the_line(self):
        a = sf.container_profile({"crun"}, "/var/lib/containers/storage", "/run/work-a")
        b = sf.container_profile({"crun"}, "/var/lib/containers/storage", "/run/work-b")
        found = {"podman": {"rootful": True, "runtime": "crun", "graphroot": "/var/lib/containers/storage"}}
        self.assertNotEqual(sf.profile_line(found, a), sf.profile_line(found, b))
        self.assertIn("/run/work-a/", sf.profile_line(found, a))

    def test_g14_staged_quadlet_no_podman_info(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            b = self.tool(d, "podman")
            q = os.path.join(d, "quadlet")
            os.makedirs(q)
            open(os.path.join(q, "web.container"), "w").close()
            r = self.read(d, "", ctr={"path": b, "quadlet": [q]}, info={"store": {"graphRoot": "/x/storage"}})
            self.assertTrue(r["containers"]["podman"]["rootful"])
            self.assertFalse([a for a in r["_calls"] if a[0].endswith("podman")])

class GateShellTest(unittest.TestCase):
    """Gate 4 and 5: the reload and restore scripts, run with fake tools."""

    def sh(self, script, fakes, args):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            calls = os.path.join(d, "calls")
            for name, body in fakes.items():
                with open(os.path.join(d, name), "w") as f:
                    f.write("#!/bin/sh\necho \"%s $*\" >> %s\n%s\n" % (name, calls, body))
                os.chmod(os.path.join(d, name), 0o755)
            env = dict(os.environ, PATH=d + ":" + os.environ["PATH"])
            p = subprocess.run(["/bin/sh", "-c", script, "sh"] + args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True, timeout=120)
            return p.returncode, p.stdout, open(calls).read() if os.path.exists(calls) else ""

    def test_g4_failed_load_is_a_failure(self):
        src = open(os.path.join(HERE, "..", "roles", "fapolicyd_fix", "files", "fapolicyd_fix_reload.sh")).read()
        script = "back() { echo BACKCALLED; }\nset -- rules active /bin/true 1\n" + src
        fakes = {"fagenrules": 'case "$*" in *--load*) exit 1;; esac; exit 0', "fapolicyd-cli": "exit 0",
                 "systemctl": '[ "$1" = is-active ] && exit 0; exit 0', "journalctl": "echo 'Ruleset identity: x'", "sleep": "exit 0"}
        rc, out, calls = self.sh(script, fakes, [])
        self.assertNotIn("RESULT active", out)
        self.assertIn("RESULT rolled-back", out)

    def test_g5_failed_rebuild_keeps_the_running_daemon(self):
        src = open(os.path.join(HERE, "..", "roles", "fapolicyd_fix", "files", "fapolicyd_restore.sh")).read()
        script = "back() { return 0; }\n" + src + "\nrestore active\necho rc=$?\n"
        fakes = {"fagenrules": "exit 1", "systemctl": '[ "$1" = is-active ] && { echo active; exit 0; }; exit 0'}
        rc, out, calls = self.sh(script, fakes, [])
        self.assertNotIn("systemctl restart", calls)
        self.assertIn("rc=1", out)
        self.assertIn("STATE active", out)


class ReGateTest(unittest.TestCase):
    """1.158.0 re-gate (gate2.log): the profile in its own file, nothing else rewritten; each red before its fix."""
    read = ProfileTest.read
    dirs = ProfileTest.dirs

    def test_rA_own_file_profile_only(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            r = self.read(d, CRUN_NOPATH)
            prof = [x for x in r["changes"] if x["kind"] == "profile"][0]
            self.assertTrue(prof["line"].startswith("container profile: 04-site-container-profile.rules - "))
            body = [x for x in prof["content"].splitlines() if x.strip() and not x.startswith("#")]
            self.assertEqual(body, CRUN8)
            plan = ff.fapolicyd_rules_job_plan(r, [prof["line"]])
            self.assertIn("rm -f %s/rules.d/04-site-container-profile.rules || rc=1" % d, ff.fapolicyd_rules_job_rollback(plan, r, "/tmp/b"))
            self.assertNotIn("05-site-container-runtime", ff.fapolicyd_rules_job_rollback(plan, r, "/tmp/b"))

    def test_rB_other_files_never_rewritten(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            f05 = os.path.join(d, "rules.d", "05-site-container-runtime.rules")
            with open(f05, "w") as f:
                f.write("%%workers=1001\ndeny perm=open uid=%%workers : all\n%s\nallow perm=open uid=0 : path=/srv/keep\n" % FIELD_RULE)
            r = self.read(d, CRUN_NOPATH)
            prof = [x for x in r["changes"] if x["kind"] == "profile"][0]
            for x in ("workers", FIELD_RULE, "/srv/keep"):
                self.assertNotIn(x, prof["content"])
            self.assertIn("also in 05-site-container-runtime.rules (kept as it is)", prof["why"])
            plan = ff.fapolicyd_rules_job_plan(r, [prof["line"]])
            self.assertEqual([b for b in ff.fapolicyd_rules_job_backups(plan, r) if "05-" in b[0]], [])

    def test_late_line_said(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            with open(os.path.join(d, "rules.d", "50-late.rules"), "w") as f:
                f.write(CRUN8[1] + "\n")
            r = self.read(d, CRUN_NOPATH)
            self.assertTrue(any("50-late.rules: after 30-patterns.rules" in x and "SA-FAPO-03" in x for x in r["by_hand"]), r["by_hand"])

    def test_rC_rpm_owned_only_for_a_trusted_subject(self):
        owned = lambda p: "pkg-1" if p in ("/etc/passwd", "/usr/bin/worker") else ""
        for rule in ("allow perm=open trust=0 exe=/usr/bin/worker : path=/etc/passwd", "allow perm=open exe=/usr/bin/worker : path=/etc/passwd",
                     "allow perm=open uid=0 trust=1 exe=/ : path=/etc/passwd", "allow perm=open uid=0 : path=/etc/passwd"):
            self.assertFalse([x for x in sf.review_rules([("10-x.rules", rule + "\n")], owned) if x["what"].startswith("RPM-owned")], rule)
        self.assertTrue([x for x in sf.review_rules([("10-x.rules", "allow perm=open uid=0 trust=1 : path=/etc/passwd\n")], owned)
                         if x["what"].startswith("RPM-owned")])

    def test_rE_runtime_dir_in_the_line(self):
        g = sf.container_profile({"crun"}, "/var/lib/containers/storage", "/run/runc")
        line = sf.profile_line({"podman": {"rootful": True, "runtime": "crun"}}, g)
        self.assertIn("/run/runc/", line)
        self.assertNotIn("folders", sf.profile_line({"podman": {"rootful": True, "runtime": "crun"}},
                                                     sf.container_profile({"crun"}, "/var/lib/containers/storage", "")))

    def test_rF_workbook_not_read(self):
        hv = {"_fa_rpm": {"rc": 0}, "_fa_active": {"stdout": "active"}, "_fa_auditd": {"stdout": "active"}, "_fa_count": "0",
              "_fa_denials": {"rc": 1, "stdout": ""}, "_fa_denials_site": {"rc": 2, "stdout": ""}}
        hosts = [x for x in ff.fapolicyd_denials_sheets([hv], ["h1"]) if x["name"] == "Hosts"][0]
        self.assertEqual(hosts["rows"][0][3], "not read")


class ReGateShellTest(GateShellTest):
    def test_g4_failed_load_is_a_failure(self):
        pass

    def test_g5_failed_rebuild_keeps_the_running_daemon(self):
        pass

    def test_rD_conf_changed_restart_even_when_rebuild_fails(self):
        # active and permissive before; this run made it enforcing (action restart) and python is denied; the rollback's
        # rebuild fails - fapolicyd.conf put back AND fapolicyd restarted: it must stay active, never stopped
        src = open(os.path.join(HERE, "..", "roles", "fapolicyd_fix", "files", "fapolicyd_fix_reload.sh")).read()
        with tempfile.TemporaryDirectory() as w:
            conf, state = os.path.join(w, "conf"), os.path.join(w, "state")
            loaded = os.path.join(w, "loaded")                 # what the running daemon read at its last start
            open(conf, "w").write("permissive = 0\n")
            open(loaded, "w").write("permissive = 0\n")
            open(state, "w").write("active\n")
            py = os.path.join(w, "py")
            open(py, "w").write("#!/bin/sh\ngrep -q 'permissive = 1' %s\n" % loaded)
            os.chmod(py, 0o755)
            script = ("back() { echo 'permissive = 1' > %s; }\nset -- restart active %s 1\n" % (conf, py)) + src
            fakes = {"fagenrules": "exit 1", "fapolicyd-cli": "exit 0", "journalctl": "exit 0", "sleep": "exit 0",
                     "systemctl": 'case "$1" in is-active) [ "$(cat %s)" = active ] || exit 3; [ "$2" = --quiet ] || cat %s; exit 0;; '
                                  'restart) echo active > %s; cp %s %s;; stop) echo inactive > %s;; esac; exit 0' % (state, state, state, conf, loaded, state)}
            rc, out, calls = self.sh(script, fakes, [])
            self.assertIn("systemctl restart", calls)
            self.assertIn("RESULT rolled-back", out)
            self.assertEqual(open(state).read().strip(), "active", out)


class ReGate3Test(unittest.TestCase):
    """1.158.0 re-gate 3 (gate3.log): 04 is ours only with our header; it only grows; the fix's rescue restarts only after
    a fapolicyd.conf change. Each red before its fix."""
    read = ProfileTest.read
    dirs = ProfileTest.dirs

    def test_g3_1_a_site_owned_04_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            with open(os.path.join(d, "rules.d", "04-site-container-profile.rules"), "w") as f:
                f.write("# our own\nallow perm=open uid=0 : path=/srv/worker.dat\n")
            r = self.read(d, CRUN_NOPATH)
            self.assertFalse([x for x in r["changes"] if x["kind"] == "profile"])
            self.assertTrue(any("SA-FAPO-09" in x and "rename or merge it by hand" in x for x in r["by_hand"]), r["by_hand"])

    def test_g3_2_our_04_only_grows(self):
        with tempfile.TemporaryDirectory() as d:
            self.dirs(d)
            g = sf.container_profile({"runc"})
            with open(os.path.join(d, "rules.d", "04-site-container-profile.rules"), "w") as f:
                f.write(sf.profile_file_text(g))
            prof = [x for x in self.read(d, CRUN_NOPATH)["changes"] if x["kind"] == "profile"][0]
            body = [x for x in prof["content"].splitlines() if x.strip() and not x.startswith("#")]
            self.assertEqual(body, RUNC2 + CRUN8)
            self.assertTrue(prof["content"].startswith(sf.PROFILE_HEADER))

    def test_g3_3_fix_rescue_conf_only_when_conf_changed(self):
        import jinja2
        from shlex import quote
        text = open(os.path.join(HERE, "..", "roles", "fapolicyd_fix", "tasks", "apply.yml")).read()
        line = [x.strip() for x in text.splitlines() if x.strip().startswith("restore {{")][0]
        env = jinja2.Environment()
        env.filters["quote"] = quote
        render = lambda plan: env.from_string(line).render(_ff={"active": "active"}, _ff_plan=plan).split()
        self.assertEqual(render({"db_to": "", "permissive_to": ""}), ["restore", "active"])
        self.assertEqual(render({"db_to": "auto", "permissive_to": ""}), ["restore", "active", "conf"])
        self.assertEqual(render({"db_to": "", "permissive_to": "1"}), ["restore", "active", "conf"])

class InputLogsTest(unittest.TestCase):
    """1.158.0 (SA-FAPO-01): every ausearch the repo runs reads the audit log itself (--input-logs) - without it, with its
    stdin a pipe (Ansible with pipelining), it reads that pipe and finds nothing."""

    def test_every_ausearch_has_input_logs(self):
        import glob
        import re
        root = os.path.join(HERE, "..")
        files = []
        for pat in ("roles/*/tasks/*.yml", "roles/*/library/*.py", "roles/*/defaults/main.yml", "playbooks/*.yml", "plugins/module_utils/*.py"):
            files += glob.glob(os.path.join(root, pat))
        bad = []
        for f in files:
            with open(f) as fh:
                for n, line in enumerate(fh, 1):
                    t = line.strip()
                    if "ausearch" not in t or t.startswith("#") or "hint" in t or "sudo ausearch" in t:
                        continue
                    if re.search(r'ausearch"?,? +"?(-m|--message)\b|\[ausearch,', t) and "--input-logs" not in t:
                        bad.append("%s:%d" % (os.path.relpath(f, root), n))
        self.assertEqual(bad, [])


class DenialsReadTest(unittest.TestCase):
    """1.158.0 (SA-FAPO-01): ACT's read saw nothing (ausearch read an empty stdin), the job's own read has the denials."""

    def test_site_read_wins(self):
        base = {"_fa_rpm": {"rc": 0}, "_fa_active": {"stdout": "active"}, "_fa_auditd": {"stdout": "active"}, "_fa_count": "0",
                "_fa_denials": {"rc": 1, "stdout": "", "stderr": "<no matches>"}}
        quiet = ff.fapolicyd_denials_report([base], ["h1"], web=True)
        self.assertIn("No denials", [s["title"] for s in quiet["sections"]])
        hv = dict(base, _fa_denials_site={"rc": 0, "stdout": CRUN_NOPATH + RUNC_NOPATH})
        rep = ff.fapolicyd_denials_report([hv], ["h1"], web=True)
        titles = [s["title"] for s in rep["sections"]]
        self.assertNotIn("No denials", titles)
        self.assertIn("Denials ACT's read did not see", titles)
        self.assertEqual(ff.host_result("h1", hv)["count"], 2)
        self.assertIn("/ (run from memory: /usr/bin/crun)", [k[0] for k in ff._groups(hv)])

    def test_missed_denials_share_one_table(self):
        from server_view_filters import fapolicyd_server_view
        from site_filters import report_tidy

        names = ["app03", "app01", "app02"]
        hosts = [{"_fa_rpm": {"rc": 0}, "_fa_count": count,
                  "_fa_denials_site": {"rc": 0, "stdout": CRUN_NOPATH + RUNC_NOPATH}} for count in (1, 1, 0)]
        servers = fapolicyd_server_view(hosts, names)
        for web, links in ((False, {}), (True, {}), (True, servers["host_ids"])):
            with self.subTest(web=web, links=links):
                report = ff.fapolicyd_denials_report(hosts, names, web=web, host_ids=links)
                if links:
                    report["sections"].insert(0, servers)
                section, = [s for s in report_tidy(report, notes=web)["sections"] if s["title"] == "Denials ACT's read did not see"]
                self.assertEqual(section["status"], "warning")
                self.assertIn("SA-FAPO-01", section["note"] if web else section["text"])
                self.assertEqual(section["columns"], ["Host", "Denials ACT did not see"])
                self.assertEqual(section["rows"], [["app02", 2], ["app01", 1], ["app03", 1], ["Total", 4]])
                self.assertFalse(section.get("lines") or section.get("grouped_items"))
                if links:
                    self.assertEqual(section["cell_links"]["urls"], [links[h] for h in ("app02", "app01", "app03")] + [""])
                else:
                    self.assertNotIn("cell_links", section)


class WorkflowTest(unittest.TestCase):
    def test_plan_per_host_and_held(self):
        enforcing = host()
        quiet = host(permissive=True, changes=[{"kind": "permissive", "from": "1", "to": "0", "line": "permissive: 1 -> 0"}])
        busy = host(permissive=True, blocks=[{"kind": "would deny", "count": 2}],
                    changes=[enforcing["changes"][0], {"kind": "permissive", "from": "1", "to": "0", "line": "permissive: 1 -> 0"}])
        w = ff.fapolicyd_workflow([{"_fr": enforcing}, {"_fr": quiet}, {"_fr": busy}, {}], ["a", "q", "b", "gone"])
        self.assertEqual(w["plan"]["a"], [c["line"] for c in enforcing["changes"] if not c.get("stricter") and c["kind"] != "permissive"])
        self.assertEqual(w["plan"]["q"], ["permissive: 1 -> 0"])                 # a quiet day: enforcing proposed
        self.assertEqual(w["plan"]["b"], [enforcing["changes"][0]["line"]])      # would-be blocks: their change first
        held = dict(((h, l), why) for h, l, why in w["held"])
        self.assertIn("a person decides", held[("a", "permissive: 0 -> 1")])
        self.assertIn("only while permissive", held[("a", "remove rule: 50-local.rules: allow perm=any all : dir=/usr/lib/")])
        self.assertIn("2 would-be block(s)", held[("b", "permissive: 1 -> 0")])
        self.assertNotIn("gone", w["plan"])
        # permissive, a stricter clean-up to make: it goes in, enforcing waits
        p = host(permissive=True, changes=[enforcing["changes"][3], {"kind": "permissive", "from": "1", "to": "0", "line": "permissive: 1 -> 0"}])
        w = ff.fapolicyd_workflow([{"_fr": p}], ["p"])
        self.assertEqual((w["plan"]["p"], w["held"][0][1]), ([enforcing["changes"][3]["line"]], "permissive: 1 -> 0"))
        # not running: it starts permissive first - never straight to enforcing
        down = host(active="inactive", permissive=True, changes=[{"kind": "permissive", "from": "1", "to": "0", "line": "permissive: 1 -> 0"}])
        w = ff.fapolicyd_workflow([{"_fr": down}], ["d"])
        self.assertEqual((w["plan"], w["held"][0][2]), ({}, "fapolicyd is not running: it starts permissive first"))

    def test_plan_with_getting_it_running(self):
        fix = {"state": "read", "error": "", "active": "inactive", "fixes": [
            {"kind": "enable", "line": "enable fapolicyd at boot (it is disabled)"}, {"kind": "permissive", "line": "permissive: 0 -> 1"},
            {"kind": "restart", "line": "restart fapolicyd (it is inactive)"}]}
        rules = host(active="inactive", changes=[host()["changes"][2]])
        w = ff.fapolicyd_workflow([{"_ff": fix, "_fr": rules}], ["h"])
        self.assertEqual(w["plan"]["h"], ["enable fapolicyd at boot (it is disabled)", "permissive: 0 -> 1", "restart fapolicyd (it is inactive)",
                                          "remove rule: 50-local.rules: allow perm=open all : dir=/srv/data/"])

    def test_split(self):
        lines = ["trust file: /opt/app/tool size 51 sha256 " + SHA, "restart fapolicyd (it is inactive)", "permissive: 0 -> 1",
                 "enable fapolicyd at boot (it is disabled)", "rm -rf /", "db_max_size: 50 -> 100"]
        s = ff.fapolicyd_split(lines)
        self.assertEqual(s["fix"], ["restart fapolicyd (it is inactive)", "permissive: 0 -> 1", "enable fapolicyd at boot (it is disabled)",
                                    "rm -rf /", "db_max_size: 50 -> 100"])
        self.assertEqual(s["rules"], ["trust file: /opt/app/tool size 51 sha256 " + SHA, "permissive: 0 -> 1", "rm -rf /"])

    def test_all_report(self):
        fix = {"state": "read", "error": "", "active": "inactive", "enabled": "disabled", "version": "fapolicyd-1.4.5", "by_hand": [], "journal": [],
               "db": {"current": "100", "need_mb": 5, "trust_mb": 1, "rpm_files": 10},
               "fixes": [{"kind": "enable", "line": "enable fapolicyd at boot (it is disabled)", "why": "a reboot"}]}
        r = ff.fapolicyd_all_report([{"_ff": fix, "_fr": host(active="inactive")}], ["h"])
        s = {x["title"]: x for x in r["sections"]}
        self.assertEqual(s["Changes to approve"]["lines"][0], "enable fapolicyd at boot (it is disabled)")
        self.assertIn("trust file: /opt/app/tool size 51 sha256 " + SHA, s["Changes to approve"]["lines"])
        self.assertEqual(s["Why each change"]["rows"][0][3], "gets fapolicyd running")
        self.assertEqual(r["title"].count("fapolicyd not running"), 1)
        self.assertIn("The trust database", s)
        self.assertEqual([x for x in r["summary"] if x["label"] == "Changes to approve"][0]["value"], len(s["Changes to approve"]["lines"]))


class ReportTest(unittest.TestCase):
    def test_report(self):
        blocks = [{"kind": "denied", "exe": "/usr/bin/bash", "path": "/opt/app/tool", "perm": "execute", "count": 2, "last": "x",
                   "rule_no": "13", "rule": "deny_audit perm=execute all : all", "where": "the host", "change": "trust file: ..."}]
        r = ff.fapolicyd_rules_job_report([{"_fr": host(blocks=blocks)}, {"_fr": host(permissive=True, changes=[], blocks=[
            dict(blocks[0], kind="would deny", count=3)])}, {"_fr": {"state": "not installed"}}, {}], ["a", "b", "c", "gone"])
        s = {x["title"]: x for x in r["sections"]}
        self.assertEqual([(x["label"], x["value"]) for x in r["summary"]][:2], [("Blocked", 2), ("Would be blocked (permissive)", 3)])
        h = head_of.head(r)                                   # review: "3 of them would-be" is no count - each count has its own noun
        self.assertNotIn("of them", h["counts_text"])
        self.assertEqual([c["text"] for c in h["counts"]][:2], ["1 permissive", "2 blocked"])
        self.assertIn("3 would-be blocks", h["counts_text"])
        self.assertIn("permissive on 1", r["title"])
        self.assertEqual(r["status"], "critical")
        self.assertEqual(s["Changes to approve"]["lines"][0], "trust file: /opt/app/tool size 51 sha256 " + SHA)
        self.assertEqual(s["What fapolicyd blocked"]["rows"][1][1], "Low - would be (permissive)")   # 1.56.0
        self.assertIn("c", s["fapolicyd not installed"]["lines"][0])


if __name__ == "__main__":
    unittest.main()
