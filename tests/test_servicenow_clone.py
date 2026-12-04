#!/usr/bin/env python3
"""Unit tests for ServiceNow PROD -> DEV clone-down (roles/servicenow_clone).

Covers all 15 security and data-safety gates:
- Item 1: Locked-down sudoers (no podman cp, no -u 0, no shell, exact inspect format, no systemctl on DB VMs)
          and host-written 0600 temp option file (O_EXCL, registered before write, cleanup failure raises error)
- Item 2: PROD grants strictly SELECT, SHOW VIEW, TRIGGER (flags LOCK TABLES, EVENT, PROCESS, GRANT OPTION, unescaped _)
- Item 3: Separate PROD/DEV DB admin credential types + PROD != DEV proof (container_id, @@hostname, server_uuid)
- Item 4: Workflow approval gate via real local fake AAP HTTP API (standalone refused, pending/denied refused, approved passes)
- Item 5: Structured JSON markers ({run_id, stage, attempt, status, outputs, finished_at}), delete-before-start, hash verification
- Item 6: Write-once DEV export (refused if sealed or after drop/restore started)
- Item 7: Full 5-field DEV target identity verification against preflight and != saved PROD
- Item 12: Strict positive allow-list for property SQL (rejects client commands, delimiter, multi-statement, other tables)
- Item 14: Safe SQL error extraction (error number/SQLSTATE only, no raw stderr/values) and 0600 error log file
- Item 15: Exact 3 runtime reset tables (refuses overlap with keep tables) and final verification failure on mismatch
- Plus identifier/run_id/keep-table validation, preflight, SHOW CREATE DATABASE, fingerprints, reports, docs SA-SNCL-01..25.

    python3 tests/test_servicenow_clone.py
"""
import gzip
import hashlib
import http.server
import io
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from unittest import mock

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "plugins", "module_utils"))
sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
sys.path.insert(0, os.path.join(REPO, "roles", "servicenow_clone", "library"))

import site_aap  # noqa: E402
import site_servicenow_clone_common as C  # noqa: E402
import servicenow_clone_filters as F  # noqa: E402

sys.modules["ansible.module_utils.site_aap"] = site_aap
sys.modules["ansible.module_utils.site_servicenow_clone_common"] = C
import site_servicenow_clone as M  # noqa: E402
import site_servicenow_clone_gate as G  # noqa: E402


class IdentifierValidationTests(unittest.TestCase):
    def test_valid_identifiers(self):
        for name in ("sys_properties", "servicenow_dev", "u_imp_saml_user_example", "table_01"):
            ok, val = C.validate_identifier(name)
            self.assertTrue(ok, name)
            self.assertEqual(val, name)

    def test_rejects_sql_suffix_and_bad_chars(self):
        for bad in (
            "",
            "   ",
            "idp_certificate.sql",
            "saml2_update1_properties.SQL",
            "sys_*",
            "../etc/passwd",
            "sys properties",
            "sys;DROP",
            "a" * 65,
        ):
            ok, reason = C.validate_identifier(bad)
            self.assertFalse(ok, "should reject %r" % bad)
            self.assertTrue(reason)

    def test_run_id_validation(self):
        self.assertTrue(C.validate_run_id("snclone-20261203-170000")[0])
        self.assertTrue(C.validate_run_id("run_01.test")[0])
        for bad in ("", "../escape", "a/b", "a\\b", "-leadingdash", "bad space", "x"):
            self.assertFalse(C.validate_run_id(bad)[0], "should reject %r" % bad)


class KeepTableResolutionTests(unittest.TestCase):
    def test_default_has_39_tables_with_saml_slot(self):
        self.assertEqual(len(C.DEFAULT_KEEP_TABLES), 39)
        self.assertEqual(C.DEFAULT_KEEP_TABLES[34], C.SAML_IMPORT_PLACEHOLDER)
        res = C.resolve_keep_tables(C.DEFAULT_KEEP_TABLES, "u_imp_saml_user_example")
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["tables"]), 39)
        self.assertEqual(res["tables"][34], "u_imp_saml_user_example")
        self.assertEqual(res["tables"][0], "sys_properties")
        self.assertEqual(res["tables"][-1], "mid_server")

    def test_empty_saml_import_table_refused_sa_sncl_06(self):
        res = C.resolve_keep_tables(C.DEFAULT_KEEP_TABLES, "")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "SA-SNCL-06")

    def test_sql_suffix_in_saml_table_refused_sa_sncl_06(self):
        res = C.resolve_keep_tables(C.DEFAULT_KEEP_TABLES, "u_imp_saml_user_example.sql")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "SA-SNCL-06")
        self.assertIn(".sql", res["error"])

    def test_sql_suffix_or_duplicate_in_keep_tables_refused_sa_sncl_07(self):
        bad_list = list(C.DEFAULT_KEEP_TABLES)
        bad_list[30] = "saml2_assertion_attribute.sql"
        res = C.resolve_keep_tables(bad_list, "u_imp_saml_user_example")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "SA-SNCL-07")

        dup_list = list(C.DEFAULT_KEEP_TABLES)
        dup_list[1] = "sys_properties"
        res2 = C.resolve_keep_tables(dup_list, "u_imp_saml_user_example")
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["code"], "SA-SNCL-07")
        self.assertIn("duplicate", res2["error"])


class PreflightAndIdentityTests(unittest.TestCase):
    def _base_payload(self):
        return {
            "prod": {
                "host": "sndb-prod01.corp.example.mil",
                "container": "mariadb",
                "db": "servicenow_prod",
                "container_running": True,
                "auth_ok": True,
                "db_exists": True,
                "version": "10.6.18-MariaDB",
                "sql_hostname": "prod-db-ctr",
                "server_uuid": "11111111-1111-1111-1111-111111111111",
                "container_id": "aaaa1111aaaa1111",
            },
            "dev": {
                "host": "sndb-dev01.corp.example.mil",
                "container": "mariadb",
                "db": "servicenow_dev",
                "container_running": True,
                "auth_ok": True,
                "db_exists": True,
                "version": "10.6.18-MariaDB",
                "sql_hostname": "dev-db-ctr",
                "server_uuid": "22222222-2222-2222-2222-222222222222",
                "container_id": "bbbb2222bbbb2222",
                "missing_keep_tables": [],
            },
            "keep_tables": list(C.DEFAULT_KEEP_TABLES),
            "saml_import_table": "u_imp_saml_user_example",
            "space": C.evaluate_space(50 * 1024**3, 10 * 1024**3, 1 * 1024**3, 1.3),
            "units": {"hosts_checked": 1, "missing_units": []},
            "saml_settings": {
                "issuer": "https://dev.corp.example.mil",
                "service_url": "https://dev.corp.example.mil/navpage.do",
                "audience": "https://dev.corp.example.mil",
                "prod_domain": "corp.example.mil",
            },
            "property_script_source": "/root/generate_sys_prop_updates.sh",
            "expected_mariadb_prefix": "10.6.",
            "require_mount": True,
            "mount_ok": True,
            "runtime_reset_tables": list(C.RUNTIME_RESET_TABLES),
        }

    def test_happy_path_preflight(self):
        res = F.snclone_evaluate_preflight(self._base_payload())
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["warnings"], [])
        self.assertEqual(len(res["keep_tables"]), 39)
        self.assertEqual(len(res["actions"]), 17)    # 1.157.0: + 02a / 08a snapshot DEV

    def test_non_10_6_mariadb_warns_not_fails(self):
        p = self._base_payload()
        p["prod"]["version"] = "11.8.9-MariaDB"
        res = F.snclone_evaluate_preflight(p)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["warnings"]), 1)
        self.assertIn("11.8.9-MariaDB", res["warnings"][0])

    def test_refuses_prod_equals_dev_alias_container_id_hostname_or_uuid(self):
        p = self._base_payload()
        # Different host alias strings, same container ID -> MUST fail!
        p["dev"]["container_id"] = p["prod"]["container_id"]
        res = F.snclone_evaluate_preflight(p)
        self.assertFalse(res["ok"])
        self.assertIn("SA-SNCL-01", [e["code"] for e in res["errors"]])

        p2 = self._base_payload()
        p2["dev"]["sql_hostname"] = p2["prod"]["sql_hostname"]
        res2 = F.snclone_evaluate_preflight(p2)
        self.assertFalse(res2["ok"])
        self.assertIn("SA-SNCL-01", [e["code"] for e in res2["errors"]])

        p3 = self._base_payload()
        p3["dev"]["server_uuid"] = p3["prod"]["server_uuid"]
        res3 = F.snclone_evaluate_preflight(p3)
        self.assertFalse(res3["ok"])
        self.assertIn("SA-SNCL-01", [e["code"] for e in res3["errors"]])

    def test_item7_verify_target_identity_checks_all_5_fields_and_prod_uuid(self):
        saved_prod = {
            "host": "sndb-prod01.corp.example.mil",
            "container": "mariadb",
            "db": "servicenow_prod",
            "container_id": "prod1111",
            "sql_hostname": "prod-ctr",
            "server_uuid": "1111-prod-uuid",
        }
        saved_dev = {
            "host": "sndb-dev01.corp.example.mil",
            "container": "mariadb",
            "db": "servicenow_dev",
            "container_id": "dev2222",
            "sql_hostname": "dev-ctr",
            "server_uuid": "2222-dev-uuid",
        }
        self.assertTrue(C.verify_target_identity(saved_dev, dict(saved_dev), saved_prod=saved_prod)["ok"])

        for field, bad_val in (
            ("host", "sndb-other01.corp.example.mil"),
            ("container_id", "replaced9999"),
            ("server_uuid", "9999-other-uuid"),
            ("sql_hostname", "other-ctr"),
            ("db", "servicenow_other"),
        ):
            mut = dict(saved_dev)
            mut[field] = bad_val
            chk = C.verify_target_identity(saved_dev, mut, saved_prod=saved_prod)
            self.assertFalse(chk["ok"], "changing %s must fail" % field)

        # Target server_uuid equals PROD's saved server_uuid -> refused
        prod_hit = dict(saved_dev)
        prod_hit["server_uuid"] = saved_prod["server_uuid"]
        chk_p = C.verify_target_identity(saved_dev, prod_hit, saved_prod=saved_prod)
        self.assertFalse(chk_p["ok"])
        self.assertTrue(any("server_uuid" in r for r in chk_p["reasons"]))

        # Gate2 G: Schema name comparison must be EXACT case (no case folding!)
        case_diff = dict(saved_dev, db="Servicenow_Dev")
        chk_case = C.verify_target_identity(saved_dev, case_diff, saved_prod=saved_prod)
        self.assertFalse(chk_case["ok"], "different schema case must be refused")
        self.assertTrue(any("exact case" in r.lower() for r in chk_case["reasons"]))

    def test_refuses_missing_keep_table_low_space_unmounted_auth_units_and_script(self):
        p = self._base_payload()
        p["dev"]["missing_keep_tables"] = ["mid_server"]
        p["space"] = C.evaluate_space(1024, 10 * 1024**3, 2 * 1024**3, 1.3)
        p["mount_ok"] = False
        p["prod"]["auth_ok"] = False
        p["prod"]["auth_error"] = "option file unreadable"
        p["units"] = {"hosts_checked": 1, "missing_units": ["snapp-dev01:servicenow-dev.service"]}
        p["property_script_source"] = "/root/bad\npath.sh"
        p["runtime_reset_tables"] = ["sys_ha_database", "sys_cluster_state", "sys_properties"]
        res = F.snclone_evaluate_preflight(p)
        self.assertFalse(res["ok"])
        codes = set(e["code"] for e in res["errors"])
        self.assertTrue({"SA-SNCL-07", "SA-SNCL-08", "SA-SNCL-09", "SA-SNCL-10", "SA-SNCL-13", "SA-SNCL-14"} <= codes, codes)

    def test_refuses_partial_or_invalid_saml_urls(self):
        p = self._base_payload()
        p["saml_settings"]["service_url"] = "not-a-url"
        p["saml_settings"]["audience"] = ""
        res = F.snclone_evaluate_preflight(p)
        self.assertFalse(res["ok"])
        self.assertIn("SA-SNCL-17", [e["code"] for e in res["errors"]])


