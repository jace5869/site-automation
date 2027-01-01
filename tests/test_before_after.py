#!/usr/bin/env python3
"""Unit and playbook tests for Linux - before and after (no network, no root).

Run: python3 tests/test_before_after.py
"""
import ast
import csv
import importlib.util
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SCRIPT = os.path.join(REPO, "roles", "linux_before_after", "files", "server_snapshot.py")
PLAYBOOK = os.path.join(REPO, "playbooks", "linux_before_after.yml")
ROLE_TASKS = os.path.join(REPO, "roles", "linux_before_after", "tasks", "main.yml")
ROLE_DEFAULTS = os.path.join(REPO, "roles", "linux_before_after", "defaults", "main.yml")
AP = os.environ.get("ANSIBLE_PLAYBOOK", "ansible-playbook")

SAMPLE_MOUNTS = """\
/dev/mapper/rhel-root / xfs rw,seclabel,relatime,attr2,inode64,noquota 0 0
devtmpfs /dev devtmpfs rw,seclabel,nosuid,size=4096k,mode=755 0 0
tmpfs /dev/shm tmpfs rw,seclabel,nosuid,nodev 0 0
devpts /dev/pts devpts rw,seclabel,nosuid,noexec,relatime,gid=5,mode=600 0 0
sysfs /sys sysfs rw,seclabel,nosuid,nodev,noexec,relatime 0 0
cgroup2 /sys/fs/cgroup cgroup2 rw,seclabel,nosuid,nodev,noexec,relatime 0 0
proc /proc proc rw,nosuid,nodev,noexec,relatime 0 0
systemd-1 /proc/sys/fs/binfmt_misc autofs rw,relatime,fd=41,pgrp=1,direct 0 0
tmpfs /run tmpfs rw,seclabel,nosuid,nodev,mode=755 0 0
tmpfs /run/user/1000 tmpfs rw,seclabel,nosuid,nodev,relatime,uid=1000,gid=1000 0 0
none /run/credentials/systemd-journald.service tmpfs ro,seclabel,nosuid,nodev,noexec 0 0
tmpfs /tmp tmpfs rw,seclabel,nosuid,nodev 0 0
/dev/vda1 /boot ext4 rw,seclabel,relatime 0 0
192.0.2.50:/export/share /mnt/my\\040share nfs4 rw,relatime,vers=4.2 0 0
sunrpc /var/lib/nfs/rpc_pipefs rpc_pipefs rw,relatime 0 0
overlay /var/lib/containers/storage/overlay/abc123/merged overlay rw,relatime 0 0
nsfs /run/netns/cni-1234 nsfs rw 0 0
"""

SAMPLE_PASSWD = """\
root:x:0:0:Super User Secret Field:/root:/bin/bash
sshd:x:74:74:Privilege-separated SSH:/usr/share/empty.sshd:/usr/sbin/nologin
svc_app:x:1001:1001:App Account Do Not Store:/home/svc_app:/sbin/nologin
"""

SAMPLE_GROUP = """\
root:x:0:
wheel:x:10:svc_app,ops_admin
svc_app:x:1001:svc_app
"""

SAMPLE_RPM = (
    "bash.x86_64\t0:5.1.8-9.el9\n"
    "kernel-core.x86_64\t0:5.14.0-503.el9\n"
    "kernel-core.x86_64\t0:5.14.0-427.el9\n"
    "glibc.x86_64\t0:2.34-100.el9\n"
    "glibc.i686\t0:2.34-100.el9\n"
    "openssl.x86_64\t1:3.0.7-24.el9\n"
)

SAMPLE_UNIT_FILES = """\
chronyd.service enabled enabled
sshd.service enabled enabled
httpd.service disabled
auditd.service static -
"""

SAMPLE_UNITS = """\
chronyd.service loaded active running NTP client/server
sshd.service loaded active running OpenSSH server daemon
httpd.service loaded inactive dead The Apache HTTP Server
auditd.service loaded active running Security Auditing Service
"""

SAMPLE_SS = """\
tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=101,fd=3))
tcp LISTEN 0 128 [::]:22 [::]:* users:(("systemd",pid=1,fd=45),("sshd",pid=101,fd=4))
tcp LISTEN 0 511 192.0.2.10:443 0.0.0.0:* users:(("nginx",pid=201,fd=6),("nginx",pid=202,fd=6))
udp UNCONN 0 0 127.0.0.1:323 0.0.0.0:* users:(("chronyd",pid=301,fd=5))
udp UNCONN 0 0 127.0.0.53%lo:53 0.0.0.0:*
udp UNCONN 0 0 0.0.0.0:5353 0.0.0.0:* users:(("avahi-daemon",pid=401,fd=12))
udp UNCONN 0 0 0.0.0.0:5353 0.0.0.0:* users:(("avahi-daemon",pid=402,fd=13))
"""


