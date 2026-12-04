# -*- coding: utf-8 -*-
"""Jinja2 filter plugin for ServiceNow PROD -> DEV MariaDB clone-down (roles/servicenow_clone)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import os
import sys

_UTILS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "module_utils")
if _UTILS not in sys.path:
    sys.path.insert(0, _UTILS)

import site_servicenow_clone_common as C  # noqa: E402


def snclone_resolve_keep_tables(keep_tables, saml_import_table):
    return C.resolve_keep_tables(keep_tables, saml_import_table)


def snclone_validate_identifier(name, label="identifier"):
    ok, res = C.validate_identifier(name, label)
    return {"ok": ok, "value": res if ok else "", "error": "" if ok else res}


def snclone_validate_run_id(run_id):
    ok, res = C.validate_run_id(run_id)
    return {"ok": ok, "value": res if ok else "", "error": "" if ok else res}


def snclone_format_error(code, what, fix, cause="", log_ref=""):
    return C.format_error(code, what, fix, cause=cause, log_ref=log_ref)


def snclone_evaluate_preflight(payload):
    p = payload or {}
    return C.evaluate_preflight_plan(
        prod_info=p.get("prod") or {},
        dev_info=p.get("dev") or {},
        keep_tables=p.get("keep_tables") or C.DEFAULT_KEEP_TABLES,
        saml_import_table=p.get("saml_import_table") or "",
        space_info=p.get("space"),
        units_info=p.get("units"),
        saml_settings=p.get("saml_settings"),
        property_script_source=p.get("property_script_source") or "",
        expected_mariadb_prefix=p.get("expected_mariadb_prefix", "10.6."),
        require_mount=bool(p.get("require_mount", True)),
        mount_ok=bool(p.get("mount_ok", True)),
        runtime_reset_tables=p.get("runtime_reset_tables"),
    )


def snclone_evaluate_space(free_bytes, prod_bytes, attachment_doc_bytes=0, factor=1.3):
    return C.evaluate_space(free_bytes, prod_bytes, attachment_doc_bytes, factor)


def snclone_build_report(payload):
    p = payload or {}
    return C.build_clone_report(
        run_id=p.get("run_id") or "",
        site_label=p.get("site_label") or "SITEA",
        prod_ref=p.get("prod_ref") or "",
        dev_ref=p.get("dev_ref") or "",
        stages=p.get("stages") or {},
        warnings=p.get("warnings") or [],
        check_mode=bool(p.get("check_mode", False)),
        snapshots=p.get("snapshots") or [],
    )


def snclone_analyze_prop_sql(sql_text):
    return C.analyze_property_script_sql(sql_text)


def snclone_compare_tables(expected_tables, actual_tables):
    return C.compare_table_fingerprints(expected_tables, actual_tables)


def snclone_validate_saml(issuer, service_url, audience, prod_domain):
    return C.validate_saml_settings(issuer, service_url, audience, prod_domain)


def snclone_compare_grants(grant_lines, role, db_name, skip_triggers=False):
    return C.compare_grants(grant_lines, role, db_name, skip_triggers=bool(skip_triggers))


def snclone_evaluate_sudo(
    stdout_text,
    role,
    container="mariadb",
    dev_units=(),
    podman_bin="/usr/bin/podman",
    systemctl_bin="/usr/bin/systemctl",
    client_bin="mariadb",
    dump_bin="mariadb-dump",
    require_property_script=False,
    container_client_user=C.DEFAULT_CONTAINER_CLIENT_USER,
):
    return C.evaluate_sudo_access(
        stdout_text,
        role=role,
        container=container,
        dev_units=dev_units,
        podman_bin=podman_bin,
        systemctl_bin=systemctl_bin,
        client_bin=client_bin,
        dump_bin=dump_bin,
        require_property_script=bool(require_property_script),
        container_client_user=container_client_user,
    )


def snclone_evaluate_check_access(payload):
    p = payload or {}
    return C.evaluate_check_access(
        prod_res=p.get("prod"),
        dev_res=p.get("dev"),
        app_results=p.get("apps") or (),
        expected_mariadb_prefix=p.get("expected_mariadb_prefix", "10.6."),
        allow_extra_grants=bool(p.get("allow_extra_grants", False)),
    )


def snclone_redact_grants(grant_lines):
    return C.redact_grant_lines(grant_lines)


def snclone_escape_grant_db(db_name):
    return C.escape_grant_db(db_name)


def snclone_check_distinct(prod_info, dev_info, require_ids=True):
    return C.check_prod_dev_distinct(prod_info or {}, dev_info or {}, require_ids=bool(require_ids))


def snclone_validate_reset_tables(reset_tables, keep_tables=None):
    return C.validate_reset_tables(reset_tables, keep_tables=keep_tables)


def snclone_snapshot_name(run_id, kind):
    return C.dev_snapshot_name(run_id, kind)


def snclone_evaluate_snapshot(payload):
    p = payload or {}
    return C.evaluate_dev_snapshot(
        kind=p.get("kind"),
        run_id=p.get("run_id"),
        vm_name=p.get("vm_name"),
        vms=p.get("vms") or [],
        dev_hosts=p.get("dev_hosts") or [],
        existing_names=p.get("existing_names") or [],
    )


class FilterModule(object):
    def filters(self):
        return {
            "snclone_resolve_keep_tables": snclone_resolve_keep_tables,
            "snclone_validate_identifier": snclone_validate_identifier,
            "snclone_validate_run_id": snclone_validate_run_id,
            "snclone_format_error": snclone_format_error,
            "snclone_evaluate_preflight": snclone_evaluate_preflight,
            "snclone_evaluate_space": snclone_evaluate_space,
            "snclone_build_report": snclone_build_report,
            "snclone_snapshot_name": snclone_snapshot_name,
            "snclone_evaluate_snapshot": snclone_evaluate_snapshot,
            "snclone_analyze_prop_sql": snclone_analyze_prop_sql,
            "snclone_compare_tables": snclone_compare_tables,
            "snclone_validate_saml": snclone_validate_saml,
            "snclone_compare_grants": snclone_compare_grants,
            "snclone_evaluate_sudo": snclone_evaluate_sudo,
            "snclone_evaluate_check_access": snclone_evaluate_check_access,
            "snclone_redact_grants": snclone_redact_grants,
            "snclone_escape_grant_db": snclone_escape_grant_db,
            "snclone_check_distinct": snclone_check_distinct,
            "snclone_validate_reset_tables": snclone_validate_reset_tables,
        }