class StrictPropertySqlAndErrorTests(unittest.TestCase):
    def test_item12_strict_property_sql_accepts_only_exact_update_patterns(self):
        sql = "\n".join([
            "-- generated updates",
            "",
            "UPDATE sys_properties SET value = 'SuperSecretToken123!' WHERE name = 'glide.servlet.uri';",
            "UPDATE `sys_properties` SET `value` = 'it''s ''quoted''' WHERE `name` = 'glide.product.description';",
            "UPDATE sys_properties SET value = 'val2' WHERE sys_id = '0123456789abcdef0123456789abcdef';",
        ])
        res = F.snclone_analyze_prop_sql(sql)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["statement_count"], 3)
        self.assertEqual(
            res["property_names"],
            ["glide.servlet.uri", "glide.product.description", "sys_id:0123456789abcdef0123456789abcdef"],
        )
        self.assertNotIn("SuperSecretToken123!", str(res))

    def test_item12_rejects_client_commands_delimiter_other_tables_and_multi_stmt(self):
        bad_cases = (
            "\\! id",
            "system /usr/bin/id",
            "source /tmp/evil.sql",
            "\\. /etc/passwd",
            "DELIMITER //",
            "DROP TABLE sys_properties;",
            "TRUNCATE TABLE sys_properties;",
            "DELETE FROM sys_properties;",
            "UPDATE incident SET value = 'x' WHERE name = 'a';",
            "UPDATE sys_properties SET value = 'x' WHERE name = 'a'; DROP TABLE sys_properties;",
            "UPDATE sys_properties SET value = 'x' WHERE name IN ('a', 'b');",
            "UPDATE sys_properties SET value = 'x' WHERE sys_id = 'not-32-hex';",
            "USE other_db;\nUPDATE sys_properties SET value = 'x' WHERE name = 'a';",
            "/*!40101 DROP TABLE sys_properties */;",
            "# shell comment",
            "UPDATE sys_properties SET value = 'a\x00b' WHERE name = 'x';",
            # Gate2 F: ANY backslash on any line MUST be rejected (prevents NO_BACKSLASH_ESCAPES breakout)
            "UPDATE sys_properties SET value = 'C:\\windows\\path' WHERE name = 'glide.x';",
            "UPDATE sys_properties SET value = 'x\\' ; DROP TABLE sys_properties; -- ' WHERE name = 'a';",
            "-- comment with \\ backslash",
        )
        for bad in bad_cases:
            res = C.analyze_property_script_sql(bad)
            self.assertFalse(res["ok"], "MUST reject: %r" % bad)
            self.assertTrue(res["disallowed_lines"], bad)
        bs_res = C.analyze_property_script_sql("UPDATE sys_properties SET value = 'a\\b' WHERE name = 'x';")
        self.assertIn("by hand", bs_res["error"].lower())

    def test_item14_safe_sql_error_never_leaks_row_values_and_writes_0600_log(self):
        raw_stderr = (
            "ERROR 1062 (23000) at line 14: Duplicate entry 'SUPER_SECRET_KEY_VALUE_999' for key 'PRIMARY'\n"
            "DETAIL: password=TopSecretPassword!"
        )
        safe = C.extract_safe_sql_error(raw_stderr)
        self.assertEqual(safe, "ERROR 1062 (23000)")
        self.assertNotIn("SUPER_SECRET_KEY_VALUE_999", safe)
        self.assertNotIn("TopSecretPassword!", safe)

        cause = M._safe_cause("apply_props", rc=1, stderr_text=raw_stderr, table="sys_properties")
        self.assertIn("stage=apply_props", cause)
        self.assertIn("table=sys_properties", cause)
        self.assertIn("ERROR 1062 (23000)", cause)
        self.assertNotIn("SUPER_SECRET_KEY_VALUE_999", cause)

        # Unrecognized raw stderr never leaks either
        self.assertEqual(C.extract_safe_sql_error("script leaked SECRET_VALUE_ABC"), "no_sql_code")

        with tempfile.TemporaryDirectory() as td:
            log_path = M._write_stage_error_log(td, "apply_props", raw_stderr, secrets=("TopSecretPassword!",))
            self.assertTrue(os.path.isfile(log_path))
            mode = stat.S_IMODE(os.stat(log_path).st_mode)
            self.assertEqual(mode, 0o600)
            with open(log_path, encoding="utf-8") as lfh:
                body = lfh.read()
            self.assertNotIn("TopSecretPassword!", body)
            self.assertIn("ERROR 1062 (23000)", body)

    def test_show_create_database_parse_and_build(self):
        parsed = C.parse_show_create_database(
            "CREATE DATABASE `servicenow_dev` /*!40100 DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci */"
        )
        self.assertEqual(parsed["charset"], "utf8mb4")
        self.assertEqual(parsed["collation"], "utf8mb4_unicode_ci")
        sql = C.build_create_database_sql("servicenow_dev", parsed["charset"], parsed["collation"])
        self.assertEqual(sql, "CREATE DATABASE `servicenow_dev` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")

    def test_table_fingerprint_comparison_catches_id_swap(self):
        _, h_dev = C.hash_ordered_sys_ids(["AAA1", "BBB2"])
        _, h_prod = C.hash_ordered_sys_ids(["AAA1", "CCC3"])
        exp = {"sys_properties": {"row_count": 2, "has_sys_id": True, "sys_id_sha256": h_dev}}
        ok_act = {"sys_properties": {"row_count": 2, "has_sys_id": True, "sys_id_sha256": h_dev}}
        bad_act = {"sys_properties": {"row_count": 2, "has_sys_id": True, "sys_id_sha256": h_prod}}

        self.assertTrue(F.snclone_compare_tables(exp, ok_act)["ok"])
        cmp_bad = F.snclone_compare_tables(exp, bad_act)
        self.assertFalse(cmp_bad["ok"])
        self.assertEqual(cmp_bad["mismatches"][0]["table"], "sys_properties")
        self.assertIn("sys_id_sha256 mismatch", cmp_bad["mismatches"][0]["reason"])

    def test_error_formatting_and_redaction(self):
        msg = C.format_error(
            "SA-SNCL-09",
            "Auth failed",
            "Check credentials",
            cause="mysql -pTopSecret99 password=TopSecret99 failed",
            log_ref="/backup/run1/preflight",
            secrets=("TopSecret99",),
        )
        self.assertTrue(msg.startswith("SA-SNCL-09: Auth failed - Check credentials. See docs/SERVICENOW_CLONE.md#sa-sncl-09\nCause: "))
        self.assertNotIn("TopSecret99", msg)
        self.assertIn("<redacted>", msg)
        self.assertEqual(C.redact_text("container=snclone-test-prod-123"), "container=snclone-test-prod-123")

    def test_report_builder_house_rules_and_no_secrets(self):
        rep = F.snclone_build_report({
            "run_id": "snclone-20261203-170000",
            "site_label": "SITEA",
            "prod_ref": "sndb-prod01/mariadb/servicenow_prod",
            "dev_ref": "sndb-dev01/mariadb/servicenow_dev",
            "stages": {
                "preflight": {"status": "ok", "warnings": ["PROD: MariaDB version 11.8.9-MariaDB"], "summary": "PROD != DEV verified"},
                "prod_dump": {"status": "ok", "summary": "prod_servicenow_prod.sql.gz verified"},
            },
            "warnings": ["PROD: MariaDB version 11.8.9-MariaDB differs from expected 10.6.x"],
            "check_mode": False,
        })
        self.assertEqual(rep["status"], "warning")
        self.assertEqual(rep["sections"][0]["rows"][0][1], "Warning")
        self.assertEqual(len(rep["sections"][0]["rows"]), len(C.STAGE_LABELS))
        self.assertEqual(rep["sections"][-1]["title"], "Notes")


