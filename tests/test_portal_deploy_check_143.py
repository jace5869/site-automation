#!/usr/bin/env python3
"""1.143.0 tests for:
- SA-PORTAL-01..49 check schema, docs/SITE_PORTAL.md#sa-portal-nn anchors, secret redaction,
  and ANSI-free <=100-col AAP Job Output formatter (green Way A, fail+rollback+fallback A->B, hard stop, check-only);
- Fallback resolver (auto, include, own_nginx, manual, portal_own_nginx: true, upgrade safety, post-rollback);
- site_portal_nginx.py (inspect single-file vs dir mount SA-PORTAL-16, mTLS, location / anchor, apply inode-preserving
  & idempotent 2nd run, auto-rollback SA-PORTAL-36 on simulated nginx -t / reload / parity failure);
- site_portal_tls_check.py (valid cert/key/CA/CRL, encrypted key, bad mode, modulus mismatch, expired cert, SAN, CRL);
- site_portal_ldap_check.py (lockout-safe single-attempt bind across 3 DCs, cleartext refused, DOMAIN\\Group, dup CN);
- site_portal_preflight.py (disk/CA/reports/SELinux :Z conflict/logo/network/AAP 401 redacted);
- scripts/airgap-kit-load.sh (manifest verify, symlink/traversal, sha256 mismatch, mock podman load, tag mismatch, freetds);
- site_readiness_check.py (SA-READY-01..10 & docs/AIRGAP_READINESS.md anchors);
- Catalog workflow 'AAP - backup and bundle', restore runbook 'Variables to change on the new site', 1-page checklist PDF.

    export TMPDIR=/tmp/site143 PATH=$HOME/.cache/sa-venv222/bin:$PATH ANSIBLE_LOCAL_TEMP=/tmp/site143/ansible
    python3 tests/test_portal_deploy_check_143.py
"""
import ast
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest

import yaml
from jinja2 import StrictUndefined
from jinja2.nativetypes import NativeEnvironment

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
sys.path.insert(0, os.path.join(REPO, "plugins", "module_utils"))

import site_portal_check_filters as cf  # noqa: E402


def _load(name, *parts):
    spec = importlib.util.spec_from_file_location(name, os.path.join(REPO, *parts))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ng = _load("site_portal_nginx", "roles", "site_portal_stack", "library", "site_portal_nginx.py")
tlsc = _load("site_portal_tls_check", "roles", "site_portal_stack", "library", "site_portal_tls_check.py")
ldapc = _load("site_portal_ldap_check", "roles", "site_portal_stack", "library", "site_portal_ldap_check.py")
pre = _load("site_portal_preflight", "roles", "site_portal_stack", "library", "site_portal_preflight.py")
ready = _load("site_readiness_check", "roles", "site_readiness", "library", "site_readiness_check.py")


class SyntaxAndSchema(unittest.TestCase):
    def test_python36_syntax(self):
        rels = (
            "plugins/filter/site_portal_check_filters.py",
            "roles/site_portal_stack/library/site_portal_preflight.py",
            "roles/site_portal_stack/library/site_portal_nginx.py",
            "roles/site_portal_stack/library/site_portal_tls_check.py",
            "roles/site_portal_stack/library/site_portal_ldap_check.py",
            "roles/site_readiness/library/site_readiness_check.py",
        )
        for rel in rels:
            with open(os.path.join(REPO, rel), encoding="utf-8") as fh:
                src = fh.read()
            tree = ast.parse(src, feature_version=(3, 6))
            named = getattr(ast, "NamedExpr", None)
            if named is not None:
                self.assertFalse(any(isinstance(n, named) for n in ast.walk(tree)), rel)

    def test_49_codes_unique_and_anchored_in_docs(self):
        codes = [c["code"] for c in cf.PORTAL_CHECKS]
        self.assertEqual(len(codes), 49)
        self.assertEqual(len(set(codes)), 49)
        self.assertEqual(codes, ["SA-PORTAL-%02d" % i for i in range(1, 50)])
        doc = open(os.path.join(REPO, "docs", "SITE_PORTAL.md"), encoding="utf-8").read()
        for c in cf.PORTAL_CHECKS:
            self.assertIn(c["phase"], ("before", "deploy", "after"))
            self.assertTrue(c["what"] and c["fix"])
            self.assertIn("### %s" % c["code"], doc, "Missing troubleshooting anchor for %s" % c["code"])

    def test_after_checks_wait_for_restarted_app(self):
        # 1.179.2: right after the restart the app did not listen yet -> SA-PORTAL-40/42/48 failed on a working deploy
        with open(os.path.join(REPO, "roles/site_portal_stack/tasks/main.yml"), encoding="utf-8") as fh:
            tasks = yaml.safe_load(fh)
        names = [t.get("name", "") for t in tasks]
        wait = names.index("After | wait for the restarted app to answer before the live checks")
        self.assertEqual(names[wait + 1], "After | run read-only live verification checks")
        self.assertGreater(wait, names.index("Proxy | apply Way A/B/C wiring, auto-rollback, and backup manifest"))
        t = tasks[wait]
        self.assertIn("/healthz", " ".join(t["ansible.builtin.command"]["argv"]))
        self.assertEqual(t["until"], "_portal_after_wait.rc == 0")
        self.assertEqual(t["retries"], "{{ portal_ready_retries }}")
        self.assertFalse(t["failed_when"])

    def test_after_checks_use_refresh_result_and_superuser_role(self):
        with open(os.path.join(REPO, "roles/site_portal_stack/tasks/check_after.yml"), encoding="utf-8") as fh:
            tasks = yaml.safe_load(fh)[-1]["block"]
        facts = tasks[-1]["ansible.builtin.set_fact"]
        env = NativeEnvironment(undefined=StrictUndefined)
        env.filters["bool"] = bool
        template = env.from_string(facts["_portal_after_checks"])
        # No AD *_groups configured -> skip
        rows_skip = template.render(_portal_after_healthz={"rc": 0}, _portal_after_proxy={"checks": []},
                                    _portal_after_aap={"pick": {"on": True, "is_superuser": True}}, portal_check_jinja=False,
                                    _portal_after_ad={}, _portal_all_ad_groups=[])
        self.assertEqual({r["code"]: r for r in rows_skip}["SA-PORTAL-47"]["status"], "skip")

        cases = (
            ({}, "warn", "readers"),
            ({"ok": True}, "warn", "expired"),
            ({"ok": True, "fresh": False, "age": 500, "ttl": 420, "configured_groups": ["readers"], "missing_groups": []}, "warn", "stale"),
            ({"ok": True, "fresh": True, "age": 420, "ttl": 420, "configured_groups": ["readers"], "missing_groups": []}, "warn", "stale"),
            ({"ok": True, "fresh": True, "age": 12, "ttl": 420, "configured_groups": ["readers"], "missing_groups": ["SG_Missing"]}, "warn", "SG_Missing"),
            ({"ok": True, "fresh": True, "age": 12, "ttl": 420, "groups": {"readers": [{"setting": "readers", "found": False}]}}, "warn", "readers"),
            ({"ok": True, "fresh": True, "age": 12, "ttl": 420, "missing_groups": []}, "warn", "reader group list"),
            ({"ok": True, "fresh": True, "age": 12, "ttl": 420, "configured_groups": ["old_readers"], "missing_groups": []}, "warn", "differ"),
            ({"ok": True, "fresh": True, "age": 12, "ttl": 420, "configured_groups": ["readers"], "missing_groups": []}, "pass", ""),
            ({"ok": False, "error": "LDAP failed"}, "fail", "LDAP failed"),
        )
        for refresh, expected, want_substr in cases:
            rows = template.render(_portal_after_healthz={"rc": 0}, _portal_after_proxy={"checks": []},
                                   _portal_after_aap={"pick": {"on": True, "is_superuser": True}}, portal_check_jinja=False,
                                   _portal_after_ad=refresh, _portal_all_ad_groups=["readers"])
            checks = {r["code"]: r for r in rows}
            self.assertEqual(checks["SA-PORTAL-46"]["status"], "pass")
            self.assertEqual(checks["SA-PORTAL-47"]["status"], expected, "Failed for %r -> %r" % (refresh, checks["SA-PORTAL-47"]))
            if want_substr:
                self.assertIn(want_substr, checks["SA-PORTAL-47"].get("cause", ""))

    def test_error_line_redaction_and_cause(self):
        line = cf.format_error_line("SA-PORTAL-25")
        self.assertRegex(" ".join(line.split()), r"^SA-PORTAL-25: .+ - .+\. See docs/SITE_PORTAL\.md#sa-portal-25$")
        self.assertLessEqual(max(map(len, ("  " + line).splitlines())), 100)
        failure = cf.format_error_line("SA-PORTAL-47", "Live AD groups sync failed", "fix LDAP bind/CA and re-run deploy")
        self.assertIn("Live AD groups sync failed - fix LDAP bind/CA and re-run deploy", " ".join(failure.split()))
        cause = cf.format_cause_line("HTTPError: HTTP 401 (Bearer super_secret_token_999) bind_pw=MyPass123!")
        self.assertIn("<REDACTED>", cause)
        self.assertNotIn("super_secret_token_999", cause)
        self.assertNotIn("MyPass123", cause)


