#!/usr/bin/env python3
"""Unit tests for fapolicyd's blocks and rules (playbooks/fapolicyd.yml, roles/fapolicyd_rules), the workflow's plan,
the line split and the one report: a block told apart from an audited allow
(plugins/module_utils/site_fapolicyd.py), the clean-up each review finding becomes and the file's new name
(roles/fapolicyd_rules/library/site_fapolicyd_rules.py), the plan from the approved lines, the rules file edit, the way
back and the report (plugins/filter/fapolicyd_filters.py).
    python3 tests/test_fapolicyd_rules.py"""
import importlib.util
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
        self.assertEqual(got[(4, "allow perm=execute all : path=/usr/bin/ls")], ("remove", fr.SAME))      # RPM-owned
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
FIELD_RULE = "allow perm=open uid=0 trust=0 comm=3 : ftype=application/x-sharedlib trust=1"


class RuntimeTest(unittest.TestCase):
    """1.157.0: a container runtime run from memory (exe=/) denied a trusted shared library - the field's own rule, in
    05-site-container-runtime.rules, through the approval flow; never 'allow perm=open exe=/ : path=...'."""

    def read(self, d, audit):
        class M(object):
            params = {"since": "today", "dir": d, "own_rules": "36-site-approved.rules", "own_trust": "site-approved", "never_edit": [],
                      "labels": r"(^|:)(container_[a-z0-9_]*_t|spc_t)(:|$)", "programs": ["podman", "crun", "runc", "conmon"],
                      "paths": [], "user_dirs": ["/home/"], "hash_max_mb": 1, "max_groups": 10, "timeout": 5,
                      "offer": [], "storage_conf": os.path.join(d, "no-storage.conf")}

            @staticmethod
            def get_bin_path(name):
                return None
        with open(os.path.join(d, "fapolicyd.conf"), "w") as f:
            f.write("permissive = 0\n")
        saved = fr.run

        def run(args, t):
            if args[:2] == ["rpm", "-q"] and args[-1] == "fapolicyd" and len(args) == 3:
                return 0, "fapolicyd-1.4.5", ""
            if args[0] == "systemctl":
                return 0, "active", ""
            if args[0] == "ausearch":
                return 0, audit, ""
            return 1, "", "<no matches>"
        fr.run = run
        try:
            return fr.Reader(M()).read()
        finally:
            fr.run = saved

    def test_offered_then_already_in(self):
        with tempfile.TemporaryDirectory() as d:
            for x in ("rules.d", "trust.d"):
                os.mkdir(os.path.join(d, x))
            r = self.read(d, RUNTIME_I)
            rules = [c for c in r["changes"] if c["kind"] == "rule"]
            self.assertEqual([(c["line"], c.get("file")) for c in rules], [("allow rule: " + FIELD_RULE, "05-site-container-runtime.rules")])
            self.assertIn("/ (run from memory: /usr/bin/conmon)", rules[0]["why"])
            self.assertFalse(any("exe=/ " in c["line"] for c in r["changes"]))
            self.assertEqual(r["blocks"][0]["where"], "container runtime run from memory")
            self.assertEqual((r["runtime_rules"], r["runtime_rules_exists"]), (os.path.join(d, "rules.d", "05-site-container-runtime.rules"), False))
            # the plan: its own file, and the way back takes the file out again (it did not exist)
            plan = ff.fapolicyd_rules_job_plan(r, ["allow rule: " + FIELD_RULE])
            self.assertEqual((plan["add"], plan["add_runtime"], plan["action"]), ([], [FIELD_RULE], "rules"))
            self.assertEqual(ff.fapolicyd_rules_job_backups(plan, r), [])
            self.assertIn("rm -f %s/rules.d/05-site-container-runtime.rules || rc=1" % d, ff.fapolicyd_rules_job_rollback(plan, r, "/tmp/b"))
            # the user's hand-made file (the same line): nothing offered, "already in"
            with open(os.path.join(d, "rules.d", "05-site-container-runtime.rules"), "w") as f:
                f.write(FIELD_RULE + "\n")
            r = self.read(d, RUNTIME_I)
            self.assertFalse([c for c in r["changes"] if c["kind"] == "rule"])
            self.assertIn("already in 05-site-container-runtime.rules", r["blocks"][0]["note"])
            self.assertEqual(r["runtime_managed"], [FIELD_RULE])
            self.assertFalse([x for x in r["review"] if x["file"] == "05-site-container-runtime.rules"])
            plan = ff.fapolicyd_rules_job_plan(dict(r, changes=[{"kind": "rule", "rule": "x", "file": "05-site-container-runtime.rules",
                                                                  "line": "allow rule: allow perm=open uid=0 trust=0 comm=4 : ftype=application/x-sharedlib trust=1"}]),
                                               ["allow rule: allow perm=open uid=0 trust=0 comm=4 : ftype=application/x-sharedlib trust=1"])
            self.assertEqual(ff.fapolicyd_rules_job_backups(plan, r), [[r["runtime_rules"], "runtime.rules"]])
            self.assertIn("cp -p /tmp/b/runtime.rules %s || rc=1" % r["runtime_rules"], ff.fapolicyd_rules_job_rollback(plan, r, "/tmp/b"))

    def test_not_a_container_is_by_hand(self):
        with tempfile.TemporaryDirectory() as d:
            for x in ("rules.d", "trust.d"):
                os.mkdir(os.path.join(d, x))
            text = RUNTIME_I.replace("container_runtime_t", "unconfined_service_t").replace("/usr/bin/conmon", "/usr/bin/foo")
            r = self.read(d, text)
            self.assertFalse([c for c in r["changes"] if c["kind"] in ("rule", "trust", "reload")])
            self.assertTrue(any("run from memory" in x and "not a container's" in x for x in r["by_hand"]), r["by_hand"])

    def test_job_file_text(self):
        self.assertTrue(ff.fapolicyd_rules_job_file([], [FIELD_RULE], "playbooks/fapolicyd.yml", "a container runtime").endswith(FIELD_RULE + "\n"))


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