class WorkflowApprovalGateTests(unittest.TestCase):
    """Item 4: Test workflow approval enforcement against a real local fake AAP HTTP API."""

    def setUp(self):
        self.state = {
            "nodes": [
                {"id": 10, "workflow_job": 42, "identifier": "preflight", "job": 100, "success_nodes": [11],
                 "summary_fields": {"job": {"id": 100, "type": "job", "status": "successful", "name": "ServiceNow clone - 01 preflight"},
                                    "unified_job_template": {"unified_job_type": "job", "name": "ServiceNow clone - 01 preflight"}}},
                {"id": 11, "workflow_job": 42, "identifier": "approve_pre_snap", "job": 101, "success_nodes": [12],
                 "summary_fields": {"job": {"id": 101, "type": "workflow_approval", "status": "successful", "timed_out": False, "failed": False,
                                            "name": "DEV pre-restore snapshot taken (no memory)"},
                                    "unified_job_template": {"unified_job_type": "workflow_approval", "name": "DEV pre-restore snapshot taken (no memory)"}}},
                {"id": 12, "workflow_job": 42, "identifier": "stop_dev", "job": 102, "success_nodes": [13],
                 "summary_fields": {"job": {"id": 102, "type": "job", "status": "running", "name": "ServiceNow clone - 04 stop DEV"},
                                    "unified_job_template": {"unified_job_type": "job", "name": "ServiceNow clone - 04 stop DEV"}}},
                {"id": 13, "workflow_job": 42, "identifier": "dev_export", "job": 103, "success_nodes": [14],
                 "summary_fields": {"job": {"id": 103, "type": "job", "status": "successful", "name": "ServiceNow clone - 05 DEV export"},
                                    "unified_job_template": {"unified_job_type": "job", "name": "ServiceNow clone - 05 DEV export"}}},
                {"id": 14, "workflow_job": 42, "identifier": "approve_drop", "job": 104, "success_nodes": [15],
                 "summary_fields": {"job": {"id": 104, "type": "workflow_approval", "status": "pending", "timed_out": False, "failed": False,
                                            "name": "drop DEV database"},
                                    "unified_job_template": {"unified_job_type": "workflow_approval", "name": "drop DEV database"}}},
                {"id": 15, "workflow_job": 42, "identifier": "drop_create", "job": 105, "success_nodes": [16],
                 "summary_fields": {"job": {"id": 105, "type": "job", "status": "running", "name": "ServiceNow clone - 07 drop and create DEV"},
                                    "unified_job_template": {"unified_job_type": "job", "name": "ServiceNow clone - 07 drop and create DEV"}}},
                {"id": 16, "workflow_job": 42, "identifier": "restore_prod", "job": 106, "success_nodes": [17],
                 "summary_fields": {"job": {"id": 106, "type": "job", "status": "pending", "name": "ServiceNow clone - 08 restore PROD"},
                                    "unified_job_template": {"unified_job_type": "job", "name": "ServiceNow clone - 08 restore PROD"}}},
                {"id": 17, "workflow_job": 42, "identifier": "approve_post_snap", "job": 107, "success_nodes": [18],
                 "summary_fields": {"job": {"id": 107, "type": "workflow_approval", "status": "successful", "timed_out": False, "failed": False,
                                            "name": "post-restore snapshot taken"},
                                    "unified_job_template": {"unified_job_type": "workflow_approval", "name": "post-restore snapshot taken"}}},
                {"id": 18, "workflow_job": 42, "identifier": "reimport_dev", "job": 108, "success_nodes": [19],
                 "summary_fields": {"job": {"id": 108, "type": "job", "status": "running", "name": "ServiceNow clone - 10 reimport DEV tables"},
                                    "unified_job_template": {"unified_job_type": "job", "name": "ServiceNow clone - 10 reimport DEV tables"}}},
                {"id": 19, "workflow_job": 42, "identifier": "approve_start", "job": 109, "success_nodes": [20],
                 "summary_fields": {"job": {"id": 109, "type": "workflow_approval", "status": "failed", "timed_out": False, "failed": True,
                                            "name": "start DEV"},
                                    "unified_job_template": {"unified_job_type": "workflow_approval", "name": "start DEV"}}},
                {"id": 20, "workflow_job": 42, "identifier": "start_dev", "job": 110, "success_nodes": [],
                 "summary_fields": {"job": {"id": 110, "type": "job", "status": "running", "name": "ServiceNow clone - 15 start DEV and verify"},
                                    "unified_job_template": {"unified_job_type": "job", "name": "ServiceNow clone - 15 start DEV and verify"}}},
            ]
        }
        state_ref = self.state

        class FakeAAPHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer fake-token":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b'{"detail":"unauthorized"}')
                    return
                if self.path.startswith("/api/controller/v2/me/"):
                    body = json.dumps({"results": [{"username": "svc_aap"}]}).encode()
                    self.send_response(200)
                elif self.path.rstrip("/") == "/api/controller/v2/workflow_jobs/42":
                    body = json.dumps({
                        "id": 42,
                        "workflow_job_template": 7,
                        "name": "ServiceNow - clone PROD to DEV",
                        "summary_fields": {"workflow_job_template": {"id": 7, "name": "ServiceNow - clone PROD to DEV"}},
                    }).encode()
                    self.send_response(200)
                elif self.path.startswith("/api/controller/v2/workflow_jobs/42/workflow_nodes/"):
                    body = json.dumps({"count": len(state_ref["nodes"]), "next": None, "results": state_ref["nodes"]}).encode()
                    self.send_response(200)
                elif self.path.rstrip("/") == "/api/controller/v2/workflow_jobs/99":
                    # Same display name in another AAP organization, DIFFERENT workflow_job_template ID (99 != 7)!
                    body = json.dumps({
                        "id": 99,
                        "workflow_job_template": 99,
                        "name": "ServiceNow - clone PROD to DEV",
                        "summary_fields": {"workflow_job_template": {"id": 99, "name": "ServiceNow - clone PROD to DEV"}},
                    }).encode()
                    self.send_response(200)
                elif self.path.startswith("/api/controller/v2/workflow_jobs/99/workflow_nodes/"):
                    other_nodes = [
                        {"id": 901, "workflow_job": 99, "identifier": "approve_drop", "job": 910, "success_nodes": [902],
                         "summary_fields": {"job": {"id": 910, "type": "workflow_approval", "status": "successful", "timed_out": False, "failed": False,
                                                    "name": "drop DEV database"},
                                            "unified_job_template": {"unified_job_type": "workflow_approval", "name": "drop DEV database"}}},
                        {"id": 902, "workflow_job": 99, "identifier": "drop_create", "job": 911, "success_nodes": [],
                         "summary_fields": {"job": {"id": 911, "type": "job", "status": "running", "name": "ServiceNow clone - 07 drop and create DEV"},
                                            "unified_job_template": {"unified_job_type": "job", "name": "ServiceNow clone - 07 drop and create DEV"}}},
                    ]
                    body = json.dumps({"count": len(other_nodes), "next": None, "results": other_nodes}).encode()
                    self.send_response(200)
                else:
                    body = b'{"detail":"not found"}'
                    self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeAAPHandler)
        self.port = self.srv.server_address[1]
        self.thr = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thr.start()
        self.env = {
            "CONTROLLER_HOST": "http://127.0.0.1:%d" % self.port,
            "CONTROLLER_OAUTH_TOKEN": "fake-token",
            "CONTROLLER_VERIFY_SSL": "false",
        }

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_item4_standalone_pending_denied_and_approved_gates(self):
        # 1. Standalone run (no awx_workflow_job_id) -> refused
        r_alone = G.verify_workflow_approval_via_api("drop_create", "", env=self.env, expected_workflow_template_id=7)
        self.assertFalse(r_alone["ok"])
        self.assertEqual(r_alone["code"], "SA-SNCL-25")

        # 2. Missing AAP credential -> refused
        r_nocred = G.verify_workflow_approval_via_api("stop_dev", "42", env={}, current_job_id="102", expected_workflow_template_id=7)
        self.assertFalse(r_nocred["ok"])
        self.assertEqual(r_nocred["code"], "SA-SNCL-25")

        # 2b. Gate3 #2: Missing expected_workflow_template_id -> refused (never matched by display name)
        r_notpl = G.verify_workflow_approval_via_api("stop_dev", "42", env=self.env, current_job_id="102", expected_workflow_template_id=0)
        self.assertFalse(r_notpl["ok"])
        self.assertEqual(r_notpl["code"], "SA-SNCL-25")

        # 3. Pending approval ('drop DEV database') -> refused for drop_create and restore_prod
        r_pend = G.verify_workflow_approval_via_api("drop_create", "42", env=self.env, current_job_id="105", expected_workflow_template_id=7)
        self.assertFalse(r_pend["ok"])
        self.assertEqual(r_pend["code"], "SA-SNCL-25")
        self.assertIn("pending", r_pend["reason"])

        # 4. Denied approval ('start DEV', status=failed) -> refused
        r_deny = G.verify_workflow_approval_via_api("start_dev", "42", env=self.env, current_job_id="110", expected_workflow_template_id=7)
        self.assertFalse(r_deny["ok"])
        self.assertEqual(r_deny["code"], "SA-SNCL-25")

        # 5. Approved ancestor ('approve_pre_snap' -> 'stop_dev') in exact wf 42 & tpl ID 7 -> PASSES!
        r_ok = G.verify_workflow_approval_via_api("stop_dev", "42", env=self.env, current_job_id="102", expected_workflow_template_id=7)
        self.assertTrue(r_ok["ok"], r_ok)
        self.assertEqual(r_ok["approval_job_id"], 101)
        self.assertEqual(r_ok["workflow_template_id"], 7)

        # 6. Job from another workflow (current_job_id not in workflow 42 nodes) -> refused
        r_other = G.verify_workflow_approval_via_api("stop_dev", "42", env=self.env, current_job_id="9999", expected_workflow_template_id=7)
        self.assertFalse(r_other["ok"])
        self.assertEqual(r_other["code"], "SA-SNCL-25")

        # 6b. Gate2 B: Missing awx_job_id -> refused
        r_no_jid = G.verify_workflow_approval_via_api("stop_dev", "42", env=self.env, current_job_id="", expected_workflow_template_id=7)
        self.assertFalse(r_no_jid["ok"])
        self.assertEqual(r_no_jid["code"], "SA-SNCL-25")

        # 6c. Gate3 #2: Different workflow_job_template ID (99 != 7) with IDENTICAL display name -> REFUSED!
        r_other_wf = G.verify_workflow_approval_via_api("drop_create", "99", env=self.env, current_job_id="911", expected_workflow_template_id=7)
        self.assertFalse(r_other_wf["ok"])
        self.assertEqual(r_other_wf["code"], "SA-SNCL-25")
        self.assertIn("99", r_other_wf["reason"])

        # 6d. Gate3 #2: Display name match on approval node without matching identifier -> REFUSED!
        fake_nodes = [
            {"id": 14, "workflow_job": 42, "identifier": "wrong_ident", "job": 104, "success_nodes": [15],
             "summary_fields": {"job": {"id": 104, "type": "workflow_approval", "status": "successful", "timed_out": False, "failed": False, "name": "drop DEV database"},
                                "unified_job_template": {"unified_job_type": "workflow_approval", "name": "drop DEV database"}}},
            {"id": 15, "workflow_job": 42, "identifier": "drop_create", "job": 105, "success_nodes": [],
             "summary_fields": {"job": {"id": 105, "type": "job", "status": "running"}}},
        ]
        r_disp = C.evaluate_workflow_approval(
            "drop_create", 42, fake_nodes, current_job_id=105,
            workflow_job={"id": 42, "workflow_job_template": 7},
            expected_workflow_template_id=7,
        )
        self.assertFalse(r_disp["ok"])
        self.assertEqual(r_disp["code"], "SA-SNCL-25")

        # 6e. Gate3 #2: Node missing workflow_job binding -> REFUSED!
        unbound_nodes = [dict(n) for n in fake_nodes]
        unbound_nodes[0] = dict(unbound_nodes[0], identifier="approve_drop")
        unbound_nodes[0].pop("workflow_job")
        r_unb = C.evaluate_workflow_approval(
            "drop_create", 42, unbound_nodes, current_job_id=105,
            workflow_job={"id": 42, "workflow_job_template": 7},
            expected_workflow_template_id=7,
        )
        self.assertFalse(r_unb["ok"])

        # 7. Flip approve_drop to 'approved' (and 'successful') -> drop_create and restore_prod PASS!
        for n in self.state["nodes"]:
            if n["identifier"] == "approve_drop":
                n["summary_fields"]["job"]["status"] = "approved"
        r_drop_ok = G.verify_workflow_approval_via_api("drop_create", "42", env=self.env, current_job_id="105", expected_workflow_template_id=7)
        self.assertTrue(r_drop_ok["ok"], r_drop_ok)
        for n in self.state["nodes"]:
            if n["identifier"] == "approve_drop":
                n["summary_fields"]["job"]["status"] = "successful"
        r_rest_ok = G.verify_workflow_approval_via_api("restore_prod", "42", env=self.env, current_job_id="106", expected_workflow_template_id=7)
        self.assertTrue(r_rest_ok["ok"], r_rest_ok)

    def test_gate2_b_require_approval_task_fails_closed_without_explicit_ok(self):
        with open(os.path.join(REPO, "roles", "servicenow_clone", "tasks", "_require_approval.yml"), encoding="utf-8") as fh:
            tasks = yaml.safe_load(fh)
        enforce = tasks[1]
        when_str = str(enforce.get("when") or "")
        self.assertIn("not (_snc_gate_res.ok | default(false) | bool)", when_str)