def _write_exec(path, body):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.chmod(path, 0o755)


def _make_stub(directory, name, stdout="", stderr="", rc=0, body=None):
    path = os.path.join(directory, name)
    if body is not None:
        _write_exec(path, body)
        return path
    script = "#!/bin/sh\n"
    if stdout:
        data_out = path + ".out"
        with open(data_out, "w", encoding="utf-8") as fh:
            fh.write(stdout)
        script += '/bin/cat "%s"\n' % data_out
    if stderr:
        data_err = path + ".err"
        with open(data_err, "w", encoding="utf-8") as fh:
            fh.write(stderr)
        script += '/bin/cat "%s" >&2\n' % data_err
    script += "exit %d\n" % rc
    _write_exec(path, script)
    return path


def _make_systemctl_stub(directory, unit_files=SAMPLE_UNIT_FILES, units=SAMPLE_UNITS, uf_rc=0, lu_rc=0, lu_err=""):
    uf_file = os.path.join(directory, "systemctl.uf")
    lu_file = os.path.join(directory, "systemctl.lu")
    with open(uf_file, "w", encoding="utf-8") as fh:
        fh.write(unit_files)
    with open(lu_file, "w", encoding="utf-8") as fh:
        fh.write(units)
    err_line = ""
    if lu_err:
        err_file = os.path.join(directory, "systemctl.lu.err")
        with open(err_file, "w", encoding="utf-8") as fh:
            fh.write(lu_err)
        err_line = '/bin/cat "%s" >&2\n' % err_file
    body = (
        "#!/bin/sh\n"
        'if [ "$1" = "list-unit-files" ]; then\n'
        '  /bin/cat "%s"\n'
        "  exit %d\n"
        "fi\n"
        'if [ "$1" = "list-units" ]; then\n'
        "  %s"
        '  /bin/cat "%s"\n'
        "  exit %d\n"
        "fi\n"
        "exit 2\n"
    ) % (uf_file, uf_rc, err_line, lu_file, lu_rc)
    return _make_stub(directory, "systemctl", body=body)


def _make_fake_root(root, mounts=SAMPLE_MOUNTS, passwd=SAMPLE_PASSWD, group=SAMPLE_GROUP):
    if mounts is not None:
        os.makedirs(os.path.join(root, "proc", "self"), exist_ok=True)
        with open(os.path.join(root, "proc", "self", "mounts"), "w", encoding="utf-8") as fh:
            fh.write(mounts)
    if passwd is not None or group is not None:
        os.makedirs(os.path.join(root, "etc"), exist_ok=True)
    if passwd is not None:
        with open(os.path.join(root, "etc", "passwd"), "w", encoding="utf-8") as fh:
            fh.write(passwd)
    if group is not None:
        with open(os.path.join(root, "etc", "group"), "w", encoding="utf-8") as fh:
            fh.write(group)


def _run_cli(args, path_env=None):
    env = dict(os.environ)
    if path_env is not None:
        env["PATH"] = path_env
    return subprocess.run(
        [sys.executable, SCRIPT] + list(args),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )


def _make_snapshot(host="app01.corp.example.mil", taken="2027-01-01T12:00:00Z", topics=None):
    default_topics = {
        "packages": {"status": "ok", "items": {"bash.x86_64": ["0:5.1.8-9.el9"]}, "notes": []},
        "services": {
            "status": "ok",
            "items": {"enabled:sshd.service": "enabled", "running:sshd.service": "active/running"},
            "notes": [],
        },
        "ports": {"status": "ok", "items": {"tcp 0.0.0.0:22": ["sshd"]}, "notes": []},
        "mounts": {"status": "ok", "items": {"/": "xfs relatime,rw", "/dev/shm": "tmpfs nodev,nosuid,rw"}, "notes": []},
        "accounts": {"status": "ok", "items": {"group:root": 0, "user:root": 0}, "notes": []},
    }
    if topics is not None:
        default_topics.update(topics)
    return {"schema": 1, "host": host, "taken": taken, "topics": default_topics}


