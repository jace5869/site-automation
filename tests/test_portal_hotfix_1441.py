#!/usr/bin/env python3
"""1.144.1 regression tests for field hotfix:
- Existing manual /portal/ behind STIG Manager's nginx (single-file bind mount) is kept without hard stop.
- Checks belonging to unused proxy ways become 'info' and never block.
- SA-PORTAL-15 parses full nginx config (includes, http{} mTLS, server block serving /portal/, nginx -T) and warns when unsure.
- SA-PORTAL-11 resolves relative portal_logo_src (playbook_dir / role files / repo files) and accepts deployed host portal_logo.
- SA-PORTAL-28 runs without ldap3 in EE (container probe or pure-stdlib RFC 4511 LDAPS/StartTLS) and warns if untestable.
- Full end-to-end reproduction of all 7 field failures via ansible-playbook -> deploy/check proceeds with warnings.

    export TMPDIR=/tmp/site1441 PATH=$HOME/.cache/sa-venv222/bin:$PATH ANSIBLE_LOCAL_TEMP=/tmp/site1441/ansible
    python3 tests/test_portal_hotfix_1441.py
"""
import http.server
import importlib.util
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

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


ng = _load("site_portal_nginx_1441", "roles", "site_portal_stack", "library", "site_portal_nginx.py")
pre = _load("site_portal_preflight_1441", "roles", "site_portal_stack", "library", "site_portal_preflight.py")
ldapc = _load("site_portal_ldap_check_1441", "roles", "site_portal_stack", "library", "site_portal_ldap_check.py")

TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
    b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class ProxyClassificationAndKeptTests(unittest.TestCase):
    def test_unused_way_checks_become_info_and_way_gates_block_only_when_selected(self):
        # Way C keeping existing /portal/: Way A-only (14..19) and Way B (04, 20..24) must be 'info', never fail
        checks = [
            {"code": "SA-PORTAL-04", "phase": "before", "status": "fail", "blocking": False, "what": "nginx image missing"},
            {"code": "SA-PORTAL-15", "phase": "before", "status": "fail", "blocking": False, "what": "mTLS missing"},
            {"code": "SA-PORTAL-16", "phase": "before", "status": "fail", "blocking": False, "what": "single-file mount"},
            {"code": "SA-PORTAL-20", "phase": "before", "status": "fail", "blocking": False, "what": "TLS files missing"},
            {"code": "SA-PORTAL-24", "phase": "before", "status": "fail", "blocking": False, "what": "port 443 busy"},
            {"code": "SA-PORTAL-28", "phase": "before", "status": "warn", "blocking": False, "what": "LDAPS untestable",
             "fix": "check SA-PORTAL-47 after deploy", "cause": "no ldap3 or unreachable from preflight"},
        ]
        dec = cf.portal_resolve_proxy_way("auto", False, True, {"legacy_manual": True}, {"way_a_ok": False, "way_b_ok": False, "way_c_ok": True})
        self.assertEqual(dec["way"], "C")
        self.assertTrue(dec["existing_kept"])
        self.assertIn("existing /portal/ kept", dec["chain"])

        rep = cf.portal_build_report(
            meta={"host": "stig01.corp.example.mil", "run_id": "20261129-070000", "public_url": "https://stig01.corp.example.mil/portal/"},
            checks=checks,
            proxy_info={"mode": "auto", "way": "C", "used": dec["label"], "chain": dec["chain"], "existing_kept": True},
        )
        self.assertEqual(rep["result_status"], "WARN")
        self.assertEqual(rep["failures"], [])
        self.assertEqual(len(rep["warnings"]), 1)
        self.assertEqual(rep["warnings"][0]["code"], "SA-PORTAL-28")
        by_code = {c["code"]: c for c in rep["checks"]}
        for code in ("SA-PORTAL-04", "SA-PORTAL-15", "SA-PORTAL-16", "SA-PORTAL-20", "SA-PORTAL-24"):
            self.assertEqual(by_code[code]["status"], "info", code)
            self.assertFalse(by_code[code]["blocking"], code)

        txt = cf.portal_format_job_output(rep)
        self.assertIn("FAILURES (0)", txt)
        self.assertIn("WARNINGS (1)", txt)
        self.assertIn("SA-PORTAL-28:", txt)
        self.assertIn("existing /portal/ kept", txt)
        self.assertNotIn("\x1b[", txt)
        for ln in txt.splitlines():
            self.assertLessEqual(len(ln), 100, ln)

    def test_forced_way_a_blocks_on_16_and_way_b_blocks_on_04_20_24(self):
        c16 = [{"code": "SA-PORTAL-16", "phase": "before", "status": "fail", "blocking": False}]
        cls_a = cf.portal_classify_checks(c16, {"mode": "include", "way": "none"})
        self.assertEqual(cls_a[0]["status"], "fail")
        self.assertTrue(cls_a[0]["blocking"])

        # SA-PORTAL-15 warn never blocks even when Way A is forced
        c15w = [{"code": "SA-PORTAL-15", "phase": "before", "status": "warn", "blocking": False}]
        cls_a15 = cf.portal_classify_checks(c15w, {"mode": "include", "way": "A"})
        self.assertEqual(cls_a15[0]["status"], "warn")
        self.assertFalse(cls_a15[0]["blocking"])

        cb = [
            {"code": "SA-PORTAL-04", "phase": "before", "status": "fail", "blocking": False},
            {"code": "SA-PORTAL-20", "phase": "before", "status": "fail", "blocking": False},
            {"code": "SA-PORTAL-24", "phase": "before", "status": "fail", "blocking": False},
        ]
        cls_b = cf.portal_classify_checks(cb, {"mode": "own_nginx", "way": "B"})
        for row in cls_b:
            self.assertEqual(row["status"], "fail")
            self.assertTrue(row["blocking"])