class MarkersWriteOnceAndOptionFileTests(unittest.TestCase):
    def test_item5_marker_schema_hash_verification_and_delete_before_start(self):
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "prod_servicenow_prod.sql.gz")
            with open(out_path, "wb") as fh:
                fh.write(b"payload-bytes")
            sha = hashlib.sha256(b"payload-bytes").hexdigest()

            marker = M._build_marker("run-01", "prod_dump", attempt=1, outputs={"prod_servicenow_prod.sql.gz": sha})
            self.assertEqual(marker["run_id"], "run-01")
            self.assertEqual(marker["stage"], "prod_dump")
            self.assertEqual(marker["attempt"], 1)
            self.assertEqual(marker["status"], "ok")
            self.assertTrue(marker["finished_at"])

            # Valid marker passes
            res_ok = C.validate_stage_marker(marker, "run-01", "prod_dump", hash_checker=M._hash_checker(td))
            self.assertTrue(res_ok["ok"], res_ok)

            # Wrong run_id rejected
            self.assertFalse(C.validate_stage_marker(marker, "run-OTHER", "prod_dump", hash_checker=M._hash_checker(td))["ok"])

            # Non-ok status rejected
            bad_st = dict(marker, status="failed")
            self.assertFalse(C.validate_stage_marker(bad_st, "run-01", "prod_dump", hash_checker=M._hash_checker(td))["ok"])

            # Tampered output file rejected
            with open(out_path, "wb") as fh:
                fh.write(b"tampered")
            res_tamp = C.validate_stage_marker(marker, "run-01", "prod_dump", hash_checker=M._hash_checker(td))
            self.assertFalse(res_tamp["ok"])
            self.assertTrue(any("sha256 mismatch" in r for r in res_tamp["reasons"]))

            # _begin_stage_attempt deletes own marker before starting and increments attempt
            mp = os.path.join(td, C.STAGE_MARKERS["restore_prod"])
            M._atomic_write_json(mp, M._build_marker("run-01", "restore_prod", attempt=2, outputs={}), mode=0o600)
            self.assertTrue(os.path.isfile(mp))
            next_att = M._begin_stage_attempt(td, "restore_prod")
            self.assertEqual(next_att, 3)
            self.assertFalse(os.path.exists(mp))

    def test_item6_dev_export_write_once_refuses_sealed_or_post_drop(self):
        class _FakeFail(Exception):
            def __init__(self, kwargs):
                super().__init__(kwargs.get("msg", ""))
                self.kwargs = kwargs

        class _FakeModule:
            check_mode = False

            def fail_json(self, **kwargs):
                raise _FakeFail(kwargs)

            def exit_json(self, **kwargs):
                return kwargs

        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run-01")
            os.makedirs(run_dir)
            base_params = {
                "run_id": "run-01",
                "db_name": "servicenow_dev",
                "keep_tables": ["sys_properties"],
                "backup_host_dir": td,
                "backup_container_dir": "/backup",
                "property_script_enabled": False,
            }

            # Case A: sealed dev_export marker already exists -> refused SA-SNCL-03
            M._atomic_write_json(
                os.path.join(run_dir, C.STAGE_MARKERS["dev_export"]),
                M._build_marker("run-01", "dev_export", attempt=1, outputs={}),
                mode=0o600,
            )
            with self.assertRaises(_FakeFail) as ctx1:
                M._action_dev_export(_FakeModule(), base_params)
            self.assertEqual(ctx1.exception.kwargs["error_code"], "SA-SNCL-03")
            self.assertIn("write-once", ctx1.exception.kwargs["msg"].lower())

            # Case B: no dev_export marker, but restore_prod marker exists -> refused SA-SNCL-03
            os.unlink(os.path.join(run_dir, C.STAGE_MARKERS["dev_export"]))
            M._atomic_write_json(
                os.path.join(run_dir, C.STAGE_MARKERS["restore_prod"]),
                M._build_marker("run-01", "restore_prod", attempt=1, outputs={}),
                mode=0o600,
            )
            with self.assertRaises(_FakeFail) as ctx2:
                M._action_dev_export(_FakeModule(), base_params)
            self.assertEqual(ctx2.exception.kwargs["error_code"], "SA-SNCL-03")

            # Case C: .drop_started sentinel exists -> refused SA-SNCL-03
            os.unlink(os.path.join(run_dir, C.STAGE_MARKERS["restore_prod"]))
            open(os.path.join(run_dir, ".drop_started"), "w").close()
            with self.assertRaises(_FakeFail) as ctx3:
                M._action_dev_export(_FakeModule(), base_params)
            self.assertEqual(ctx3.exception.kwargs["error_code"], "SA-SNCL-03")

    def test_gate2_a_in_container_client_cnf_and_no_host_temp_files(self):
        # Validate non-root container client user helper
        self.assertTrue(C.validate_container_client_user("mysql")[0])
        self.assertTrue(C.validate_container_client_user("mariadb_ro")[0])
        for bad_u in ("", "root", "ROOT", "0", "0:0", "mysql:0", "bad user", "../root"):
            self.assertFalse(C.validate_container_client_user(bad_u)[0], "must reject %r" % bad_u)

        # Validate in-container path helper requires dedicated dir for client_cnf, allows /root/.my.cnf for admin_defaults_file
        self.assertTrue(C.validate_container_cnf_path("/etc/snclone/svc_aap.cnf")[0])
        self.assertTrue(C.validate_container_cnf_path("/root/.my.cnf", require_dedicated_dir=False)[0])
        for bad in ("", "etc/snclone/x.cnf", "/etc/../etc/shadow", "/backup/.snclone.cnf", "/backup/sub/x.cnf", "/etc/snclone/a b.cnf", "/etc/snclone/x;y", "/root/.snclone-svc_aap.cnf", "/etc/svc_aap.cnf", "/tmp/snclone/svc_aap.cnf"):
            self.assertFalse(C.validate_container_cnf_path(bad, "/backup")[0], "must reject %r" % bad)

        with tempfile.TemporaryDirectory() as td:
            c = M.ContainerClient(
                "/usr/bin/podman",
                "mariadb",
                client_cnf="/etc/snclone/svc_aap.cnf",
                use_sudo=True,
                exec_as_root=True,  # MUST be ignored when use_sudo=True / non-admin!
                backup_container_dir="/backup",
                container_client_user="mysql",
            )
            self.assertFalse(c.exec_as_root, "svc_aap (use_sudo=True) must never get -u 0")
            with c:
                self.assertEqual(c.active_defaults_file(), "/etc/snclone/svc_aap.cnf")
                argv = c._client_base_argv("servicenow_dev")
                self.assertIn("--defaults-file=/etc/snclone/svc_aap.cnf", argv)
                idx_u = argv.index("-u")
                self.assertEqual(argv[idx_u + 1], "mysql", "non-admin client MUST pass -u mysql")
                self.assertNotIn("0", argv)
                self.assertEqual(os.listdir(td), [], "must never create host temp option files")

    def test_gate2_c_run_lock_o_excl_and_marker_deleted_first_before_checks(self):
        class _FakeFail(BaseException):
            def __init__(self, kwargs):
                super().__init__(kwargs.get("msg", ""))
                self.kwargs = kwargs

        class _FakeModule:
            check_mode = False

            def fail_json(self, **kwargs):
                raise _FakeFail(kwargs)

            def exit_json(self, **kwargs):
                return kwargs

        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run-01")
            os.makedirs(run_dir)

            # 1. Per-run O_EXCL lock refuses concurrent holder and cleans up in finally
            with M._RunLock(run_dir, "run-01", "dev_export"):
                lock_path = os.path.join(run_dir, ".snclone.lock")
                self.assertTrue(os.path.isfile(lock_path))
                self.assertEqual(stat.S_IMODE(os.stat(lock_path).st_mode), 0o600)
                with self.assertRaises(M.RunLockBusyError):
                    with M._RunLock(run_dir, "run-01", "dev_export"):
                        pass
                # Concurrent dev_export action refuses with SA-SNCL-11
                with self.assertRaises(_FakeFail) as ctx_lock:
                    M._action_dev_export(_FakeModule(), {
                        "run_id": "run-01",
                        "db_name": "servicenow_dev",
                        "keep_tables": ["sys_properties"],
                        "backup_host_dir": td,
                        "backup_container_dir": "/backup",
                        "property_script_enabled": False,
                    })
                self.assertEqual(ctx_lock.exception.kwargs["error_code"], "SA-SNCL-11")
                self.assertIn("lock_busy=true", ctx_lock.exception.kwargs["cause"])
            self.assertFalse(os.path.exists(os.path.join(run_dir, ".snclone.lock")))

            # 2. Gate2 C (07): restore_prod deletes its OWN old marker FIRST before failing checksum/predecessor check!
            old_restore = os.path.join(run_dir, C.STAGE_MARKERS["restore_prod"])
            M._atomic_write_json(old_restore, M._build_marker("run-01", "restore_prod", attempt=1, outputs={}), mode=0o600)
            self.assertTrue(os.path.isfile(old_restore))
            with self.assertRaises(_FakeFail) as ctx_r:
                M._action_restore_prod(_FakeModule(), {
                    "run_id": "run-01",
                    "db_name": "servicenow_dev",
                    "backup_host_dir": td,
                    "backup_container_dir": "/backup",
                    "command_timeout": 60,
                    "podman_bin": "/usr/bin/podman",
                    "container": "mariadb",
                })
            self.assertEqual(ctx_r.exception.kwargs["error_code"], "SA-SNCL-11")
            self.assertFalse(os.path.exists(old_restore), "old restore marker must be deleted FIRST even when check fails")
            self.assertFalse(os.path.exists(os.path.join(run_dir, ".snclone.lock")))

    def test_gate2_d_drop_uses_preflight_keep_tables_and_requires_complete_outputs(self):
        class _FakeFail(BaseException):
            def __init__(self, kwargs):
                super().__init__(kwargs.get("msg", ""))
                self.kwargs = kwargs

        class _FakeModule:
            check_mode = False

            def fail_json(self, **kwargs):
                raise _FakeFail(kwargs)

            def exit_json(self, **kwargs):
                return kwargs

        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run-01")
            exp_dir = os.path.join(run_dir, "dev_exports")
            os.makedirs(exp_dir)
            plan_path = os.path.join(run_dir, "plan.json")
            M._atomic_write_json(plan_path, {"keep_tables": ["sys_properties", "mid_server"]}, mode=0o600)
            plan_sha, _ = M._sha256_file(plan_path)
            M._atomic_write_json(
                os.path.join(run_dir, C.STAGE_MARKERS["preflight"]),
                M._build_marker("run-01", "preflight", 1, outputs={"plan.json": plan_sha}, extra={"keep_tables": ["sys_properties", "mid_server"]}),
                mode=0o600,
            )

            # Empty outputs map fails required_outputs check
            bad_m = M._build_marker("run-01", "dev_export", 1, outputs={})
            chk_out = C.validate_stage_marker(
                bad_m, "run-01", "dev_export", hash_checker=M._hash_checker(run_dir),
                required_outputs=["dev_exports/dev_sys_properties.sql"],
            )
            self.assertFalse(chk_out["ok"])
            self.assertTrue(any("missing required file" in r for r in chk_out["reasons"]))

            # Case 1: Current keep_tables omits 'mid_server' saved at preflight -> DROP refuses SA-SNCL-03!
            with self.assertRaises(_FakeFail) as ctx1:
                M._action_drop_create(_FakeModule(), {
                    "run_id": "run-01",
                    "db_name": "servicenow_dev",
                    "keep_tables": ["sys_properties"],
                    "backup_host_dir": td,
                    "backup_container_dir": "/backup",
                    "command_timeout": 60,
                    "podman_bin": "/usr/bin/podman",
                    "container": "mariadb",
                })
            self.assertEqual(ctx1.exception.kwargs["error_code"], "SA-SNCL-03")
            self.assertIn("preflight", ctx1.exception.kwargs["msg"].lower())

            # Case 2: Keep tables match preflight, but dev_export outputs map is empty -> DROP refuses SA-SNCL-03!
            dump_path = os.path.join(run_dir, "prod_servicenow_prod.sql.gz")
            with gzip.open(dump_path, "wt", encoding="utf-8") as gz:
                gz.write("CREATE TABLE `incident` (id INT);\nINSERT INTO `incident` VALUES (1);\n-- Dump completed\n")
            d_sha, _ = M._sha256_file(dump_path)
            M._atomic_write_json(
                os.path.join(run_dir, C.STAGE_MARKERS["prod_dump"]),
                M._build_marker("run-01", "prod_dump", 1, outputs={"prod_servicenow_prod.sql.gz": d_sha}, extra={
                    "dump_filename": "prod_servicenow_prod.sql.gz", "sha256": d_sha,
                    "create_table_count": 1, "prod_base_table_count": 1, "non_empty_prod_tables": ["incident"],
                    "insert_tables": ["incident"], "insert_table_count": 1, "trailer_ok": True,
                }),
                mode=0o600,
            )
            M._atomic_write_json(
                os.path.join(run_dir, C.STAGE_MARKERS["dev_export"]),
                M._build_marker("run-01", "dev_export", 1, outputs={}, extra={
                    "dev_db": "servicenow_dev",
                    "table_order": ["sys_properties", "mid_server"],
                    "tables": {"sys_properties": {"file": "dev_exports/dev_sys_properties.sql"}, "mid_server": {"file": "dev_exports/dev_mid_server.sql"}},
                }),
                mode=0o600,
            )
            with self.assertRaises(_FakeFail) as ctx2:
                M._action_drop_create(_FakeModule(), {
                    "run_id": "run-01",
                    "db_name": "servicenow_dev",
                    "keep_tables": ["sys_properties", "mid_server"],
                    "backup_host_dir": td,
                    "backup_container_dir": "/backup",
                    "command_timeout": 60,
                    "podman_bin": "/usr/bin/podman",
                    "container": "mariadb",
                })
            self.assertEqual(ctx2.exception.kwargs["error_code"], "SA-SNCL-03")
            self.assertIn("missing required file", ctx2.exception.kwargs["cause"])

    def test_gate2_e_schema_only_prod_dump_refused_and_h_pipe_errors_fail_zero_exit(self):
        with tempfile.TemporaryDirectory() as td:
            # Gate2 E: schema-only dump records empty insert_tables; dump with INSERT records table name
            schema_only = os.path.join(td, "schema_only.sql.gz")
            with gzip.open(schema_only, "wt", encoding="utf-8") as gz:
                gz.write("CREATE TABLE `incident` (id INT);\n-- Dump completed\n")
            v_so = M._verify_gzip_sql_file(schema_only)
            self.assertTrue(v_so["ok"])
            self.assertEqual(v_so["insert_tables"], [])

            with_data = os.path.join(td, "with_data.sql.gz")
            with gzip.open(with_data, "wt", encoding="utf-8") as gz:
                gz.write("CREATE TABLE `incident` (id INT);\nINSERT INTO `incident` VALUES (1);\n-- Dump completed\n")
            v_wd = M._verify_gzip_sql_file(with_data)
            self.assertEqual(v_wd["insert_tables"], ["incident"])

            # Gate2 H: stream_fh_to_client MUST fail (rc != 0) on write/flush/close errors even when client exits 0!
            c = M.ContainerClient("/usr/bin/podman", "mariadb", client_cnf="/etc/snclone/svc_aap.cnf")

            class _FakeStdin:
                def __init__(self, fail_on):
                    self.fail_on = fail_on

                def write(self, _chunk):
                    if self.fail_on == "write":
                        raise BrokenPipeError(32, "Broken pipe")

                def flush(self):
                    if self.fail_on == "flush":
                        raise OSError(5, "Flush error")

                def close(self):
                    if self.fail_on == "close":
                        raise BrokenPipeError(32, "Close pipe error")

            class _FakeProc:
                def __init__(self, fail_on):
                    self.stdin = _FakeStdin(fail_on)
                    self.stdout = io.BytesIO(b"")
                    self.stderr = io.BytesIO(b"")

                def kill(self):
                    pass

                def wait(self, timeout=None):
                    return 0  # Client exits 0 despite broken pipe!

            for mode in ("write", "flush", "close"):
                with mock.patch("subprocess.Popen", return_value=_FakeProc(mode)):
                    rc, _out, err = c.stream_fh_to_client("servicenow_dev", io.BytesIO(b"SELECT 1;\n"), is_gzip=False)
                self.assertNotEqual(rc, 0, "pipe %s error must fail even when client exits 0" % mode)
                self.assertIn("stdin_", err)


class ResetAndFinalVerifyTests(unittest.TestCase):
    def test_item15_reset_tables_exact_3_and_refuses_keep_overlap(self):
        self.assertTrue(F.snclone_validate_reset_tables(list(C.RUNTIME_RESET_TABLES), ["sys_properties", "u_imp_saml_user_example"])["ok"])
        bad_overlap = C.validate_reset_tables(["sys_ha_database", "sys_cluster_state", "sys_properties"], ["sys_properties"])
        self.assertFalse(bad_overlap["ok"])
        self.assertIn("overlap", bad_overlap["error"])

        bad_custom = C.validate_reset_tables(["sys_ha_database", "sys_cluster_state", "u_custom_table"], ["u_custom_table"])
        self.assertFalse(bad_custom["ok"])

        bad_missing = C.validate_reset_tables(["sys_ha_database", "sys_cluster_state"])
        self.assertFalse(bad_missing["ok"])

    def test_item15_final_verify_compares_runtime_mail_redirect_and_kept_counts(self):
        rt_ok = {"sys_ha_database": 0, "sys_cluster_state": 0, "sys_status": 0}
        mail_ok = {"glide.email.read.active": "false", "glide.email.smtp.active": "false"}
        exp_kept = {"sys_properties": {"row_count": 8}, "mid_server": {"row_count": 1}}
        kept_ok = {"sys_properties": 8, "mid_server": 1}

        res_ok = C.evaluate_final_verify(rt_ok, mail_ok, C.EMAIL_DISABLE_PROPERTIES, True, kept_ok, exp_kept)
        self.assertTrue(res_ok["ok"], res_ok)

        # Non-zero runtime table -> FAIL
        rt_bad = dict(rt_ok, sys_status=2)
        self.assertFalse(C.evaluate_final_verify(rt_bad, mail_ok, C.EMAIL_DISABLE_PROPERTIES, True, kept_ok, exp_kept)["ok"])

        # Mail flag true -> FAIL
        mail_bad = dict(mail_ok, **{"glide.email.smtp.active": "true"})
        self.assertFalse(C.evaluate_final_verify(rt_ok, mail_bad, C.EMAIL_DISABLE_PROPERTIES, True, kept_ok, exp_kept)["ok"])

        # Redirect mismatch -> FAIL
        self.assertFalse(C.evaluate_final_verify(rt_ok, mail_ok, C.EMAIL_DISABLE_PROPERTIES, False, kept_ok, exp_kept)["ok"])

        # Truncated keep table (count 0 vs expected 8) -> FAIL
        kept_bad = {"sys_properties": 0, "mid_server": 1}
        res_kept = C.evaluate_final_verify(rt_ok, mail_ok, C.EMAIL_DISABLE_PROPERTIES, True, kept_bad, exp_kept)
        self.assertFalse(res_kept["ok"])
        self.assertTrue(any("sys_properties" in f for f in res_kept["failures"]))


