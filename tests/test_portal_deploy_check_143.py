#!/usr/bin/env python3
"""1.143.0 tests for:
- SA-PORTAL-01..48 check schema, docs/SITE_PORTAL.md#sa-portal-nn anchors, secret redaction,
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
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import yaml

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

    def test_48_codes_unique_and_anchored_in_docs(self):
        codes = [c["code"] for c in cf.PORTAL_CHECKS]
        self.assertEqual(len(codes), 48)
        self.assertEqual(len(set(codes)), 48)
        self.assertEqual(codes, ["SA-PORTAL-%02d" % i for i in range(1, 49)])
        doc = open(os.path.join(REPO, "docs", "SITE_PORTAL.md"), encoding="utf-8").read()
        for c in cf.PORTAL_CHECKS:
            self.assertIn(c["phase"], ("before", "deploy", "after"))
            self.assertTrue(c["what"] and c["fix"])
            self.assertIn("### %s" % c["code"], doc, "Missing troubleshooting anchor for %s" % c["code"])

    def test_error_line_redaction_and_cause(self):
        line = cf.format_error_line("SA-PORTAL-25")
        self.assertRegex(line, r"^SA-PORTAL-25: .+ - .+\. See docs/SITE_PORTAL\.md#sa-portal-25$")
        self.assertLessEqual(len("  " + line), 100)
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
        checks = [{"code": "SA-PORTAL-%02d" % i, "phase": cf.CHECK_BY_CODE["SA-PORTAL-%02d" % i]["phase"], "status": "pass"} for i in range(1, 49)]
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
    def test_kit_loader_verify_and_errors(self):
        tmp = tempfile.mkdtemp(prefix="sa-kit-143-")
        self.addCleanup(shutil.rmtree, tmp, True)
        kit = os.path.join(tmp, "kit")
        os.makedirs(kit)
        img_tar = os.path.join(kit, "site-ee.tar")
        open(img_tar, "wb").write(b"MOCK-TAR")
        h = hashlib.sha256(b"MOCK-TAR").hexdigest()
        open(os.path.join(kit, "SHA256SUMS"), "w").write("%s  site-ee.tar\n" % h)

        bindir = os.path.join(tmp, "bin")
        os.makedirs(bindir)
        pod = os.path.join(bindir, "podman")
        open(pod, "w").write(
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
        self.assertIn("RESULT:   PASS", open(logf).read())

        # Tamper file -> SA-KIT-03
        open(img_tar, "wb").write(b"TAMPERED")
        r_bad = subprocess.run(["bash", os.path.join(REPO, "scripts", "airgap-kit-load.sh"),
                                "--kit", kit, "--verify-only", "--log", logf],
                               env=env, capture_output=True, text=True)
        self.assertNotEqual(r_bad.returncode, 0)
        self.assertIn("SA-KIT-03:", r_bad.stdout)
        self.assertIn("Cause:", r_bad.stdout)

        # Path traversal -> SA-KIT-02
        open(os.path.join(kit, "SHA256SUMS"), "w").write("%s  ../etc/passwd\n" % h)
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
        self.assertIn("AAP - backup and bundle", wf_names)
        tpl_names = {t["name"] for t in cat["job_templates"]}
        self.assertIn("Site portal - check", tpl_names)
        self.assertIn("Site - readiness check", tpl_names)

        runbook = open(os.path.join(REPO, "docs", "AAP_BACKUP_RESTORE_RUNBOOK.md"), encoding="utf-8").read()
        self.assertIn("## Variables to change on the new site", runbook)

        pdf = os.path.join(REPO, "guides", "Site-Automation-New-Site-Checklist.pdf")
        self.assertTrue(os.path.isfile(pdf))
        with open(pdf, "rb") as fh:
            data = fh.read()
        self.assertEqual(len(re.findall(rb"/Type\s*/Page\b(?!s)", data)), 1)


class EndToEndPlaybookChecks(unittest.TestCase):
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
            fh.write("#!/bin/sh\necho inactive\nexit 0\n")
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
        self.assertIn("changed=0", r2.stdout)
        self.assertEqual(len([f for f in os.listdir(rdir) if f.endswith(".txt")]), 1)


if __name__ == "__main__":
    unittest.main()