class JobOutputFormatter(unittest.TestCase):
    def _assert_clean_output(self, text):
        self.assertNotIn("\x1b[", text)
        for ln in text.splitlines():
            self.assertLessEqual(len(ln), 100, "Line exceeds 100 cols: %r" % ln)

    def test_all_green_way_a(self):
        checks = [{"code": "SA-PORTAL-%02d" % i, "phase": cf.CHECK_BY_CODE["SA-PORTAL-%02d" % i]["phase"], "status": "pass"} for i in range(1, 50)]
        rep = cf.portal_build_report(
            meta={"host": "stig01.site-alpha.example", "job": "Site portal - deploy", "run_id": "20261128-154209",
                  "public_url": "https://stig.site-alpha.example/portal/", "backup_dir": "/var/backups/site-portal/20261128-154209/"},
            checks=checks,
            proxy_info={"mode": "auto", "fallback_enabled": True, "used": "A include", "chain": "A include -> reload ok"},
            changed_items=["modified  /etc/stigman/nginx/default.conf (1 include line at L24)"],
            after_summary={"url": "PASS  https://stig.site-alpha.example/portal/", "card": "PASS  mTLS enforced", "ad": "PASS  3/3 groups"},
            log_path="/var/backups/site-portal/20261128-154209/deploy-check.txt",
        )
        txt = cf.portal_format_job_output(rep)
        self._assert_clean_output(txt)
        self.assertIn("FAILURES (0)", txt)
        self.assertIn("RESULT:   PASS -", txt)

    def test_fallback_a_to_b_and_hard_stop_failures_first(self):
        rep_fb = cf.portal_build_report(
            meta={"host": "stig02.site-alpha.example", "run_id": "20261128-161044", "public_url": "https://stig.site-alpha.example:8443/portal/"},
            checks=[{"code": "SA-PORTAL-34", "phase": "deploy", "status": "fail", "cause": "podman exec stigman-nginx nginx -t (rc=1): Permission denied"}],
            proxy_info={"mode": "auto", "fallback_enabled": True, "fallback_used": True, "used": "B own nginx",
                        "chain": "A include -> nginx -t failed -> rolled back -> B own nginx", "rollback": "default.conf restored"},
            changed_items=["restored  /etc/stigman/nginx/default.conf"],
            after_summary={"url": "PASS  :8443/portal/"},
            log_path="/var/backups/site-portal/20261128-161044/deploy-check.txt",
        )
        txt_fb = cf.portal_format_job_output(rep_fb)
        self._assert_clean_output(txt_fb)
        self.assertLess(txt_fb.index("FAILURES (1)"), txt_fb.index("STAGES"))
        self.assertIn("SA-PORTAL-34:", txt_fb)
        self.assertIn("Cause: podman exec stigman-nginx", txt_fb)
        self.assertIn("PASS WITH FALLBACK", txt_fb)

        rep_stop = cf.portal_build_report(
            meta={"host": "stig01.site-bravo.example", "run_id": "20261128-162511", "hard_stop": True},
            checks=[{"code": "SA-PORTAL-03", "phase": "before", "status": "fail", "blocking": True, "cause": "podman image exists (rc=1): image not known"},
                    {"code": "SA-PORTAL-25", "phase": "before", "status": "fail", "blocking": True, "cause": "HTTP 401 (Bearer secret_abc)"}],
            proxy_info={"mode": "auto", "fallback_enabled": True, "used": "none", "chain": "not started"},
            changed_items=[],
            after_summary={"url": "SKIP  deploy did not run"},
            log_path="/tmp/site-portal-logs/site-portal-deploy-20261128-162511.txt (controller; 0 target host writes)",
        )
        txt_stop = cf.portal_format_job_output(rep_stop)
        self._assert_clean_output(txt_stop)
        self.assertIn("FAILURES (2)", txt_stop)
        self.assertNotIn("secret_abc", txt_stop)
        self.assertIn("RESULT:   FAIL - Hard stop in BEFORE", txt_stop)


class FallbackResolver(unittest.TestCase):
    def test_auto_ladder_pinned_and_upgrade_safety(self):
        # New site auto: A -> B -> C
        self.assertEqual(cf.portal_resolve_proxy_way("auto", False, True, {}, {"way_a_ok": True, "way_b_ok": True, "way_c_ok": True})["way"], "A")
        self.assertEqual(cf.portal_resolve_proxy_way("auto", False, True, {}, {"way_a_ok": False, "way_b_ok": True, "way_c_ok": True})["way"], "B")
        self.assertEqual(cf.portal_resolve_proxy_way("auto", False, True, {}, {"way_a_ok": False, "way_b_ok": False, "way_c_ok": True})["way"], "C")
        self.assertEqual(cf.portal_resolve_proxy_way("auto", False, True, {}, {"way_a_ok": False, "way_b_ok": False, "way_c_ok": False})["way"], "none")
        # Legacy portal_own_nginx: true selects B
        self.assertEqual(cf.portal_resolve_proxy_way("auto", True, True, {}, {"way_a_ok": True, "way_b_ok": True, "way_c_ok": True})["way"], "B")
        # Pinned include refuses fallback
        self.assertEqual(cf.portal_resolve_proxy_way("include", False, True, {}, {"way_a_ok": False, "way_b_ok": True, "way_c_ok": True})["way"], "none")
        # Pinned manual
        self.assertEqual(cf.portal_resolve_proxy_way("manual", False, False, {}, {"way_a_ok": True, "way_b_ok": True, "way_c_ok": True})["way"], "C")
        # Upgrade safety: existing legacy manual /portal/ stays C
        self.assertEqual(cf.portal_resolve_proxy_way("auto", False, True, {"legacy_manual": True}, {"way_a_ok": True, "way_b_ok": True, "way_c_ok": True})["way"], "C")
        # Upgrade safety: existing Way B active stays B
        self.assertEqual(cf.portal_resolve_proxy_way("auto", False, True, {"own_nginx_active": True}, {"way_a_ok": True, "way_b_ok": True, "way_c_ok": True})["way"], "B")
        # Post-rollback fallback
        self.assertEqual(cf.portal_resolve_fallback_after_rollback("auto", True, {"way_b_ok": True, "way_c_ok": True})["way"], "B")
        self.assertEqual(cf.portal_resolve_fallback_after_rollback("auto", True, {"way_b_ok": False, "way_c_ok": True})["way"], "C")
        self.assertEqual(cf.portal_resolve_fallback_after_rollback("include", True, {"way_b_ok": True, "way_c_ok": True})["way"], "none")