class DevSnapshotTests(unittest.TestCase):
    """1.157.0: ServiceNow clone - snapshot DEV (the workflow takes the two DEV snapshots itself)."""

    def _ev(self, **kw):
        p = {"kind": "pre", "run_id": "snclone-20261204-101500", "vm_name": "SNDB-DEV01",
             "vms": [{"name": "SNDB-DEV01", "hostname": "sndb-dev01.corp.example.mil"}],
             "dev_hosts": ["sndb-dev01"], "existing_names": []}
        p.update(kw)
        return F.snclone_evaluate_snapshot(p)

    def test_names(self):
        self.assertEqual(C.dev_snapshot_name("r1", "pre"), "snclone-r1-pre")
        self.assertEqual(F.snclone_snapshot_name("r1", "POST"), "snclone-r1-post")

    def test_guest_hostname_short_or_fqdn_any_case(self):
        m = C.guest_host_matches
        self.assertTrue(m("SNDB-DEV01.corp.example.mil", ["sndb-dev01"]))
        self.assertTrue(m("sndb-dev01", ["SNDB-DEV01.corp.example.mil"]))
        self.assertTrue(m("sndb-dev01.corp.example.mil.", ["SNDB-DEV01.CORP.EXAMPLE.MIL"]))
        self.assertTrue(m("", ["sndb-dev01"]), "unknown guest host name (Tools not running) is no mismatch")
        self.assertTrue(m("sndb-dev01", ["192.0.2.10", "sndb-dev01.corp.example.mil"]))
        self.assertFalse(m("sndb-prod01.corp.example.mil", ["sndb-dev01"]))
        self.assertFalse(m("sndb-dev01.other.example.mil", ["sndb-dev01.corp.example.mil"]), "two FQDNs must be equal")
        self.assertFalse(m("sndb-dev01", ["192.0.2.10"]), "an IP is never compared")
        self.assertFalse(m("sndb-dev011", ["sndb-dev01"]))

    def test_ok(self):
        r = self._ev()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["name"], "snclone-20261204-101500-pre")
        r = self._ev(kind="post", vms=[{"name": "SNDB-DEV01", "hostname": ""}])
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["name"].endswith("-post"))

    def test_refusals(self):
        for kw, words in (
            ({"kind": ""}, "pre or post"),
            ({"kind": "during"}, "pre or post"),
            ({"run_id": ""}, "no valid run ID"),
            ({"run_id": "../x"}, "no valid run ID"),
            ({"vm_name": ""}, "snclone_dev_vm_name is not set"),
            ({"vm_name": "SNDB-*"}, "wildcard"),
            ({"vms": []}, "no VM is named SNDB-DEV01"),
            ({"vms": [{"name": "SNDB-DEV01", "hostname": ""}, {"name": "SNDB-DEV01", "hostname": ""}]}, "2 VMs are named SNDB-DEV01"),
            ({"vms": [{"name": "SNDB-DEV01", "hostname": "sndb-prod01.corp.example.mil"}]}, "is not the DEV database host"),
            ({"existing_names": ["baseline", "snclone-20261204-101500-pre"]}, "already has a snapshot named"),
        ):
            r = self._ev(**kw)
            self.assertFalse(r["ok"], kw)
            self.assertIn("No snapshot taken", r["what"], kw)
            self.assertIn(words, r["what"], kw)
            self.assertTrue(r["fix"], kw)
            msg = F.snclone_format_error("SA-SNCL-26", r["what"], r["fix"], r["cause"])
            self.assertTrue(msg.startswith("SA-SNCL-26: No snapshot taken"), msg)
            self.assertIn("docs/SERVICENOW_CLONE.md#sa-sncl-26", msg)
        # another snapshot name on the VM does not block
        self.assertTrue(self._ev(existing_names=["snclone-20261204-101500-post"])["ok"])

    def test_step15_report_lists_both_snapshots(self):
        rep = F.snclone_build_report({"run_id": "r1", "stages": {}, "snapshots": ["snclone-r1-pre", "snclone-r1-post"]})
        sec = next(x for x in rep["sections"] if x["title"] == "DEV snapshots")
        self.assertIn("snclone-r1-pre, snclone-r1-post", sec["lines"][0])
        self.assertIn("delete them once DEV is confirmed", sec["lines"][0])
        rep = F.snclone_build_report({"run_id": "r1", "stages": {}})
        self.assertNotIn("DEV snapshots", [x["title"] for x in rep["sections"]])
        with open(os.path.join(REPO, "roles", "servicenow_clone", "tasks", "start_dev.yml"), encoding="utf-8") as fh:
            sd = fh.read()
        self.assertIn("_snc_report_snapshots", sd)
        self.assertIn("delete them once DEV is confirmed", sd)

    def test_workflow_shape_snapshot_nodes_and_unchanged_approvals(self):
        with open(os.path.join(REPO, "aap", "job_templates.yml"), encoding="utf-8") as fh:
            cat = yaml.safe_load(fh)
        wf = next(w for w in cat["workflows"] if w["name"] == "ServiceNow - clone PROD to DEV")
        nodes = {n["id"]: n for n in wf["nodes"]}
        self.assertEqual([n["id"] for n in wf["nodes"]], [
            "check_access", "preflight", "prod_dump", "snapshot_pre", "approve_pre_snap", "stop_dev", "dev_export",
            "approve_drop", "drop_create", "restore_prod", "snapshot_post", "approve_post_snap", "reimport_dev",
            "apply_props", "resets", "sso", "saml", "approve_start", "start_dev"])
        # success edges only: a failed snapshot stops the workflow before anything is dropped
        for n in wf["nodes"]:
            self.assertFalse(n.get("failure") or n.get("always"), n["id"])
        self.assertEqual(nodes["prod_dump"]["success"], ["snapshot_pre"])
        self.assertEqual(nodes["snapshot_pre"]["success"], ["approve_pre_snap"])
        self.assertEqual(nodes["restore_prod"]["success"], ["snapshot_post"])
        self.assertEqual(nodes["snapshot_post"]["success"], ["approve_post_snap"])
        for nid, kind in (("snapshot_pre", "pre"), ("snapshot_post", "post")):
            self.assertEqual(nodes[nid]["template"], "ServiceNow clone - snapshot DEV")
            self.assertEqual(nodes[nid]["extra_data"], {"snclone_snapshot_kind": kind})
        # the SA-SNCL-25 gate matches these identifiers: unchanged, and each still straight before its gated stage
        for stage, (ident, name) in C.STAGE_REQUIRED_APPROVAL.items():
            self.assertIn(ident, nodes, stage)
            self.assertEqual(nodes[ident]["approval"]["name"], name, stage)
        self.assertEqual(nodes["approve_pre_snap"]["success"], ["stop_dev"])
        self.assertEqual(nodes["approve_drop"]["success"], ["drop_create"])
        self.assertEqual(nodes["approve_post_snap"]["success"], ["reimport_dev"])
        self.assertEqual(nodes["approve_start"]["success"], ["start_dev"])
        self.assertEqual(sorted(i for i, n in nodes.items() if n.get("approval")),
                         ["approve_drop", "approve_post_snap", "approve_pre_snap", "approve_start"])
        self.assertIn("snclone-<run>-pre: check it in vCenter, then approve", nodes["approve_pre_snap"]["approval"]["description"])
        self.assertIn("snclone-<run>-post: check it in vCenter, then approve", nodes["approve_post_snap"]["approval"]["description"])
        self.assertEqual(wf["playbooks"].count("playbooks/servicenow_clone_snapshot_dev.yml"), 2)
        tpl = next(t for t in cat["job_templates"] if t["name"] == "ServiceNow clone - snapshot DEV")
        self.assertEqual(tpl["playbook"], "playbooks/servicenow_clone_snapshot_dev.yml")
        self.assertEqual(set(tpl["credentials"]), {"machine", "vmware"})
        q = {x["variable"]: x for x in tpl["survey"]}
        self.assertEqual(q["snclone_snapshot_kind"]["choices"], ["pre", "post"])
        self.assertIn("snclone_run_id", q)
        self.assertFalse(tpl["allow_simultaneous"])

    def test_snapshot_task_refuses_before_taking_and_reuses_snapshot_create(self):
        with open(os.path.join(REPO, "roles", "servicenow_clone", "tasks", "snapshot_dev.yml"), encoding="utf-8") as fh:
            t = yaml.safe_load(fh)
        names = [x["name"] for x in t]
        take = next(i for i, x in enumerate(t) if (x.get("ansible.builtin.include_role") or {}).get("tasks_from") == "snapshot_create.yml")
        for i, x in enumerate(t):
            if "ansible.builtin.fail" in x and "refuse" in x["name"].lower():
                self.assertLess(i, take, x["name"])
        self.assertEqual(t[take]["vars"]["vm_snapshot_name"], "{{ _snc_snap.name }}")
        self.assertIn("{{ snclone_run_id }}", t[take]["vars"]["vm_snapshot_description"])
        self.assertTrue(any("preflight marker" in n for n in names))
        with open(os.path.join(REPO, "roles", "vmware_vm", "tasks", "snapshot_create.yml"), encoding="utf-8") as fh:
            self.assertIn("memory_dump: false", fh.read())
        defs = yaml.safe_load(open(os.path.join(REPO, "roles", "servicenow_clone", "defaults", "main.yml"), encoding="utf-8"))
        self.assertEqual(defs["snclone_dev_vm_name"], "")
        self.assertIs(defs["snclone_dev_vm_quiesce"], False)


