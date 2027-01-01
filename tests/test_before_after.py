#!/usr/bin/env python3
"""Unit and playbook tests for Linux - before and after (no network, no root).

Run: python3 tests/test_before_after.py
"""
import ast
import csv
import importlib.util
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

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


def _load_snapshot_module():
    spec = importlib.util.spec_from_file_location("server_snapshot_mod", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _has_raw_control(text, allow_newline=False):
    for ch in text:
        code = ord(ch)
        if allow_newline and ch == "\n":
            continue
        if code < 0x20 or (0x7F <= code <= 0x9F) or code in (0x2028, 0x2029):
            return True
    return False


def _write_exec(path, body):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.chmod(path, 0o755)


def _make_stub(directory, name, stdout="", stderr="", rc=0, body=None, stdout_bytes=None):
    path = os.path.join(directory, name)
    if body is not None:
        _write_exec(path, body)
        return path
    script = "#!/bin/sh\n"
    if stdout_bytes is not None:
        data_out = path + ".out"
        with open(data_out, "wb") as fh:
            fh.write(stdout_bytes)
        script += '/bin/cat "%s"\n' % data_out
    elif stdout:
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


def _make_systemctl_stub(
    directory,
    unit_files=SAMPLE_UNIT_FILES,
    units=SAMPLE_UNITS,
    uf_rc=0,
    lu_rc=0,
    lu_err="",
    unit_files_bytes=None,
    units_bytes=None,
):
    uf_file = os.path.join(directory, "systemctl.uf")
    lu_file = os.path.join(directory, "systemctl.lu")
    if unit_files_bytes is not None:
        with open(uf_file, "wb") as fh:
            fh.write(unit_files_bytes)
    else:
        with open(uf_file, "w", encoding="utf-8") as fh:
            fh.write(unit_files)
    if units_bytes is not None:
        with open(lu_file, "wb") as fh:
            fh.write(units_bytes)
    else:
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


def _make_fake_root(root, mounts=SAMPLE_MOUNTS, passwd=SAMPLE_PASSWD, group=SAMPLE_GROUP, hostname=None):
    if mounts is not None:
        os.makedirs(os.path.join(root, "proc", "self"), exist_ok=True)
        mode = "wb" if isinstance(mounts, bytes) else "w"
        kw = {} if isinstance(mounts, bytes) else {"encoding": "utf-8"}
        with open(os.path.join(root, "proc", "self", "mounts"), mode, **kw) as fh:
            fh.write(mounts)
    if passwd is not None or group is not None or hostname is not None:
        os.makedirs(os.path.join(root, "etc"), exist_ok=True)
    if passwd is not None:
        mode = "wb" if isinstance(passwd, bytes) else "w"
        kw = {} if isinstance(passwd, bytes) else {"encoding": "utf-8"}
        with open(os.path.join(root, "etc", "passwd"), mode, **kw) as fh:
            fh.write(passwd)
    if group is not None:
        mode = "wb" if isinstance(group, bytes) else "w"
        kw = {} if isinstance(group, bytes) else {"encoding": "utf-8"}
        with open(os.path.join(root, "etc", "group"), mode, **kw) as fh:
            fh.write(group)
    if hostname is not None:
        mode = "wb" if isinstance(hostname, bytes) else "w"
        kw = {} if isinstance(hostname, bytes) else {"encoding": "utf-8"}
        with open(os.path.join(root, "etc", "hostname"), mode, **kw) as fh:
            fh.write(hostname)


def _run_cli(args, path_env=None, extra_env=None):
    env = dict(os.environ)
    if path_env is not None:
        env["PATH"] = path_env
    if extra_env:
        env.update(extra_env)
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


def _extract_debug_msgs(ansible_stdout):
    """Extract every parsed 'msg' value from ansible-playbook default callback output."""
    msgs = []
    # Match each `ok: [host] => { ... }` JSON object emitted by ansible.builtin.debug
    pattern = re.compile(r"=>\s*(\{.*?\n\})", re.S)
    for match in pattern.finditer(ansible_stdout):
        try:
            obj = json.loads(match.group(1))
        except ValueError:
            continue
        if isinstance(obj, dict) and "msg" in obj:
            msgs.append(obj["msg"])
    return msgs


class CompatibilityAndStyleTests(unittest.TestCase):
    def test_python36_syntax_and_stdlib_only_and_heredoc_safe(self):
        with open(SCRIPT, "r", encoding="utf-8") as fh:
            src = fh.read()
        tree = ast.parse(src, feature_version=(3, 6))
        self.assertNotIn(":=", src)
        self.assertNotIn("capture_output=", src)
        self.assertNotIn("utcnow(", src)
        self.assertNotIn(".isascii(", src)
        self.assertNotIn(".removeprefix(", src)
        self.assertNotIn(".removesuffix(", src)
        self.assertNotIn("__SA_BEFORE_AFTER_EOF__", src)
        self.assertLess(len(src.encode("utf-8")), 96 * 1024)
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

    def test_playbook_and_role_use_only_controller_actions_and_raw_on_server(self):
        # Every task executed by playbooks/linux_before_after.yml (including imported site_exclude
        # and os_guard) must be controller-only or ansible.builtin.raw: zero target Python modules.
        allowed_keys = {
            "name", "vars", "when", "register", "changed_when", "failed_when", "check_mode",
            "ignore_errors", "ignore_unreachable", "no_log", "become", "args", "loop", "loop_control",
            "tags", "block", "rescue", "always", "delegate_to", "delegate_facts", "run_once",
            "hosts", "gather_facts", "pre_tasks", "tasks", "post_tasks", "roles", "role",
        }
        allowed_actions = {
            "ansible.builtin.set_fact",
            "ansible.builtin.assert",
            "ansible.builtin.debug",
            "ansible.builtin.fail",
            "ansible.builtin.meta",
            "ansible.builtin.add_host",
            "ansible.builtin.include_role",
            "ansible.builtin.import_role",
            "ansible.builtin.import_playbook",
            "ansible.builtin.raw",
        }
        files_to_check = (
            PLAYBOOK,
            ROLE_TASKS,
            os.path.join(REPO, "playbooks", "site_exclude.yml"),
            os.path.join(REPO, "roles", "site_exclude", "tasks", "main.yml"),
            os.path.join(REPO, "roles", "site_findings", "tasks", "os_guard.yml"),
        )
        for path in files_to_check:
            with open(path, "r", encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)

            def check_list(items):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if "hosts" in item:
                        self.assertIs(item.get("gather_facts"), False, "%s play must set gather_facts: false" % path)
                    for key in item:
                        if key in allowed_keys:
                            continue
                        self.assertIn(
                            key,
                            allowed_actions,
                            "%s uses target Python module %r (forbidden for RHEL 8 Py3.6 on newest ansible-core)"
                            % (path, key),
                        )
                    for sub in ("pre_tasks", "tasks", "post_tasks", "block", "rescue", "always"):
                        if sub in item and isinstance(item[sub], list):
                            check_list(item[sub])

            check_list(doc)

    def test_project_integration_docs_and_changelog(self):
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

        doc_path = os.path.join(REPO, "docs", "BEFORE_AFTER.md")
        self.assertTrue(os.path.isfile(doc_path))
        with open(doc_path, "r", encoding="utf-8") as fh:
            doc_text = fh.read()
        self.assertLessEqual(len(doc_text.splitlines()), 55)
        for expected in (
            "contents of files",
            "settings",
            "kernel parameters",
            "-delete",
            "Before",
            "After",
        ):
            self.assertIn(expected, doc_text)

        # Tests must NOT require "## Unreleased" in CHANGELOG.md.
        with open(os.path.join(REPO, "CHANGELOG.md"), "r", encoding="utf-8") as fh:
            head = fh.read(2000)
        self.assertIn("Linux - before and after", head)
        self.assertIn('aap_templates_only: ["Linux - before and after"]', head)
        self.assertRegex(head, r"(?m)^## \d+\.\d+\.\d+ — \d{4}-\d{2}-\d{2}$")


class TakeSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bins = os.path.join(self.tmp.name, "bin")
        self.root = os.path.join(self.tmp.name, "root")
        os.makedirs(self.bins)
        os.makedirs(self.root)

    def _install_full_stubs(self, ss_out=SAMPLE_SS, rpm_out=SAMPLE_RPM, hostname="app01.corp.example.mil\n"):
        _make_stub(self.bins, "rpm", stdout=rpm_out)
        _make_systemctl_stub(self.bins)
        _make_stub(self.bins, "ss", stdout=ss_out)
        _make_fake_root(self.root, hostname=hostname)

    def test_hostname_from_etc_hostname_under_root_and_never_dns(self):
        mod = _load_snapshot_module()

        def forbid_dns(*_args, **_kwargs):
            raise AssertionError("DNS lookup must never be called")

        with mock.patch.object(socket, "getfqdn", side_effect=forbid_dns), \
             mock.patch.object(socket, "getaddrinfo", side_effect=forbid_dns), \
             mock.patch.object(socket, "gethostbyname", side_effect=forbid_dns), \
             mock.patch.object(socket, "gethostbyaddr", side_effect=forbid_dns):
            # First word of <root>/etc/hostname (ignores comments and trailing words)
            _make_fake_root(self.root, hostname="# comment\n  web07.corp.example.mil extra-alias\n")
            self.assertEqual(mod.get_host_name(self.root), "web07.corp.example.mil")

            # Fallback to socket.gethostname() when /etc/hostname is missing
            os.unlink(os.path.join(self.root, "etc", "hostname"))
            with mock.patch.object(socket, "gethostname", return_value="short-host"):
                self.assertEqual(mod.get_host_name(self.root), "short-host")

        # Also verify via CLI --root
        self._install_full_stubs(hostname="db03.corp.example.mil second-word\n")
        out_path = os.path.join(self.tmp.name, "host.json")
        res = _run_cli(["take", "--out", out_path, "--root", self.root], path_env=self.bins)
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        with open(out_path, "r", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["host"], "db03.corp.example.mil")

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
        self.assertEqual(snap["host"], "app01.corp.example.mil")
        self.assertRegex(snap["taken"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

        topics = snap["topics"]
        self.assertEqual(list(topics.keys()), ["packages", "services", "ports", "mounts", "accounts"])
        for t in topics.values():
            self.assertEqual(t["status"], "ok")
            self.assertEqual(t["notes"], [])

        pkgs = topics["packages"]["items"]
        self.assertEqual(pkgs["kernel-core.x86_64"], ["0:5.14.0-427.el9", "0:5.14.0-503.el9"])
        self.assertEqual(pkgs["glibc.x86_64"], ["0:2.34-100.el9"])
        self.assertEqual(pkgs["glibc.i686"], ["0:2.34-100.el9"])
        self.assertEqual(pkgs["openssl.x86_64"], ["1:3.0.7-24.el9"])

        svcs = topics["services"]["items"]
        self.assertEqual(svcs["enabled:sshd.service"], "enabled")
        self.assertEqual(svcs["enabled:httpd.service"], "disabled")
        self.assertEqual(svcs["enabled:auditd.service"], "static")
        self.assertEqual(svcs["running:sshd.service"], "active/running")
        self.assertEqual(svcs["running:httpd.service"], "inactive/dead")

        ports = topics["ports"]["items"]
        self.assertEqual(ports["tcp 0.0.0.0:22"], ["sshd"])
        self.assertEqual(ports["tcp [::]:22"], ["sshd", "systemd"])
        self.assertEqual(ports["tcp 192.0.2.10:443"], ["nginx"])
        self.assertEqual(ports["udp 127.0.0.1:323"], ["chronyd"])
        self.assertEqual(ports["udp 127.0.0.53%lo:53"], [])
        self.assertEqual(ports["udp 0.0.0.0:5353"], ["avahi-daemon"])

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

    def test_empty_rpm_and_empty_unit_files_unavailable_but_empty_ss_ok(self):
        # rpm exits 0 with no output; systemctl list-unit-files exits 0 with no output
        # (even though list-units succeeds); ss exits 0 with no output.
        _make_stub(self.bins, "rpm", stdout="", rc=0)
        _make_systemctl_stub(self.bins, unit_files="", units=SAMPLE_UNITS, uf_rc=0, lu_rc=0)
        _make_stub(self.bins, "ss", stdout="", rc=0)
        _make_fake_root(self.root, hostname="app01.corp.example.mil\n")

        out_path = os.path.join(self.tmp.name, "empty.json")
        res = _run_cli(["take", "--out", out_path, "--root", self.root], path_env=self.bins)
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        with open(out_path, "r", encoding="utf-8") as fh:
            snap = json.load(fh)

        self.assertEqual(snap["topics"]["packages"]["status"], "unavailable")
        self.assertTrue(snap["topics"]["packages"]["notes"])
        self.assertEqual(snap["topics"]["services"]["status"], "unavailable")
        self.assertTrue(any("list-unit-files" in n for n in snap["topics"]["services"]["notes"]))
        self.assertEqual(snap["topics"]["ports"]["status"], "ok")
        self.assertEqual(snap["topics"]["ports"]["items"], {})
        self.assertEqual(snap["topics"]["ports"]["notes"], [])

    def test_ss_ipv6_with_zone_and_plain_star_addresses(self):
        ss_before = (
            'udp UNCONN 0 0 fe80::1%eth0:546 [::]:* users:(("dhclient",pid=501,fd=7))\n'
            'udp UNCONN 0 0 fe80::1%eth0 [::]:* users:(("radvd",pid=502,fd=8))\n'
            'udp UNCONN 0 0 *:5353 *:* users:(("avahi-daemon",pid=503,fd=9))\n'
            'udp UNCONN 0 0 * * users:(("customd",pid=504,fd=10))\n'
            'udp UNCONN 0 0 *%eth0:68 *:* users:(("dhclient",pid=505,fd=11))\n'
            'tcp LISTEN 0 128 :::22 :::* users:(("sshd",pid=506,fd=3))\n'
        )
        ss_after = (
            'udp UNCONN 0 0 [fe80::1]%eth0:546 [::]:* users:(("dhclient",pid=901,fd=7))\n'
            'udp UNCONN 0 0 [fe80::1]%eth0 [::]:* users:(("radvd",pid=902,fd=8))\n'
            'udp UNCONN 0 0 *:5353 *:* users:(("avahi-daemon",pid=903,fd=9))\n'
            'udp UNCONN 0 0 * * users:(("customd",pid=904,fd=10))\n'
            'udp UNCONN 0 0 *%eth0:68 *:* users:(("dhclient",pid=905,fd=11))\n'
            'tcp LISTEN 0 128 [::]:22 [::]:* users:(("sshd",pid=906,fd=3))\n'
        )
        self._install_full_stubs(ss_out=ss_before)
        b_path = os.path.join(self.tmp.name, "ss_b.json")
        a_path = os.path.join(self.tmp.name, "ss_a.json")
        self.assertEqual(_run_cli(["take", "--out", b_path, "--root", self.root], path_env=self.bins).returncode, 0)
        with open(b_path, "r", encoding="utf-8") as fh:
            b_ports = json.load(fh)["topics"]["ports"]
        self.assertEqual(b_ports["status"], "ok")
        self.assertEqual(b_ports["items"]["udp [fe80::1]%eth0:546"], ["dhclient"])
        self.assertEqual(b_ports["items"]["udp [fe80::1]%eth0"], ["radvd"])
        self.assertEqual(b_ports["items"]["udp *:5353"], ["avahi-daemon"])
        self.assertEqual(b_ports["items"]["udp *"], ["customd"])
        self.assertEqual(b_ports["items"]["udp *%eth0:68"], ["dhclient"])
        self.assertEqual(b_ports["items"]["tcp [::]:22"], ["sshd"])

        # Modern bracketed format matches older unbracketed format cleanly
        _make_stub(self.bins, "ss", stdout=ss_after)
        self.assertEqual(_run_cli(["take", "--out", a_path, "--root", self.root], path_env=self.bins).returncode, 0)
        cmp_res = _run_cli(["compare", b_path, a_path])
        self.assertEqual(cmp_res.returncode, 0, cmp_res.stdout.decode() + cmp_res.stderr.decode())

        # RFC 6874 [fe80::1%eth0]:546 also canonicalizes identically
        _make_stub(self.bins, "ss", stdout='udp UNCONN 0 0 [fe80::1%eth0]:546 [::]:* users:(("dhclient",pid=1,fd=7))\n')
        c_path = os.path.join(self.tmp.name, "ss_c.json")
        self.assertEqual(_run_cli(["take", "--out", c_path, "--root", self.root], path_env=self.bins).returncode, 0)
        with open(c_path, "r", encoding="utf-8") as fh:
            self.assertIn("udp [fe80::1]%eth0:546", json.load(fh)["topics"]["ports"]["items"])

        # Invalid address line is flagged incomplete
        _make_stub(self.bins, "ss", stdout="tcp LISTEN 0 128 not-an-address 0.0.0.0:*\n")
        d_path = os.path.join(self.tmp.name, "ss_d.json")
        self.assertEqual(_run_cli(["take", "--out", d_path, "--root", self.root], path_env=self.bins).returncode, 0)
        with open(d_path, "r", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["topics"]["ports"]["status"], "incomplete")

    def test_duplicate_passwd_and_group_names_keep_both_numbers_and_show_second_uid_0(self):
        self._install_full_stubs()
        b_path = os.path.join(self.tmp.name, "dup_b.json")
        a_path = os.path.join(self.tmp.name, "dup_a.json")
        self.assertEqual(_run_cli(["take", "--out", b_path, "--root", self.root], path_env=self.bins).returncode, 0)

        # Add a duplicate root (second UID 0!), duplicate svc_app with UID 0 BEFORE 1001,
        # and duplicate wheel group with GID 0.
        dup_passwd = (
            "root:x:0:0:root:/root:/bin/bash\n"
            "root:x:0:0:backdoor:/root:/bin/sh\n"
            "sshd:x:74:74:sshd:/usr/share/empty.sshd:/usr/sbin/nologin\n"
            "svc_app:x:0:0:backdoor:/root:/bin/sh\n"
            "svc_app:x:1001:1001:App:/home/svc_app:/sbin/nologin\n"
        )
        dup_group = (
            "root:x:0:\n"
            "wheel:x:10:svc_app\n"
            "wheel:x:0:svc_app\n"
            "svc_app:x:1001:svc_app\n"
        )
        _make_fake_root(self.root, passwd=dup_passwd, group=dup_group, hostname="app01.corp.example.mil\n")
        self.assertEqual(_run_cli(["take", "--out", a_path, "--root", self.root], path_env=self.bins).returncode, 0)

        with open(a_path, "r", encoding="utf-8") as fh:
            accts = json.load(fh)["topics"]["accounts"]["items"]
        self.assertEqual(accts["user:root"], [0, 0])
        self.assertEqual(accts["user:svc_app"], [0, 1001])
        self.assertEqual(accts["group:wheel"], [10, 0])

        cmp_res = _run_cli(["compare", b_path, a_path])
        self.assertEqual(cmp_res.returncode, 1, cmp_res.stdout.decode() + cmp_res.stderr.decode())
        txt = cmp_res.stdout.decode()
        self.assertIn("changed user:root: 0 -> 0, 0", txt)
        self.assertIn("changed user:svc_app: 1001 -> 0, 1001", txt)
        self.assertIn("changed group:wheel: 10 -> 10, 0", txt)

    def test_non_utf8_bytes_and_nel_in_any_source_never_lose_snapshot_or_topic(self):
        # Inject invalid UTF-8 bytes (\xff\xfe\x80) and Unicode NEL (\xc2\x85) / VT (\x0b) / CR (\r)
        # across EVERY source, and run under LC_ALL=C.
        _make_stub(
            self.bins,
            "rpm",
            stdout_bytes=b"bash.x86_64\t0:5.1.8-9.el9\npkg-\xffbad.x86_64\t0:1.0-1.el9\n",
        )
        _make_systemctl_stub(
            self.bins,
            unit_files_bytes=b"sshd.service enabled enabled\nsvc-\xfe.service disabled\n",
            units_bytes=b"sshd.service loaded active running OpenSSH \xff\xfe daemon\n",
        )
        _make_stub(
            self.bins,
            "ss",
            stdout_bytes=b'tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("ssh\xffd",pid=101,fd=3))\n',
        )
        _make_fake_root(
            self.root,
            hostname=b"app01.corp.example.mil \xff\n",
            mounts=b"/dev/vda1 / xfs rw,relatime 0 0\n/dev/vdb1 /mnt/caf\xe9 ext4 rw 0 0\n",
            passwd=(
                b"root:x:0:0:Admin\xc2\x85Name\x0bWith\rWeird\xffBytes:/root:/bin/bash\n"
                b"jdoe:x:1001:1001:J\xffhn:/home/jdoe:/bin/bash\n"
            ),
            group=b"root:x:0:\nstaff:x:100:\xffmember\xc2\x85two\n",
        )

        out_path = os.path.join(self.tmp.name, "nonutf8.json")
        res = _run_cli(
            ["take", "--out", out_path, "--root", self.root],
            path_env=self.bins,
            extra_env={"LC_ALL": "C", "LANG": "C"},
        )
        self.assertEqual(res.returncode, 0, res.stderr.decode(errors="replace"))
        with open(out_path, "r", encoding="utf-8") as fh:
            snap = json.load(fh)
        self.assertEqual(snap["host"], "app01.corp.example.mil")
        for tname in ("packages", "services", "ports", "mounts", "accounts"):
            self.assertEqual(snap["topics"][tname]["status"], "ok", tname)
        self.assertEqual(snap["topics"]["accounts"]["items"]["user:root"], 0)
        self.assertEqual(snap["topics"]["accounts"]["items"]["user:jdoe"], 1001)
        self.assertEqual(snap["topics"]["accounts"]["items"]["group:staff"], 100)

        # Comparing two snapshots containing replacement chars also works under LC_ALL=C
        out2 = os.path.join(self.tmp.name, "nonutf8_2.json")
        _make_stub(self.bins, "rpm", stdout_bytes=b"bash.x86_64\t0:5.1.8-9.el9\n")
        self.assertEqual(_run_cli(["take", "--out", out2, "--root", self.root], path_env=self.bins).returncode, 0)
        cmp_res = _run_cli(["compare", out_path, out2], extra_env={"LC_ALL": "C", "LANG": "C"})
        self.assertEqual(cmp_res.returncode, 1, cmp_res.stderr.decode(errors="replace"))

    def test_missing_failing_and_timed_out_sources_do_not_stop_other_topics(self):
        _make_systemctl_stub(self.bins, lu_rc=1, lu_err="System has not been booted with systemd as init system\n")
        _make_stub(self.bins, "ss", stderr="Cannot open netlink socket\n", rc=1)
        _make_fake_root(self.root, group=None, hostname="app01.corp.example.mil\n")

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
        _make_fake_root(self.root, passwd=bad_passwd, hostname="app01.corp.example.mil\n")
        out_path = os.path.join(self.tmp.name, "badacct.json")
        res = _run_cli(["take", "--out", out_path, "--root", self.root], path_env=self.bins)
        self.assertEqual(res.returncode, 0)
        with open(out_path, "r", encoding="utf-8") as fh:
            raw = fh.read()
        snap = json.loads(raw)
        self.assertEqual(snap["topics"]["accounts"]["status"], "incomplete")
        self.assertNotIn("SECRET_TOKEN_XYZ", raw)
        self.assertNotIn("Private GECOS", raw)

    def test_take_refuses_input_file_symlink_device_and_pipe(self):
        self._install_full_stubs()
        passwd_path = os.path.join(self.root, "etc", "passwd")
        with open(passwd_path, "r", encoding="utf-8") as fh:
            orig_passwd = fh.read()

        # Input file (<root>/etc/passwd)
        res_in = _run_cli(["take", "--out", passwd_path, "--root", self.root], path_env=self.bins)
        self.assertEqual(res_in.returncode, 2)
        self.assertIn("input file", res_in.stderr.decode().lower())
        with open(passwd_path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), orig_passwd)

        # Symbolic link & dangling symbolic link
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
        self.assertEqual(_run_cli(["take", "--out", dangling, "--root", self.root], path_env=self.bins).returncode, 2)
        self.assertFalse(os.path.exists(dangling_target))

        # Device (/dev/null)
        res_dev = _run_cli(["take", "--out", "/dev/null", "--root", self.root], path_env=self.bins)
        self.assertEqual(res_dev.returncode, 2)
        self.assertIn("device", res_dev.stderr.decode().lower())

        # Pipe (FIFO)
        fifo = os.path.join(self.tmp.name, "out.fifo")
        os.mkfifo(fifo)
        res_fifo = _run_cli(["take", "--out", fifo, "--root", self.root], path_env=self.bins)
        self.assertEqual(res_fifo.returncode, 2)
        self.assertIn("pipe", res_fifo.stderr.decode().lower())
        self.assertTrue(stat.S_ISFIFO(os.lstat(fifo).st_mode))

        # Missing dir and directory
        missing_dir = os.path.join(self.tmp.name, "nope", "snap.json")
        self.assertEqual(_run_cli(["take", "--out", missing_dir, "--root", self.root], path_env=self.bins).returncode, 2)
        self.assertEqual(_run_cli(["take", "--out", self.tmp.name, "--root", self.root], path_env=self.bins).returncode, 2)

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

    def _write_raw(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_compare_identical_exit_0(self):
        b = self._write_snap("b.json", _make_snapshot())
        a = self._write_snap("a.json", _make_snapshot(taken="2027-01-01T12:30:00Z"))
        res = _run_cli(["compare", b, a])
        self.assertEqual(res.returncode, 0)
        self.assertIn("No differences across all 5 topics (services, ports, accounts, mounts, packages).", res.stdout.decode())

    def test_compare_order_not_compared_above_entries_counts_cap_and_full_json_csv(self):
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
            "services": {
                "status": "ok",
                "items": {"enabled:sshd.service": "enabled", "running:sshd.service": "active/running"},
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
        after_pkgs = {
            "bash.x86_64": ["0:5.1.8-9.el9"],
            "kernel-core.x86_64": ["0:5.14.0-427.el9", "0:5.14.0-503.el9"],
        }
        for i in range(12):
            after_pkgs["pkg%02d.x86_64" % i] = ["0:1.0-1.el9"]
        a = self._write_snap("a.json", _make_snapshot(
            taken="2027-01-01T13:00:00Z",
            topics={
                "packages": {"status": "ok", "items": after_pkgs, "notes": []},
                "services": {
                    "status": "ok",
                    "items": {
                        "enabled:sshd.service": "enabled",
                        "running:sshd.service": "active/running",
                        "enabled:httpd.service": "enabled",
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
                    "items": {"user:root": 0, "group:root": 0, "user:svc_web": 1002},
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
        res = _run_cli(["compare", b, a, "--json", j_out, "--csv", c_out, "--max-per-topic", "10"])
        self.assertEqual(res.returncode, 1, res.stderr.decode())

        txt = res.stdout.decode()
        # Not compared MUST appear ABOVE all topic entries
        idx_nc = txt.index("Not compared:")
        idx_svc = txt.index("services: 1 new, 0 gone, 0 changed")
        idx_acc = txt.index("accounts: 1 new, 0 gone, 0 changed")
        idx_mnt = txt.index("mounts: 0 new, 0 gone, 1 changed")
        idx_pkg = txt.index("packages: 12 new, 1 gone, 1 changed")
        self.assertTrue(idx_nc < idx_svc < idx_acc < idx_mnt < idx_pkg, txt)

        # packages has 14 total diffs -> 10 shown + "and 4 more"
        self.assertIn("  and 4 more", txt)
        pkg_section = txt[idx_pkg:].splitlines()[1:]
        pkg_entries = [ln for ln in pkg_section if ln.startswith(("  new ", "  gone ", "  changed "))]
        self.assertEqual(len(pkg_entries), 10)

        # Full JSON and CSV contain ALL 14 package diffs (not truncated)
        self.assertEqual(stat.S_IMODE(os.lstat(j_out).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.lstat(c_out).st_mode), 0o600)
        with open(j_out, "r", encoding="utf-8") as fh:
            jdoc = json.load(fh)
        pkg_json_diffs = [d for d in jdoc["differences"] if d["topic"] == "packages"]
        self.assertEqual(len(pkg_json_diffs), 14)
        with open(c_out, "r", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
        pkg_csv_rows = [r for r in rows[1:] if r[0] == "packages"]
        self.assertEqual(len(pkg_csv_rows), 14)

        # When all 5 topics are compared, exact order is services, ports, accounts, mounts, packages
        a_all = self._write_snap("a_all.json", _make_snapshot(
            taken="2027-01-01T13:05:00Z",
            topics={
                "ports": {"status": "ok", "items": {"tcp 0.0.0.0:22": ["sshd"], "tcp 0.0.0.0:443": ["nginx"]}, "notes": []},
            },
        ))
        res_all = _run_cli(["compare", b, a_all])
        self.assertEqual(res_all.returncode, 1)
        all_txt = res_all.stdout.decode()
        pos = [all_txt.index(t + ": ") for t in ("services", "ports", "accounts", "mounts", "packages")]
        self.assertEqual(pos, sorted(pos), all_txt)

    def test_control_chars_never_printed_raw_and_csv_protects_blanks_and_linebreaks(self):
        b = self._write_snap("b.json", _make_snapshot(host="app01\x1b[31m.corp.example.mil"))
        a = self._write_snap("a.json", _make_snapshot(
            host="app01\x1b[31m.corp.example.mil",
            taken="2027-01-01T13:00:00Z",
            topics={
                "packages": {
                    "status": "ok",
                    "items": {
                        "bash.x86_64": ["0:5.1.8-9.el9"],
                        "  =leadspace.pkg": ["\t+1+1"],
                        "\n-leadnl.pkg": [" \r\n @SUM(A1)"],
                        "ok\n=inner.pkg": ["ok\r\n  +2+2"],
                        "\x00=nul.pkg": ["\x1b[32mgreen\x07\x7f\x9b0m"],
                    },
                    "notes": [],
                },
                "mounts": {
                    "status": "ok",
                    "items": {
                        "/": "xfs relatime,rw",
                        "/dev/shm": "tmpfs nodev,nosuid,rw",
                        "/mnt/bad\nline\x1b[31m": "ext4 rw",
                    },
                    "notes": [],
                },
                "ports": {
                    "status": "unavailable",
                    "items": {},
                    "notes": ["ss failed\x1b[2J\x07\ninjected"],
                },
            },
        ))
        c_out = os.path.join(self.tmp.name, "safe.csv")
        res = _run_cli(["compare", b, a, "--csv", c_out])
        self.assertEqual(res.returncode, 1, res.stderr.decode())
        txt = res.stdout.decode()
        self.assertFalse(_has_raw_control(txt, allow_newline=True), repr(txt))
        self.assertIn("\\x1b[31m", txt)
        self.assertIn("\\n", txt)

        # Stderr on error also never prints raw control chars
        bad_name = os.path.join(self.tmp.name, "bad\x1b[31mname.json")
        res_err = _run_cli(["compare", bad_name, a])
        self.assertEqual(res_err.returncode, 2)
        err_txt = res_err.stderr.decode()
        self.assertFalse(_has_raw_control(err_txt, allow_newline=True), repr(err_txt))
        self.assertEqual(len(err_txt.strip().splitlines()), 1)

        # CSV protects cells where blanks or line breaks come before = + - @
        with open(c_out, "r", encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh))
        by_key = {r[1]: r for r in rows[1:]}
        for expected_key, expected_after_prefix in (
            ("'  =leadspace.pkg", "'\t+1+1"),
            ("'\n-leadnl.pkg", "' \r\n @SUM(A1)"),
            ("'ok\n=inner.pkg", "'ok\r\n  +2+2"),
            ("'\x00=nul.pkg", None),
        ):
            self.assertIn(expected_key, by_key, "CSV did not protect %r: %r" % (expected_key, list(by_key)))
            if expected_after_prefix is not None:
                self.assertEqual(by_key[expected_key][4], expected_after_prefix)

    def test_compare_not_compared_with_no_diffs_exits_3_and_never_implies_no_difference(self):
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
        self.assertLess(txt.index("Not compared:"), txt.index("Compared topics"))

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

    def test_compare_refuses_input_files_symlinks_devices_and_pipes(self):
        b = self._write_snap("b.json", _make_snapshot())
        a = self._write_snap("a.json", _make_snapshot(taken="2027-01-01T12:10:00Z"))
        with open(b, "r", encoding="utf-8") as fh:
            b_orig = fh.read()
        with open(a, "r", encoding="utf-8") as fh:
            a_orig = fh.read()

        # Hard link to input file
        b_hard = os.path.join(self.tmp.name, "b_hard.json")
        os.link(b, b_hard)

        target = os.path.join(self.tmp.name, "victim.txt")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("keep")
        link = os.path.join(self.tmp.name, "out.link")
        os.symlink(target, link)
        fifo = os.path.join(self.tmp.name, "cmp.fifo")
        os.mkfifo(fifo)

        for flag in ("--json", "--csv"):
            # Overwriting BEFORE, AFTER, via .., or hard link
            for bad_out in (b, a, os.path.join(self.tmp.name, ".", "b.json"), b_hard):
                res = _run_cli(["compare", b, a, flag, bad_out])
                self.assertEqual(res.returncode, 2, (flag, bad_out))
                self.assertIn("input file", res.stderr.decode().lower())
            # Symlink
            res_l = _run_cli(["compare", b, a, flag, link])
            self.assertEqual(res_l.returncode, 2)
            # Device
            res_d = _run_cli(["compare", b, a, flag, "/dev/null"])
            self.assertEqual(res_d.returncode, 2)
            self.assertIn("device", res_d.stderr.decode().lower())
            # Pipe
            res_p = _run_cli(["compare", b, a, flag, fifo])
            self.assertEqual(res_p.returncode, 2)
            self.assertIn("pipe", res_p.stderr.decode().lower())

        with open(b, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), b_orig)
        with open(a, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), a_orig)
        with open(target, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "keep")
        self.assertTrue(stat.S_ISFIFO(os.lstat(fifo).st_mode))

        same = os.path.join(self.tmp.name, "same.out")
        res_same = _run_cli(["compare", b, a, "--json", same, "--csv", same])
        self.assertEqual(res_same.returncode, 2)
        self.assertEqual(len(res_same.stderr.decode().strip().splitlines()), 1)

        res_cli = _run_cli(["compare", "--unknown-flag"])
        self.assertEqual(res_cli.returncode, 2)
        self.assertEqual(len(res_cli.stderr.decode().strip().splitlines()), 1)
        self.assertNotIn("Traceback", res_cli.stderr.decode())

    def test_compare_strict_snapshot_validation_exit_2_one_line(self):
        valid = self._write_snap("valid.json", _make_snapshot())
        cases = [
            ("missing", os.path.join(self.tmp.name, "nope.json")),
            ("dir", self.tmp.name),
            ("badjson", self._write_raw("bad.json", "{not valid json")),
            ("nanjson", self._write_raw("nan.json", '{"schema": 1, "host": "a", "taken": "2027-01-01T00:00:00Z", "topics": {"accounts": {"status": "ok", "items": {"user:a": NaN}, "notes": []}}}')),
            ("listjson", self._write_raw("list.json", "[1, 2, 3]")),
            ("foreign", self._write_snap("foreign.json", {"hello": "world"})),
            ("extra_top", self._write_snap("extratop.json", dict(_make_snapshot(), extra=1))),
            ("schema2", self._write_snap("schema2.json", dict(_make_snapshot(), schema=2))),
            ("schemabool", self._write_snap("schemabool.json", dict(_make_snapshot(), schema=True))),
            ("bad_ts_word", self._write_snap("badts1.json", dict(_make_snapshot(), taken="yesterday"))),
            ("bad_ts_date", self._write_snap("badts2.json", dict(_make_snapshot(), taken="2027-02-30T12:00:00Z"))),
            ("bad_ts_fmt", self._write_snap("badts3.json", dict(_make_snapshot(), taken="2027-01-01 12:00:00"))),
            ("badstatus", self._write_snap("badstatus.json", _make_snapshot(
                topics={"packages": {"status": "maybe", "items": {}, "notes": []}}
            ))),
            ("status_case", self._write_snap("statuscase.json", _make_snapshot(
                topics={"packages": {"status": "OK", "items": {}, "notes": []}}
            ))),
            ("status_bool", self._write_snap("statusbool.json", _make_snapshot(
                topics={"packages": {"status": True, "items": {}, "notes": []}}
            ))),
            ("unknown_topic", self._write_snap("unktopic.json", _make_snapshot(
                topics={"kernel": {"status": "ok", "items": {}, "notes": []}}
            ))),
            ("extra_topic_key", self._write_snap("extratkey.json", _make_snapshot(
                topics={"packages": {"status": "ok", "items": {}, "notes": [], "extra": 1}}
            ))),
            ("baditems", self._write_snap("baditems.json", _make_snapshot(
                topics={"packages": {"status": "ok", "items": [], "notes": []}}
            ))),
            ("badnotes", self._write_snap("badnotes.json", _make_snapshot(
                topics={"packages": {"status": "ok", "items": {}, "notes": [123]}}
            ))),
            ("acct_true", self._write_snap("accttrue.json", _make_snapshot(
                topics={"accounts": {"status": "ok", "items": {"user:root": True}, "notes": []}}
            ))),
            ("acct_false", self._write_snap("acctfalse.json", _make_snapshot(
                topics={"accounts": {"status": "ok", "items": {"user:root": False}, "notes": []}}
            ))),
            ("acct_list_bool", self._write_snap("acctlistbool.json", _make_snapshot(
                topics={"accounts": {"status": "ok", "items": {"user:root": [0, True]}, "notes": []}}
            ))),
            ("acct_str", self._write_snap("acctstr.json", _make_snapshot(
                topics={"accounts": {"status": "ok", "items": {"user:root": "0"}, "notes": []}}
            ))),
            ("acct_neg", self._write_snap("acctneg.json", _make_snapshot(
                topics={"accounts": {"status": "ok", "items": {"user:root": -1}, "notes": []}}
            ))),
            ("acct_float", self._write_snap("acctflt.json", _make_snapshot(
                topics={"accounts": {"status": "ok", "items": {"user:root": 1.5}, "notes": []}}
            ))),
            ("pkg_str", self._write_snap("pkgstr.json", _make_snapshot(
                topics={"packages": {"status": "ok", "items": {"bash.x86_64": "0:5.1"}, "notes": []}}
            ))),
            ("pkg_empty_list", self._write_snap("pkgempty.json", _make_snapshot(
                topics={"packages": {"status": "ok", "items": {"bash.x86_64": []}, "notes": []}}
            ))),
            ("pkg_int_ver", self._write_snap("pkgint.json", _make_snapshot(
                topics={"packages": {"status": "ok", "items": {"bash.x86_64": [1]}, "notes": []}}
            ))),
            ("svc_list", self._write_snap("svclist.json", _make_snapshot(
                topics={"services": {"status": "ok", "items": {"enabled:sshd.service": ["enabled"]}, "notes": []}}
            ))),
            ("port_str", self._write_snap("portstr.json", _make_snapshot(
                topics={"ports": {"status": "ok", "items": {"tcp 0.0.0.0:22": "sshd"}, "notes": []}}
            ))),
            ("port_bool", self._write_snap("portbool.json", _make_snapshot(
                topics={"ports": {"status": "ok", "items": {"tcp 0.0.0.0:22": [False]}, "notes": []}}
            ))),
            ("mount_int", self._write_snap("mountint.json", _make_snapshot(
                topics={"mounts": {"status": "ok", "items": {"/": 1}, "notes": []}}
            ))),
            ("empty_key", self._write_snap("emptykey.json", _make_snapshot(
                topics={"mounts": {"status": "ok", "items": {"": "xfs rw"}, "notes": []}}
            ))),
            ("notopics", self._write_snap("notopics.json", {
                "schema": 1, "host": "app01.corp.example.mil", "taken": "2027-01-01T00:00:00Z", "topics": {},
            })),
        ]
        for label, bad_path in cases:
            with self.subTest(label):
                res = _run_cli(["compare", bad_path, valid])
                self.assertEqual(res.returncode, 2, label)
                err = res.stderr.decode()
                self.assertTrue(err.strip(), label)
                self.assertEqual(len(err.strip().splitlines()), 1, "%s: %r" % (label, err))
                self.assertNotIn("Traceback", err, label)


class PlaybookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = os.path.realpath(self.tmp.name)
        self.bins = os.path.join(self.work, "bin")
        os.makedirs(self.bins)

        # Build an isolated copy of the playbook + role whose base folder is
        # <work>/var/lib/site-automation so non-root tests run the exact same
        # validation, symlink walk, and existing-folder mode preservation logic.
        self.fake_base = os.path.join(self.work, "var", "lib", "site-automation")
        os.makedirs(os.path.dirname(self.fake_base), exist_ok=True)
        self.snap_dir = os.path.join(self.fake_base, "before-after")

        self.pb_dir = os.path.join(self.work, "pb")
        os.makedirs(os.path.join(self.pb_dir, "playbooks"))
        os.makedirs(os.path.join(self.pb_dir, "roles"))
        shutil.copy2(PLAYBOOK, os.path.join(self.pb_dir, "playbooks", "linux_before_after.yml"))
        shutil.copy2(
            os.path.join(REPO, "playbooks", "site_exclude.yml"),
            os.path.join(self.pb_dir, "playbooks", "site_exclude.yml"),
        )
        shutil.copytree(
            os.path.join(REPO, "roles", "linux_before_after"),
            os.path.join(self.pb_dir, "roles", "linux_before_after"),
        )
        shutil.copytree(
            os.path.join(REPO, "roles", "site_exclude"),
            os.path.join(self.pb_dir, "roles", "site_exclude"),
        )
        shutil.copytree(
            os.path.join(REPO, "roles", "site_findings"),
            os.path.join(self.pb_dir, "roles", "site_findings"),
        )
        os.symlink(os.path.join(REPO, "plugins"), os.path.join(self.pb_dir, "plugins"))
        for rel in (
            os.path.join("roles", "linux_before_after", "tasks", "main.yml"),
            os.path.join("roles", "linux_before_after", "defaults", "main.yml"),
            os.path.join("roles", "linux_before_after", "files", "server_snapshot.py"),
        ):
            p = os.path.join(self.pb_dir, rel)
            with open(p, "r", encoding="utf-8") as fh:
                content = fh.read()
            content = content.replace("/var/lib/site-automation", self.fake_base)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(content)
        self.iso_playbook = os.path.join(self.pb_dir, "playbooks", "linux_before_after.yml")

        self.inv = os.path.join(self.work, "hosts.ini")
        self._write_inventory(sys.executable)

    def _write_inventory(self, interpreter):
        with open(self.inv, "w", encoding="utf-8") as fh:
            if interpreter is None:
                fh.write("app01.corp.example.mil ansible_connection=local ansible_become=false\n")
            else:
                fh.write(
                    "app01.corp.example.mil ansible_connection=local ansible_become=false "
                    "ansible_python_interpreter=%s\n" % interpreter
                )

    def _run_playbook(self, step, snap_dir=None, check=False, extra=None, playbook=None):
        pb = playbook or self.iso_playbook
        cmd = [
            AP, "-i", self.inv, pb,
            "-e", "before_after_step=%s" % step,
            "-e", "before_after_dir=%s" % (self.snap_dir if snap_dir is None else snap_dir),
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
            ANSIBLE_ROLES_PATH=os.path.join(self.pb_dir, "roles") if playbook is None else os.path.join(REPO, "roles"),
            ANSIBLE_FILTER_PLUGINS=os.path.join(REPO, "plugins", "filter"),
        )
        return subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)

    def test_real_playbook_refuses_bad_folder_settings_before_changing_anything(self):
        outside = os.path.join(self.work, "outside_dir")
        os.makedirs(outside)
        os.chmod(outside, 0o755)

        for bad_dir in (
            outside,
            "/var/lib/site-automation",
            "/var/lib/site-automation/",
            "/var/lib/site-automation-evil/sub",
            "/var/lib/site-automation/../tmp",
            "/var/lib/site-automation/a/../b",
            "/var/lib/site-automation/a..b",
            "/etc/before-after",
        ):
            with self.subTest(bad_dir=bad_dir):
                res = self._run_playbook("before", snap_dir=bad_dir, playbook=PLAYBOOK)
                self.assertNotEqual(res.returncode, 0, bad_dir)
                self.assertIn("/var/lib/site-automation/", res.stdout.decode() + res.stderr.decode())
        # Pre-existing outside folder mode must never be touched
        self.assertEqual(stat.S_IMODE(os.lstat(outside).st_mode), 0o755)

    def test_never_changes_mode_of_existing_folder_and_refuses_symlink_in_path(self):
        # 1. Pre-existing base (0755) and pre-existing target folder (0755) keep their modes
        os.makedirs(self.fake_base, mode=0o755)
        os.chmod(self.fake_base, 0o755)
        existing_sub = os.path.join(self.fake_base, "existing-shared")
        os.makedirs(existing_sub, mode=0o755)
        os.chmod(existing_sub, 0o755)

        _make_stub(self.bins, "rpm", stdout=SAMPLE_RPM)
        _make_systemctl_stub(self.bins)
        _make_stub(self.bins, "ss", stdout=SAMPLE_SS)

        r_exist = self._run_playbook("before", snap_dir=existing_sub)
        self.assertEqual(r_exist.returncode, 0, r_exist.stdout.decode() + r_exist.stderr.decode())
        self.assertEqual(stat.S_IMODE(os.lstat(self.fake_base).st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(os.lstat(existing_sub).st_mode), 0o755)
        written = os.listdir(existing_sub)
        self.assertEqual(len(written), 1)
        self.assertEqual(stat.S_IMODE(os.lstat(os.path.join(existing_sub, written[0])).st_mode), 0o600)

        # 2. Newly created folder gets mode 0700 while existing base stays 0755
        r_new = self._run_playbook("before", snap_dir=self.snap_dir)
        self.assertEqual(r_new.returncode, 0, r_new.stdout.decode() + r_new.stderr.decode())
        self.assertEqual(stat.S_IMODE(os.lstat(self.fake_base).st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(os.lstat(self.snap_dir).st_mode), 0o700)

        # 3. Symlink in an intermediate component is refused before creating anything (Run & Check)
        real_dir = os.path.join(self.work, "real_target")
        os.makedirs(real_dir)
        os.chmod(real_dir, 0o755)
        mid_link = os.path.join(self.fake_base, "midlink")
        os.symlink(real_dir, mid_link)
        nested = os.path.join(mid_link, "sub")
        for is_check in (True, False):
            r_sym = self._run_playbook("before", snap_dir=nested, check=is_check)
            self.assertNotEqual(r_sym.returncode, 0)
            self.assertIn("symbolic link", r_sym.stdout.decode() + r_sym.stderr.decode())
            self.assertFalse(os.path.exists(os.path.join(real_dir, "sub")))
            self.assertEqual(stat.S_IMODE(os.lstat(real_dir).st_mode), 0o755)

    def test_rhel8_python36_shim_works_without_target_ansible_modules(self):
        # Simulate RHEL 8 platform-python 3.6 under newest ansible-core:
        # this shim accepts ONLY our -c version check (reporting 3.6.8) and stdin `- job ...`.
        # Any Ansible Python module invocation immediately exits 99!
        py36 = os.path.join(self.work, "platform-python")
        _write_exec(
            py36,
            "#!/bin/sh\n"
            'if [ "$1" = "-c" ]; then\n'
            '  echo "3.6.8"\n'
            "  exit 0\n"
            "fi\n"
            'if [ "$1" = "-" ] && [ "$2" = "job" ]; then\n'
            '  exec "%s" "$@"\n'
            "fi\n"
            'echo "ANSIBLE MODULE EXECUTED ON PYTHON 3.6" >&2\n'
            "exit 99\n" % sys.executable,
        )
        self._write_inventory(py36)
        _make_stub(self.bins, "rpm", stdout=SAMPLE_RPM)
        _make_systemctl_stub(self.bins)
        _make_stub(self.bins, "ss", stdout=SAMPLE_SS)

        r_b = self._run_playbook("before")
        self.assertEqual(r_b.returncode, 0, r_b.stdout.decode() + r_b.stderr.decode())
        r_a = self._run_playbook("after")
        self.assertEqual(r_a.returncode, 0, r_a.stdout.decode() + r_a.stderr.decode())
        msgs = _extract_debug_msgs(r_a.stdout.decode())
        self.assertEqual(len(msgs), 1)
        self.assertIsInstance(msgs[0], list)

    def test_old_or_missing_python_reports_clear_line(self):
        # Old Python 3.5 -> clear single line mentioning Python 3.6+
        py35 = os.path.join(self.work, "old-python")
        _write_exec(
            py35,
            "#!/bin/sh\n"
            'if [ "$1" = "-c" ]; then\n'
            '  echo "3.5.9"\n'
            "  exit 1\n"
            "fi\n"
            "exit 1\n",
        )
        self._write_inventory(py35)
        r_old = self._run_playbook("before")
        self.assertNotEqual(r_old.returncode, 0)
        out = r_old.stdout.decode() + r_old.stderr.decode()
        self.assertIn("No Python 3.6 or newer found", out)
        self.assertIn("3.5.9", out)

        # Missing Python binary -> clear single line
        self._write_inventory("/nonexistent/python-missing")
        r_miss = self._run_playbook("before")
        self.assertNotEqual(r_miss.returncode, 0)
        out2 = r_miss.stdout.decode() + r_miss.stderr.decode()
        self.assertIn("No Python 3.6 or newer found", out2)

    def test_end_to_end_job_output_list_truncation_order_paths_and_after_without_before(self):
        # 1. After without Before: clear line, host not failed, nothing written, Check mode says the same
        no_before_msgs = []
        for is_check in (True, False):
            r = self._run_playbook("after", check=is_check)
            self.assertEqual(r.returncode, 0, r.stdout.decode() + r.stderr.decode())
            out = r.stdout.decode()
            self.assertIn("changed=0", out)
            msgs = _extract_debug_msgs(out)
            self.assertEqual(len(msgs), 1, out)
            self.assertIsInstance(msgs[0], list)
            self.assertEqual(len(msgs[0]), 1)
            self.assertIn("No Before snapshot found", msgs[0][0])
            self.assertIn("Nothing written", msgs[0][0])
            self.assertFalse(os.path.exists(self.snap_dir))
            no_before_msgs.append(msgs[0])
        self.assertEqual(no_before_msgs[0], no_before_msgs[1])

        # 2. Before in Check mode writes nothing and prints list of lines
        r_chk = self._run_playbook("before", check=True)
        self.assertEqual(r_chk.returncode, 0, r_chk.stdout.decode() + r_chk.stderr.decode())
        chk_msgs = _extract_debug_msgs(r_chk.stdout.decode())
        self.assertEqual(len(chk_msgs), 1)
        self.assertIsInstance(chk_msgs[0], list)
        self.assertIn("Nothing written", chk_msgs[0][0])
        self.assertFalse(os.path.exists(self.snap_dir))

        # 3. Take 3 Before snapshots: every Before is kept (no automatic deletion)
        _make_stub(self.bins, "rpm", stdout="bash.x86_64\t0:5.1.8-9.el9\npkg_old.x86_64\t0:1.0-1.el9\n")
        _make_systemctl_stub(self.bins)
        _make_stub(self.bins, "ss", stdout=SAMPLE_SS)
        r_b1 = self._run_playbook("before")
        self.assertEqual(r_b1.returncode, 0, r_b1.stdout.decode() + r_b1.stderr.decode())

        _make_stub(self.bins, "rpm", stdout="bash.x86_64\t0:5.1.8-9.el9\npkg_mid1.x86_64\t0:1.5-1.el9\n")
        self.assertEqual(self._run_playbook("before").returncode, 0)

        _make_stub(self.bins, "rpm", stdout="bash.x86_64\t0:5.1.8-9.el9\npkg_mid2.x86_64\t0:2.0-1.el9\n")
        r_b3 = self._run_playbook("before")
        self.assertEqual(r_b3.returncode, 0, r_b3.stdout.decode() + r_b3.stderr.decode())
        before_files = sorted(f for f in os.listdir(self.snap_dir) if f.startswith("before-"))
        self.assertEqual(len(before_files), 3)
        newest_before = before_files[-1]

        # 4. After in Check mode previews newest Before and writes nothing
        r_achk = self._run_playbook("after", check=True)
        self.assertEqual(r_achk.returncode, 0, r_achk.stdout.decode() + r_achk.stderr.decode())
        achk_msgs = _extract_debug_msgs(r_achk.stdout.decode())
        self.assertEqual(len(achk_msgs), 1)
        self.assertIsInstance(achk_msgs[0], list)
        self.assertIn(newest_before, achk_msgs[0][0])
        self.assertIn("Nothing written", achk_msgs[0][0])
        self.assertEqual(len(os.listdir(self.snap_dir)), 3)

        # 5. After run: 13 package changes (12 new, 1 gone, 1 changed = 14 diffs), 1 service change,
        # ss fails (not compared), and control char in package name!
        after_rpm_lines = ["bash.x86_64\t0:5.1.8-10.el9"] + [
            "pkg_%02d.x86_64\t0:1.0-1.el9" % i for i in range(11)
        ] + ["pkg_ctrl\x1b[31m.x86_64\t0:1.0-1.el9"]
        _make_stub(self.bins, "rpm", stdout="\n".join(after_rpm_lines) + "\n")
        _make_systemctl_stub(
            self.bins,
            unit_files=SAMPLE_UNIT_FILES + "newapp.service enabled enabled\n",
            units=SAMPLE_UNITS + "newapp.service loaded active running New App\n",
        )
        _make_stub(self.bins, "ss", stderr="netlink error\x1b[31m\n", rc=1)

        r_after = self._run_playbook("after")
        self.assertEqual(r_after.returncode, 0, r_after.stdout.decode() + r_after.stderr.decode())
        out = r_after.stdout.decode()
        msgs = _extract_debug_msgs(out)
        self.assertEqual(len(msgs), 1, out)
        lines = msgs[0]
        # Per server one short result as a list of lines (never one text with \n, never raw control chars)
        self.assertIsInstance(lines, list)
        for ln in lines:
            self.assertIsInstance(ln, str)
            self.assertNotIn("\n", ln)
            self.assertFalse(_has_raw_control(ln, allow_newline=False), repr(ln))

        joined = "\n".join(lines)
        self.assertIn(newest_before, lines[0])
        self.assertNotIn("pkg_old.x86_64", joined)
        self.assertNotIn("pkg_mid1.x86_64", joined)

        # Not compared is shown ABOVE all entries; topic order services, accounts, mounts, packages
        idx_nc = next(i for i, ln in enumerate(lines) if ln == "Not compared:")
        idx_svc = next(i for i, ln in enumerate(lines) if ln.startswith("services: "))
        idx_acc = next(i for i, ln in enumerate(lines) if ln.startswith("accounts: "))
        idx_mnt = next(i for i, ln in enumerate(lines) if ln.startswith("mounts: "))
        idx_pkg = next(i for i, ln in enumerate(lines) if ln.startswith("packages: "))
        self.assertTrue(idx_nc < idx_svc < idx_acc < idx_mnt < idx_pkg, joined)

        # Per-topic counts and 10-entry cap + "and N more"
        self.assertEqual(lines[idx_svc], "services: 2 new, 0 gone, 0 changed")
        self.assertEqual(lines[idx_pkg], "packages: 12 new, 1 gone, 1 changed")
        self.assertIn("  and 4 more", lines)

        # Full JSON and CSV paths are in output and stay beside snapshots on server (mode 0600)
        json_line = next(ln for ln in lines if ln.startswith("Full result (JSON): "))
        csv_line = next(ln for ln in lines if ln.startswith("Full result (CSV): "))
        json_path = json_line.split(": ", 1)[1]
        csv_path = csv_line.split(": ", 1)[1]
        self.assertEqual(os.path.dirname(json_path), self.snap_dir)
        self.assertEqual(os.path.dirname(csv_path), self.snap_dir)
        self.assertTrue(os.path.isfile(json_path))
        self.assertTrue(os.path.isfile(csv_path))
        self.assertEqual(stat.S_IMODE(os.lstat(json_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.lstat(csv_path).st_mode), 0o600)
        with open(json_path, "r", encoding="utf-8") as fh:
            jdoc = json.load(fh)
        self.assertEqual(len([d for d in jdoc["differences"] if d["topic"] == "packages"]), 14)
        self.assertEqual(len(jdoc["not_compared"]), 1)
        with open(csv_path, "r", encoding="utf-8") as fh:
            csv_rows = list(csv.reader(fh))
        self.assertEqual(len([r for r in csv_rows[1:] if r[0] == "packages"]), 14)

    def test_invalid_step_is_refused(self):
        r_bad = self._run_playbook("invalid")
        self.assertNotEqual(r_bad.returncode, 0)
        self.assertIn("before_after_step", r_bad.stdout.decode() + r_bad.stderr.decode())


if __name__ == "__main__":
    unittest.main()