class NginxParser1441Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa-ng-1441-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_include_expansion_http_mtls_and_non443_server_with_portal(self):
        inc_dir = os.path.join(self.tmp, "conf.d")
        os.makedirs(inc_dir)
        top_conf = os.path.join(self.tmp, "nginx.conf")
        site_conf = os.path.join(inc_dir, "stigman.conf")
        with open(top_conf, "w", encoding="utf-8") as fh:
            fh.write(
                "http {\n"
                "    ssl_client_certificate /etc/nginx/ca.pem;\n"
                "    ssl_verify_client optional;\n"
                "    include /etc/nginx/conf.d/*.conf;\n"
                "}\n"
            )
        with open(site_conf, "w", encoding="utf-8") as fh:
            fh.write(
                "server {\n"
                "    listen 8443 ssl;\n"
                "    server_name stig.corp.example.mil;\n"
                "    location /portal/ {\n"
                "        proxy_pass http://site-portal-app:8080/;\n"
                "    }\n"
                "    location / {\n"
                "        proxy_pass http://stigman:54000;\n"
                "    }\n"
                "}\n"
            )
        with open(top_conf, "r", encoding="utf-8") as fh:
            txt = fh.read()
        parsed = ng.parse_nginx_conf(txt, portal_path="/portal/", conf_path=top_conf, mount_map={"/etc/nginx/conf.d": inc_dir})
        srv = parsed["target_server"]
        self.assertIsNotNone(srv)
        self.assertTrue(srv["listen_443_ssl"])
        self.assertTrue(srv["ssl_client_certificate"])
        self.assertEqual(srv["ssl_verify_client"], "optional")
        self.assertTrue(srv["location_portal_lines"])
        self.assertTrue(parsed["legacy_manual"])

    def test_manual_import_routes_and_body_limit_in_dump(self):
        dump = ("# configuration file /etc/nginx/nginx.conf:\n"
                "http { server { include conf.d/portal.conf; } server { ROUTES } }\n"
                "# configuration file /etc/nginx/conf.d/portal.conf:\n"
                "location ^~ /portal/ { LIMIT }\nROUTES")
        routes = ["location = /portal/api/zta/import/%s {}" % action for action in ("apply", "preview")]
        big = ["location = /portal/api/zta/import/%s { client_max_body_size 25m; }" % a for a in ("apply", "preview")]
        for size, locations, warn in [
                # the /portal/ block alone decides when no other location takes the import URLs (nginx: exact, else longest prefix)
                ("16M", [], False), ("16384k", [], False), ("0", [], False), ("25m", [], False), ("15m", [], True), ("64k", [], True),
                # exact locations without their own limit inherit the server/http value, not the /portal/ block's
                ("25m", routes, True), ("25m", routes[:1], True), ("25m", [r.replace(" = ", " ") for r in routes], True),
                # exact locations with their own 25m: the /portal/ limit does not matter (the deploy's own nginx-portal.conf)
                ("64k", big, False), ("64k", big[:1], True)]:
            with self.subTest(size=size, locations=locations):
                sample = dump.replace("LIMIT", "client_max_body_size %s;" % size)
                sample = sample.replace("ROUTES", "", 1).replace("ROUTES", " ".join(locations))
                self.assertEqual(bool(ng._manual_import_warning(sample, "/portal/", "nginx", {})), warn)
        sample = dump.replace("portal.conf", "site-portal.inc")
        self.assertIsNone(ng._manual_import_warning(sample, "/portal/", "nginx", {}))
        marked = dump.replace("location ^~ /portal/ { LIMIT }",
                              ng.BEGIN_MARKER + "\nlocation /portal/ {}\n" + ng.END_MARKER)
        self.assertIsNone(ng._manual_import_warning(marked, "/portal/", "nginx", {}))

    def test_inspect_uses_nginx_T_for_single_file_mount_and_warns_when_unsure(self):
        conf_path = os.path.join(self.tmp, "nginx.conf")
        # Top file only has minimal server + unmounted include; full mTLS comes from nginx -T
        with open(conf_path, "w", encoding="utf-8") as fh:
            fh.write(
                "server {\n"
                "    listen 443 ssl;\n"
                "    include /etc/nginx/snippets/mtls.conf;\n"
                "    location /portal/ {\n"
                "        proxy_pass http://site-portal-app:8080/;\n"
                "    }\n"
                "    location / {\n"
                "        proxy_pass http://stigman:54000;\n"
                "    }\n"
                "}\n"
            )
        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir)
        ps_json = json.dumps([{"Names": ["stigman-nginx"], "Image": "nginx:stable", "Ports": [{"host_port": 443}]}])
        insp_json = json.dumps([{"Mounts": [{"Source": conf_path, "Destination": "/etc/nginx/nginx.conf"}]}])
        dump_out = (
            "# configuration file /etc/nginx/nginx.conf:\n"
            "server {\n"
            "    listen 443 ssl;\n"
            "    ssl_client_certificate /etc/nginx/ca.pem;\n"
            "    ssl_verify_client on;\n"
            "    location /portal/ { proxy_pass http://site-portal-app:8080/; }\n"
            "    location / { proxy_pass http://stigman:54000; }\n"
            "}\n"
        )
        pod = os.path.join(bindir, "podman")
        with open(pod, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/usr/bin/env python3\nimport sys\na = sys.argv[1:]\n"
                "if a[:2] == ['ps', '--format']: print(%r); sys.exit(0)\n"
                "if a[:1] == ['inspect']: print(%r); sys.exit(0)\n"
                "if a == ['exec', 'stigman-nginx', 'nginx', '-T']: print(%r); sys.exit(0)\n"
                "if a == ['exec', 'stigman-nginx', 'nginx', '-t']: sys.exit(0)\n"
                "sys.exit(1)\n" % (ps_json, insp_json, dump_out)
            )
        os.chmod(pod, 0o755)
        sc = os.path.join(bindir, "systemctl")
        with open(sc, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho inactive\nexit 3\n")
        os.chmod(sc, 0o755)

        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = bindir + ":" + old_path
        try:
            ins = ng._do_inspect({
                "scope": "system", "nginx_container": "", "nginx_conf": "", "nginx_include_dir": "",
                "portal_path": "/portal/", "baseline_url": "", "ca_file": "", "timeout": 5,
            })
            c15 = next(c for c in ins["checks"] if c["code"] == "SA-PORTAL-15")
            c16 = next(c for c in ins["checks"] if c["code"] == "SA-PORTAL-16")
            c17 = next(c for c in ins["checks"] if c["code"] == "SA-PORTAL-17")
            self.assertEqual(c15["status"], "pass")
            self.assertEqual(c16["status"], "fail")  # single-file bind mount -> becomes info in Way C
            self.assertEqual(c17["status"], "pass")
            self.assertIn("existing /portal/ kept", c17["observed"])
            report = cf.portal_build_report(meta={}, checks=ins["checks"], proxy_info={"way": "C"})
            warning = next(w for w in report["warnings"] if w["code"] == "SA-PORTAL-49")
            self.assertFalse(warning["blocking"])
            summary = " ".join(cf.portal_format_job_output(report).split())
            self.assertIn("hand-written /portal/ block in %s: the Zero Trust import needs "
                          "client_max_body_size 25m there; a single-file nginx.conf mount needs "
                          "podman restart stigman-nginx after editing" % conf_path, summary)
            self.assertTrue(ins["existing"]["legacy_manual"])

            # Now test unsure (nginx -T fails and mTLS not in top file) -> SA-PORTAL-15 MUST warn, never fail
            with open(pod, "w", encoding="utf-8") as fh:
                fh.write(
                    "#!/usr/bin/env python3\nimport sys\na = sys.argv[1:]\n"
                    "if a[:2] == ['ps', '--format']: print(%r); sys.exit(0)\n"
                    "if a[:1] == ['inspect']: print(%r); sys.exit(0)\n"
                    "if a == ['exec', 'stigman-nginx', 'nginx', '-T']: sys.exit(1)\n"
                    "if a == ['exec', 'stigman-nginx', 'nginx', '-t']: sys.exit(0)\n"
                    "sys.exit(1)\n" % (ps_json, insp_json)
                )
            os.chmod(pod, 0o755)
            ins_warn = ng._do_inspect({
                "scope": "system", "nginx_container": "", "nginx_conf": "", "nginx_include_dir": "",
                "portal_path": "/portal/", "baseline_url": "", "ca_file": "", "timeout": 5,
            })
            c15w = next(c for c in ins_warn["checks"] if c["code"] == "SA-PORTAL-15")
            self.assertEqual(c15w["status"], "warn")
            self.assertFalse(c15w["blocking"])
        finally:
            os.environ["PATH"] = old_path

    def test_unexpanded_line_numbers_with_large_include_and_port80_sibling(self):
        # Large included file before server blocks MUST NOT shift edit line numbers
        mime_file = os.path.join(self.tmp, "mime.types")
        with open(mime_file, "w", encoding="utf-8") as fh:
            fh.write("types {\n" + "".join("    text/plain txt%d;\n" % i for i in range(60)) + "}\n")

        conf_path = os.path.join(self.tmp, "nginx.conf")
        conf_text = (
            "http {\n"
            "    include %s;\n"
            "    server {\n"
            "        listen 80;\n"
            "        location / {\n"
            "            return 301 https://$host$request_uri;\n"
            "        }\n"
            "    }\n"
            "    server {\n"
            "        listen 443 ssl;\n"
            "        ssl_client_certificate /etc/nginx/ca.pem;\n"
            "        ssl_verify_client on;\n"
            "        location / {\n"
            "            proxy_pass http://stigman:54000;\n"
            "        }\n"
            "    }\n"
            "}\n" % mime_file
        )
        with open(conf_path, "w", encoding="utf-8") as fh:
            fh.write(conf_text)

        # Unexpanded line 13 is the 443 ssl mTLS `location / {` (line 5 is port 80 redirect)
        expected_line = next(i for i, ln in enumerate(conf_text.splitlines(), 1) if "location / {" in ln and i > 8)
        self.assertEqual(expected_line, 13)

        p_no_path = ng.parse_nginx_conf(conf_text)
        self.assertEqual(p_no_path["top_location_root_lines"], [expected_line])
        self.assertEqual(p_no_path["target_server"]["location_root_lines"], [expected_line])

        p_with_path = ng.parse_nginx_conf(conf_text, conf_path=conf_path)
        self.assertEqual(p_with_path["top_location_root_lines"], [expected_line])
        self.assertEqual(p_with_path["target_server"]["location_root_lines"], [expected_line])

        new_text, state, anchor = ng.insert_or_update_include(conf_text, "/etc/nginx/conf.d/site-portal.inc")
        self.assertEqual(state, "inserted")
        self.assertEqual(anchor, expected_line)
        lines = new_text.splitlines()
        # Port-80 block remains completely untouched; include sits directly before line 13 inside 443 block
        inc_idx = lines.index("        " + ng.BEGIN_MARKER)
        self.assertEqual(inc_idx, expected_line - 1)
        self.assertEqual(lines[inc_idx + 3], "        location / {")
        self.assertNotIn("site-portal.inc", "\n".join(lines[:8]))

    def test_port80_only_in_top_conf_with_tls_in_include_refuses_way_a(self):
        inc_dir = os.path.join(self.tmp, "conf.d")
        os.makedirs(inc_dir)
        top_conf = os.path.join(self.tmp, "nginx.conf")
        site_conf = os.path.join(inc_dir, "stigman.conf")
        top_text = (
            "http {\n"
            "    server {\n"
            "        listen 80;\n"
            "        location / {\n"
            "            return 301 https://$host$request_uri;\n"
            "        }\n"
            "    }\n"
            "    include /etc/nginx/conf.d/*.conf;\n"
            "}\n"
        )
        site_no_portal = (
            "server {\n"
            "    listen 443 ssl;\n"
            "    ssl_client_certificate /etc/nginx/ca.pem;\n"
            "    ssl_verify_client on;\n"
            "    location / {\n"
            "        proxy_pass http://stigman:54000;\n"
            "    }\n"
            "}\n"
        )
        with open(top_conf, "w", encoding="utf-8") as fh:
            fh.write(top_text)
        with open(site_conf, "w", encoding="utf-8") as fh:
            fh.write(site_no_portal)

        # Parser must NOT match port-80 block as top_location_root_lines
        parsed = ng.parse_nginx_conf(top_text, conf_path=top_conf, mount_map={"/etc/nginx/conf.d": inc_dir})
        self.assertEqual(parsed["top_location_root_lines"], [])
        self.assertIsNone(parsed["edit_server"])
        self.assertTrue(parsed["server_in_include"])

        # insert_or_update_include MUST refuse to touch port-80 block
        out_txt, state, anchor = ng.insert_or_update_include(top_text, "/etc/nginx/conf.d/site-portal.inc")
        self.assertTrue(state.startswith("error:"), state)
        self.assertEqual(anchor, 0)
        self.assertEqual(out_txt, top_text)

        # _do_inspect with writable conf.d must still set way_a_ok=False, anchor_line=0, clear message -> Way C
        bindir = os.path.join(self.tmp, "bin-inc")
        os.makedirs(bindir)
        ps_json = json.dumps([{"Names": ["stigman-nginx"], "Image": "nginx:stable", "Ports": [{"host_port": 443}]}])
        insp_json = json.dumps([{"Mounts": [
            {"Source": top_conf, "Destination": "/etc/nginx/nginx.conf"},
            {"Source": inc_dir, "Destination": "/etc/nginx/conf.d"},
        ]}])
        pod = os.path.join(bindir, "podman")
        with open(pod, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/usr/bin/env python3\nimport sys\na = sys.argv[1:]\n"
                "if a[:2] == ['ps', '--format']: print(%r); sys.exit(0)\n"
                "if a[:1] == ['inspect']: print(%r); sys.exit(0)\n"
                "if a == ['exec', 'stigman-nginx', 'nginx', '-t']: sys.exit(0)\n"
                "sys.exit(1)\n" % (ps_json, insp_json)
            )
        os.chmod(pod, 0o755)
        sc = os.path.join(bindir, "systemctl")
        with open(sc, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho inactive\nexit 3\n")
        os.chmod(sc, 0o755)

        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = bindir + ":" + old_path
        try:
            ins = ng._do_inspect({
                "scope": "system", "nginx_container": "", "nginx_conf": top_conf, "nginx_include_dir": inc_dir,
                "portal_path": "/portal/", "baseline_url": "", "ca_file": "", "timeout": 5,
            })
            self.assertFalse(ins["way_a_ok"])
            self.assertEqual(ins["anchor_line"], 0)
            c15 = next(c for c in ins["checks"] if c["code"] == "SA-PORTAL-15")
            self.assertEqual(c15["status"], "warn")
            self.assertIn("included", c15["what"].lower())
            self.assertIn("Way C", c15["observed"])
            dec = cf.portal_resolve_proxy_way("auto", False, True, ins["existing"], {"way_a_ok": ins["way_a_ok"], "way_b_ok": False, "way_c_ok": True})
            self.assertEqual(dec["way"], "C")

            # When included TLS block already has /portal/ -> keep existing /portal/ (Way C), no edit
            with open(site_conf, "w", encoding="utf-8") as fh:
                fh.write(site_no_portal.replace("location / {", "location /portal/ { proxy_pass http://site-portal-app:8080/; }\n    location / {"))
            ins_kept = ng._do_inspect({
                "scope": "system", "nginx_container": "", "nginx_conf": top_conf, "nginx_include_dir": inc_dir,
                "portal_path": "/portal/", "baseline_url": "", "ca_file": "", "timeout": 5,
            })
            self.assertFalse(ins_kept["way_a_ok"])
            self.assertEqual(ins_kept["anchor_line"], 0)
            self.assertTrue(ins_kept["existing"]["legacy_manual"])
            dec_kept = cf.portal_resolve_proxy_way("auto", False, True, ins_kept["existing"], {"way_a_ok": ins_kept["way_a_ok"], "way_b_ok": False, "way_c_ok": True})
            self.assertEqual(dec_kept["way"], "C")
            self.assertTrue(dec_kept["existing_kept"])
        finally:
            os.environ["PATH"] = old_path

    def test_ambiguous_tls_servers_and_redirect_only_443_refuse_edit(self):
        amb_text = (
            "server {\n"
            "    listen 443 ssl;\n"
            "    server_name app1.corp.example.mil;\n"
            "    ssl_client_certificate /etc/nginx/ca.pem;\n"
            "    ssl_verify_client on;\n"
            "    location / { proxy_pass http://app1:8080; }\n"
            "}\n"
            "server {\n"
            "    listen 443 ssl;\n"
            "    server_name app2.corp.example.mil;\n"
            "    ssl_client_certificate /etc/nginx/ca.pem;\n"
            "    ssl_verify_client on;\n"
            "    location / { proxy_pass http://app2:8080; }\n"
            "}\n"
        )
        p_amb = ng.parse_nginx_conf(amb_text)
        self.assertTrue(p_amb["way_a_ambiguous"])
        self.assertEqual(p_amb["top_location_root_lines"], [])
        self.assertIsNone(p_amb["edit_server"])
        out_amb, st_amb, ln_amb = ng.insert_or_update_include(amb_text, "/etc/nginx/conf.d/site-portal.inc")
        self.assertTrue(st_amb.startswith("error:") and "ambiguous" in st_amb.lower(), st_amb)
        self.assertEqual(ln_amb, 0)
        self.assertEqual(out_amb, amb_text)

        # Redirect-only 443 server block must never be edited
        redir_443 = (
            "server {\n"
            "    listen 443 ssl;\n"
            "    ssl_client_certificate /etc/nginx/ca.pem;\n"
            "    ssl_verify_client on;\n"
            "    location / {\n"
            "        return 301 https://new.corp.example.mil$request_uri;\n"
            "    }\n"
            "}\n"
        )
        p_red = ng.parse_nginx_conf(redir_443)
        self.assertEqual(p_red["top_location_root_lines"], [])
        out_red, st_red, ln_red = ng.insert_or_update_include(redir_443, "/etc/nginx/conf.d/site-portal.inc")
        self.assertTrue(st_red.startswith("error:"), st_red)
        self.assertEqual(ln_red, 0)
        self.assertEqual(out_red, redir_443)

        # _do_inspect on ambiguous conf_path -> way_a_ok=False, clear SA-PORTAL-15 warn -> Way C
        conf_path = os.path.join(self.tmp, "amb.conf")
        inc_dir = os.path.join(self.tmp, "amb-inc")
        os.makedirs(inc_dir)
        with open(conf_path, "w", encoding="utf-8") as fh:
            fh.write(amb_text)
        bindir = os.path.join(self.tmp, "bin-amb")
        os.makedirs(bindir)
        with open(os.path.join(bindir, "podman"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho '[]'\nexit 0\n")
        with open(os.path.join(bindir, "systemctl"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\ncase \"$*\" in 'is-active nginx.service') echo active; exit 0;; *) echo inactive; exit 3;; esac\n")
        with open(os.path.join(bindir, "nginx"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        for n in ("podman", "systemctl", "nginx"):
            os.chmod(os.path.join(bindir, n), 0o755)
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = bindir + ":" + old_path
        try:
            ins = ng._do_inspect({
                "scope": "system", "nginx_container": "", "nginx_conf": conf_path, "nginx_include_dir": inc_dir,
                "portal_path": "/portal/", "baseline_url": "", "ca_file": "", "timeout": 5,
            })
            self.assertFalse(ins["way_a_ok"])
            self.assertEqual(ins["anchor_line"], 0)
            c15 = next(c for c in ins["checks"] if c["code"] == "SA-PORTAL-15")
            self.assertEqual(c15["status"], "warn")
            self.assertIn("ambiguous", c15["observed"].lower())
            self.assertIn("Way C", c15["observed"])
        finally:
            os.environ["PATH"] = old_path

    def test_way_a_rerun_nginx_T_recognises_own_include_not_foreign_conflict(self):
        inc_dir = os.path.join(self.tmp, "snippets")
        os.makedirs(inc_dir)
        conf_path = os.path.join(self.tmp, "nginx.conf")
        inc_path = os.path.join(inc_dir, "site-portal.inc")
        inc_body = (
            "location = /portal {\n"
            "    return 301 /portal/;\n"
            "}\n"
            "location /portal/ {\n"
            "    proxy_pass http://site-portal-app:8080/;\n"
            "}\n"
        )
        with open(inc_path, "w", encoding="utf-8") as fh:
            fh.write(inc_body)

        conf_text = (
            "http {\n"
            "    include /etc/nginx/mime.types;\n"
            "    server {\n"
            "        listen 443 ssl;\n"
            "        ssl_client_certificate /etc/nginx/ca.pem;\n"
            "        ssl_verify_client on;\n"
            "        " + ng.BEGIN_MARKER + "\n"
            "        include /etc/nginx/snippets/site-portal.inc;\n"
            "        " + ng.END_MARKER + "\n"
            "        location / {\n"
            "            proxy_pass http://stigman:54000;\n"
            "        }\n"
            "    }\n"
            "}\n"
        )
        with open(conf_path, "w", encoding="utf-8") as fh:
            fh.write(conf_text)

        dump_out = (
            "# configuration file /etc/nginx/nginx.conf:\n"
            + conf_text
            + "# configuration file /etc/nginx/mime.types:\n"
            "types {\n"
            "    text/html html;\n"
            "}\n"
            "# configuration file /etc/nginx/snippets/site-portal.inc:\n"
            + inc_body
        )

        # 1. Direct parse_nginx_conf on nginx -T dump recognises our own include -> no foreign conflict
        p_dump = ng.parse_nginx_conf(dump_out, portal_path="/portal/", expand_includes=False)
        self.assertTrue(p_dump["has_managed_include"])
        self.assertFalse(p_dump["foreign_conflict"])
        self.assertFalse(p_dump["legacy_manual"])

        # 2. _do_inspect on Way A re-run with unresolved /etc/nginx/mime.types -> SA-PORTAL-17 passes, Way A reconciles
        bindir = os.path.join(self.tmp, "bin-rerun")
        os.makedirs(bindir)
        ps_json = json.dumps([{"Names": ["stigman-nginx"], "Image": "nginx:stable", "Ports": [{"host_port": 443}]}])
        insp_json = json.dumps([{"Mounts": [
            {"Source": conf_path, "Destination": "/etc/nginx/nginx.conf"},
            {"Source": inc_dir, "Destination": "/etc/nginx/snippets"},
        ]}])
        pod = os.path.join(bindir, "podman")

        def _write_pod(dump_text):
            with open(pod, "w", encoding="utf-8") as fh:
                fh.write(
                    "#!/usr/bin/env python3\nimport sys\na = sys.argv[1:]\n"
                    "if a[:2] == ['ps', '--format']: print(%r); sys.exit(0)\n"
                    "if a[:1] == ['inspect']: print(%r); sys.exit(0)\n"
                    "if a == ['exec', 'stigman-nginx', 'nginx', '-T']: print(%r); sys.exit(0)\n"
                    "if a == ['exec', 'stigman-nginx', 'nginx', '-t']: sys.exit(0)\n"
                    "sys.exit(1)\n" % (ps_json, insp_json, dump_text)
                )
            os.chmod(pod, 0o755)

        _write_pod(dump_out)
        sc = os.path.join(bindir, "systemctl")
        with open(sc, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho inactive\nexit 3\n")
        os.chmod(sc, 0o755)

        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = bindir + ":" + old_path
        try:
            ins = ng._do_inspect({
                "scope": "system", "nginx_container": "", "nginx_conf": "", "nginx_include_dir": "",
                "portal_path": "/portal/", "baseline_url": "", "ca_file": "", "timeout": 5,
            })
            c17 = next(c for c in ins["checks"] if c["code"] == "SA-PORTAL-17")
            self.assertEqual(c17["status"], "pass", ins)
            self.assertIn("managed Way A include present", c17["observed"])
            self.assertTrue(ins["existing"]["managed_include"])
            self.assertFalse(ins["existing"]["legacy_manual"])
            self.assertTrue(ins["way_a_ok"], ins)
            dec = cf.portal_resolve_proxy_way(
                "auto", False, True, ins["existing"],
                {"way_a_ok": ins["way_a_ok"], "way_b_ok": False, "way_c_ok": True},
            )
            self.assertEqual(dec["way"], "A")
            self.assertIn("reconcile", dec["chain"])

            # 3a. Genuine foreign conflict in another dumped file alongside our managed include -> SA-PORTAL-17 fails
            dump_foreign_file = (
                dump_out
                + "# configuration file /etc/nginx/conf.d/other.conf:\n"
                "location /portal/ {\n"
                "    proxy_pass http://other:9000/;\n"
                "}\n"
            )
            _write_pod(dump_foreign_file)
            ins_ff = ng._do_inspect({
                "scope": "system", "nginx_container": "", "nginx_conf": "", "nginx_include_dir": "",
                "portal_path": "/portal/", "baseline_url": "", "ca_file": "", "timeout": 5,
            })
            c17_ff = next(c for c in ins_ff["checks"] if c["code"] == "SA-PORTAL-17")
            self.assertEqual(c17_ff["status"], "fail", ins_ff)
            self.assertFalse(ins_ff["way_a_ok"])
        finally:
            os.environ["PATH"] = old_path

        # 3b. Inline /portal/ outside BEGIN..END in nginx.conf -> foreign_conflict
        inline_foreign = dump_out.replace(
            "location / {",
            "location /portal/ { proxy_pass http://other:9000/; }\n        location / {",
        )
        p_inl = ng.parse_nginx_conf(inline_foreign, portal_path="/portal/", expand_includes=False)
        self.assertTrue(p_inl["foreign_conflict"])

        # 4. Hand-made site-portal.inc without BEGIN..END markers -> legacy_manual=True, never treated as managed
        hand_made_dump = (
            "# configuration file /etc/nginx/nginx.conf:\n"
            "server {\n"
            "    listen 443 ssl;\n"
            "    ssl_client_certificate /etc/nginx/ca.pem;\n"
            "    ssl_verify_client on;\n"
            "    include /etc/nginx/snippets/site-portal.inc;\n"
            "    location / { proxy_pass http://stigman:54000; }\n"
            "}\n"
            "# configuration file /etc/nginx/snippets/site-portal.inc:\n"
            + inc_body
        )
        p_hand = ng.parse_nginx_conf(
            hand_made_dump,
            portal_path="/portal/",
            expand_includes=False,
            managed_inc_paths=["/etc/nginx/snippets/site-portal.inc"],
        )
        self.assertFalse(p_hand["has_managed_include"])
        self.assertTrue(p_hand["legacy_manual"])
        self.assertFalse(p_hand["foreign_conflict"])


class LogoResolution1441Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa-logo-1441-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_relative_resolution_and_host_deployed_fallback(self):
        pb_dir = os.path.join(self.tmp, "playbooks")
        role_dir = os.path.join(self.tmp, "roles", "site_portal_stack")
        os.makedirs(os.path.join(pb_dir, "files"))
        os.makedirs(os.path.join(role_dir, "files"))

        # 1. Playbook files/<name>
        pb_logo = os.path.join(pb_dir, "files", "report_logo.png")
        with open(pb_logo, "wb") as fh:
            fh.write(TINY_PNG)
        r_pb = cf.portal_check_logo_src("files/report_logo.png", playbook_dir=pb_dir, role_path=role_dir)
        self.assertTrue(r_pb["valid"], r_pb)
        self.assertEqual(r_pb["path"], pb_logo)

        # 2. Role files/<name> when absent from playbook_dir
        os.unlink(pb_logo)
        role_logo = os.path.join(role_dir, "files", "report_logo.png")
        with open(role_logo, "wb") as fh:
            fh.write(TINY_PNG)
        r_role = cf.portal_check_logo_src("files/report_logo.png", playbook_dir=pb_dir, role_path=role_dir)
        self.assertTrue(r_role["valid"], r_role)
        self.assertEqual(r_role["path"], role_logo)

        # 3. Repo root files/<name> when absent from both playbook_dir and role_path/files
        os.unlink(role_logo)
        repo_files = os.path.join(self.tmp, "files")
        os.makedirs(repo_files)
        repo_logo = os.path.join(repo_files, "report_logo.png")
        with open(repo_logo, "wb") as fh:
            fh.write(TINY_PNG)
        r_repo = cf.portal_check_logo_src("files/report_logo.png", playbook_dir=pb_dir, role_path=role_dir)
        self.assertTrue(r_repo["valid"], r_repo)
        self.assertEqual(r_repo["path"], repo_logo)

        # 4. Absent on controller, but deployed on host at portal_logo -> preflight SA-PORTAL-11 passes
        os.unlink(repo_logo)
        host_logo = os.path.join(self.tmp, "logo.png")
        with open(host_logo, "wb") as fh:
            fh.write(TINY_PNG)
        c11 = pre._check_logo("files/report_logo.png", logo_dest_path=host_logo, search_dirs=[pb_dir, role_dir])
        self.assertEqual(c11["status"], "pass")
        self.assertTrue(c11["used_host_logo"])

        # 5. Absent on both controller and host -> fail
        os.unlink(host_logo)
        c11_miss = pre._check_logo("files/report_logo.png", logo_dest_path=host_logo, search_dirs=[pb_dir, role_dir])
        self.assertEqual(c11_miss["status"], "fail")
        self.assertTrue(c11_miss["blocking"])

    def test_unreadable_host_logo_returns_sa_portal_11_fail_with_cause_no_crash(self):
        host_logo = os.path.join(self.tmp, "restricted_logo.png")
        with open(host_logo, "wb") as fh:
            fh.write(TINY_PNG)

        # 1. Real 0000 mode when non-root
        if os.geteuid() != 0:
            os.chmod(host_logo, 0o000)
            try:
                c11 = pre._check_logo("files/report_logo.png", logo_dest_path=host_logo)
                self.assertEqual(c11["code"], "SA-PORTAL-11")
                self.assertEqual(c11["status"], "fail")
                self.assertTrue(c11["blocking"])
                self.assertIn("PermissionError", c11["cause"])
            finally:
                os.chmod(host_logo, 0o600)

        # 2. Deterministic OSError on open() (works even under root)
        orig_open = pre.open if hasattr(pre, "open") else None
        import builtins
        real_open = builtins.open

        def deny_open(p, *a, **kw):
            if os.path.abspath(str(p)) == os.path.abspath(host_logo):
                raise PermissionError(13, "Permission denied", p)
            return real_open(p, *a, **kw)

        pre.open = deny_open
        try:
            c11_open = pre._check_logo("files/report_logo.png", logo_dest_path=host_logo)
        finally:
            if orig_open is None:
                delattr(pre, "open")
            else:
                pre.open = orig_open
        self.assertEqual(c11_open["code"], "SA-PORTAL-11")
        self.assertEqual(c11_open["status"], "fail")
        self.assertTrue(c11_open["blocking"])
        self.assertIn("Permission denied", c11_open["cause"])

        # 3. Deterministic OSError on os.path.getsize()
        orig_getsize = pre.os.path.getsize
        pre.os.path.getsize = lambda p: (_ for _ in ()).throw(OSError(13, "Permission denied", p)) if p == host_logo else orig_getsize(p)
        try:
            c11_stat = pre._validate_logo_file(host_logo, used_host_logo=True)
        finally:
            pre.os.path.getsize = orig_getsize
        self.assertEqual(c11_stat["code"], "SA-PORTAL-11")
        self.assertEqual(c11_stat["status"], "fail")
        self.assertTrue(c11_stat["blocking"])
        self.assertIn("Permission denied", c11_stat["cause"])

        # Verify report formatter renders SA-PORTAL-11 failure with Cause cleanly (<=100 cols)
        rep = cf.portal_build_report(
            meta={"host": "stig01.corp.example.mil", "run_id": "20261129-071500"},
            checks=[c11_open],
            proxy_info={"mode": "auto", "way": "C", "used": "C hand-paste"},
        )
        txt = cf.portal_format_job_output(rep)
        self.assertIn("SA-PORTAL-11:", txt)
        self.assertIn("Cause:", txt)
        for ln in txt.splitlines():
            self.assertLessEqual(len(ln), 100, ln)


class _MockLdapServer(object):
    """Minimal in-process TLS LDAPv3 server for testing _stdlib_connect without ldap3."""

    def __init__(self, cert_file, key_file, accept_pw="GoodPass123!", duplicate_group=False):
        self.cert_file = cert_file
        self.key_file = key_file
        self.accept_pw = accept_pw
        self.duplicate_group = duplicate_group
        self.bind_attempts = 0
        self._stop = False
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(4)
        self.port = self._sock.getsockname()[1]
        self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop:
            try:
                self._sock.settimeout(0.2)
                raw, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn = self._ctx.wrap_socket(raw, server_side=True)
            except Exception:
                raw.close()
                continue
            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _handle_client(self, conn):
        try:
            while not self._stop:
                try:
                    raw = ldapc._ber_read_msg(conn)
                except Exception:
                    break
                top = ldapc._ber_decode_children(raw)
                if not top:
                    break
                seq = ldapc._ber_decode_children(top[0][1])
                mid = ldapc._ber_decode_int(seq[0][1])
                op_tag, op_val = seq[1]
                if op_tag == 0x60:  # BindRequest
                    self.bind_attempts += 1
                    items = ldapc._ber_decode_children(op_val)
                    pw = items[2][1].decode("utf-8", "replace") if len(items) > 2 else ""
                    code = 0 if pw == self.accept_pw else 49
                    diag = "" if code == 0 else "80090308: LdapErr: DSID-0C09044E, invalidCredentials"
                    resp = ldapc._ber_tlv(0x61, ldapc._ber_int(code, tag=0x0A) + ldapc._ber_str("") + ldapc._ber_str(diag))
                    conn.sendall(ldapc._ber_seq([ldapc._ber_int(mid), resp]))
                elif op_tag == 0x63:  # SearchRequest
                    items = ldapc._ber_decode_children(op_val)
                    base = items[0][1].decode("utf-8", "replace") if items else ""
                    flt_tag, flt_val = items[6]
                    if base == "" and flt_tag == 0x87:  # RootDSE
                        attr_seq = ldapc._ber_seq([
                            ldapc._ber_seq([ldapc._ber_str("defaultNamingContext"), ldapc._ber_tlv(0x31, ldapc._ber_str("DC=corp,DC=example,DC=mil"))])
                        ])
                        conn.sendall(ldapc._ber_seq([ldapc._ber_int(mid), ldapc._ber_tlv(0x64, ldapc._ber_str("") + attr_seq)]))
                    elif flt_tag == 0xA0 and b"memberOf" in flt_val:  # Members
                        attr_seq = ldapc._ber_seq([
                            ldapc._ber_seq([ldapc._ber_str("sAMAccountName"), ldapc._ber_tlv(0x31, ldapc._ber_str("1234567890.civ"))])
                        ])
                        conn.sendall(ldapc._ber_seq([ldapc._ber_int(mid), ldapc._ber_tlv(0x64, ldapc._ber_str("CN=User1,DC=corp,DC=example,DC=mil") + attr_seq)]))
                    else:  # Group search
                        dns = ["CN=Portal-Admins,OU=Sec,DC=corp,DC=example,DC=mil"]
                        if self.duplicate_group:
                            dns.append("CN=Portal-Admins,OU=Other,DC=corp,DC=example,DC=mil")
                        for dn in dns:
                            attr_seq = ldapc._ber_seq([
                                ldapc._ber_seq([ldapc._ber_str("distinguishedName"), ldapc._ber_tlv(0x31, ldapc._ber_str(dn))]),
                                ldapc._ber_seq([ldapc._ber_str("cn"), ldapc._ber_tlv(0x31, ldapc._ber_str("Portal-Admins"))]),
                            ])
                            conn.sendall(ldapc._ber_seq([ldapc._ber_int(mid), ldapc._ber_tlv(0x64, ldapc._ber_str(dn) + attr_seq)]))
                    done = ldapc._ber_tlv(0x65, ldapc._ber_int(0, tag=0x0A) + ldapc._ber_str("") + ldapc._ber_str(""))
                    conn.sendall(ldapc._ber_seq([ldapc._ber_int(mid), done]))
                elif op_tag == 0x42:  # Unbind
                    break
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def close(self):
        self._stop = True
        try:
            self._sock.close()
        except Exception:
            pass


class LdapNoLdap3Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa-ldap-1441-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_untestable_warns_and_container_probe_passes(self):
        # Without ldap3 and without running container -> warn (never blocking fail!)
        orig_ldap3 = ldapc.sl.ldap3
        ldapc.sl.ldap3 = None
        try:
            res_warn = ldapc.probe_ldap(
                {
                    "groups": ["Portal-Admins"],
                    "servers": [{"fqdn": "dc01.corp.example.mil", "address": "127.0.0.1"}],
                    "domain": "corp.example.mil",
                    "user": "svc_ldap@corp.example.mil",
                    "password": "SecretPassword99!",
                    "ports": {"ldaps": 1, "ldap": 1},
                    "timeout": 1,
                },
                container_probe_fn=lambda p: None,
            )
            self.assertEqual(res_warn["status"], "warn")
            self.assertFalse(res_warn["blocking"])
            self.assertIn("could not be tested", res_warn["what"])
            self.assertNotIn("SecretPassword99!", res_warn["cause"])

            # With running portal container probe returning pass -> pass
            res_cont = ldapc.probe_ldap(
                {
                    "groups": ["Portal-Admins"],
                    "servers": [{"fqdn": "dc01.corp.example.mil"}],
                    "domain": "corp.example.mil",
                    "user": "svc_ldap@corp.example.mil",
                    "password": "SecretPassword99!",
                },
                container_probe_fn=lambda p: {
                    "code": "SA-PORTAL-28", "phase": "before", "status": "pass", "blocking": True,
                    "observed": "bound dc01.corp.example.mil:636 via site-portal-app; 1/1 groups unique",
                    "stripped_groups": ["Portal-Admins"], "resolved": {"Portal-Admins": {"dn": "CN=Portal-Admins", "enabled_members": 3}},
                },
            )
            self.assertEqual(res_cont["status"], "pass")
            self.assertIn("site-portal-app", res_cont["observed"])
        finally:
            ldapc.sl.ldap3 = orig_ldap3

    def test_stdlib_ldaps_pass_lockout_safe_refusal_and_dup_group(self):
        if not shutil.which("openssl"):
            self.skipTest("openssl not available")
        key = os.path.join(self.tmp, "dc.key")
        cert = os.path.join(self.tmp, "dc.pem")
        subprocess.check_call([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", key, "-out", cert, "-days", "5",
            "-subj", "/CN=dc01.corp.example.mil",
            "-addext", "subjectAltName=DNS:dc01.corp.example.mil,DNS:localhost,IP:127.0.0.1",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        srv = _MockLdapServer(cert, key, accept_pw="GoodPass123!")
        self.addCleanup(srv.close)

        orig_ldap3 = ldapc.sl.ldap3
        ldapc.sl.ldap3 = None
        try:
            # 1. Pass with pure-stdlib LDAPS client
            res_ok = ldapc.probe_ldap(
                {
                    "groups": [r"CORP\Portal-Admins"],
                    "servers": [{"fqdn": "dc01.corp.example.mil", "address": "127.0.0.1"}],
                    "domain": "corp.example.mil",
                    "user": "svc_ldap@corp.example.mil",
                    "password": "GoodPass123!",
                    "ca_file": cert,
                    "ports": {"ldaps": srv.port, "ldap": 389},
                    "timeout": 3,
                },
                container_probe_fn=lambda p: None,
            )
            self.assertEqual(res_ok["status"], "pass", res_ok)
            self.assertEqual(res_ok["resolved"][r"CORP\Portal-Admins"]["enabled_members"], 1)

            # 2. Bad password -> lockout-safe single attempt across 2 DCs, blocking fail
            srv.bind_attempts = 0
            res_bad = ldapc.probe_ldap(
                {
                    "groups": ["Portal-Admins"],
                    "servers": [{"fqdn": "dc01.corp.example.mil", "address": "127.0.0.1"}, {"fqdn": "dc02.corp.example.mil", "address": "127.0.0.1"}],
                    "domain": "corp.example.mil",
                    "user": "svc_ldap@corp.example.mil",
                    "password": "WrongSecretPassword!",
                    "ca_file": cert,
                    "ports": {"ldaps": srv.port, "ldap": 389},
                    "timeout": 3,
                },
                container_probe_fn=lambda p: None,
            )
            self.assertEqual(res_bad["status"], "fail")
            self.assertTrue(res_bad["blocking"])
            self.assertEqual(srv.bind_attempts, 1)
            self.assertNotIn("WrongSecretPassword!", res_bad["cause"])
        finally:
            ldapc.sl.ldap3 = orig_ldap3


class EndToEndFieldBugReproductionTests(unittest.TestCase):
    def test_exact_field_bug_7_failures_now_passes_with_warnings(self):
        ap = shutil.which("ansible-playbook")
        if not ap:
            self.skipTest("ansible-playbook not on PATH")

        tmp = tempfile.mkdtemp(prefix="sa-e2e-1441-")
        self.addCleanup(shutil.rmtree, tmp, True)
        bindir = os.path.join(tmp, "bin")
        os.makedirs(bindir)
        etc_portal = os.path.join(tmp, "etc-portal")
        os.makedirs(etc_portal)
        reports_dir = os.path.join(tmp, "reports")
        os.makedirs(reports_dir)
        logdir = os.path.join(tmp, "logs")
        os.makedirs(logdir)

        # Deployed host logo exists at /etc/site-portal/logo.png; relative portal_logo_src absent on controller
        host_logo = os.path.join(etc_portal, "logo.png")
        with open(host_logo, "wb") as fh:
            fh.write(TINY_PNG)

        # Single-file bind-mounted STIG Manager nginx.conf with hand-made /portal/ location
        nginx_dir = os.path.join(tmp, "stigman-nginx")
        os.makedirs(nginx_dir)
        nginx_conf = os.path.join(nginx_dir, "nginx.conf")
        with open(nginx_conf, "w", encoding="utf-8") as fh:
            fh.write(
                "http {\n"
                "    include /etc/nginx/conf.d/*.conf;\n"
                "    server {\n"
                "        listen 443 ssl;\n"
                "        location /portal/ {\n"
                "            proxy_pass http://site-portal-app:8080/;\n"
                "        }\n"
                "        location / {\n"
                "            proxy_pass http://stigman:54000;\n"
                "        }\n"
                "    }\n"
                "}\n"
            )
        nginx_dump = (
            "# configuration file /etc/nginx/nginx.conf:\n"
            "http {\n"
            "    ssl_client_certificate /etc/nginx/ca.pem;\n"
            "    ssl_verify_client on;\n"
            "    server {\n"
            "        listen 443 ssl;\n"
            "        location /portal/ { proxy_pass http://site-portal-app:8080/; }\n"
            "        location / { proxy_pass http://stigman:54000; }\n"
            "    }\n"
            "}\n"
        )

        # Mock local AAP /me/ endpoint + CA trust bundle
        ca_key = os.path.join(tmp, "aap.key")
        ca_cert = os.path.join(tmp, "aap.pem")
        subprocess.check_call([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", ca_key, "-out", ca_cert, "-days", "5",
            "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        class _AapHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/api/controller/v2/me/":
                    body = json.dumps({"results": [{"username": "svc_site_portal"}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, fmt, *args):
                pass

        httpd = http.server.HTTPServer(("127.0.0.1", 0), _AapHandler)
        srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        srv_ctx.load_cert_chain(certfile=ca_cert, keyfile=ca_key)
        httpd.socket = srv_ctx.wrap_socket(httpd.socket, server_side=True)
        aap_port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        # Mock podman, systemctl, loginctl, ss
        # - portal_image exists, docker.io/library/nginx:stable does NOT exist (SA-PORTAL-04)
        # - port 443 busy by stigman-nginx (SA-PORTAL-24)
        # - stigman-nginx has single-file bind mount ONLY (SA-PORTAL-16)
        # - site-portal-app not active yet -> SA-PORTAL-28 runs in host/EE (no ldap3) -> warns cleanly
        ps_json = json.dumps([{"Names": ["stigman-nginx"], "Image": "nginx:stable", "Ports": [{"host_port": 443}]}])
        insp_json = json.dumps([{"Mounts": [{"Source": nginx_conf, "Destination": "/etc/nginx/nginx.conf"}]}])
        net_json = json.dumps([{"dns_enabled": True, "subnets": [{"gateway": "192.0.2.1"}]}])

        pod = os.path.join(bindir, "podman")
        with open(pod, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "a = sys.argv[1:]\n"
                "if a[:2] == ['version', '--format']: print('4.9.4'); sys.exit(0)\n"
                "if a[:2] == ['image', 'exists']:\n"
                "    sys.exit(1 if 'nginx' in (a[2] if len(a) > 2 else '') else 0)\n"
                "if a[:2] == ['ps', '--format']: print(%r); sys.exit(0)\n"
                "if a[:2] == ['inspect', '-f']: print('false'); sys.exit(1)\n"
                "if a[:1] == ['inspect']: print(%r); sys.exit(0)\n"
                "if a[:2] == ['network', 'inspect']: print(%r); sys.exit(0)\n"
                "if a == ['exec', 'stigman-nginx', 'nginx', '-t']: sys.exit(0)\n"
                "if a == ['exec', 'stigman-nginx', 'nginx', '-T']: print(%r); sys.exit(0)\n"
                "sys.exit(1)\n" % (ps_json, insp_json, net_json, nginx_dump)
            )
        with open(os.path.join(bindir, "systemctl"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\ncase \"$*\" in *is-system-running*) echo running; exit 0;; *) echo inactive; exit 3;; esac\n")
        with open(os.path.join(bindir, "loginctl"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho yes; exit 0\n")
        with open(os.path.join(bindir, "ss"), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho 'LISTEN 0 128 0.0.0.0:443 0.0.0.0:* users:((\"podman\",pid=99,fd=3))'\n")
        for n in ("podman", "systemctl", "loginctl", "ss"):
            os.chmod(os.path.join(bindir, n), 0o755)

        inv = os.path.join(tmp, "inv.yml")
        with open(inv, "w", encoding="utf-8") as fh:
            fh.write("all:\n  hosts:\n    localhost:\n      ansible_connection: local\n")

        # Hide ldap3 if installed in venv so we truly reproduce missing ldap3 in EE
        noldap_dir = os.path.join(tmp, "noldap")
        os.makedirs(noldap_dir)
        with open(os.path.join(noldap_dir, "ldap3.py"), "w", encoding="utf-8") as fh:
            fh.write("raise ImportError('No module named ldap3')\n")

        home_dir = os.path.join(tmp, "home")
        os.makedirs(os.path.join(home_dir, ".config", "containers", "systemd"))
        env = dict(
            os.environ,
            HOME=home_dir,
            PATH=bindir + ":" + os.environ.get("PATH", ""),
            PYTHONPATH=noldap_dir + (":" + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""),
            ANSIBLE_NOCOLOR="1",
            ANSIBLE_LOCAL_TEMP=os.path.join(tmp, "ans_loc"),
            ANSIBLE_REMOTE_TEMP=os.path.join(tmp, "ans_rem"),
        )
        evars = {
            "target": "localhost",
            "ansible_become": False,
            "ansible_user_dir": home_dir,
            "portal_scope": "user",
            "portal_inventory": "site-inv",
            "portal_image": "localhost/site-portal:1.144.1",
            "portal_nginx_image": "docker.io/library/nginx:stable",
            "portal_network": "stigman-net",
            "portal_config_dir": etc_portal,
            "portal_reports_dir": reports_dir,
            "portal_backup_dir": os.path.join(tmp, "bak"),
            "portal_logo_src": "files/report_logo.png",
            "portal_logo": host_logo,
            "portal_cert_file": "",
            "portal_key_file": "",
            "portal_ca_file": "",
            "portal_trust_host_cas": False,
            "portal_aap_url": "https://127.0.0.1:%d" % aap_port,
            "portal_aap_token": "tok_placeholder_12345",
            "portal_aap_validate_certs": False,
            "portal_admin_groups": ["Portal-Admins"],
            "portal_ldap_server": "127.0.0.1",
            "portal_ldap_domain": "corp.example.mil",
            "portal_ldap_ports": {"ldaps": 1, "ldap": 1},
            "portal_ldap_timeout": 1,
            "MICROSOFT_AD_LDAP_USERNAME": "svc_ldap@corp.example.mil",
            "MICROSOFT_AD_LDAP_PASSWORD": "SecretFieldPassword99!",
            "portal_report_dest": os.path.join(logdir, "out.html"),
        }
        r = subprocess.run(
            [ap, "-i", inv, "playbooks/site_portal_check.yml", "-e", json.dumps(evars)],
            cwd=REPO, env=env, capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stdout + "\n" + r.stderr)
        self.assertIn("changed=0", r.stdout)
        self.assertIn("FAILURES (0)", r.stdout)
        self.assertIn("WARNINGS (2)", r.stdout)
        self.assertIn("SA-PORTAL-49:", r.stdout)
        self.assertIn("SA-PORTAL-28:", r.stdout)
        self.assertIn("existing /portal/ kept", r.stdout)
        self.assertIn("PASS WITH WARNINGS", r.stdout)
        self.assertNotIn("SecretFieldPassword99!", r.stdout)
        txts = [f for f in os.listdir(logdir) if f.endswith(".txt")]
        self.assertEqual(len(txts), 1, logdir)
        with open(os.path.join(logdir, txts[0]), encoding="utf-8") as fh:
            txt = fh.read()
        for ln in txt.splitlines():
            self.assertLessEqual(len(ln), 100, ln)


class ProbeAfterAndAuditorWarningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa-probe48-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _start_server(self, responses):
        seen = []

        class _H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("X-SSL-Client-Verify"), self.headers.get("X-SSL-Client-S-DN")))
                code = responses.get(self.path, 404)
                self.send_response(code)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), _H)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1], seen

    def _run_probe_exec(self, settings, params):
        settings_path = os.path.join(self.tmp, "settings.json")
        with open(settings_path, "w", encoding="utf-8") as fh:
            json.dump(settings, fh)
        env = dict(os.environ, PORTAL_SETTINGS=settings_path)
        env.pop("PORTAL_LISTEN", None)
        env.pop("PORTAL_PATH", None)
        captured = {}
        orig_run = ng._run

        def fake_run(cmd, timeout=15):
            captured["cmd"] = list(cmd)
            # Execute the exact shell + python3 command generated for podman exec (cmd[3:])
            p = subprocess.run(cmd[3:], env=env, capture_output=True, text=True, timeout=timeout)
            return p.returncode, p.stdout, p.stderr

        try:
            ng._run = fake_run
            res = ng._do_probe_after(params)
        finally:
            ng._run = orig_run
        return res, captured["cmd"], env

    def test_sa_portal_48_executes_probe_against_live_http_server(self):
        # 1. Wall ON, non-default listen port from PORTAL_SETTINGS -> PASS
        port, seen = self._start_server({
            "/static/portal.css": 200,
            "/reports/": 200,
            "/wall": 200,
        })
        base_params = {
            "public_url": "", "ca_file": "", "timeout": 5, "way_used": "A",
            "portal_path": "/portal/", "check_wall": True, "check_stigman": False,
            "baseline_url": "", "baseline_status": 0, "app_container": "site-portal-app",
        }
        res, cmd, env = self._run_probe_exec({"PORTAL_LISTEN": "127.0.0.1:%d" % port, "PORTAL_PATH": "/portal/"}, base_params)
        c48 = next(c for c in res["checks"] if c["code"] == "SA-PORTAL-48")
        self.assertEqual(c48["status"], "pass", c48)
        self.assertEqual(c48["observed"], "/static/portal.css=200,/reports/=200,/wall=200")
        self.assertEqual([p for p, _, _ in seen], ["/static/portal.css", "/reports/", "/wall"])
        for _, vfy, dn in seen:
            self.assertEqual(vfy, "SUCCESS")
            self.assertIn("CN=", dn)

        # Also execute the generated script directly via python3 -c to guard against any syntax issue
        direct = subprocess.run([sys.executable, "-c", cmd[-1]], env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(direct.returncode, 0, direct.stderr)
        self.assertEqual(direct.stdout.strip(), "/static/portal.css=200,/reports/=200,/wall=200")

        # 2. Wall OFF -> /wall is NOT probed even if server would fail it
        port2, seen2 = self._start_server({
            "/static/portal.css": 200,
            "/reports/": 200,
            "/wall": 500,
        })
        params_nowall = dict(base_params, check_wall=False)
        res2, _, _ = self._run_probe_exec({"PORTAL_LISTEN": "0.0.0.0:%d" % port2}, params_nowall)
        c48_2 = next(c for c in res2["checks"] if c["code"] == "SA-PORTAL-48")
        self.assertEqual(c48_2["status"], "pass", c48_2)
        self.assertEqual(c48_2["observed"], "/static/portal.css=200,/reports/=200")
        self.assertNotIn("/wall", [p for p, _, _ in seen2])

        # 3. Server serves under PORTAL_PATH prefix read from settings.json -> PASS
        port3, seen3 = self._start_server({
            "/ops/static/portal.css": 200,
            "/ops/reports/": 200,
            "/ops/wall": 200,
        })
        res3, _, _ = self._run_probe_exec({"PORTAL_LISTEN": "127.0.0.1:%d" % port3, "PORTAL_PATH": "/ops/"}, base_params)
        c48_3 = next(c for c in res3["checks"] if c["code"] == "SA-PORTAL-48")
        self.assertEqual(c48_3["status"], "pass", c48_3)
        self.assertIn("/ops/wall", [p for p, _, _ in seen3])

        # 4. Failing endpoint keeps clear Cause (no SyntaxError)
        port4, _ = self._start_server({
            "/static/portal.css": 200,
            "/reports/": 500,
            "/wall": 200,
        })
        res4, _, _ = self._run_probe_exec({"PORTAL_LISTEN": "127.0.0.1:%d" % port4}, base_params)
        c48_4 = next(c for c in res4["checks"] if c["code"] == "SA-PORTAL-48")
        self.assertEqual(c48_4["status"], "fail", c48_4)
        self.assertIn("/reports/=500", c48_4["cause"])
        self.assertNotIn("SyntaxError", c48_4["cause"])

        # 5. Unreachable port keeps clear Cause (no SyntaxError)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
        sock.close()
        res5, _, _ = self._run_probe_exec({"PORTAL_LISTEN": "127.0.0.1:%d" % closed_port}, base_params)
        c48_5 = next(c for c in res5["checks"] if c["code"] == "SA-PORTAL-48")
        self.assertEqual(c48_5["status"], "fail", c48_5)
        self.assertIn(str(closed_port), c48_5["cause"])
        self.assertNotIn("SyntaxError", c48_5["cause"])

    def test_sa_portal_46_is_warning_never_blocking(self):
        # Verify check_after.yml emits SA-PORTAL-46 as status 'warn' (never 'fail')
        with open(os.path.join(REPO, "roles", "site_portal_stack", "tasks", "check_after.yml"), encoding="utf-8") as fh:
            after_yml = fh.read()
        self.assertIn("'code': 'SA-PORTAL-46', 'phase': 'after', 'status': 'warn', 'blocking': false", after_yml)
        self.assertNotIn("'code': 'SA-PORTAL-46', 'phase': 'after', 'status': 'fail'", after_yml)

        # Even if a caller passes SA-PORTAL-46 as fail/blocking=True, classifier + report keep it warn & non-blocking
        for check_only in (False, True):
            rep = cf.portal_build_report(
                meta={"host": "stig01.corp.example.mil", "run_id": "20261129-110000",
                      "public_url": "https://stig01.corp.example.mil/portal/", "check_only": check_only},
                checks=[
                    {"code": "SA-PORTAL-46", "phase": "after", "status": "fail", "blocking": True,
                     "what": "Portal AAP account lacks Auditor role",
                     "fix": "grant Organization Auditor to svc_site_portal",
                     "cause": "auditor=[] system_auditor=false"},
                ],
                proxy_info={"mode": "auto", "way": "C", "existing_kept": True},
            )
            self.assertEqual(rep["result_status"], "WARN", (check_only, rep["result_line"]))
            self.assertEqual(rep["failures"], [])
            self.assertEqual(rep["blocking_failures"], [])
            self.assertEqual(len(rep["warnings"]), 1)
            self.assertEqual(rep["warnings"][0]["code"], "SA-PORTAL-46")
            self.assertEqual(rep["warnings"][0]["status"], "warn")
            self.assertFalse(rep["warnings"][0]["blocking"])

    def test_sa_portal_28_container_probe_executes_with_python3(self):
        """SA-PORTAL-28 container probe script compiles & runs cleanly under python3 (no SyntaxError),
        searches effective USER bases for group members, and keeps domain-wide card uniqueness on legacy base."""
        stub_dir = os.path.join(self.tmp, "stub_app")
        os.makedirs(stub_dir, exist_ok=True)
        # Stub site_ldap with a subtree-scoped fake directory: group in OU=Groups, users in OU=Standard & OU=Admins
        stub_site_ldap = """
import fnmatch, re
ldap3 = True
class _E(object):
    def __init__(self, dn, sam='', upn='', uac=512):
        self.distinguishedName = dn
        self.entry_dn = dn
        self.sAMAccountName = sam
        self.userPrincipalName = upn
        self.userAccountControl = uac

class _Conn(object):
    def __init__(self):
        self.entries = []
        self.result = {'result': 0, 'description': 'success', 'message': ''}
        self.response = []
        self.users = [
            ('CN=Standard User,OU=Standard,DC=corp,DC=example,DC=mil', '1111111111@mil', '1111111111.civ'),
            ('CN=Admin User,OU=Admins,DC=corp,DC=example,DC=mil', '2222222222@mil', '2222222222.ctr'),
            ('CN=Dup User,OU=Other,DC=corp,DC=example,DC=mil', '1111111111@mil', '1111111111.ctr'),
            ('CN=Piv Exact,OU=Standard,DC=corp,DC=example,DC=mil', '3333333333123456@mil', 'pivuser'),
            ('CN=Piv Near,OU=Admins,DC=corp,DC=example,DC=mil', '3333333333.adm@mil', 'pivuser.adm'),
            ('CN=Sole Near,OU=Standard,DC=corp,DC=example,DC=mil', '4444444444123@mil', 'solenear'),
        ]
        self.grp = 'CN=SITEA-Approvers,OU=Groups,DC=corp,DC=example,DC=mil'

    def search(self, sb, flt, search_scope='SUBTREE', attributes=None):
        sbl = str(sb or '').lower()
        self.entries = []
        self.response = []
        self.result = {'result': 0, 'description': 'success', 'message': ''}
        if search_scope == 'BASE' and flt == '(objectClass=*)':
            ok = sbl in ('ou=standard,dc=corp,dc=example,dc=mil', 'ou=admins,dc=corp,dc=example,dc=mil', 'ou=empty,dc=corp,dc=example,dc=mil', 'ou=failcard,dc=corp,dc=example,dc=mil', 'ou=groups,dc=corp,dc=example,dc=mil', 'dc=corp,dc=example,dc=mil')
            self.entries = [_E(sb)] if ok else []
            if not ok:
                self.result = {'result': 32, 'description': 'noSuchObject', 'message': 'not found'}
            return bool(self.entries)
        if '(objectClass=group)' in flt:
            self.entries = [_E(self.grp)] if self.grp.lower().endswith(sbl) else []
            return bool(self.entries)
        if 'memberOf:' in flt:
            self.entries = [_E(dn, sam, upn) for dn, upn, sam in self.users[:3] if dn.lower().endswith(sbl)]
            return bool(self.entries)
        if 'objectCategory=person' in flt and '(|' in flt:
            if sbl == 'ou=failcard,dc=corp,dc=example,dc=mil':
                self.result = {'result': 50, 'description': 'insufficientAccessRights', 'message': 'Access denied on FailCard'}
                return False
            terms = re.findall(r'\\((\\w+)=([^()]*)\\)', flt.split('(|', 1)[1])
            for dn, upn, sam in self.users:
                if not dn.lower().endswith(sbl):
                    continue
                vals = {'userPrincipalName': upn, 'sAMAccountName': sam}
                if any(fnmatch.fnmatchcase(vals.get(attr, '').lower(), pat.lower()) for attr, pat in terms):
                    self.entries.append(_E(dn, sam, upn))
            return bool(self.entries)
        return bool(self.entries)

    def unbind(self):
        return True

def connect(fqdn, addr, port, how, user, pw, timeout, validate, ca):
    return _Conn(), 1, ''

def short_err(e):
    return str(e)
"""
        with open(os.path.join(stub_dir, "site_ldap.py"), "w", encoding="utf-8") as fh:
            fh.write(stub_site_ldap)

        env = dict(os.environ)
        py_path = [stub_dir, os.path.join(REPO, "plugins", "module_utils")]
        if env.get("PYTHONPATH"):
            py_path.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(py_path)

        captured = {}
        orig_run_cmd = ldapc._run_cmd

        def fake_run_cmd(cmd, timeout=10, stdin_text=None):
            if cmd[:2] == ["podman", "inspect"]:
                return 0, "true\n", ""
            captured["cmd"] = list(cmd)
            captured["stdin"] = stdin_text
            # Execute the exact /bin/sh -c ... python3 -c "$1" probe command (cmd[4:])
            p = subprocess.run(cmd[4:], input=stdin_text, env=env, capture_output=True, text=True, timeout=timeout)
            return p.returncode, p.stdout, p.stderr

        ou_grp = "OU=Groups,DC=corp,DC=example,DC=mil"
        ou_std = "OU=Standard,DC=corp,DC=example,DC=mil"
        ou_adm = "OU=Admins,DC=corp,DC=example,DC=mil"
        try:
            ldapc._run_cmd = fake_run_cmd
            # 1. Separate group_base & user_base -> group found in OU=Groups, 2 members found in user OUs (NOT 0!)
            res = ldapc._probe_via_container({
                "groups": ["SITEA-Approvers"],
                "servers": [{"fqdn": "dc01.corp.example.mil"}],
                "domain": "corp.example.mil",
                "group_base": ou_grp,
                "user_base": [ou_std, ou_adm],
                "card_test_cn": "USER.STANDARD.A.1111111111",
                "user": "svc", "password": "pw",
                "app_container": "site-portal-app",
            })
            self.assertIsNotNone(res)
            self.assertEqual(res["status"], "pass", res)
            self.assertEqual(res["resolved"]["SITEA-Approvers"]["enabled_members"], 2)
            self.assertEqual(res["group_bases"], [ou_grp])
            self.assertEqual(res["user_bases"], [ou_std, ou_adm])
            self.assertEqual(len(res["card_tested"]["dns"]), 1)

            # Also run the generated script directly via python3 -c to prove syntax & execution
            direct = subprocess.run(
                [sys.executable, "-c", captured["cmd"][-1]],
                input=captured["stdin"], env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(direct.returncode, 0, direct.stderr)
            self.assertNotIn("SyntaxError", direct.stderr)
            parsed = json.loads(direct.stdout.strip())
            self.assertTrue(parsed["connected"])
            self.assertEqual(parsed["resolved"]["SITEA-Approvers"]["enabled_members"], 2)

            # 2. Legacy base=OU=Groups (no user_base/group_base): memberOf stays strictly under OU=Groups (0 members,
            #    no widening), while usr_bases stays domain root -> catches duplicate card account!
            res_leg = ldapc._probe_via_container({
                "groups": ["SITEA-Approvers"],
                "servers": [{"fqdn": "dc01.corp.example.mil"}],
                "domain": "corp.example.mil",
                "base": ou_grp,
                "user_base": "",
                "group_base": "",
                "card_test_cn": "USER.STANDARD.A.1111111111",
                "user": "svc", "password": "pw",
                "app_container": "site-portal-app",
            })
            self.assertIsNotNone(res_leg)
            self.assertEqual(res_leg["status"], "fail", res_leg)
            self.assertIn("matched 2 accounts", res_leg["cause"])
            self.assertEqual(res_leg["user_bases"], ["DC=corp,DC=example,DC=mil"])
            self.assertEqual(res_leg["member_bases"], [ou_grp])
            self.assertEqual(res_leg["resolved"]["SITEA-Approvers"]["enabled_members"], 0)

            # 3. Early-exit branch (if not sl.ldap3 or not srvs:) executes cleanly with no SyntaxError
            early = subprocess.run(
                [sys.executable, "-c", ldapc._build_container_probe_script()],
                input=json.dumps({"groups": ["SITEA-Approvers"], "servers": [], "domain": ""}),
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(early.returncode, 0, early.stderr)
            self.assertEqual(json.loads(early.stdout.strip())["servers"], [])

            # 4. P2 #1 (container probe): {digits6} wildcard near-match alongside exact match PASSES (not duplicate)
            digits6_rules = [{"attribute": "userPrincipalName", "match": "{edipi}{digits6}@mil"}]
            res_near_ok = ldapc._probe_via_container({
                "groups": ["SITEA-Approvers"],
                "servers": [{"fqdn": "dc01.corp.example.mil"}],
                "domain": "corp.example.mil",
                "group_base": ou_grp,
                "user_base": [ou_std, ou_adm],
                "card_test_cn": "PIV.EXACT.A.3333333333",
                "card_matches": digits6_rules,
                "user": "svc", "password": "pw",
                "app_container": "site-portal-app",
            })
            self.assertIsNotNone(res_near_ok)
            self.assertEqual(res_near_ok["status"], "pass", res_near_ok)
            self.assertEqual(res_near_ok["card_tested"]["dns"], ["CN=Piv Exact,OU=Standard,DC=corp,DC=example,DC=mil"])

            # 5. P2 #1 (container probe): {digits6} wildcard near-match as SOLE hit FAILS (never passes)
            res_near_sole = ldapc._probe_via_container({
                "groups": ["SITEA-Approvers"],
                "servers": [{"fqdn": "dc01.corp.example.mil"}],
                "domain": "corp.example.mil",
                "group_base": ou_grp,
                "user_base": [ou_std, ou_adm],
                "card_test_cn": "NEAR.SOLE.B.4444444444",
                "card_matches": digits6_rules,
                "user": "svc", "password": "pw",
                "app_container": "site-portal-app",
            })
            self.assertIsNotNone(res_near_sole)
            self.assertEqual(res_near_sole["status"], "fail", res_near_sole)
            self.assertIn("not found", res_near_sole["cause"])
            self.assertEqual(res_near_sole["card_tested"]["dns"], [])

            # 6. P2 #2 (container probe): failed subtree search (non-zero code) in second base FAILS with cause (never empty)
            ou_fail = "OU=FailCard,DC=corp,DC=example,DC=mil"
            res_sub_fail = ldapc._probe_via_container({
                "groups": ["SITEA-Approvers"],
                "servers": [{"fqdn": "dc01.corp.example.mil"}],
                "domain": "corp.example.mil",
                "group_base": ou_grp,
                "user_base": [ou_std, ou_fail],
                "card_test_cn": "PIV.EXACT.A.3333333333",
                "card_matches": digits6_rules,
                "user": "svc", "password": "pw",
                "app_container": "site-portal-app",
            })
            self.assertIsNotNone(res_sub_fail)
            self.assertEqual(res_sub_fail["status"], "fail", res_sub_fail)
            self.assertTrue(res_sub_fail["blocking"])
            self.assertIn("subtree search failed", res_sub_fail["cause"])
            self.assertIn(ou_fail, res_sub_fail["cause"])
            self.assertIn("insufficientAccessRights", res_sub_fail["cause"])

            # 7. Regression (container probe): match in OU 1 with OU 2 empty (real ldap3 returns False with result=0) PASSES
            ou_empty = "OU=Empty,DC=corp,DC=example,DC=mil"
            res_empty_ou2 = ldapc._probe_via_container({
                "groups": ["SITEA-Approvers"],
                "servers": [{"fqdn": "dc01.corp.example.mil"}],
                "domain": "corp.example.mil",
                "group_base": ou_grp,
                "user_base": [ou_std, ou_empty],
                "card_test_cn": "PIV.EXACT.A.3333333333",
                "card_matches": digits6_rules,
                "user": "svc", "password": "pw",
                "app_container": "site-portal-app",
            })
            self.assertIsNotNone(res_empty_ou2)
            self.assertEqual(res_empty_ou2["status"], "pass", res_empty_ou2)
            self.assertEqual(res_empty_ou2["card_tested"]["dns"], ["CN=Piv Exact,OU=Standard,DC=corp,DC=example,DC=mil"])
        finally:
            ldapc._run_cmd = orig_run_cmd


if __name__ == "__main__":
    unittest.main()