class DocsAndCredentialsTests(unittest.TestCase):
    def test_all_error_codes_documented_in_runbook(self):
        with open(os.path.join(REPO, "docs", "SERVICENOW_CLONE.md"), encoding="utf-8") as fh:
            doc = fh.read()
        for n in range(1, 27):
            code = "SA-SNCL-%02d" % n
            self.assertIn("### %s" % code, doc, "Missing troubleshooting section for %s" % code)
        with open(os.path.join(REPO, "docs", "SERVICENOW_CLONE_ACCESS.md"), encoding="utf-8") as fh:
            adoc = fh.read()
        for n in range(19, 27):
            code = "SA-SNCL-%02d" % n
            self.assertIn(code, adoc, "Missing %s in SERVICENOW_CLONE_ACCESS.md" % code)
        self.assertNotIn("/usr/bin/podman cp", adoc)
        self.assertNotIn("no_root_squash", adoc)
        self.assertIn("unprivileged", adoc.lower())
        self.assertIn("What `svc_aap` Can Still Do", adoc)
        self.assertIn("snclone_dump_skip_triggers", adoc)
        self.assertIn("/usr/bin/podman exec -i -u mysql mariadb mariadb *", adoc)
        self.assertIn("/usr/bin/podman exec -i -u mysql mariadb mariadb-dump *", adoc)
        self.assertIn("/usr/bin/podman exec -i mariadb /bin/sh /root/.snclone/sys_prop_script.sh", adoc)
        self.assertIn("runs the copied script as container root - only an admin (set up access) can change it", adoc)
        self.assertIn("verification at set-up time only", adoc.lower())
        self.assertIn("between export and DROP", adoc)

    def test_item3_separate_prod_and_dev_admin_credential_types(self):
        self.assertFalse(os.path.exists(os.path.join(REPO, "aap", "credential_types", "servicenow_clone_admin_db.yml")))
        for fname, env_u, env_p in (
            ("servicenow_clone_prod_db.yml", "SNCLONE_PROD_USER", "SNCLONE_PROD_PASSWORD"),
            ("servicenow_clone_dev_db.yml", "SNCLONE_DEV_USER", "SNCLONE_DEV_PASSWORD"),
            ("servicenow_clone_prod_admin_db.yml", "SNCLONE_ADMIN_PROD_USER", "SNCLONE_ADMIN_PROD_PASSWORD"),
            ("servicenow_clone_dev_admin_db.yml", "SNCLONE_ADMIN_DEV_USER", "SNCLONE_ADMIN_DEV_PASSWORD"),
        ):
            with open(os.path.join(REPO, "aap", "credential_types", fname), encoding="utf-8") as fh:
                ct = yaml.safe_load(fh)
            fields = {f["id"]: f for f in ct["inputs"]["fields"]}
            self.assertTrue(fields["password"].get("secret"), fname)
            self.assertEqual(set(ct["injectors"]["env"]), {env_u, env_p})
            self.assertNotIn("extra_vars", ct["injectors"])

    def test_workflow_starts_with_check_access_before_preflight(self):
        with open(os.path.join(REPO, "aap", "job_templates.yml"), encoding="utf-8") as fh:
            cat = yaml.safe_load(fh)
        wf = next(w for w in cat["workflows"] if w["name"] == "ServiceNow - clone PROD to DEV")
        self.assertEqual(wf["nodes"][0]["id"], "check_access")
        self.assertEqual(wf["nodes"][0]["template"], "ServiceNow clone - check access")
        self.assertEqual(wf["nodes"][0]["success"], ["preflight"])
        self.assertEqual(wf["nodes"][1]["id"], "preflight")
        self.assertEqual(wf["nodes"][1]["template"], "ServiceNow clone - 01 preflight")
        by_name = {t["name"]: t for t in cat["job_templates"]}
        self.assertIn("ServiceNow clone - set up access", by_name)
        self.assertIn("ServiceNow clone - check access", by_name)
        # Gated templates require AAP credential for workflow approval check; AAP DB creds ONLY on set up access
        self.assertIn("snclone_prod_db", by_name["ServiceNow clone - set up access"]["credentials"])
        self.assertIn("snclone_dev_db", by_name["ServiceNow clone - set up access"]["credentials"])
        for routine in (
            "ServiceNow clone - check access",
            "ServiceNow clone - 01 preflight",
            "ServiceNow clone - 02 PROD dump",
            "ServiceNow clone - 07 drop and create DEV",
            "ServiceNow clone - 15 start DEV and verify",
        ):
            all_creds = set(by_name[routine].get("credentials") or []) | set(by_name[routine].get("optional_credentials") or [])
            self.assertNotIn("snclone_prod_db", all_creds, routine)
            self.assertNotIn("snclone_dev_db", all_creds, routine)
        self.assertIn("aap", by_name["ServiceNow clone - 07 drop and create DEV"]["credentials"])
        self.assertIn("aap", by_name["ServiceNow clone - 15 start DEV and verify"]["credentials"])

    def test_role_defaults_have_39_keep_tables(self):
        with open(os.path.join(REPO, "roles", "servicenow_clone", "defaults", "main.yml"), encoding="utf-8") as fh:
            defs = yaml.safe_load(fh)
        self.assertEqual(tuple(defs["snclone_keep_tables"]), C.DEFAULT_KEEP_TABLES)
        self.assertEqual(defs["snclone_saml_import_table"], "")
        self.assertEqual(defs["snclone_runtime_reset_tables"], list(C.RUNTIME_RESET_TABLES))
        self.assertEqual(defs["snclone_email_disable_properties"], list(C.EMAIL_DISABLE_PROPERTIES))
        self.assertEqual(defs["snclone_service_user"], "svc_aap")
        self.assertEqual(defs["snclone_container_client_user"], "mysql")
        self.assertEqual(defs["snclone_prod_client_cnf"], "/etc/snclone/svc_aap.cnf")
        self.assertEqual(defs["snclone_dev_client_cnf"], "/etc/snclone/svc_aap.cnf")
        self.assertEqual(defs["snclone_workflow_template_id"], 0)
        self.assertEqual(defs["snclone_property_script_source"], "")
        self.assertNotIn("snclone_property_script", defs)
        self.assertFalse(defs["snclone_dump_skip_triggers"])
        self.assertIn("--no-tablespaces", C.DUMP_BASE_FLAGS)

    def test_filter_module_exposes_all_filters(self):
        fm = F.FilterModule().filters()
        for name in (
            "snclone_resolve_keep_tables",
            "snclone_validate_identifier",
            "snclone_validate_run_id",
            "snclone_format_error",
            "snclone_evaluate_preflight",
            "snclone_evaluate_space",
            "snclone_build_report",
            "snclone_analyze_prop_sql",
            "snclone_compare_tables",
            "snclone_validate_saml",
            "snclone_compare_grants",
            "snclone_evaluate_sudo",
            "snclone_evaluate_check_access",
            "snclone_redact_grants",
            "snclone_escape_grant_db",
            "snclone_check_distinct",
            "snclone_validate_reset_tables",
            "snclone_snapshot_name",
            "snclone_evaluate_snapshot",
        ):
            self.assertIn(name, fm)


class GrantComparisonAndRedactionTests(unittest.TestCase):
    def test_sql_string_literal_is_coercible_and_safe(self):
        lit = C.sql_string_literal("glide.email.read.active")
        self.assertEqual(lit, "'glide.email.read.active'")
        self.assertEqual(C.sql_hex_literal("it's\\test"), "'it''s\\\\test'")
        self.assertNotIn("CONVERT(", lit)
        with self.assertRaises(ValueError):
            C.sql_string_literal("bad\x00null")

    def test_redact_grant_lines_strips_password_hashes(self):
        lines = [
            "GRANT USAGE ON *.* TO `svc_aap`@`localhost` IDENTIFIED BY PASSWORD '*FBAB4614E0F93FE8CC48A9DECA0A2A8AAF7AD7FA'",
            "GRANT SELECT, SHOW VIEW, TRIGGER ON `servicenow\\_prod`.* TO `svc_aap`@`localhost`",
        ]
        red = C.redact_grant_lines(lines)
        self.assertNotIn("FBAB4614E0F93FE8CC48A9DECA0A2A8AAF7AD7FA", "\n".join(red))
        self.assertIn("IDENTIFIED BY PASSWORD '<redacted>'", red[0])

    def test_item2_prod_grants_exact_select_show_view_trigger_only(self):
        grants = [
            "GRANT USAGE ON *.* TO `svc_aap`@`localhost` IDENTIFIED BY PASSWORD '*ABCD1234'",
            "GRANT SELECT, SHOW VIEW, TRIGGER ON `servicenow\\_prod`.* TO `svc_aap`@`localhost`",
        ]
        res = F.snclone_compare_grants(grants, "prod", "servicenow_prod")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["missing"], [])
        self.assertEqual(res["extra"], [])

        # LOCK TABLES and EVENT are now flagged as extra on PROD!
        extra_le = [
            "GRANT USAGE ON *.* TO `svc_aap`@`localhost`",
            "GRANT SELECT, SHOW VIEW, TRIGGER, EVENT, LOCK TABLES ON `servicenow\\_prod`.* TO `svc_aap`@`localhost`",
        ]
        res_le = C.compare_grants(extra_le, "prod", "servicenow_prod")
        self.assertFalse(res_le["ok"])
        joined = " | ".join(res_le["extra"])
        self.assertIn("LOCK TABLES", joined)
        self.assertIn("EVENT", joined)

    def test_prod_grants_missing_privilege_fails(self):
        grants = [
            "GRANT USAGE ON *.* TO `svc_aap`@`localhost`",
            "GRANT SELECT, SHOW VIEW ON `servicenow\\_prod`.* TO `svc_aap`@`localhost`",
        ]
        res = C.compare_grants(grants, "prod", "servicenow_prod")
        self.assertFalse(res["ok"])
        self.assertEqual(res["missing"], ["TRIGGER"])
        self.assertEqual(res["extra"], [])

        # Gate2 I: with skip_triggers=True, SELECT + SHOW VIEW passes and TRIGGER is flagged as extra
        res_skip = F.snclone_compare_grants(grants, "prod", "servicenow_prod", skip_triggers=True)
        self.assertTrue(res_skip["ok"], res_skip)
        with_trig = [
            "GRANT USAGE ON *.* TO `svc_aap`@`localhost`",
            "GRANT SELECT, SHOW VIEW, TRIGGER ON `servicenow\\_prod`.* TO `svc_aap`@`localhost`",
        ]
        res_skip_extra = C.compare_grants(with_trig, "prod", "servicenow_prod", skip_triggers=True)
        self.assertFalse(res_skip_extra["ok"])
        self.assertTrue(any("TRIGGER" in x for x in res_skip_extra["extra"]))
        plan_skip = C.build_access_sql_plan("prod", "servicenow_prod", "svc_aap", skip_triggers=True)
        self.assertTrue(any("GRANT SELECT, SHOW VIEW ON" in s for s in plan_skip))
        self.assertFalse(any("TRIGGER" in s for s in plan_skip))

    def test_prod_grants_flags_global_grant_option_write_and_unescaped_wildcard(self):
        grants = [
            "GRANT PROCESS ON *.* TO `svc_aap`@`localhost` WITH GRANT OPTION",
            "GRANT SELECT, INSERT, SHOW VIEW, TRIGGER ON `servicenow_prod`.* TO `svc_aap`@`localhost`",
        ]
        res = C.compare_grants(grants, "prod", "servicenow_prod")
        self.assertFalse(res["ok"])
        self.assertTrue(res["has_grant_option"])
        self.assertEqual(res["global_privileges"], ["PROCESS"])
        self.assertTrue(res["unescaped_wildcard"])
        joined = " | ".join(res["extra"])
        self.assertIn("GRANT OPTION", joined)
        self.assertIn("PROCESS", joined)
        self.assertIn("INSERT", joined)
        self.assertIn("unescaped underscore", joined)

    def test_dev_grants_exact_pass_and_missing_or_extra_fail(self):
        ok_grants = [
            "GRANT USAGE ON *.* TO `svc_aap`@`localhost` IDENTIFIED BY PASSWORD '*1234'",
            "GRANT ALL PRIVILEGES ON `servicenow\\_dev`.* TO `svc_aap`@`localhost`",
        ]
        self.assertTrue(C.compare_grants(ok_grants, "dev", "servicenow_dev")["ok"])

        missing_grants = [
            "GRANT USAGE ON *.* TO `svc_aap`@`localhost`",
            "GRANT SELECT, INSERT, UPDATE ON `servicenow\\_dev`.* TO `svc_aap`@`localhost`",
        ]
        res_miss = C.compare_grants(missing_grants, "dev", "servicenow_dev")
        self.assertFalse(res_miss["ok"])
        self.assertEqual(res_miss["missing"], ["ALL PRIVILEGES"])

        extra_grants = [
            "GRANT ALL PRIVILEGES ON *.* TO `svc_aap`@`localhost` WITH GRANT OPTION",
            "GRANT ALL PRIVILEGES ON `servicenow\\_dev`.* TO `svc_aap`@`localhost`",
        ]
        res_ex = C.compare_grants(extra_grants, "dev", "servicenow_dev")
        self.assertFalse(res_ex["ok"])
        self.assertTrue(res_ex["has_grant_option"])

        unescaped = [
            "GRANT USAGE ON *.* TO `svc_aap`@`localhost`",
            "GRANT ALL PRIVILEGES ON `servicenow_dev`.* TO `svc_aap`@`localhost`",
        ]
        res_un = C.compare_grants(unescaped, "dev", "servicenow_dev")
        self.assertFalse(res_un["ok"])
        self.assertTrue(res_un["unescaped_wildcard"])