class NginxWayAAndRollback(unittest.TestCase):
    SAMPLE_CONF = (
        "# Managed by Ansible (stigman_stack)\n"
        "server {\n"
        "    listen 443 ssl;\n"
        "    server_name stig01.site-alpha.example;\n"
        "    ssl_client_certificate /etc/nginx/ca.pem;\n"
        "    ssl_verify_client on;\n"
        "    location / {\n"
        "        proxy_pass http://stigman-api:54000;\n"
        "    }\n"
        "}\n"
    )

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa-nginx-143-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.conf_dir = os.path.join(self.tmp, "conf.d")
        self.bak_dir = os.path.join(self.tmp, "backups", "run1")
        os.makedirs(self.conf_dir)
        os.makedirs(self.bak_dir)
        self.conf_path = os.path.join(self.conf_dir, "default.conf")
        with open(self.conf_path, "w", encoding="utf-8") as fh:
            fh.write(self.SAMPLE_CONF)

    def _make_mock_bin(self, mode="ok"):
        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir, exist_ok=True)
        pod = os.path.join(bindir, "podman")
        mounts_json = json.dumps([{"Mounts": [{"Source": self.conf_dir, "Destination": "/etc/nginx/conf.d"}]}])
        ps_json = json.dumps([{"Names": ["stigman-nginx"], "Image": "nginx:stable", "Ports": [{"host_port": 443}]}])
        script = """#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
if args[:2] == ["ps", "--format"]:
    print(%r)
    sys.exit(0)
if args[:1] == ["inspect"]:
    print(%r)
    sys.exit(0)
if args[:3] == ["exec", "stigman-nginx", "nginx"]:
    if args[3:] == ["-t"]:
        if %r == "fail_nginx_t" and os.path.isfile(%r):
            print('nginx: [emerg] "site-portal.inc" (13: Permission denied)', file=sys.stderr)
            sys.exit(1)
        print("nginx: configuration file /etc/nginx/nginx.conf test is successful", file=sys.stderr)
        sys.exit(0)
    if args[3:] == ["-s", "reload"]:
        if %r == "fail_reload" and os.path.isfile(%r):
            print("nginx: reload failed", file=sys.stderr)
            sys.exit(1)
        sys.exit(0)
if args[:3] == ["exec", "stigman-nginx", "/bin/sh"]:
    # Visibility check: host path simulated
    conf_text = open(%r).read()
    inc_ok = os.path.isfile(%r)
    sys.exit(0 if ("site-portal.inc" in conf_text and inc_ok) else 1)
sys.exit(0)
""" % (ps_json, mounts_json, mode, os.path.join(self.conf_dir, "site-portal.inc"),
       mode, os.path.join(self.conf_dir, "site-portal.inc"), self.conf_path, os.path.join(self.conf_dir, "site-portal.inc"))
        with open(pod, "w", encoding="utf-8") as fh:
            fh.write(script)
        os.chmod(pod, 0o755)
        sc = os.path.join(bindir, "systemctl")
        with open(sc, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho inactive\nexit 3\n")
        os.chmod(sc, 0o755)
        return bindir

    def test_parser_and_apply_idempotent_inode_preserved(self):
        parsed = ng.parse_nginx_conf(self.SAMPLE_CONF)
        self.assertTrue(parsed["has_stigman_marker"])
        self.assertFalse(parsed["has_managed_include"])
        self.assertEqual(parsed["target_server"]["location_root_lines"], [7])

        bindir = self._make_mock_bin("ok")
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = bindir + ":" + old_path
        try:
            ins = ng._do_inspect({
                "scope": "system", "nginx_container": "", "nginx_conf": "", "nginx_include_dir": "",
                "portal_path": "/portal/", "baseline_url": "", "ca_file": "", "timeout": 5,
            })
            self.assertTrue(ins["way_a_ok"], ins)
            self.assertEqual(ins["container_name"], "stigman-nginx")

            inode_orig = os.stat(self.conf_path).st_ino
            params = {
                "nginx_container": "stigman-nginx", "nginx_conf": self.conf_path, "nginx_include_dir": self.conf_dir,
                "container_conf_path": "/etc/nginx/conf.d/default.conf", "container_inc_path": "/etc/nginx/conf.d/site-portal.inc",
                "portal_path": "/portal/", "backup_dir": self.bak_dir, "baseline_url": "", "baseline_status": 0,
                "ca_file": "", "timeout": 5, "inc_content": "location /portal/ { return 200; }\n",
            }
            r1 = ng._do_apply(params)
            self.assertTrue(r1["changed"])
            self.assertTrue(r1["way_a_ok"])
            self.assertEqual(os.stat(self.conf_path).st_ino, inode_orig)
            self.assertTrue(os.path.isfile(os.path.join(self.bak_dir, "nginx.conf.bak")))
            self.assertTrue(os.path.isfile(os.path.join(self.bak_dir, "nginx.conf.bak.sha256")))

            # Second run MUST be idempotent (changed: False, 1 include block only)
            r2 = ng._do_apply(params)
            self.assertFalse(r2["changed"])
            self.assertTrue(r2["way_a_ok"])
            self.assertEqual(open(self.conf_path).read().count(ng.BEGIN_MARKER), 1)
        finally:
            os.environ["PATH"] = old_path

    def test_single_file_mount_rejected_sa_portal_16(self):
        bindir = self._make_mock_bin("ok")
        pod = os.path.join(bindir, "podman")
        # Overwrite podman inspect to report single-file mount ONLY
        sf_mounts = json.dumps([{"Mounts": [{"Source": self.conf_path, "Destination": "/etc/nginx/conf.d/default.conf"}]}])
        txt = open(pod).read()
        old_mounts = json.dumps([{"Mounts": [{"Source": self.conf_dir, "Destination": "/etc/nginx/conf.d"}]}])
        open(pod, "w").write(txt.replace(repr(old_mounts), repr(sf_mounts)))
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = bindir + ":" + old_path
        try:
            ins = ng._do_inspect({
                "scope": "system", "nginx_container": "", "nginx_conf": "", "nginx_include_dir": "",
                "portal_path": "/portal/", "baseline_url": "", "ca_file": "", "timeout": 5,
            })
            self.assertFalse(ins["way_a_ok"])
            c16 = next(c for c in ins["checks"] if c["code"] == "SA-PORTAL-16")
            self.assertEqual(c16["status"], "fail")
        finally:
            os.environ["PATH"] = old_path

    def test_auto_rollback_on_nginx_t_failure(self):
        bindir = self._make_mock_bin("fail_nginx_t")
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = bindir + ":" + old_path
        try:
            inode_orig = os.stat(self.conf_path).st_ino
            sha_orig = hashlib.sha256(self.SAMPLE_CONF.encode("utf-8")).hexdigest()
            res = ng._do_apply({
                "nginx_container": "stigman-nginx", "nginx_conf": self.conf_path, "nginx_include_dir": self.conf_dir,
                "container_conf_path": "/etc/nginx/conf.d/default.conf", "container_inc_path": "/etc/nginx/conf.d/site-portal.inc",
                "portal_path": "/portal/", "backup_dir": self.bak_dir, "baseline_url": "", "baseline_status": 0,
                "ca_file": "", "timeout": 5, "inc_content": "location /portal/ { return 200; }\n",
            })
            self.assertFalse(res["way_a_ok"])
            self.assertTrue(res["rolled_back"])
            self.assertEqual(os.stat(self.conf_path).st_ino, inode_orig)
            self.assertEqual(hashlib.sha256(open(self.conf_path, "rb").read()).hexdigest(), sha_orig)
            self.assertFalse(os.path.exists(os.path.join(self.conf_dir, "site-portal.inc")))
            self.assertEqual(next(c for c in res["checks"] if c["code"] == "SA-PORTAL-34")["status"], "fail")
            self.assertEqual(next(c for c in res["checks"] if c["code"] == "SA-PORTAL-36")["status"], "pass")
        finally:
            os.environ["PATH"] = old_path


class TlsAndLdapChecks(unittest.TestCase):
    def test_tls_validator_cases(self):
        if not shutil.which("openssl"):
            self.skipTest("openssl not available")
        tmp = tempfile.mkdtemp(prefix="sa-tls-143-")
        self.addCleanup(shutil.rmtree, tmp, True)
        key = os.path.join(tmp, "srv.key")
        cert = os.path.join(tmp, "srv.pem")
        key2 = os.path.join(tmp, "other.key")
        subprocess.check_call([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", key, "-out", cert, "-days", "60",
            "-subj", "/CN=stig01.site-alpha.example",
            "-addext", "subjectAltName=DNS:stig01.site-alpha.example",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.chmod(key, 0o640)
        subprocess.check_call(["openssl", "genrsa", "-out", key2, "2048"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.chmod(key2, 0o640)

        # Run module via python subprocess to verify full end-to-end JSON
        def run_tls(extra):
            args = {"ANSIBLE_MODULE_ARGS": dict({"cert_file": cert, "key_file": key, "ca_file": cert,
                                                 "server_name": "stig01.site-alpha.example", "verify_depth": 3, "warn_days": 30}, **extra)}
            p = subprocess.run([sys.executable, tlsc.__file__], input=json.dumps(args), capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)

        ok = run_tls({})
        self.assertTrue(ok["way_b_ok"], ok)

        # Mismatched key
        bad_mod = run_tls({"key_file": key2})
        self.assertFalse(bad_mod["way_b_ok"])
        self.assertEqual(next(c for c in bad_mod["checks"] if c["code"] == "SA-PORTAL-21")["status"], "fail")

        # Bad SAN
        bad_san = run_tls({"server_name": "wrong.site-alpha.example"})
        self.assertFalse(bad_san["way_b_ok"])
        self.assertEqual(next(c for c in bad_san["checks"] if c["code"] == "SA-PORTAL-22")["status"], "fail")

    def test_ldap_lockout_safe_single_attempt_and_domain_strip(self):
        attempts = []

        def fake_connect_refused(fqdn, addr, port, how, user, pw, timeout, validate, ca):
            attempts.append((fqdn, port, how))
            return None, 5, "the bind was refused - invalidCredentials: 80090308"

        res = ldapc.probe_ldap({
            "groups": [r"CORP\Portal-Admins"],
            "servers": [{"fqdn": "dc01.corp.example.mil"}, {"fqdn": "dc02.corp.example.mil"}, {"fqdn": "dc03.corp.example.mil"}],
            "domain": "corp.example.mil",
            "user": "svc_ldap@corp.example.mil",
            "password": "VerySecretPassword123",
            "starttls": True,
        }, connect_fn=fake_connect_refused)
        self.assertEqual(res["status"], "fail")
        self.assertEqual(len(attempts), 1, "Must stop after 1 bind attempt to prevent AD lockout")
        self.assertEqual(res["stripped_groups"], ["Portal-Admins"])
        self.assertNotIn("VerySecretPassword123", res["cause"])
        self.assertIn("<REDACTED>", res["cause"])

    def test_ldap_duplicate_group_flagged(self):
        class FakeEntry(object):
            def __init__(self, dn):
                self.distinguishedName = dn

        class FakeConn(object):
            def __init__(self):
                self.entries = []

            def search(self, base, flt, search_scope=None, attributes=None):
                self.entries = [FakeEntry("CN=Admins,OU=East,DC=corp,DC=example,DC=mil"),
                                FakeEntry("CN=Admins,OU=West,DC=corp,DC=example,DC=mil")]
                return True

            def unbind(self):
                pass

        res = ldapc.probe_ldap({
            "groups": ["Admins"],
            "servers": [{"fqdn": "dc01.corp.example.mil"}],
            "domain": "corp.example.mil",
            "user": "svc_ldap@corp.example.mil",
            "password": "pw",
        }, connect_fn=lambda *a: (FakeConn(), 2, ""))
        self.assertEqual(res["status"], "fail")
        self.assertIn("use exact DN", res["cause"])


class KitLoaderAndReadiness(unittest.TestCase):
    @staticmethod
    def _write_tar(path, members, gz=False):
        mode = "w:gz" if gz else "w"
        with tarfile.open(path, mode) as tf:
            for name, payload in members.items():
                ti = tarfile.TarInfo(name=name)
                ti.size = len(payload)
                tf.addfile(ti, io.BytesIO(payload))

    def test_kit_loader_verify_and_errors(self):
        tmp = tempfile.mkdtemp(prefix="sa-kit-143-")
        self.addCleanup(shutil.rmtree, tmp, True)
        kit = os.path.join(tmp, "kit")
        os.makedirs(kit)
        img_tar = os.path.join(kit, "site-ee.tar")
        self._write_tar(img_tar, {"manifest.json": b"[]"})
        with open(img_tar, "rb") as fh:
            h = hashlib.sha256(fh.read()).hexdigest()
        with open(os.path.join(kit, "SHA256SUMS"), "w", encoding="utf-8") as fh:
            fh.write("%s  site-ee.tar\n" % h)

        bindir = os.path.join(tmp, "bin")
        os.makedirs(bindir)
        pod = os.path.join(bindir, "podman")
        with open(pod, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/bin/sh\n"
                "if [ \"$1 $2\" = 'load -i' ]; then echo 'Loaded image: aap.example.mil/site-ee-all:1'; exit 0; fi\n"
                "if [ \"$1 $2 $3\" = 'image exists aap.example.mil/site-ee-all:1' ]; then exit 0; fi\n"
                "exit 1\n"
            )
        os.chmod(pod, 0o755)
        logf = os.path.join(tmp, "kit.log")
        env = dict(os.environ, PATH=bindir + ":" + os.environ.get("PATH", ""))

        r_ok = subprocess.run(["bash", os.path.join(REPO, "scripts", "airgap-kit-load.sh"),
                               "--kit", kit, "--expect-image", "aap.example.mil/site-ee-all:1", "--log", logf],
                              env=env, capture_output=True, text=True)
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
        with open(logf, encoding="utf-8") as fh:
            self.assertIn("RESULT:   PASS", fh.read())

        # Tamper file -> SA-KIT-03
        with open(img_tar, "wb") as fh:
            fh.write(b"TAMPERED")
        r_bad = subprocess.run(["bash", os.path.join(REPO, "scripts", "airgap-kit-load.sh"),
                                "--kit", kit, "--verify-only", "--log", logf],
                               env=env, capture_output=True, text=True)
        self.assertNotEqual(r_bad.returncode, 0)
        self.assertIn("SA-KIT-03:", r_bad.stdout)
        self.assertIn("Cause:", r_bad.stdout)

        # Path traversal -> SA-KIT-02
        with open(os.path.join(kit, "SHA256SUMS"), "w", encoding="utf-8") as fh:
            fh.write("%s  ../etc/passwd\n" % h)
        r_trav = subprocess.run(["bash", os.path.join(REPO, "scripts", "airgap-kit-load.sh"),
                                 "--kit", kit, "--verify-only", "--log", logf],
                                env=env, capture_output=True, text=True)
        self.assertNotEqual(r_trav.returncode, 0)
        self.assertIn("SA-KIT-02:", r_trav.stdout)

    def test_readiness_anchors_and_offline_trap(self):
        doc = open(os.path.join(REPO, "docs", "AIRGAP_READINESS.md"), encoding="utf-8").read()
        for i in range(1, 9):
            self.assertIn("### SA-KIT-%02d" % i, doc)
        for i in range(1, 11):
            self.assertIn("### SA-READY-%02d" % i, doc)
        c9, c10 = ready._check_disk_and_offline(True, True)
        self.assertEqual(c9["status"], "pass")
        self.assertEqual(c10["status"], "fail")
        self.assertEqual(c10["code"], "SA-READY-10")


class DocsAndDeliverables(unittest.TestCase):
    def test_workflow_restore_runbook_and_1page_checklist_pdf(self):
        cat = yaml.safe_load(open(os.path.join(REPO, "aap", "job_templates.yml"), encoding="utf-8"))
        wf_names = {w["name"]: w for w in cat["workflows"]}
        self.assertNotIn("AAP - backup and bundle", wf_names)
        tpl_names = {t["name"] for t in cat["job_templates"]}
        self.assertIn("AAP - bundle for air-gap", tpl_names)
        self.assertIn("Site portal - check", tpl_names)
        self.assertIn("Site - readiness check", tpl_names)

        runbook = open(os.path.join(REPO, "docs", "AAP_BACKUP_RESTORE_RUNBOOK.md"), encoding="utf-8").read()
        self.assertIn("## Variables to change on the new site", runbook)

        pdf = os.path.join(REPO, "guides", "Site-Automation-New-Site-Checklist.pdf")
        self.assertTrue(os.path.isfile(pdf))
        with open(pdf, "rb") as fh:
            data = fh.read()
        self.assertEqual(len(re.findall(rb"/Type\s*/Page\b(?!s)", data)), 1)


class WallStyleSettings(unittest.TestCase):
    def test_legacy_wall_styles_pass_preflight_and_deploy_settings(self):
        role = os.path.join(REPO, "roles", "site_portal_stack")
        with open(os.path.join(role, "tasks", "check_before.yml"), encoding="utf-8") as fh:
            before = {task["name"]: task for task in yaml.safe_load(fh)}
        with open(os.path.join(role, "tasks", "main.yml"), encoding="utf-8") as fh:
            deploy = {task["name"]: task for task in yaml.safe_load(fh)}
        settings = deploy["Config | the service's settings"]["vars"]["_settings"]
        preflight = before["Before | check core settings syntax (SA-PORTAL-09)"]
        wall_check = deploy["Settings | portal_wall_style is a known name"]["ansible.builtin.assert"]["that"][0]
        env = NativeEnvironment(undefined=StrictUndefined)
        env.tests["match"] = lambda value, pattern: re.match(pattern, value) is not None

        for style in ("metro", "strata", "relay", "map", "unknown"):
            with self.subTest(style=style):
                values = dict(portal_wall_style=style, portal_motion="auto", portal_theme_season="none",
                              portal_path="/portal/", portal_reports_dir="/reports")
                normalize = before.get("Before | normalize the wall style", {})
                local = {key: env.from_string(template).render(values)
                         for key, template in normalize.get("vars", {}).items()}
                values.update({key: env.from_string(template).render(values, **local)
                               for key, template in normalize.get("ansible.builtin.set_fact", {}).items()})
                problems = env.from_string(preflight["ansible.builtin.set_fact"]["_portal_c09_problems"]).render(values)
                self.assertEqual(problems, ["portal_wall_style invalid"] if style == "unknown" else [])
                self.assertEqual(env.compile_expression(wall_check)(values), style != "unknown")
                legacy = style in ("metro", "strata", "relay")
                self.assertEqual(env.from_string(settings["PORTAL_WALL_STYLE"]).render(values),
                                 "cockpit" if legacy else style)
                warning = before["Before | warn when a wall style is unavailable"]
                self.assertEqual(env.compile_expression(warning["when"])(values), legacy)
                if legacy:
                    self.assertEqual(env.from_string(warning["ansible.builtin.debug"]["msg"]).render(values),
                                     "WARNING: portal_wall_style '%s' is unavailable. Using cockpit." % style)


class EndToEndPlaybookChecks(unittest.TestCase):
    def test_refresh_ldap_retries_until_running_login_matches(self):
        with open(os.path.join(REPO, "roles/site_portal_stack/tasks/refresh_ldap.yml")) as f:
            tasks = yaml.safe_load(f)
        pending = next(t["ansible.builtin.set_fact"]["_portal_ldap_pending"] for t in tasks
                       if "_portal_ldap_pending" in t.get("ansible.builtin.set_fact", {}))
        env = NativeEnvironment(undefined=StrictUndefined)
        env.filters["hash"] = lambda value, alg: hashlib.new(alg, value.encode()).hexdigest()
        digest = hashlib.sha256(b"replacement").hexdigest()
        for active, rc, marker, expected in (("old", 0, False, True), ("", 1, False, False),
                                             ("", 1, True, True), (digest, 0, False, False)):
            self.assertIs(env.from_string(pending).render(_portal_ldap_login="replacement",
                          _portal_ldap_restart={"stat": {"exists": marker}},
                          _portal_ldap_state={"stdout": digest}, _portal_ldap_active={"stdout": active, "rc": rc}), expected)

    def test_refresh_ldap_unreadable_login_warns(self):
        with open(os.path.join(REPO, "roles/site_portal_stack/tasks/refresh_ldap.yml")) as f:
            tasks = yaml.safe_load(f)
        result = NativeEnvironment(undefined=StrictUndefined).from_string(tasks[-1]["ansible.builtin.debug"]["msg"])
        self.assertEqual(result.render(_portal_ldap_pending=False, _portal_ldap_active={"rc": 1}),
                         "could not confirm the running portal has the current LDAP login - run Site portal - deploy if logins fail")

    def test_refresh_ldap_check_change_and_repeat(self):
        ap = shutil.which("ansible-playbook")
        if not ap:
            self.skipTest("ansible-playbook not on PATH")
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, PATH=tmp + ":" + os.environ["PATH"], STATE=tmp,
                       ANSIBLE_LOCAL_TEMP=tmp + "/local", ANSIBLE_REMOTE_TEMP=tmp + "/remote",
                       MICROSOFT_AD_LDAP_USERNAME="reader", MICROSOFT_AD_LDAP_PASSWORD="replacement-test-password")
            for name, script in {
                "podman": """
case "$1 $2" in
  'version --format') echo 4.9.4 ;;
  'exec site-portal-app') cat "$STATE/active" ;;
  'secret inspect') cat "$STATE/hash" ;;
  'volume inspect') test "$3" = site-portal-data || exit 1
                    mkdir -p "$STATE/vol"
                    if [ ! -f "$STATE/vol_seeded" ]; then touch "$STATE/vol_seeded"; echo refused > "$STATE/vol/ldap-refused"; echo clear >> "$STATE/events"; fi
                    echo "$STATE/vol" ;;
  'secret create') test "$(stat -c %a "$STATE/ldap-restart-pending")" = 600 || exit 1
                   test "$3" = --replace || exit 1
                   sha256sum | cut -d' ' -f1 > "$STATE/hash"
                   echo create >> "$STATE/events" ;;
  *) exit 1 ;;
esac
""",
                "systemctl": """
case "$*" in
  *show*) echo LoadState=loaded; echo ActiveState=active ;;
  *restart*site-portal-app.service*) echo restart >> "$STATE/events"
                                  if ! test -f "$STATE/failed"; then touch "$STATE/failed"; exit 1; fi
                                  cp "$STATE/hash" "$STATE/active" ;;
  *) exit 1 ;;
esac
""",
            }.items():
                path = os.path.join(tmp, name)
                with open(path, "w") as f:
                    f.write("#!/bin/sh\n" + script)
                os.chmod(path, 0o755)
            with open(tmp + "/hash", "w") as f:
                f.write("old")
            with open(tmp + "/events", "w+") as events:
                for args, message, expected in [
                    (["--check"], "LDAP login would be updated", []),
                    ([], None, ["create", "clear", "restart"]),
                    ([], "LDAP login updated - portal restarted (", ["create", "clear", "restart", "restart"]),
                    ([], "LDAP login unchanged", ["create", "clear", "restart", "restart"]),
                ]:
                    result = subprocess.run([ap, "-i", "localhost,", "-c", "local",
                                             "playbooks/site_portal_refresh_ldap.yml", "-e", "target=localhost",
                                             "-e", "ansible_become=false", "-e", "portal_config_dir=" + tmp] + args, cwd=REPO, env=env,
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                    self.assertNotIn(env["MICROSOFT_AD_LDAP_PASSWORD"], result.stdout)
                    if message is None:
                        self.assertNotEqual(result.returncode, 0, result.stdout)
                    else:
                        self.assertEqual(result.returncode, 0, result.stdout)
                        self.assertIn(message, result.stdout)
                    events.seek(0)
                    self.assertEqual(events.read().splitlines(), expected)

    def test_site_portal_check_and_readiness_check_playbooks(self):
        ap = shutil.which("ansible-playbook")
        if not ap:
            self.skipTest("ansible-playbook not on PATH")
        tmp = tempfile.mkdtemp(prefix="sa-e2e-143-")
        self.addCleanup(shutil.rmtree, tmp, True)
        bindir = os.path.join(tmp, "bin")
        os.makedirs(bindir)
        # Mock podman + systemctl + chronyc so playbooks run read-only in sandbox without systemd/podman daemon
        with open(os.path.join(bindir, "podman"), "w", encoding="utf-8") as fh:
            fh.write(
                "#!/bin/sh\n"
                "case \"$1 $2\" in\n"
                "  'version --format') echo '4.9.4'; exit 0 ;;\n"
                "  'image exists') exit 1 ;;\n"
                "  'ps --format') echo '[]'; exit 0 ;;\n"
                "  *) exit 1 ;;\n"
                "esac\n"
            )
        with open(os.path.join(bindir, "systemctl"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\ncase \"$*\" in *is-system-running*) echo running; exit 0;; *) echo inactive; exit 0;; esac\n")
        with open(os.path.join(bindir, "loginctl"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho yes\nexit 0\n")
        for n in ("podman", "systemctl", "loginctl"):
            os.chmod(os.path.join(bindir, n), 0o755)

        inv = os.path.join(tmp, "inv.yml")
        with open(inv, "w", encoding="utf-8") as fh:
            fh.write("all:\n  hosts:\n    localhost:\n      ansible_connection: local\n")
        logdir = os.path.join(tmp, "logs")
        os.makedirs(logdir)
        env = dict(
            os.environ,
            PATH=bindir + ":" + os.environ.get("PATH", ""),
            ANSIBLE_NOCOLOR="1",
            ANSIBLE_LOCAL_TEMP=os.path.join(tmp, "ans_loc"),
            ANSIBLE_REMOTE_TEMP=os.path.join(tmp, "ans_rem"),
        )
        # 1. site_portal_check.yml: expects fail on missing image/AAP, 0 host changes, .txt written, no HTML
        r1 = subprocess.run(
            [ap, "-i", inv, "playbooks/site_portal_check.yml",
             "-e", "target=localhost",
             "-e", "ansible_become=false",
             "-e", "portal_scope=user",
             "-e", "portal_aap_url=",
             "-e", "portal_aap_token=",
             "-e", "portal_reports_dir=" + tmp,
             "-e", "portal_backup_dir=" + os.path.join(tmp, "bak"),
             "-e", "portal_report_dest=" + os.path.join(logdir, "out.html")],
            cwd=REPO, env=env, capture_output=True, text=True,
        )
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("SITE PORTAL CHECK SUMMARY", r1.stdout)
        self.assertIn("SA-PORTAL-03:", r1.stdout)
        self.assertIn("SA-PORTAL-25:", r1.stdout)
        self.assertIn("Cause:", r1.stdout)
        self.assertIn("changed=0", r1.stdout)
        self.assertFalse(os.path.exists(os.path.join(logdir, "out.html")), "HTML must NOT be written when portal not running")
        txts = [f for f in os.listdir(logdir) if f.endswith(".txt")]
        self.assertEqual(len(txts), 1, logdir)

        # 2. site_readiness_check.yml: expects fail on missing image, 0 host changes, .txt log written
        rdir = os.path.join(tmp, "ready_logs")
        r2 = subprocess.run(
            [ap, "-i", inv, "playbooks/site_readiness_check.yml",
             "-e", "target=localhost",
             "-e", "readiness_check_collections=false",
             "-e", "readiness_check_ntp=false",
             "-e", "readiness_check_certs=false",
             "-e", "readiness_log_dir=" + rdir],
            cwd=REPO, env=env, capture_output=True, text=True,
        )
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn("SITE READINESS CHECK SUMMARY", r2.stdout)
        self.assertIn("SA-READY-01:", r2.stdout)
        # Check the generated .txt report file directly for <=100 cols and preserved doc link
        r_txts = [f for f in os.listdir(rdir) if f.endswith(".txt")]
        self.assertEqual(len(r_txts), 1)
        with open(os.path.join(rdir, r_txts[0]), encoding="utf-8") as fh:
            r_txt = fh.read()
        self.assertIn(". See docs/AIRGAP_READINESS.md#sa-ready-01", " ".join(r_txt.split()))
        for ln in r_txt.splitlines():
            self.assertLessEqual(len(ln), 100, ln)
        self.assertIn("changed=0", r2.stdout)


class CarbonGateRegressions143(unittest.TestCase):
    """1.143.0 regression tests covering all 8 Carbon gate review findings + check_public."""

    SAMPLE_CONF = NginxWayAAndRollback.SAMPLE_CONF

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa-gate-143-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_f1_way_a_w_ok_fsync_rollback_and_quote_safe_args(self):
        conf_dir = os.path.join(self.tmp, "conf.d")
        bak_dir = os.path.join(self.tmp, "bak")
        os.makedirs(conf_dir)
        os.makedirs(bak_dir)
        conf_path = os.path.join(conf_dir, "default.conf")
        with open(conf_path, "w", encoding="utf-8") as fh:
            fh.write(self.SAMPLE_CONF + "# trailing padding for shrink test\n" * 4)
        inode_orig = os.stat(conf_path).st_ino
        sha_orig = hashlib.sha256(open(conf_path, "rb").read()).hexdigest()

        # Verify _write_inplace truncates BEFORE os.fsync so truncated size is on disk at fsync
        observed_sizes = []
        orig_fsync = ng.os.fsync

        def spy_fsync(fd):
            observed_sizes.append(os.fstat(fd).st_size)
            return orig_fsync(fd)

        ng.os.fsync = spy_fsync
        try:
            ng._write_inplace(conf_path, self.SAMPLE_CONF.encode("utf-8"))
        finally:
            ng.os.fsync = orig_fsync
        self.assertEqual(observed_sizes, [len(self.SAMPLE_CONF.encode("utf-8"))])
        self.assertEqual(os.stat(conf_path).st_ino, inode_orig)

        # W_OK precheck fails SA-PORTAL-15 and _do_apply when conf_path is not writable
        orig_access = ng.os.access
        ng.os.access = lambda p, m: False if (os.path.realpath(p) == os.path.realpath(conf_path) and (m & os.W_OK)) else orig_access(p, m)
        try:
            res_apply = ng._do_apply({
                "nginx_container": "", "nginx_conf": conf_path, "nginx_include_dir": conf_dir,
                "container_conf_path": "", "container_inc_path": "",
                "portal_path": "/portal/", "backup_dir": bak_dir, "baseline_url": "", "baseline_status": 0,
                "ca_file": "", "timeout": 5, "inc_content": "location /portal/ { return 200; }\n",
            })
            self.assertFalse(res_apply["way_a_ok"])
            self.assertFalse(res_apply["changed"])
            self.assertEqual(res_apply["checks"][0]["code"], "SA-PORTAL-33")
            self.assertEqual(res_apply["checks"][0]["status"], "fail")

            # _do_inspect SA-PORTAL-15 also fails on W_OK=False
            bindir = os.path.join(self.tmp, "bin")
            os.makedirs(bindir, exist_ok=True)
            with open(os.path.join(bindir, "podman"), "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\necho '[]'\nexit 0\n")
            with open(os.path.join(bindir, "systemctl"), "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\ncase \"$*\" in\n  'is-active nginx.service') echo active; exit 0;;\n  'reload nginx.service') exit 0;;\n  *) echo inactive; exit 3;;\nesac\n")
            with open(os.path.join(bindir, "nginx"), "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\nexit 0\n")
            for n in ("podman", "systemctl", "nginx"):
                os.chmod(os.path.join(bindir, n), 0o755)
            old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = bindir + ":" + old_path
            try:
                ins = ng._do_inspect({
                    "scope": "system", "nginx_container": "", "nginx_conf": conf_path, "nginx_include_dir": conf_dir,
                    "portal_path": "/portal/", "baseline_url": "", "ca_file": "", "timeout": 5,
                })
                self.assertFalse(ins["way_a_ok"])
                c15 = next(c for c in ins["checks"] if c["code"] == "SA-PORTAL-15")
                self.assertEqual(c15["status"], "fail")
                self.assertIn("not writable", c15["what"])
            finally:
                os.environ["PATH"] = old_path
        finally:
            ng.os.access = orig_access

        # Write error in _write_inplace triggers _do_rollback restoring conf and removing site-portal.inc
        sha_sample = hashlib.sha256(self.SAMPLE_CONF.encode("utf-8")).hexdigest()
        orig_wip = ng._write_inplace

        def fail_first_write(path, data):
            if b"BEGIN site-portal include" in data:
                raise OSError("simulated disk write error")
            return orig_wip(path, data)

        ng._write_inplace = fail_first_write
        try:
            old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = bindir + ":" + old_path
            try:
                rb = ng._do_apply({
                    "nginx_container": "", "nginx_conf": conf_path, "nginx_include_dir": conf_dir,
                    "container_conf_path": "", "container_inc_path": "",
                    "portal_path": "/portal/", "backup_dir": bak_dir, "baseline_url": "", "baseline_status": 0,
                    "ca_file": "", "timeout": 5, "inc_content": "location /portal/ { return 200; }\n",
                })
            finally:
                os.environ["PATH"] = old_path
        finally:
            ng._write_inplace = orig_wip
        self.assertFalse(rb["way_a_ok"])
        self.assertTrue(rb["rolled_back"])
        self.assertFalse(os.path.exists(os.path.join(conf_dir, "site-portal.inc")))
        with open(conf_path, "rb") as fh:
            self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), sha_sample)
        self.assertEqual(os.stat(conf_path).st_ino, inode_orig)

        # Quote-safe $1 / $2 args in visibility check
        seen_cmds = []
        orig_run = ng._run

        def spy_run(cmd, timeout=15):
            seen_cmds.append(cmd)
            return 0, "", ""

        ng._run = spy_run
        try:
            ng._do_apply({
                "nginx_container": "stigman-nginx", "nginx_conf": conf_path, "nginx_include_dir": conf_dir,
                "container_conf_path": "/etc/nginx/conf.d/my conf;id.conf",
                "container_inc_path": "/etc/nginx/conf.d/site-portal.inc",
                "portal_path": "/portal/", "backup_dir": os.path.join(self.tmp, "bak2"),
                "baseline_url": "", "baseline_status": 0, "ca_file": "", "timeout": 5,
                "inc_content": "location /portal/ { return 200; }\n",
            })
        finally:
            ng._run = orig_run
        vis_cmds = [c for c in seen_cmds if len(c) >= 6 and c[:4] == ["podman", "exec", "stigman-nginx", "/bin/sh"]]
        self.assertTrue(vis_cmds)
        self.assertIn('"$1"', vis_cmds[0][5])
        self.assertIn('"$2"', vis_cmds[0][5])
        self.assertEqual(vis_cmds[0][6:], ["_", "/etc/nginx/conf.d/my conf;id.conf", "/etc/nginx/conf.d/site-portal.inc"])

    def test_f2_way_a_to_b_fallback_reconfigures_app_and_passes_check_public(self):
        import jinja2
        with open(os.path.join(REPO, "roles", "site_portal_stack", "templates", "site-portal-app.container.j2"), encoding="utf-8") as fh:
            tpl_src = fh.read()
        env = jinja2.Environment()
        env.filters["bool"] = lambda v: str(v).lower() in ("1", "true", "yes", "on") if not isinstance(v, bool) else v
        rendered = env.from_string(tpl_src).render(
            portal_own_nginx=False,
            _portal_use_own_nginx=True,
            portal_image="aap.example.mil/site-ee-all:1",
            portal_network="stigman-net",
            portal_config_dir="/etc/site-portal",
            portal_reports_dir="/srv/reports",
            portal_reports_mount="ro,z",
            _portal_has_trust=False,
            portal_scope="system",
        )
        self.assertIn("Requires=site-portal-network.service", rendered)
        self.assertIn("Network=site-portal.network", rendered)
        self.assertNotIn("Network=stigman-net", rendered)

        with open(os.path.join(REPO, "roles", "site_portal_stack", "tasks", "deploy_proxy.yml"), encoding="utf-8") as fh:
            dp_txt = fh.read()
        self.assertIn("_portal_net_name: site-portal", dp_txt)
        self.assertIn("site-portal-app.container", dp_txt)
        self.assertIn("name: site-portal-app.service", dp_txt)
        self.assertIn("state: restarted", dp_txt)
        self.assertIn("or ['127.0.0.1']", dp_txt)
        self.assertNotIn("10." + "89.0.1", dp_txt)

        pub = subprocess.run([sys.executable, os.path.join(REPO, "tests", "check_public.py")], cwd=REPO, capture_output=True, text=True)
        self.assertEqual(pub.returncode, 0, pub.stdout + pub.stderr)

    def test_f3_main_yml_asserts_not_bypassed_and_sa_portal_26_stops_blank_false_null(self):
        with open(os.path.join(REPO, "roles", "site_portal_stack", "tasks", "main.yml"), encoding="utf-8") as fh:
            tasks = yaml.safe_load(fh)

        def walk_asserts(ts):
            out = []
            for t in ts:
                if "ansible.builtin.assert" in t:
                    out.append((t.get("name", ""), str(t.get("when", ""))))
                if "block" in t:
                    out.extend(walk_asserts(t["block"]))
            return out

        bypassed = [(n, w) for n, w in walk_asserts(tasks) if "_portal_preflight_done" in w]
        self.assertEqual(bypassed, [], "Asserts must never be bypassed by _portal_preflight_done: %r" % (bypassed,))

        ap = shutil.which("ansible-playbook")
        if not ap:
            return
        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir)
        with open(os.path.join(bindir, "podman"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\ncase \"$1 $2\" in 'version --format') echo '4.9.4';; 'ps --format') echo '[]';; *) exit 1;; esac\n")
        with open(os.path.join(bindir, "systemctl"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\ncase \"$*\" in *is-system-running*) echo running; exit 0;; *) echo inactive; exit 0;; esac\n")
        with open(os.path.join(bindir, "loginctl"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho yes; exit 0\n")
        for n in ("podman", "systemctl", "loginctl"):
            os.chmod(os.path.join(bindir, n), 0o755)
        inv = os.path.join(self.tmp, "inv.yml")
        with open(inv, "w", encoding="utf-8") as fh:
            fh.write(
                "all:\n  hosts:\n"
                "    h_blank:\n      ansible_connection: local\n      portal_viewers: ['']\n"
                "    h_false:\n      ansible_connection: local\n      portal_runners: false\n"
                "    h_null:\n      ansible_connection: local\n      portal_admins: null\n"
            )
        logdir = os.path.join(self.tmp, "logs")
        os.makedirs(logdir)
        env = dict(os.environ, PATH=bindir + ":" + os.environ.get("PATH", ""), ANSIBLE_NOCOLOR="1",
                   ANSIBLE_LOCAL_TEMP=os.path.join(self.tmp, "ans_loc"),
                   ANSIBLE_REMOTE_TEMP=os.path.join(self.tmp, "ans_rem"))
        r = subprocess.run(
            [ap, "-i", inv, "playbooks/site_portal_check.yml", "-e", "target=all", "-e", "ansible_become=false",
             "-e", "portal_scope=user", "-e", "portal_reports_dir=" + self.tmp,
             "-e", "portal_backup_dir=" + os.path.join(self.tmp, "bak"),
             "-e", "portal_report_dest=" + os.path.join(logdir, "out.html")],
            cwd=REPO, env=env, capture_output=True, text=True,
        )
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("SA-PORTAL-26:", r.stdout)
        self.assertIn("changed=0", r.stdout)

    def test_f4_sa_portal_24_own_nginx_discovery_and_unselected_way_gates(self):
        # 4a: SA-PORTAL-24 allows our own site-portal-nginx on port 8443, rejects foreign holder
        def fake_run_own(cmd, timeout=15):
            if cmd[:2] == ["ss", "-ltnp"]:
                return 0, "LISTEN 0 128 0.0.0.0:8443 0.0.0.0:*", ""
            if cmd[:2] == ["podman", "ps"]:
                return 0, json.dumps([{"Names": ["site-portal-nginx"], "Ports": [{"host_port": 8443}]}]), ""
            if cmd[:2] == ["firewall-cmd", "--state"]:
                return 0, "running\n", ""
            return 1, "", ""

        orig_run = pre._run
        pre._run = fake_run_own
        try:
            c24_own = pre._check_port_firewall(8443, "system")
        finally:
            pre._run = orig_run
        self.assertEqual(c24_own["status"], "pass")
        self.assertIn("site-portal-nginx", c24_own["observed"])

        def fake_run_other(cmd, timeout=15):
            if cmd[:2] == ["ss", "-ltnp"]:
                return 0, "LISTEN 0 128 0.0.0.0:8443 0.0.0.0:*", ""
            if cmd[:2] == ["podman", "ps"]:
                return 0, json.dumps([{"Names": ["other-proxy"], "Ports": [{"host_port": 8443}]}]), ""
            return 1, "", ""

        pre._run = fake_run_other
        try:
            c24_other = pre._check_port_firewall(8443, "system")
        finally:
            pre._run = orig_run
        self.assertEqual(c24_other["status"], "fail")

        # 4b: _discover_nginx_container ignores our own site-portal-nginx
        orig_ng_run = ng._run
        ng._run = lambda cmd, timeout=15: (0, json.dumps([
            {"Names": ["site-portal-nginx"], "Image": "nginx:stable", "Ports": [{"host_port": 443}]},
            {"Names": ["stigman-nginx"], "Image": "nginx:stable", "Ports": [{"host_port": 8443}]},
        ]), "")
        try:
            chosen, _ = ng._discover_nginx_container("")
        finally:
            ng._run = orig_ng_run
        self.assertEqual(chosen["Names"], ["stigman-nginx"])

        # 4c: check_only ignores unselected-way gates when selected way succeeds
        checks_a = [{"code": "SA-PORTAL-%02d" % i, "phase": cf.CHECK_BY_CODE["SA-PORTAL-%02d" % i]["phase"], "status": "pass"} for i in range(1, 50)]
        for c in checks_a:
            if c["code"] in ("SA-PORTAL-04", "SA-PORTAL-20", "SA-PORTAL-24"):
                c["status"] = "fail"
        rep_a = cf.portal_build_report(
            meta={"check_only": True, "public_url": "https://stig.site-alpha.example/portal/"},
            checks=checks_a,
            proxy_info={"way": "A", "used": "A include"},
        )
        self.assertEqual(rep_a["result_status"], "PASS", rep_a)
        self.assertEqual(rep_a["failures"], [])

        checks_b = [{"code": "SA-PORTAL-%02d" % i, "phase": cf.CHECK_BY_CODE["SA-PORTAL-%02d" % i]["phase"], "status": "pass"} for i in range(1, 50)]
        for c in checks_b:
            if c["code"] in ("SA-PORTAL-12", "SA-PORTAL-14", "SA-PORTAL-16"):
                c["status"] = "fail"
        rep_b = cf.portal_build_report(
            meta={"check_only": True, "public_url": "https://stig.site-alpha.example:8443/portal/"},
            checks=checks_b,
            proxy_info={"way": "B", "used": "B own nginx"},
        )
        self.assertEqual(rep_b["result_status"], "PASS", rep_b)
        self.assertEqual(rep_b["failures"], [])

    def test_f5_kit_loader_containment_empty_manifest_and_verified_tarballs_only(self):
        kit = os.path.join(self.tmp, "kit")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(os.path.join(kit, "sub"))
        os.makedirs(outside)

        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir)
        loaded_log = os.path.join(self.tmp, "loaded.txt")
        pod = os.path.join(bindir, "podman")
        with open(pod, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/bin/sh\n"
                "if [ \"$1 $2\" = 'load -i' ]; then echo \"$3\" >> %r; echo 'Loaded image: x'; exit 0; fi\n"
                "exit 0\n" % loaded_log
            )
        os.chmod(pod, 0o755)
        env = dict(os.environ, PATH=bindir + ":" + os.environ.get("PATH", ""))

        # Empty / comment-only SHA256SUMS -> SA-KIT-02
        with open(os.path.join(kit, "SHA256SUMS"), "w", encoding="utf-8") as fh:
            fh.write("# comment only\n\n")
        r_empty = subprocess.run(["bash", os.path.join(REPO, "scripts", "airgap-kit-load.sh"), "--kit", kit, "--verify-only",
                                  "--log", os.path.join(self.tmp, "e.log")], env=env, capture_output=True, text=True)
        self.assertNotEqual(r_empty.returncode, 0)
        self.assertIn("SA-KIT-02:", r_empty.stdout)

        # Symlinked parent directory escaping kit -> SA-KIT-02
        ext_file = os.path.join(outside, "evil.tar")
        KitLoaderAndReadiness._write_tar(ext_file, {"manifest.json": b"[]"})
        h_ext = hashlib.sha256(open(ext_file, "rb").read()).hexdigest()
        os.symlink(outside, os.path.join(kit, "escape"))
        with open(os.path.join(kit, "SHA256SUMS"), "w", encoding="utf-8") as fh:
            fh.write("%s  escape/evil.tar\n" % h_ext)
        r_symdir = subprocess.run(["bash", os.path.join(REPO, "scripts", "airgap-kit-load.sh"), "--kit", kit, "--verify-only",
                                   "--log", os.path.join(self.tmp, "s.log")], env=env, capture_output=True, text=True)
        self.assertNotEqual(r_symdir.returncode, 0)
        self.assertIn("SA-KIT-02:", r_symdir.stdout)
        os.unlink(os.path.join(kit, "escape"))

        # Load ONLY manifest-verified image tarballs (skip unverified rogue.tar and verified non-image collection.tar.gz)
        good_img = os.path.join(kit, "sub", "good.tar")
        col_tar = os.path.join(kit, "sub", "collection.tar.gz")
        rogue_tar = os.path.join(kit, "sub", "rogue.tar")
        KitLoaderAndReadiness._write_tar(good_img, {"manifest.json": b"[]"})
        KitLoaderAndReadiness._write_tar(col_tar, {"galaxy.yml": b"namespace: x\n"}, gz=True)
        KitLoaderAndReadiness._write_tar(rogue_tar, {"manifest.json": b"[]"})
        with open(os.path.join(kit, "SHA256SUMS"), "w", encoding="utf-8") as fh:
            fh.write("%s  sub/good.tar\n" % hashlib.sha256(open(good_img, "rb").read()).hexdigest())
            fh.write("%s  sub/collection.tar.gz\n" % hashlib.sha256(open(col_tar, "rb").read()).hexdigest())
        r_load = subprocess.run(["bash", os.path.join(REPO, "scripts", "airgap-kit-load.sh"), "--kit", kit,
                                 "--log", os.path.join(self.tmp, "l.log")], env=env, capture_output=True, text=True)
        self.assertEqual(r_load.returncode, 0, r_load.stdout + r_load.stderr)
        loaded = [ln.strip() for ln in open(loaded_log, encoding="utf-8").read().splitlines() if ln.strip()]
        self.assertEqual(len(loaded), 1)
        self.assertTrue(loaded[0].endswith("/sub/good.tar"), loaded)

    def test_f6_sa_portal_02_and_sa_portal_08(self):
        orig_run = pre._run
        try:
            # SA-PORTAL-02: rc=1 empty stdout must fail; running/degraded/starting pass
            pre._run = lambda cmd, timeout=15: (1, "", "")
            c2_fail = pre._check_systemd_quadlet("system", self.tmp)
            self.assertEqual(c2_fail["status"], "fail")

            for st in ("running\n", "degraded\n", "starting\n"):
                pre._run = lambda cmd, timeout=15, s=st: (0 if "running" in s else 1, s, "")
                c2_ok = pre._check_systemd_quadlet("system", self.tmp)
                self.assertEqual(c2_ok["status"], "pass", st)

            # SA-PORTAL-08: ro,z must NOT skip under Enforcing and must fail on private :Z MCS label
            pre._run = lambda cmd, timeout=15: (0, "system_u:object_r:container_file_t:s0:c123,c456\n", "")
            _, c8 = pre._check_reports(self.tmp, "ro,z", "Enforcing")
            self.assertEqual(c8["status"], "fail")
            self.assertIn(":Z", c8["what"])
        finally:
            pre._run = orig_run

    def test_f7_sa_portal_48_requires_wall_200(self):
        orig_run = ng._run
        try:
            ng._run = lambda cmd, timeout=15: (0, "/static/portal.css=200,/reports/=200,/wall=500\n", "")
            res_fail = ng._do_probe_after({
                "public_url": "", "ca_file": "", "timeout": 5, "way_used": "A",
                "check_wall": True, "check_stigman": False, "baseline_url": "", "baseline_status": 0, "app_container": "site-portal-app",
            })
            self.assertEqual(next(c for c in res_fail["checks"] if c["code"] == "SA-PORTAL-48")["status"], "fail")

            ng._run = lambda cmd, timeout=15: (0, "/static/portal.css=200,/reports/=200,/wall=200\n", "")
            res_ok = ng._do_probe_after({
                "public_url": "", "ca_file": "", "timeout": 5, "way_used": "A",
                "check_wall": True, "check_stigman": False, "baseline_url": "", "baseline_status": 0, "app_container": "site-portal-app",
            })
            self.assertEqual(next(c for c in res_ok["checks"] if c["code"] == "SA-PORTAL-48")["status"], "pass")
        finally:
            ng._run = orig_run

    def test_f8_sa_ready_02_delegated_and_error_lines_never_cut_doc_link(self):
        with open(os.path.join(REPO, "roles", "site_readiness", "tasks", "main.yml"), encoding="utf-8") as fh:
            tasks = yaml.safe_load(fh)
        ctrl_task = next(t for t in tasks if "SA-READY-02" in t.get("name", ""))
        self.assertEqual(ctrl_task.get("delegate_to"), "localhost")

        long_w = "W" * 180
        long_f = "F" * 180
        for c in [c["code"] for c in cf.PORTAL_CHECKS]:
            ln = cf.format_error_line(c, long_w, long_f)
            self.assertLessEqual(max(map(len, ("  " + ln).splitlines())), 100)
            self.assertTrue(ln.endswith("See docs/SITE_PORTAL.md#" + c.lower()), ln)
        for i in range(1, 11):
            code = "SA-READY-%02d" % i
            ln = cf.format_error_line(code, long_w, long_f, doc="docs/AIRGAP_READINESS.md")
            self.assertLessEqual(max(map(len, ("  " + ln).splitlines())), 100)
            self.assertTrue(ln.endswith("See docs/AIRGAP_READINESS.md#" + code.lower()), ln)


if __name__ == "__main__":
    unittest.main()