class CompatibilityAndStyleTests(unittest.TestCase):
    def test_python36_syntax_and_stdlib_only(self):
        with open(SCRIPT, "r", encoding="utf-8") as fh:
            src = fh.read()
        tree = ast.parse(src, feature_version=(3, 6))
        self.assertNotIn(":=", src)
        self.assertNotIn("capture_output=", src)
        self.assertNotIn("utcnow(", src)
        # Ensure only standard library modules are imported.
        stdlib = getattr(sys, "stdlib_module_names", None)
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
        if stdlib is not None:
            self.assertTrue(imports <= stdlib, "non-stdlib imports: %s" % sorted(imports - stdlib))

    def test_playbook_and_role_use_ansible_builtin_only(self):
        allowed_keys = {
            "name", "vars", "when", "register", "changed_when", "failed_when", "check_mode",
            "ignore_errors", "ignore_unreachable", "no_log", "become", "args", "loop", "loop_control",
            "tags", "block", "rescue", "always", "delegate_to", "run_once", "hosts", "gather_facts",
            "pre_tasks", "tasks", "post_tasks", "roles", "role",
        }
        for path in (PLAYBOOK, ROLE_TASKS):
            with open(path, "r", encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)

            def check_list(items):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    for key in item:
                        if key in allowed_keys:
                            continue
                        self.assertTrue(
                            key.startswith("ansible.builtin."),
                            "%s uses non-builtin module %r" % (path, key),
                        )
                    for sub in ("pre_tasks", "tasks", "post_tasks", "block", "rescue", "always"):
                        if sub in item and isinstance(item[sub], list):
                            check_list(item[sub])

            check_list(doc)

    def test_project_integration_files_exist(self):
        with open(os.path.join(REPO, "aap", "job_templates.yml"), "r", encoding="utf-8") as fh:
            catalog = yaml.safe_load(fh)["job_templates"]
        entry = next((e for e in catalog if e["playbook"] == "playbooks/linux_before_after.yml"), None)
        self.assertIsNotNone(entry)
        self.assertEqual(entry["name"], "Linux - before and after")
        self.assertEqual(entry["credentials"], ["machine"])
        self.assertEqual(entry["area"], "Linux")
        self.assertTrue(entry["ask_limit"])
        self.assertTrue(entry["ask_job_type"])
        self.assertTrue(os.path.isfile(os.path.join(REPO, "aap", "extra_vars", "linux_before_after.yml")))
        self.assertTrue(os.path.isfile(os.path.join(REPO, "docs", "BEFORE_AFTER.md")))
        with open(os.path.join(REPO, "CHANGELOG.md"), "r", encoding="utf-8") as fh:
            head = fh.read(1200)
        self.assertIn("## Unreleased", head)
        self.assertIn("Linux - before and after", head)


class TakeSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bins = os.path.join(self.tmp.name, "bin")
        self.root = os.path.join(self.tmp.name, "root")
        os.makedirs(self.bins)
        os.makedirs(self.root)

    def _install_full_stubs(self, ss_out=SAMPLE_SS, rpm_out=SAMPLE_RPM):
        _make_stub(self.bins, "rpm", stdout=rpm_out)
        _make_systemctl_stub(self.bins)
        _make_stub(self.bins, "ss", stdout=ss_out)
        _make_fake_root(self.root)

    def test_take_full_snapshot_schema_permissions_and_filtering(self):
        self._install_full_stubs()
        out_path = os.path.join(self.tmp.name, "before.json")
        res = _run_cli(["take", "--out", out_path, "--root", self.root], path_env=self.bins)
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        self.assertEqual(res.stderr, b"")

        st = os.lstat(out_path)
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)

        with open(out_path, "r", encoding="utf-8") as fh:
            raw = fh.read()
        snap = json.loads(raw)
        self.assertEqual(snap["schema"], 1)
        self.assertTrue(isinstance(snap["host"], str) and len(snap["host"]) > 0)
        self.assertRegex(snap["taken"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

        topics = snap["topics"]
        self.assertEqual(list(topics.keys()), ["packages", "services", "ports", "mounts", "accounts"])
        for t in topics.values():
            self.assertEqual(t["status"], "ok")
            self.assertEqual(t["notes"], [])

        # packages: multiple kernels preserved and sorted
        pkgs = topics["packages"]["items"]
        self.assertEqual(pkgs["kernel-core.x86_64"], ["0:5.14.0-427.el9", "0:5.14.0-503.el9"])
        self.assertEqual(pkgs["glibc.x86_64"], ["0:2.34-100.el9"])
        self.assertEqual(pkgs["glibc.i686"], ["0:2.34-100.el9"])
        self.assertEqual(pkgs["openssl.x86_64"], ["1:3.0.7-24.el9"])

        # services: both 2-column (RHEL 8) and 3-column (RHEL 9/10) unit files + running state
        svcs = topics["services"]["items"]
        self.assertEqual(svcs["enabled:sshd.service"], "enabled")
        self.assertEqual(svcs["enabled:httpd.service"], "disabled")
        self.assertEqual(svcs["enabled:auditd.service"], "static")
        self.assertEqual(svcs["running:sshd.service"], "active/running")
        self.assertEqual(svcs["running:httpd.service"], "inactive/dead")

        # ports: deduplicated sorted program names, merged across lines, empty list when no users:()
        ports = topics["ports"]["items"]
        self.assertEqual(ports["tcp 0.0.0.0:22"], ["sshd"])
        self.assertEqual(ports["tcp [::]:22"], ["sshd", "systemd"])
        self.assertEqual(ports["tcp 192.0.2.10:443"], ["nginx"])
        self.assertEqual(ports["udp 127.0.0.1:323"], ["chronyd"])
        self.assertEqual(ports["udp 127.0.0.53%lo:53"], [])
        self.assertEqual(ports["udp 0.0.0.0:5353"], ["avahi-daemon"])

        # mounts: kernel and runtime mounts excluded; real mounts + /tmp + /dev/shm kept with sorted opts
        mounts = topics["mounts"]["items"]
        self.assertEqual(mounts["/"], "xfs attr2,inode64,noquota,relatime,rw,seclabel")
        self.assertEqual(mounts["/dev/shm"], "tmpfs nodev,nosuid,rw,seclabel")
        self.assertEqual(mounts["/tmp"], "tmpfs nodev,nosuid,rw,seclabel")
        self.assertEqual(mounts["/boot"], "ext4 relatime,rw,seclabel")
        self.assertEqual(mounts["/mnt/my share"], "nfs4 relatime,rw,vers=4.2")
        for excluded in (
            "/proc", "/sys", "/sys/fs/cgroup", "/dev", "/dev/pts", "/run",
            "/run/user/1000", "/run/credentials/systemd-journald.service",
            "/proc/sys/fs/binfmt_misc", "/var/lib/nfs/rpc_pipefs",
            "/var/lib/containers/storage/overlay/abc123/merged", "/run/netns/cni-1234",
        ):
            self.assertNotIn(excluded, mounts)

        # accounts: numeric IDs only, never any other passwd/group field
        accts = topics["accounts"]["items"]
        self.assertEqual(accts, {
            "group:root": 0,
            "group:svc_app": 1001,
            "group:wheel": 10,
            "user:root": 0,
            "user:sshd": 74,
            "user:svc_app": 1001,
        })
        for forbidden in ("Super User", "App Account Do Not Store", "/bin/bash", "/home/svc_app", "ops_admin"):
            self.assertNotIn(forbidden, raw)

    def test_missing_failing_and_timed_out_sources_do_not_stop_other_topics(self):
        # rpm missing from PATH; ss fails with stderr; systemctl list-units fails (container); group missing
        _make_systemctl_stub(self.bins, lu_rc=1, lu_err="System has not been booted with systemd as init system\n")
        _make_stub(self.bins, "ss", stderr="Cannot open netlink socket\n", rc=1)
        _make_fake_root(self.root, group=None)

        out_path = os.path.join(self.tmp.name, "partial.json")
        res = _run_cli(["take", "--out", out_path, "--root", self.root], path_env=self.bins)
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        with open(out_path, "r", encoding="utf-8") as fh:
            snap = json.load(fh)

        self.assertEqual(snap["topics"]["packages"]["status"], "unavailable")
        self.assertTrue(any("not found" in n for n in snap["topics"]["packages"]["notes"]))
        self.assertEqual(snap["topics"]["services"]["status"], "incomplete")
        self.assertIn("enabled:sshd.service", snap["topics"]["services"]["items"])
        self.assertEqual(snap["topics"]["ports"]["status"], "unavailable")
        self.assertTrue(any("exited with code 1" in n for n in snap["topics"]["ports"]["notes"]))
        self.assertEqual(snap["topics"]["mounts"]["status"], "ok")
        self.assertEqual(snap["topics"]["accounts"]["status"], "incomplete")
        self.assertEqual(snap["topics"]["accounts"]["items"], {"user:root": 0, "user:sshd": 74, "user:svc_app": 1001})

    def test_command_timeout_marks_topic_unavailable(self):
        self._install_full_stubs()
        # Replace rpm with a slow python sleeper (no shell PATH dependency)
        _make_stub(
            self.bins,
            "rpm",
            body="#!%s\nimport time\ntime.sleep(5)\n" % sys.executable,
        )
        out_path = os.path.join(self.tmp.name, "timeout.json")
        res = _run_cli(
            ["take", "--out", out_path, "--root", self.root, "--timeout", "0.2"],
            path_env=self.bins,
        )
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        with open(out_path, "r", encoding="utf-8") as fh:
            snap = json.load(fh)
        self.assertEqual(snap["topics"]["packages"]["status"], "unavailable")
        self.assertTrue(any("timed out" in n for n in snap["topics"]["packages"]["notes"]))
        self.assertEqual(snap["topics"]["mounts"]["status"], "ok")

    def test_malformed_passwd_line_marks_incomplete_without_leaking_fields(self):
        self._install_full_stubs()
        bad_passwd = SAMPLE_PASSWD + "corrupt:SECRET_TOKEN_XYZ:notanumber:1:Private GECOS:/home/x:/bin/sh\n"
        _make_fake_root(self.root, passwd=bad_passwd)
        out_path = os.path.join(self.tmp.name, "badacct.json")
        res = _run_cli(["take", "--out", out_path, "--root", self.root], path_env=self.bins)
        self.assertEqual(res.returncode, 0)
        with open(out_path, "r", encoding="utf-8") as fh:
            raw = fh.read()
        snap = json.loads(raw)
        self.assertEqual(snap["topics"]["accounts"]["status"], "incomplete")
        self.assertNotIn("SECRET_TOKEN_XYZ", raw)
        self.assertNotIn("Private GECOS", raw)

    def test_refuses_symlink_and_dangling_symlink_and_bad_out(self):
        self._install_full_stubs()
        target = os.path.join(self.tmp.name, "target.txt")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("untouched")
        link = os.path.join(self.tmp.name, "link.json")
        os.symlink(target, link)

        res = _run_cli(["take", "--out", link, "--root", self.root], path_env=self.bins)
        self.assertEqual(res.returncode, 2)
        self.assertIn("symbolic link", res.stderr.decode().lower())
        self.assertNotIn("Traceback", res.stderr.decode())
        self.assertEqual(len(res.stderr.decode().strip().splitlines()), 1)
        self.assertTrue(os.path.islink(link))
        with open(target, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "untouched")

        dangling_target = os.path.join(self.tmp.name, "does_not_exist.txt")
        dangling = os.path.join(self.tmp.name, "dangling.json")
        os.symlink(dangling_target, dangling)
        res2 = _run_cli(["take", "--out", dangling, "--root", self.root], path_env=self.bins)
        self.assertEqual(res2.returncode, 2)
        self.assertFalse(os.path.exists(dangling_target))

        missing_dir = os.path.join(self.tmp.name, "nope", "snap.json")
        res3 = _run_cli(["take", "--out", missing_dir, "--root", self.root], path_env=self.bins)
        self.assertEqual(res3.returncode, 2)
        self.assertEqual(len(res3.stderr.decode().strip().splitlines()), 1)

        res4 = _run_cli(["take", "--out", self.tmp.name, "--root", self.root], path_env=self.bins)
        self.assertEqual(res4.returncode, 2)

    def test_atomic_overwrite_enforces_0600_and_leaves_no_temp_files(self):
        self._install_full_stubs()
        out_path = os.path.join(self.tmp.name, "snap.json")
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write("old")
        os.chmod(out_path, 0o644)

        res = _run_cli(["take", "--out", out_path, "--root", self.root], path_env=self.bins)
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        self.assertEqual(stat.S_IMODE(os.lstat(out_path).st_mode), 0o600)
        leftover = [f for f in os.listdir(self.tmp.name) if ".tmp." in f]
        self.assertEqual(leftover, [])

    def test_pid_change_alone_is_not_a_difference(self):
        self._install_full_stubs()
        b_path = os.path.join(self.tmp.name, "b.json")
        a_path = os.path.join(self.tmp.name, "a.json")
        self.assertEqual(_run_cli(["take", "--out", b_path, "--root", self.root], path_env=self.bins).returncode, 0)

        # Same listening ports and program names, completely different PIDs and extra nginx worker
        ss_new_pids = (
            'tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=9101,fd=3))\n'
            'tcp LISTEN 0 128 [::]:22 [::]:* users:(("sshd",pid=9101,fd=4),("systemd",pid=1,fd=45))\n'
            'tcp LISTEN 0 511 192.0.2.10:443 0.0.0.0:* users:(("nginx",pid=9201,fd=6),("nginx",pid=9202,fd=6),("nginx",pid=9203,fd=6))\n'
            'udp UNCONN 0 0 127.0.0.1:323 0.0.0.0:* users:(("chronyd",pid=9301,fd=5))\n'
            'udp UNCONN 0 0 127.0.0.53%lo:53 0.0.0.0:*\n'
            'udp UNCONN 0 0 0.0.0.0:5353 0.0.0.0:* users:(("avahi-daemon",pid=9401,fd=12))\n'
        )
        _make_stub(self.bins, "ss", stdout=ss_new_pids)
        self.assertEqual(_run_cli(["take", "--out", a_path, "--root", self.root], path_env=self.bins).returncode, 0)

        cmp_res = _run_cli(["compare", b_path, a_path])
        self.assertEqual(cmp_res.returncode, 0, cmp_res.stdout.decode() + cmp_res.stderr.decode())
        self.assertIn("No differences across all 5 topics", cmp_res.stdout.decode())


class CompareSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _write_snap(self, name, data):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return path

    def test_compare_identical_exit_0(self):
        b = self._write_snap("b.json", _make_snapshot())
        a = self._write_snap("a.json", _make_snapshot(taken="2027-01-01T12:30:00Z"))
        res = _run_cli(["compare", b, a])
        self.assertEqual(res.returncode, 0)
        self.assertIn("No differences across all 5 topics", res.stdout.decode())

    def test_compare_differences_json_and_safe_csv(self):
        b = self._write_snap("b.json", _make_snapshot(topics={
            "packages": {
                "status": "ok",
                "items": {
                    "bash.x86_64": ["0:5.1.8-9.el9"],
                    "telnet.x86_64": ["1:0.17-85.el9"],
                    "kernel-core.x86_64": ["0:5.14.0-427.el9"],
                },
                "notes": [],
            },
            "mounts": {
                "status": "ok",
                "items": {"/": "xfs relatime,rw", "/dev/shm": "tmpfs nodev,nosuid,rw"},
                "notes": [],
            },
            "accounts": {
                "status": "ok",
                "items": {"user:root": 0, "group:root": 0},
                "notes": [],
            },
        }))
        a = self._write_snap("a.json", _make_snapshot(
            taken="2027-01-01T13:00:00Z",
            topics={
                "packages": {
                    "status": "ok",
                    "items": {
                        "bash.x86_64": ["0:5.1.8-9.el9"],
                        "httpd.x86_64": ["0:2.4.57-5.el9"],
                        "kernel-core.x86_64": ["0:5.14.0-427.el9", "0:5.14.0-503.el9"],
                        "=evil.pkg": ["+1+1"],
                    },
                    "notes": [],
                },
                "mounts": {
                    "status": "ok",
                    "items": {"/": "xfs relatime,rw", "/dev/shm": "tmpfs nodev,noexec,nosuid,rw"},
                    "notes": [],
                },
                "accounts": {
                    "status": "ok",
                    "items": {"user:root": 0, "group:root": 0, "user:svc_web": 1002, "user: @lead": 1003},
                    "notes": [],
                },
                "ports": {
                    "status": "unavailable",
                    "items": {},
                    "notes": ["ss not found on PATH"],
                },
            },
        ))
        j_out = os.path.join(self.tmp.name, "diff.json")
        c_out = os.path.join(self.tmp.name, "diff.csv")
        res = _run_cli(["compare", b, a, "--json", j_out, "--csv", c_out])
        self.assertEqual(res.returncode, 1, res.stderr.decode())

        txt = res.stdout.decode()
        self.assertIn("new     httpd.x86_64", txt)
        self.assertIn("gone    telnet.x86_64", txt)
        self.assertIn("changed kernel-core.x86_64", txt)
        self.assertIn("changed /dev/shm", txt)
        self.assertIn("new     user:svc_web: 1002", txt)
        self.assertIn("Not compared:", txt)
        self.assertIn("ports: unavailable in after (ss not found on PATH)", txt)

        self.assertEqual(stat.S_IMODE(os.lstat(j_out).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.lstat(c_out).st_mode), 0o600)

        with open(j_out, "r", encoding="utf-8") as fh:
            jdoc = json.load(fh)
        self.assertEqual(set(jdoc.keys()), {"differences", "not_compared"})
        by_key = {(d["topic"], d["key"]): d for d in jdoc["differences"]}
        self.assertEqual(by_key[("packages", "httpd.x86_64")]["change"], "new")
        self.assertIsNone(by_key[("packages", "httpd.x86_64")]["before"])
        self.assertEqual(by_key[("packages", "telnet.x86_64")]["change"], "gone")
        self.assertIsNone(by_key[("packages", "telnet.x86_64")]["after"])
        self.assertEqual(by_key[("packages", "kernel-core.x86_64")]["change"], "changed")
        self.assertEqual(len(jdoc["not_compared"]), 1)
        self.assertIn("ports", jdoc["not_compared"][0])

        with open(c_out, "r", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
        self.assertEqual(rows[0], ["topic", "key", "change", "before", "after"])
        evil_row = next(r for r in rows[1:] if "evil.pkg" in r[1])
        self.assertTrue(evil_row[1].startswith("'="))
        self.assertTrue(evil_row[4].startswith("'+"))
        nc_row = next(r for r in rows[1:] if r[2] == "not_compared")
        self.assertEqual(nc_row[0], "ports")

    def test_compare_not_compared_with_no_diffs_exits_3_and_never_implies_no_difference_for_missing(self):
        b = self._write_snap("b.json", _make_snapshot())
        a = self._write_snap("a.json", _make_snapshot(
            taken="2027-01-01T12:15:00Z",
            topics={"services": {"status": "incomplete", "items": {"enabled:sshd.service": "enabled"}, "notes": ["systemctl list-units failed"]}},
        ))
        res = _run_cli(["compare", b, a])
        self.assertEqual(res.returncode, 3)
        txt = res.stdout.decode()
        self.assertIn("Not compared:", txt)
        self.assertIn("services: incomplete in after", txt)
        self.assertNotIn("gone    running:sshd.service", txt)

        # When zero topics could be compared, stdout must never say "no difference"
        all_bad = {t: {"status": "unavailable", "items": {}, "notes": ["missing"]} for t in ("packages", "services", "ports", "mounts", "accounts")}
        b2 = self._write_snap("b2.json", _make_snapshot(topics=all_bad))
        a2 = self._write_snap("a2.json", _make_snapshot(topics=all_bad))
        res2 = _run_cli(["compare", b2, a2])
        self.assertEqual(res2.returncode, 3)
        self.assertNotIn("no difference", res2.stdout.decode().lower())
        self.assertIn("No topics could be compared", res2.stdout.decode())

    def test_compare_different_hosts_refused_unless_other_host(self):
        b = self._write_snap("b.json", _make_snapshot(host="app01.corp.example.mil"))
        a = self._write_snap("a.json", _make_snapshot(host="app02.corp.example.mil"))

        refused = _run_cli(["compare", b, a])
        self.assertEqual(refused.returncode, 2)
        self.assertIn("--other-host", refused.stderr.decode())
        self.assertNotIn("Traceback", refused.stderr.decode())

        allowed = _run_cli(["compare", b, a, "--other-host"])
        self.assertEqual(allowed.returncode, 0)
        self.assertIn("app01.corp.example.mil", allowed.stdout.decode())
        self.assertIn("app02.corp.example.mil", allowed.stdout.decode())

    def test_compare_refuses_symlinks_for_json_and_csv(self):
        b = self._write_snap("b.json", _make_snapshot())
        a = self._write_snap("a.json", _make_snapshot())
        target = os.path.join(self.tmp.name, "victim.txt")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("keep")
        link = os.path.join(self.tmp.name, "out.link")
        os.symlink(target, link)

        for flag in ("--json", "--csv"):
            res = _run_cli(["compare", b, a, flag, link])
            self.assertEqual(res.returncode, 2)
            with open(target, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "keep")

        same = os.path.join(self.tmp.name, "same.out")
        res_same = _run_cli(["compare", b, a, "--json", same, "--csv", same])
        self.assertEqual(res_same.returncode, 2)
        self.assertEqual(len(res_same.stderr.decode().strip().splitlines()), 1)

        res_cli = _run_cli(["compare", "--unknown-flag"])
        self.assertEqual(res_cli.returncode, 2)
        self.assertEqual(len(res_cli.stderr.decode().strip().splitlines()), 1)
        self.assertNotIn("Traceback", res_cli.stderr.decode())

    def test_compare_broken_foreign_and_unreadable_snapshots_exit_2(self):
        valid = self._write_snap("valid.json", _make_snapshot())
        cases = [
            ("missing", os.path.join(self.tmp.name, "nope.json")),
            ("dir", self.tmp.name),
            ("badjson", self._write_raw("bad.json", "{not valid json")),
            ("listjson", self._write_raw("list.json", "[1, 2, 3]")),
            ("foreign", self._write_snap("foreign.json", {"hello": "world"})),
            ("schema2", self._write_snap("schema2.json", dict(_make_snapshot(), schema=2))),
            ("schemabool", self._write_snap("schemabool.json", dict(_make_snapshot(), schema=True))),
            ("badstatus", self._write_snap("badstatus.json", _make_snapshot(
                topics={"packages": {"status": "maybe", "items": {}, "notes": []}}
            ))),
            ("baditems", self._write_snap("baditems.json", _make_snapshot(
                topics={"packages": {"status": "ok", "items": [], "notes": []}}
            ))),
            ("notopics", self._write_snap("notopics.json", {"schema": 1, "host": "app01.corp.example.mil", "taken": "2027-01-01T00:00:00Z", "topics": {}})),
        ]
        for label, bad_path in cases:
            with self.subTest(label):
                res = _run_cli(["compare", bad_path, valid])
                self.assertEqual(res.returncode, 2, label)
                err = res.stderr.decode()
                self.assertTrue(err.strip(), label)
                self.assertEqual(len(err.strip().splitlines()), 1, "%s: %r" % (label, err))
                self.assertNotIn("Traceback", err, label)

    def _write_raw(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path


class PlaybookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bins = os.path.join(self.tmp.name, "bin")
        self.snap_dir = os.path.join(self.tmp.name, "before-after")
        os.makedirs(self.bins)
        self.inv = os.path.join(self.tmp.name, "hosts.ini")
        with open(self.inv, "w", encoding="utf-8") as fh:
            fh.write(
                "app01.corp.example.mil ansible_connection=local ansible_become=false "
                "ansible_python_interpreter=%s\n" % sys.executable
            )

    def _run_playbook(self, step, check=False, extra=None):
        cmd = [
            AP, "-i", self.inv, PLAYBOOK,
            "-e", "before_after_step=%s" % step,
            "-e", "before_after_dir=%s" % self.snap_dir,
        ]
        for k, v in (extra or {}).items():
            cmd += ["-e", "%s=%s" % (k, v)]
        if check:
            cmd.append("--check")
        env = dict(
            os.environ,
            PATH=self.bins + os.pathsep + os.environ.get("PATH", ""),
            ANSIBLE_NOCOLOR="1",
            ANSIBLE_STDOUT_CALLBACK="default",
            ANSIBLE_LOCALHOST_WARNING="False",
            ANSIBLE_INVENTORY_UNPARSED_WARNING="False",
        )
        return subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)

    def test_end_to_end_before_keeps_previous_and_after_compares_with_newest(self):
        # 1. After before any Before exists: clear message, writes nothing (Check and Run)
        for is_check in (True, False):
            r = self._run_playbook("after", check=is_check)
            self.assertEqual(r.returncode, 0, r.stdout.decode() + r.stderr.decode())
            self.assertIn("No Before snapshot found", r.stdout.decode())
            self.assertFalse(os.path.exists(self.snap_dir))

        # 2. Before in Check mode writes nothing
        r_chk = self._run_playbook("before", check=True)
        self.assertEqual(r_chk.returncode, 0, r_chk.stdout.decode() + r_chk.stderr.decode())
        self.assertIn("Nothing written", r_chk.stdout.decode())
        self.assertFalse(os.path.exists(self.snap_dir))

        # 3. First Before snapshot (older baseline: pkg_old present)
        _make_stub(self.bins, "rpm", stdout="bash.x86_64\t0:5.1.8-9.el9\npkg_old.x86_64\t0:1.0-1.el9\n")
        _make_systemctl_stub(self.bins)
        _make_stub(self.bins, "ss", stdout=SAMPLE_SS)
        r_b1 = self._run_playbook("before")
        self.assertEqual(r_b1.returncode, 0, r_b1.stdout.decode() + r_b1.stderr.decode())
        self.assertEqual(stat.S_IMODE(os.lstat(self.snap_dir).st_mode), 0o700)
        b1_files = sorted(os.listdir(self.snap_dir))
        self.assertEqual(len(b1_files), 1)
        self.assertEqual(stat.S_IMODE(os.lstat(os.path.join(self.snap_dir, b1_files[0])).st_mode), 0o600)

        # 4. Second Before snapshot (newer baseline: pkg_mid present, pkg_old removed)
        _make_stub(self.bins, "rpm", stdout="bash.x86_64\t0:5.1.8-9.el9\npkg_mid.x86_64\t0:2.0-1.el9\n")
        r_b2 = self._run_playbook("before")
        self.assertEqual(r_b2.returncode, 0, r_b2.stdout.decode() + r_b2.stderr.decode())
        b2_files = sorted(os.listdir(self.snap_dir))
        self.assertEqual(len(b2_files), 2)  # previous Before was kept!
        newest_before = b2_files[-1]

        # 5. After in Check mode previews comparing with newest Before and writes nothing
        r_achk = self._run_playbook("after", check=True)
        self.assertEqual(r_achk.returncode, 0, r_achk.stdout.decode() + r_achk.stderr.decode())
        self.assertIn(newest_before, r_achk.stdout.decode())
        self.assertIn("Nothing written", r_achk.stdout.decode())
        self.assertEqual(len(os.listdir(self.snap_dir)), 2)

        # 6. After run: bash upgraded, pkg_new installed, pkg_mid removed, ss fails (not compared)
        _make_stub(self.bins, "rpm", stdout="bash.x86_64\t0:5.1.8-10.el9\npkg_new.x86_64\t0:3.0-1.el9\n")
        _make_stub(self.bins, "ss", stderr="netlink error\n", rc=1)
        r_after = self._run_playbook("after")
        # Differences and uncompared topics must NOT fail the job!
        self.assertEqual(r_after.returncode, 0, r_after.stdout.decode() + r_after.stderr.decode())
        out = r_after.stdout.decode()
        self.assertIn(newest_before, out)
        self.assertIn("new     pkg_new.x86_64", out)
        self.assertIn("gone    pkg_mid.x86_64", out)
        self.assertIn("changed bash.x86_64", out)
        self.assertNotIn("pkg_old.x86_64", out)  # compared against newest Before, not older one!
        self.assertIn("Not compared:", out)
        self.assertIn("ports: unavailable in after", out)
        self.assertEqual(len(os.listdir(self.snap_dir)), 3)

    def test_invalid_step_and_symlink_dir_are_refused(self):
        r_bad = self._run_playbook("invalid")
        self.assertNotEqual(r_bad.returncode, 0)
        self.assertIn("before_after_step", r_bad.stdout.decode() + r_bad.stderr.decode())

        real_dir = os.path.join(self.tmp.name, "real_dir")
        os.makedirs(real_dir)
        os.symlink(real_dir, self.snap_dir)
        r_sym = self._run_playbook("before")
        self.assertNotEqual(r_sym.returncode, 0)
        self.assertIn("symbolic link", r_sym.stdout.decode() + r_sym.stderr.decode())


if __name__ == "__main__":
    unittest.main()