class SudoListParsingTests(unittest.TestCase):
    DB_SUDO_L = (
        "Matching Defaults entries for svc_aap on sndb-prod01:\n"
        "    !visiblepw, always_set_home, !requiretty\n\n"
        "User svc_aap may run the following commands on sndb-prod01:\n"
        "    (root) NOPASSWD: /usr/bin/podman inspect --format {{.State.Status}}|{{.Id}}|{{.ImageName}} mariadb, "
        "/usr/bin/podman exec -i -u mysql mariadb mariadb *, "
        "/usr/bin/podman exec -i -u mysql mariadb mariadb-dump *\n"
    )
    DEV_DB_SUDO_WITH_PROP_L = (
        "Matching Defaults entries for svc_aap on sndb-dev01:\n"
        "    !visiblepw, always_set_home, !requiretty\n\n"
        "User svc_aap may run the following commands on sndb-dev01:\n"
        "    (root) NOPASSWD: /usr/bin/podman inspect --format {{.State.Status}}|{{.Id}}|{{.ImageName}} mariadb, "
        "/usr/bin/podman exec -i -u mysql mariadb mariadb *, "
        "/usr/bin/podman exec -i -u mysql mariadb mariadb-dump *, "
        "/usr/bin/podman exec -i mariadb /bin/sh /root/.snclone/sys_prop_script.sh\n"
    )
    DEV_APP_SUDO_L = (
        "User svc_aap may run the following commands on snapp-dev01:\n"
        "    (root) NOPASSWD: /usr/bin/systemctl stop servicenow-dev.service, "
        "/usr/bin/systemctl start servicenow-dev.service, "
        "/usr/bin/systemctl is-active servicenow-dev.service\n"
    )

    def test_item1_valid_locked_down_sudoers_pass_for_prod_dev_and_app(self):
        ev_p = F.snclone_evaluate_sudo(self.DB_SUDO_L, "prod_db", "mariadb", ["servicenow-dev.service"])
        self.assertTrue(ev_p["ok"], ev_p)
        self.assertEqual(ev_p["missing_required"], [])
        self.assertEqual(ev_p["allowed_forbidden"], [])

        ev_d = C.evaluate_sudo_access(self.DB_SUDO_L, "dev_db", "mariadb", ["servicenow-dev.service"])
        self.assertTrue(ev_d["ok"], ev_d)

        ev_a = C.evaluate_sudo_access(self.DEV_APP_SUDO_L, "dev_app", "mariadb", ["servicenow-dev.service"])
        self.assertTrue(ev_a["ok"], ev_a)

    def test_item1_rejects_podman_cp_u0_shell_wildcard_inspect_and_systemctl_on_db(self):
        # podman cp -> rejected!
        with_cp = self.DB_SUDO_L + "    (root) NOPASSWD: /usr/bin/podman cp mariadb\\:* *\n"
        ev_cp = C.evaluate_sudo_access(with_cp, "prod_db", "mariadb")
        self.assertFalse(ev_cp["ok"])
        self.assertTrue(any("podman cp" in x for x in ev_cp["allowed_forbidden"]), ev_cp)

        # podman exec -u 0 -> rejected!
        with_u0 = self.DB_SUDO_L + "    (root) NOPASSWD: /usr/bin/podman exec -u 0 -i mariadb mariadb *\n"
        ev_u0 = C.evaluate_sudo_access(with_u0, "prod_db", "mariadb")
        self.assertFalse(ev_u0["ok"])
        self.assertTrue(any("-u 0" in x for x in ev_u0["allowed_forbidden"]), ev_u0)

        # wildcard inspect --format * -> rejected!
        wild_insp = self.DB_SUDO_L.replace("{{.State.Status}}|{{.Id}}|{{.ImageName}}", "*")
        ev_wi = C.evaluate_sudo_access(wild_insp, "prod_db", "mariadb")
        self.assertFalse(ev_wi["ok"])
        self.assertTrue(any("Config.Env" in x for x in ev_wi["allowed_forbidden"]), ev_wi)

        # wildcard podman exec -i mariadb * (allows shell!) -> rejected!
        wild_exec = (
            "User svc_aap may run the following commands on h:\n"
            "    (root) NOPASSWD: /usr/bin/podman inspect --format {{.State.Status}}|{{.Id}}|{{.ImageName}} mariadb, "
            "/usr/bin/podman exec -i mariadb *\n"
        )
        ev_we = C.evaluate_sudo_access(wild_exec, "prod_db", "mariadb")
        self.assertFalse(ev_we["ok"])
        self.assertTrue(any("shell" in x for x in ev_we["allowed_forbidden"]), ev_we)

        # systemctl on DEV DB VM -> rejected!
        db_with_sys = self.DB_SUDO_L + "    (root) NOPASSWD: /usr/bin/systemctl stop servicenow-dev.service\n"
        ev_sys = C.evaluate_sudo_access(db_with_sys, "dev_db", "mariadb", ["servicenow-dev.service"])
        self.assertFalse(ev_sys["ok"])
        self.assertTrue(any("systemctl" in x for x in ev_sys["allowed_forbidden"]), ev_sys)

        # ALL -> rejected!
        broad_all = "User svc_aap may run the following commands on h:\n    (ALL) NOPASSWD: ALL\n"
        ev_all = C.evaluate_sudo_access(broad_all, "prod_db", "mariadb")
        self.assertFalse(ev_all["ok"])
        self.assertTrue(ev_all["has_wildcard_all"])

    def test_missing_nopasswd_or_missing_unit_fails(self):
        passwd_only = "User svc_aap may run the following commands on h:\n    (root) PASSWD: /usr/bin/podman inspect --format {{.State.Status}}|{{.Id}}|{{.ImageName}} mariadb\n"
        ev = C.evaluate_sudo_access(passwd_only, "prod_db", "mariadb")
        self.assertFalse(ev["ok"])
        self.assertTrue(ev["missing_required"])

        wrong_unit = self.DEV_APP_SUDO_L.replace("servicenow-dev.service", "other.service")
        ev2 = C.evaluate_sudo_access(wrong_unit, "dev_app", "mariadb", ["servicenow-dev.service"])
        self.assertFalse(ev2["ok"])
        self.assertEqual(len(ev2["missing_required"]), 3)

    def test_dev_property_script_exact_sudoers_rule_and_client_argv(self):
        # DEV DB VM with exact 4th rule passes when require_property_script=True (and also when False)
        ev_dev_ok = F.snclone_evaluate_sudo(
            self.DEV_DB_SUDO_WITH_PROP_L, "dev_db", "mariadb", ["servicenow-dev.service"], require_property_script=True
        )
        self.assertTrue(ev_dev_ok["ok"], ev_dev_ok)
        self.assertEqual(ev_dev_ok["missing_required"], [])
        self.assertEqual(ev_dev_ok["allowed_forbidden"], [])

        # Missing 4th rule fails on DEV DB VM when property script is configured
        ev_dev_miss = C.evaluate_sudo_access(
            self.DB_SUDO_L, "dev_db", "mariadb", ["servicenow-dev.service"], require_property_script=True
        )
        self.assertFalse(ev_dev_miss["ok"])
        self.assertTrue(any("/root/.snclone/sys_prop_script.sh" in m for m in ev_dev_miss["missing_required"]))

        # Trailing wildcard on property script rule is FORBIDDEN (no extra args allowed)
        wild_prop = self.DEV_DB_SUDO_WITH_PROP_L.replace(
            "/root/.snclone/sys_prop_script.sh",
            "/root/.snclone/sys_prop_script.sh *",
        )
        ev_wild = C.evaluate_sudo_access(wild_prop, "dev_db", "mariadb", require_property_script=True)
        self.assertFalse(ev_wild["ok"])
        self.assertTrue(any("extra args" in f for f in ev_wild["allowed_forbidden"]), ev_wild)

        # Property script rule on PROD DB VM is FORBIDDEN
        ev_prod_bad = C.evaluate_sudo_access(self.DEV_DB_SUDO_WITH_PROP_L, "prod_db", "mariadb")
        self.assertFalse(ev_prod_bad["ok"])
        self.assertTrue(any("property script on prod_db" in f for f in ev_prod_bad["allowed_forbidden"]), ev_prod_bad)

        # ContainerClient runs EXACT sudo -n podman exec -i <ctr> /bin/sh /root/.snclone/sys_prop_script.sh (root on DEV) with stdin closed
        c = M.ContainerClient("/usr/bin/podman", "mariadb", use_sudo=True, sudo_bin="sudo", client_cnf="/etc/snclone/svc_aap.cnf")
        captured = {}

        def _fake_run(argv, stdin_data=None, timeout=300, extra_env=None):
            captured["argv"] = argv
            captured["stdin_data"] = stdin_data
            return 0, "-- ok\n", ""

        with mock.patch.object(M, "_run_cmd", side_effect=_fake_run):
            rc, out, _err = c.run_in_container_property_script(timeout=120)
        self.assertEqual(rc, 0)
        self.assertEqual(
            captured["argv"],
            ["sudo", "-n", "/usr/bin/podman", "exec", "-i", "mariadb", "/bin/sh", "/root/.snclone/sys_prop_script.sh"],
        )
        self.assertIsNone(captured["stdin_data"], "stdin must be closed (DEVNULL)")
        # Non-admin svc_aap client can NEVER inspect or write /root/.snclone
        with self.assertRaises(RuntimeError):
            c.write_in_container_property_script(b"#!/bin/sh\n", "0" * 64)
        with self.assertRaises(RuntimeError):
            c.inspect_in_container_property_script()


class CheckAccessEvaluatorTests(unittest.TestCase):
    def _ok_db(self, role, db):
        grants = (
            ["GRANT USAGE ON *.* TO `svc_aap`@`localhost`", "GRANT SELECT, SHOW VIEW, TRIGGER ON `%s`.* TO `svc_aap`@`localhost`" % C.escape_grant_db(db)]
            if role == "prod"
            else ["GRANT USAGE ON *.* TO `svc_aap`@`localhost`", "GRANT ALL PRIVILEGES ON `%s`.* TO `svc_aap`@`localhost`" % C.escape_grant_db(db)]
        )
        return {
            "host": "sndb-%s01.corp.example.mil" % role,
            "container": "mariadb",
            "db": db,
            "container_running": True,
            "container_state": "running",
            "binaries": {"client": "mariadb", "dump": "mariadb-dump"},
            "auth_ok": True,
            "version": "10.6.28-MariaDB",
            "current_user": "svc_aap@localhost",
            "grants_check": C.compare_grants(grants, role, db),
            "sudo": {"checked": True, "list_ok": True, "eval": {"ok": True, "rules_count": 3, "missing_required": [], "allowed_forbidden": [], "has_wildcard_all": False}},
            "backup_access": {"checked": True, "ok": True, "detail": "host-write(0600)->container-read OK"},
        }

    def test_check_access_green_and_coded_failures(self):
        prod = self._ok_db("prod", "servicenow_prod")
        dev = self._ok_db("dev", "servicenow_dev")
        dev["property_script_check"] = {
            "configured": True,
            "container_path": C.FIXED_PROPERTY_SCRIPT_PATH,
            "sudo_rule_ok": True,
            "verification_scope": "set_up_time_only",
        }
        ok_res = F.snclone_evaluate_check_access({"prod": prod, "dev": dev, "apps": [], "expected_mariadb_prefix": "10.6."})
        self.assertTrue(ok_res["ok"], ok_res["errors"])
        prop_chk = [c for c in ok_res["checks"] if c["check"] == "DEV property script"]
        self.assertEqual(len(prop_chk), 1)
        self.assertEqual(prop_chk[0]["status"], "PASS")
        self.assertIn("set-up time", prop_chk[0]["detail"])

        dev_skip = dict(dev, property_script_check={"configured": False, "container_path": C.FIXED_PROPERTY_SCRIPT_PATH, "sudo_rule_ok": True})
        skip_res = F.snclone_evaluate_check_access({"prod": prod, "dev": dev_skip, "apps": [], "expected_mariadb_prefix": "10.6."})
        self.assertTrue(skip_res["ok"])
        self.assertEqual([c for c in skip_res["checks"] if c["check"] == "DEV property script"][0]["status"], "SKIP")

        bad_prod = dict(prod)
        bad_prod["sudo"] = {"checked": True, "list_ok": True, "eval": {"ok": False, "has_wildcard_all": True, "missing_required": [], "allowed_forbidden": ["shell (/bin/sh)"]}}
        bad_prod["grants_check"] = C.compare_grants(
            ["GRANT PROCESS ON *.* TO `svc_aap`@`localhost`", "GRANT SELECT, LOCK TABLES ON `servicenow\\_prod`.* TO `svc_aap`@`localhost`"],
            "prod",
            "servicenow_prod",
        )
        bad_prod["version"] = "11.4.2-MariaDB"
        bad_prod["binaries"] = {"client": "mariadb", "dump": ""}
        bad_prod["backup_access"] = {"checked": True, "ok": False, "error": "host cannot write /backup"}

        bad_res = F.snclone_evaluate_check_access({"prod": bad_prod, "dev": dev, "apps": [], "expected_mariadb_prefix": "10.6."})
        self.assertFalse(bad_res["ok"])
        codes = {e["code"] for e in bad_res["errors"]}
        self.assertTrue({"SA-SNCL-19", "SA-SNCL-20", "SA-SNCL-21", "SA-SNCL-22", "SA-SNCL-23", "SA-SNCL-24"} <= codes, codes)


class Gate3SecurityHardeningTests(unittest.TestCase):
    """Gate3 items 1-6: non-root -u mysql client & socket audit, workflow template ID, write-once preflight,
    DROP data-evidence validation, O_NOFOLLOW + root-only stat checks on property script, mktemp in root-only dir."""

    def test_gate3_1_root_client_sudoers_refused_and_socket_auth_reported_and_warned(self):
        # Old container-root client sudoers rule (missing -u mysql) MUST be refused!
        old_root_sudo = (
            "User svc_aap may run the following commands on sndb-prod01:\n"
            "    (root) NOPASSWD: /usr/bin/podman inspect --format {{.State.Status}}|{{.Id}}|{{.ImageName}} mariadb, "
            "/usr/bin/podman exec -i mariadb mariadb *, "
            "/usr/bin/podman exec -i mariadb mariadb-dump *\n"
        )
        ev_old = C.evaluate_sudo_access(old_root_sudo, "prod_db", "mariadb")
        self.assertFalse(ev_old["ok"])
        self.assertTrue(any("container root" in x for x in ev_old["allowed_forbidden"]), ev_old)
        self.assertTrue(any("-u mysql" in x for x in ev_old["missing_required"]), ev_old)

        # mysql.global_priv parser catches unix_socket and ed25519+unix_socket for root and mysql (no hashes leaked)
        rows = [
            ("localhost", "root", json.dumps({"access": 18446744073709551615, "plugin": "mysql_native_password", "authentication_string": "*SECRETHASH", "auth_or": [{"plugin": "unix_socket"}]})),
            ("localhost", "mysql", json.dumps({"access": 1024, "plugin": "ed25519", "authentication_string": "EDSECRET", "auth_or": [{"plugin": "unix_socket"}]})),
            ("localhost", "alias_admin", json.dumps({"access": 255, "plugin": "unix_socket", "authentication_string": "mysql"})),
            ("localhost", "svc_aap", json.dumps({"access": 0, "plugin": "mysql_native_password", "authentication_string": "*SVCHASH"})),
        ]
        found = C.parse_socket_auth_accounts(rows, os_users=("root", "mysql"))
        self.assertEqual(len(found), 3, found)
        by_acct = {r["account"]: r for r in found}
        self.assertEqual(by_acct["'root'@'localhost'"]["os_user"], "root")
        self.assertEqual(by_acct["'mysql'@'localhost'"]["auth_type"], "ed25519+unix_socket")
        self.assertEqual(by_acct["'alias_admin'@'localhost'"]["os_user"], "mysql")
        self.assertNotIn("SECRETHASH", str(found))
        self.assertNotIn("EDSECRET", str(found))

        # check_access warns when 'mysql'@'localhost' has a socket login with privileges
        g_ev = C.evaluate_socket_user_grants([
            "GRANT USAGE ON *.* TO `mysql`@`localhost`",
            "GRANT SELECT ON `servicenow\\_prod`.* TO `mysql`@`localhost`",
        ])
        self.assertTrue(g_ev["has_privileges"])
        g_usage_only = C.evaluate_socket_user_grants(["GRANT USAGE ON *.* TO `mysql`@`localhost`"])
        self.assertFalse(g_usage_only["has_privileges"])

        prod_ok = CheckAccessEvaluatorTests()._ok_db("prod", "servicenow_prod")
        dev_ok = CheckAccessEvaluatorTests()._ok_db("dev", "servicenow_dev")
        prod_ok["client_user_socket_check"] = {
            "checked": True,
            "client_user": "mysql",
            "socket_login_ok": True,
            "has_privileges": True,
            "account": "mysql@localhost",
            "privileges": ["SELECT ON servicenow_prod.*"],
        }
        res_warn = C.evaluate_check_access(prod_ok, dev_ok, app_results=())
        self.assertTrue(res_warn["ok"], "socket login with privileges is a warning, not a hard error")
        self.assertTrue(any("mysql@localhost" in w for w in res_warn["warnings"]), res_warn["warnings"])
        sock_checks = [c for c in res_warn["checks"] if c["check"] == "PROD client-user socket login"]
        self.assertEqual(sock_checks[0]["status"], "WARN")

    def test_gate3_3_preflight_refuses_existing_run_with_later_or_preflight_marker(self):
        class _FakeFail(BaseException):
            def __init__(self, kwargs):
                super().__init__(kwargs.get("msg", ""))
                self.kwargs = kwargs

        class _FakeModule:
            def __init__(self, check_mode=False):
                self.check_mode = check_mode

            def fail_json(self, **kwargs):
                raise _FakeFail(kwargs)

            def exit_json(self, **kwargs):
                return kwargs

        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run-existing")
            os.makedirs(run_dir)
            orig_pref = M._build_marker("run-existing", "preflight", 1, outputs={}, extra={"dev_identity": {"db": "servicenow_dev"}})
            pref_path = os.path.join(run_dir, C.STAGE_MARKERS["preflight"])
            M._atomic_write_json(pref_path, orig_pref, mode=0o600)
            drop_path = os.path.join(run_dir, C.STAGE_MARKERS["drop_create"])
            M._atomic_write_json(drop_path, M._build_marker("run-existing", "drop_create", 1, outputs={}), mode=0o600)

            params = {
                "run_id": "run-existing",
                "backup_host_dir": td,
                "plan_data": {"dev": {"db": "other_dev"}},
                "marker_data": {"dev_identity": {"db": "other_dev"}},
            }
            # Refuses in run mode AND check mode when later-stage marker exists, leaving preflight untouched
            for cm in (False, True):
                with self.assertRaises(_FakeFail) as ctx:
                    M._action_init_run_dir(_FakeModule(check_mode=cm), params)
                self.assertEqual(ctx.exception.kwargs["error_code"], "SA-SNCL-11")
                self.assertIn("later-stage", ctx.exception.kwargs["msg"].lower())
                self.assertEqual(M._read_json(pref_path)["dev_identity"]["db"], "servicenow_dev")

            # Also refuses when only preflight marker exists (identity is write-once)
            os.unlink(drop_path)
            with self.assertRaises(_FakeFail) as ctx2:
                M._action_init_run_dir(_FakeModule(check_mode=False), params)
            self.assertEqual(ctx2.exception.kwargs["error_code"], "SA-SNCL-11")
            self.assertEqual(M._read_json(pref_path)["dev_identity"]["db"], "servicenow_dev")

    def test_gate3_4_drop_refuses_old_format_or_incomplete_prod_dump_marker(self):
        class _FakeFail(BaseException):
            def __init__(self, kwargs):
                super().__init__(kwargs.get("msg", ""))
                self.kwargs = kwargs

        class _FakeModule:
            check_mode = False

            def fail_json(self, **kwargs):
                raise _FakeFail(kwargs)

            def exit_json(self, **kwargs):
                return kwargs

        # Direct helper checks
        self.assertFalse(C.validate_prod_dump_data_evidence({"prod_base_table_count": 2, "create_table_count": 2, "trailer_ok": True})["ok"])
        self.assertFalse(C.validate_prod_dump_data_evidence({"prod_base_table_count": 2, "create_table_count": 2, "trailer_ok": True, "non_empty_prod_tables": ["incident"]})["ok"])
        self.assertFalse(C.validate_prod_dump_data_evidence({"prod_base_table_count": 2, "create_table_count": 2, "trailer_ok": True, "non_empty_prod_tables": ["incident"], "insert_tables": [], "insert_table_count": 0})["ok"])
        self.assertTrue(C.validate_prod_dump_data_evidence({"prod_base_table_count": 2, "create_table_count": 2, "trailer_ok": True, "non_empty_prod_tables": ["incident"], "insert_tables": ["incident"], "insert_table_count": 1})["ok"])

        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run-oldfmt")
            exp_dir = os.path.join(run_dir, "dev_exports")
            os.makedirs(exp_dir)
            plan_path = os.path.join(run_dir, "plan.json")
            M._atomic_write_json(plan_path, {"keep_tables": ["sys_properties"]}, mode=0o600)
            plan_sha, _ = M._sha256_file(plan_path)
            M._atomic_write_json(
                os.path.join(run_dir, C.STAGE_MARKERS["preflight"]),
                M._build_marker("run-oldfmt", "preflight", 1, outputs={"plan.json": plan_sha}, extra={"keep_tables": ["sys_properties"]}),
                mode=0o600,
            )
            dump_path = os.path.join(run_dir, "prod_servicenow_prod.sql.gz")
            with gzip.open(dump_path, "wt", encoding="utf-8") as gz:
                gz.write("CREATE TABLE `incident` (id INT);\n-- Dump completed\n")
            d_sha, _ = M._sha256_file(dump_path)
            exp_file = os.path.join(exp_dir, "dev_sys_properties.sql")
            with open(exp_file, "w", encoding="utf-8") as ef:
                ef.write("CREATE TABLE `sys_properties` (id INT);\n-- Dump completed\n")
            e_sha, _ = M._sha256_file(exp_file)
            # Old-format prod_dump marker (no non_empty_prod_tables, no insert_tables)
            M._atomic_write_json(
                os.path.join(run_dir, C.STAGE_MARKERS["prod_dump"]),
                M._build_marker("run-oldfmt", "prod_dump", 1, outputs={"prod_servicenow_prod.sql.gz": d_sha}, extra={
                    "dump_filename": "prod_servicenow_prod.sql.gz", "sha256": d_sha,
                    "create_table_count": 1, "prod_base_table_count": 1, "trailer_ok": True,
                }),
                mode=0o600,
            )
            M._atomic_write_json(
                os.path.join(run_dir, C.STAGE_MARKERS["dev_export"]),
                M._build_marker("run-oldfmt", "dev_export", 1, outputs={"dev_exports/dev_sys_properties.sql": e_sha}, extra={
                    "dev_db": "servicenow_dev",
                    "table_order": ["sys_properties"],
                    "tables": {"sys_properties": {"file": "dev_exports/dev_sys_properties.sql", "sha256": e_sha, "row_count": 0, "has_sys_id": False, "sys_id_sha256": ""}},
                }),
                mode=0o600,
            )
            with self.assertRaises(_FakeFail) as ctx:
                M._action_drop_create(_FakeModule(), {
                    "run_id": "run-oldfmt",
                    "db_name": "servicenow_dev",
                    "keep_tables": ["sys_properties"],
                    "backup_host_dir": td,
                    "backup_container_dir": "/backup",
                    "command_timeout": 60,
                    "podman_bin": "/usr/bin/podman",
                    "container": "mariadb",
                })
            self.assertEqual(ctx.exception.kwargs["error_code"], "SA-SNCL-04")
            self.assertIn("old-format", ctx.exception.kwargs["cause"].lower())

    def test_gate3_5_property_script_source_o_nofollow_and_root_stat_checks(self):
        with tempfile.TemporaryDirectory() as td:
            real_f = os.path.join(td, "real.sh")
            with open(real_f, "wb") as fh:
                fh.write(b"#!/bin/sh\necho ok\n")
            os.chmod(real_f, 0o700)
            link_f = os.path.join(td, "link.sh")
            os.symlink(real_f, link_f)

            # 1. Symlink refused via O_NOFOLLOW (even if ancestors were root-owned!)
            fake_root_dir = os.stat_result((stat.S_IFDIR | 0o700, 0, 0, 1, 0, 0, 0, 0, 0, 0))
            with mock.patch("os.lstat", return_value=fake_root_dir):
                ok_l, _b, _h, err_l = M._read_trusted_property_script_source(link_f)
            self.assertFalse(ok_l)
            self.assertIn("symlink", err_l.lower())

            # 2. Non-root owner refused
            fake_nonroot_file = os.stat_result((stat.S_IFREG | 0o700, 0, 0, 1, 1000, 1000, 18, 0, 0, 0))
            with mock.patch("os.lstat", return_value=fake_root_dir), mock.patch("os.fstat", return_value=fake_nonroot_file):
                ok_nr, _b, _h, err_nr = M._read_trusted_property_script_source(real_f)
            self.assertFalse(ok_nr)
            self.assertIn("owned by root", err_nr.lower())

            # 3. World-writable / group-writable refused
            for bad_mode in (0o702, 0o720):
                fake_w = os.stat_result((stat.S_IFREG | bad_mode, 0, 0, 1, 0, 0, 18, 0, 0, 0))
                with mock.patch("os.lstat", return_value=fake_root_dir), mock.patch("os.fstat", return_value=fake_w):
                    ok_w, _b, _h, err_w = M._read_trusted_property_script_source(real_f)
                self.assertFalse(ok_w, oct(bad_mode))
                self.assertIn("writable", err_w.lower())

            # 4. Writable ancestor directory refused
            fake_w_dir = os.stat_result((stat.S_IFDIR | 0o775, 0, 0, 1, 0, 0, 0, 0, 0, 0))
            with mock.patch("os.lstat", return_value=fake_w_dir):
                ok_ad, _b, _h, err_ad = M._read_trusted_property_script_source(real_f)
            self.assertFalse(ok_ad)
            self.assertIn("ancestor", err_ad.lower())

            # 5. Root-owned 0700 regular file in root-owned 0700 dir passes & hashes exact copied bytes
            fake_ok_file = os.stat_result((stat.S_IFREG | 0o700, 0, 0, 1, 0, 0, 18, 0, 0, 0))
            with mock.patch("os.lstat", return_value=fake_root_dir), mock.patch("os.fstat", return_value=fake_ok_file):
                ok_good, data, sha, err_g = M._read_trusted_property_script_source(real_f)
            self.assertTrue(ok_good, err_g)
            self.assertEqual(data, b"#!/bin/sh\necho ok\n")
            self.assertEqual(sha, hashlib.sha256(data).hexdigest())

    def test_gate3_6_admin_setup_temp_files_use_mktemp_in_root_only_dir(self):
        admin_c = M.ContainerClient("/usr/bin/podman", "mariadb", admin_mode=True)
        scripts = []

        def _cap_cnf(argv, stdin_data=None, timeout=30, extra_env=None):
            scripts.append(argv[argv.index("-c") + 1])
            return 0, "OK|999|999|700|999|999|600|999|999\n", ""

        with mock.patch.object(M, "_run_cmd", side_effect=_cap_cnf):
            ok_c, _st, _err = admin_c.write_in_container_cnf("/etc/snclone/svc_aap.cnf", "[client]\nuser=svc_aap\n", client_user="mysql")
        self.assertTrue(ok_c)

        def _cap_prop(argv, stdin_data=None, timeout=30, extra_env=None):
            scripts.append(argv[argv.index("-c") + 1])
            return 0, "OK|700|0|0|700|0|0|600|0|0|%s\n" % hashlib.sha256(b"x").hexdigest(), ""

        with mock.patch.object(M, "_run_cmd", side_effect=_cap_prop):
            ok_p, _info, _err = admin_c.write_in_container_property_script(b"x", hashlib.sha256(b"x").hexdigest())
        self.assertTrue(ok_p)

        for sc in scripts:
            self.assertIn("mktemp", sc)
            self.assertIn("chmod 0700 \"$rdir\" \"$tdir\"" if "$rdir" in sc else "chmod 0700 \"$dir\" \"$tdir\"", sc)
            self.assertIn("700|0|0", sc)
            self.assertIn("chmod 0600", sc)
            self.assertNotIn(".tmp.$$", sc)


class SnapshotName1570Tests(unittest.TestCase):
    def test_auto_run_id_is_not_doubled(self):
        self.assertEqual(C.dev_snapshot_name("snclone-20261204-1015", "pre"), "snclone-20261204-1015-pre")
        self.assertEqual(C.dev_snapshot_name("RUN7", "POST"), "snclone-RUN7-post")


if __name__ == "__main__":
    unittest.main()
