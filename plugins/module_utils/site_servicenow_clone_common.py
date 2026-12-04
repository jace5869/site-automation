# -*- coding: utf-8 -*-
"""Shared pure-Python logic for ServiceNow PROD -> DEV MariaDB clone-down (roles/servicenow_clone).

Used by both the target-side Ansible module (roles/servicenow_clone/library/site_servicenow_clone.py)
and the controller-side filter plugin (plugins/filter/servicenow_clone_filters.py).
Standard library only.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import fnmatch
import hashlib
import json
import re

try:
    from urllib.parse import urlparse
except ImportError:  # pragma: no cover
    from urlparse import urlparse


DOC_REF = "docs/SERVICENOW_CLONE.md"

IDENT_RE = re.compile(r"^[A-Za-z0-9_]+$")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")
SAML_IMPORT_PLACEHOLDER = "<site_saml_user_import_table>"

# Exact 39 default keep-tables in export order (38 fixed + 1 site-specific SAML import table slot).
DEFAULT_KEEP_TABLES = (
    "sys_properties",
    "sys_kmf_crypto_module",
    "sys_kmf_algorithm",
    "sys_kmf_crypto_purpose",
    "sys_kmf_crypto_spec_algorithm",
    "sys_kmf_crypto_spec_template",
    "sys_kmf_ephemeral_key",
    "sys_kmf_external_key",
    "sys_kmf_instance_key",
    "sys_kmf_certificate",
    "sn_kmf_identity_group",
    "sn_kmf_identity_group_alias",
    "sn_kmf_identity_group_member",
    "sn_kmf_resolution_framework_log",
    "sys_kmf_key_metadata",
    "sys_kmf_module_key",
    "sys_kmf_wrapped_module_key",
    "sys_attachment",
    "sys_attachment_doc",
    "sys_certificate",
    "sso_properties",
    "sys_auth_profile",
    "saml2_update1",
    "saml2_update2",
    "ecc_agent",
    "ecc_queue",
    "ecc_agent_capability",
    "ecc_agent_capability_m2m",
    "ecc_agent_property",
    "ecc_agent_cluster",
    "saml2_assertion_attribute",
    "saml2_assertion_keystore",
    "saml2_assertion_producer",
    "saml2_update1_properties",
    SAML_IMPORT_PLACEHOLDER,
    "idp_certificate",
    "ecc_agent_cluster_m2m_agent",
    "ecc_agent_validation",
    "mid_server",
)

# Exact mysqldump/mariadb-dump flags from the site procedure + --no-tablespaces (avoids global PROCESS
# privilege on MariaDB 10.6) + --default-character-set=utf8mb4.
DUMP_BASE_FLAGS = (
    "-q",
    "--quote-names",
    "--allow-keywords",
    "--add-drop-table",
    "--hex-blob",
    "--extended-insert",
    "--skip-add-locks",
    "--skip-disable-keys",
    "--no-autocommit",
    "--single-transaction",
    "--no-tablespaces",
    "--default-character-set=utf8mb4",
)

DEFAULT_SERVICE_USER = "svc_aap"
DEFAULT_CONTAINER_CLIENT_USER = "mysql"
DEFAULT_CLIENT_CNF = "/etc/snclone/svc_aap.cnf"
FIXED_PROPERTY_SCRIPT_DIR = "/root/.snclone"
FIXED_ADMIN_TMP_DIR = "/root/.snclone/tmp"
FIXED_PROPERTY_SCRIPT_PATH = "/root/.snclone/sys_prop_script.sh"
FIXED_PROPERTY_SCRIPT_SHA256_PATH = "/root/.snclone/sys_prop_script.sha256"
EXPECTED_WORKFLOW_NAME = "ServiceNow - clone PROD to DEV"
CONTAINER_CLIENT_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]{0,31}$")
_SHARED_SYSTEM_PARENT_DIRS = frozenset((
    "/",
    "/bin",
    "/dev",
    "/dev/shm",
    "/etc",
    "/home",
    "/lib",
    "/lib64",
    "/opt",
    "/proc",
    "/root",
    "/run",
    "/sbin",
    "/sys",
    "/tmp",
    "/usr",
    "/var",
    "/var/tmp",
))
EXPECTED_PROD_PRIVS = frozenset(("SELECT", "SHOW VIEW", "TRIGGER"))
EXPECTED_PROD_PRIVS_NO_TRIGGERS = frozenset(("SELECT", "SHOW VIEW"))
EXPECTED_DEV_PRIVS = frozenset(("ALL PRIVILEGES",))
DB_CLIENT_HOST_RE = re.compile(r"^[A-Za-z0-9._:%/-]{1,255}$")
PODMAN_INSPECT_FORMAT = "{{.State.Status}}|{{.Id}}|{{.ImageName}}"
ALLOWED_MARIADB_CLIENT_BINS = frozenset(("mariadb", "mysql", "/usr/bin/mariadb", "/usr/bin/mysql"))
ALLOWED_MARIADB_DUMP_BINS = frozenset(("mariadb-dump", "mysqldump", "/usr/bin/mariadb-dump", "/usr/bin/mysqldump"))

# Required workflow approval node (identifier, display name) for every destructive or service stage.
STAGE_REQUIRED_APPROVAL = {
    "stop_dev": ("approve_pre_snap", "DEV pre-restore snapshot taken (no memory)"),
    "drop_create": ("approve_drop", "drop DEV database"),
    "restore_prod": ("approve_drop", "drop DEV database"),
    "reimport_dev": ("approve_post_snap", "post-restore snapshot taken"),
    "apply_props": ("approve_post_snap", "post-restore snapshot taken"),
    "resets": ("approve_post_snap", "post-restore snapshot taken"),
    "sso": ("approve_post_snap", "post-restore snapshot taken"),
    "saml": ("approve_post_snap", "post-restore snapshot taken"),
    "start_dev": ("approve_start", "start DEV"),
}

# Stages after drop_create begins; once any of these markers exist, DEV export is permanently refused for that run.
POST_EXPORT_STAGES = (
    "drop_create",
    "restore_prod",
    "reimport_dev",
    "apply_props",
    "resets",
    "sso",
    "saml",
    "start_dev",
)

RUNTIME_RESET_TABLES = (
    "sys_ha_database",
    "sys_cluster_state",
    "sys_status",
)

EMAIL_DISABLE_PROPERTIES = (
    "glide.email.read.active",
    "glide.email.smtp.active",
)

KEYSTORE_PROPERTIES = (
    "glide.authenticate.sso.saml2.encryption.keystore",
    "glide.authenticate.sso.saml2.keystore",
)

# Ordered stages and their predecessor marker files.
STAGE_MARKERS = {
    "preflight": "stage_01_preflight.json",
    "prod_dump": "stage_02_prod_dump.json",
    "stop_dev": "stage_04_stop_dev.json",
    "dev_export": "stage_05_dev_export.json",
    "drop_create": "stage_07_drop_create.json",
    "restore_prod": "stage_08_restore_prod.json",
    "reimport_dev": "stage_10_reimport_dev.json",
    "apply_props": "stage_11_apply_props.json",
    "resets": "stage_12_resets.json",
    "sso": "stage_13_sso.json",
    "saml": "stage_14_saml.json",
    "start_dev": "stage_15_start_dev.json",
}

PREDECESSOR_STAGE = {
    "preflight": "",
    "prod_dump": "preflight",
    "stop_dev": "prod_dump",
    "dev_export": "stop_dev",
    "drop_create": "dev_export",
    "restore_prod": "drop_create",
    "reimport_dev": "restore_prod",
    "apply_props": "reimport_dev",
    "resets": "apply_props",
    "sso": "resets",
    "saml": "sso",
    "start_dev": "saml",
}

STAGE_LABELS = (
    ("preflight", "01 Preflight"),
    ("prod_dump", "02 PROD dump"),
    ("stop_dev", "04 Stop DEV"),
    ("dev_export", "05 DEV export"),
    ("drop_create", "07 Drop and create DEV"),
    ("restore_prod", "08 Restore PROD"),
    ("reimport_dev", "10 Re-import DEV tables"),
    ("apply_props", "11 Apply property updates"),
    ("resets", "12 Runtime resets and mail off"),
    ("sso", "13 SSO redirect"),
    ("saml", "14 SAML URLs"),
    ("start_dev", "15 Start DEV and verify"),
)

# Strict positive allow-list for property update SQL lines:
# Only blank lines, '--' SQL comments, and single-line UPDATE sys_properties SET value = '<quoted>'
# WHERE name = '<quoted>'; (or WHERE sys_id = '<32 hex>';) are accepted.
# Backslashes are NEVER allowed on any line (prevents NO_BACKSLASH_ESCAPES quote breakouts;
# operators apply property values containing backslashes by hand on DEV).
_SQL_SINGLE_QUOTED_STR = r"'(?:''|[^'\\])*'"
_STRICT_PROP_COMMENT_RE = re.compile(r"^--(?:\s.*)?$")
_STRICT_PROP_UPDATE_NAME_RE = re.compile(
    r"^UPDATE\s+`?sys_properties`?\s+SET\s+`?value`?\s*=\s*(?P<val>" + _SQL_SINGLE_QUOTED_STR + r")\s+"
    r"WHERE\s+`?name`?\s*=\s*(?P<name>" + _SQL_SINGLE_QUOTED_STR + r")\s*;$",
    re.I,
)
_STRICT_PROP_UPDATE_SYSID_RE = re.compile(
    r"^UPDATE\s+`?sys_properties`?\s+SET\s+`?value`?\s*=\s*(?P<val>" + _SQL_SINGLE_QUOTED_STR + r")\s+"
    r"WHERE\s+`?sys_id`?\s*=\s*'(?P<sys_id>[0-9A-Fa-f]{32})'\s*;$",
    re.I,
)
_SQL_ERR_NUM_STATE_RE = re.compile(r"\bERROR\s+(\d+)(?:\s*\(([0-9A-Za-z]{5})\))?", re.I)
_SQL_GOT_ERR_RE = re.compile(r"\bGot\s+error:\s*(\d+)\b", re.I)
_SQL_STATE_ONLY_RE = re.compile(r"\bSQLSTATE\[([0-9A-Za-z]{5})\]", re.I)
_CREATE_TABLE_RE = re.compile(r"^\s*CREATE\s+TABLE\b", re.I)
_CREATE_DB_CHARSET_RE = re.compile(
    r"CHARACTER\s+SET\s+([A-Za-z0-9_]+)",
    re.I,
)
_CREATE_DB_COLLATE_RE = re.compile(
    r"COLLATE\s+([A-Za-z0-9_]+)",
    re.I,
)
_SECRET_RE = re.compile(
    r"((?:password|passwd|pwd|secret|token)\s*[=:]\s*)(\S+)",
    re.I,
)
_MYSQL_P_ARG_RE = re.compile(r"((?:^|\s)(?:-p|--password=))(\S+)")


def redact_text(text, secrets=()):
    """Redact credentials/secrets from stderr or cause text."""
    out = str(text or "")
    for sec in secrets or ():
        s = str(sec or "")
        if len(s) >= 2:
            out = out.replace(s, "<redacted>")
    out = _SECRET_RE.sub(r"\1<redacted>", out)
    out = _MYSQL_P_ARG_RE.sub(r"\1<redacted>", out)
    return out.strip()


def format_error(code, what, fix, cause="", log_ref="", secrets=()):
    """Format the standard two-line coded stop message."""
    c = str(code or "SA-SNCL-01").strip().upper()
    anchor = c.lower()
    line1 = "%s: %s - %s. See %s#%s" % (c, str(what).strip(), str(fix).strip(), DOC_REF, anchor)
    cause_clean = redact_text(cause, secrets=secrets) or "see stage log"
    if log_ref:
        line2 = "Cause: %s | Log: %s" % (cause_clean, str(log_ref).strip())
    else:
        line2 = "Cause: %s" % cause_clean
    return line1 + "\n" + line2


def validate_identifier(name, label="identifier"):
    """Validate a MySQL/MariaDB database or table identifier against ^[A-Za-z0-9_]+$.

    Rejects empty strings, '.sql' suffixes, paths, wildcards, spaces and punctuation.
    Returns (ok, cleaned_or_reason).
    """
    raw = str(name or "").strip()
    if not raw:
        return False, "%s is empty" % label
    if raw.lower().endswith(".sql"):
        return False, "%s %r must not end in .sql (use the physical table name)" % (label, raw)
    if not IDENT_RE.match(raw):
        return False, "%s %r must match ^[A-Za-z0-9_]+$" % (label, raw)
    if len(raw) > 64:
        return False, "%s %r exceeds MariaDB 64-character identifier limit" % (label, raw)
    return True, raw


def validate_container_client_user(user):
    """Validate the non-root container OS user used for `podman exec -i -u <user> <ctr> mariadb|mariadb-dump`.

    Must be a safe non-root username (never 'root', never numeric '0', never containing ':' or whitespace).
    Returns (ok, cleaned_or_reason).
    """
    raw = str(user or "").strip()
    if not raw:
        return False, "snclone_container_client_user is empty (must be a non-root container user such as 'mysql')"
    if raw.lower() == "root" or raw == "0" or ":" in raw or raw.startswith("0"):
        return False, "snclone_container_client_user %r is refused (svc_aap client rules must never run as container root)" % raw
    if not CONTAINER_CLIENT_USER_RE.match(raw):
        return False, "snclone_container_client_user %r must be a valid non-root username (e.g. 'mysql')" % raw
    return True, raw


def validate_container_cnf_path(path, backup_container_dir="/backup", require_dedicated_dir=True):
    """Validate an in-container MariaDB client option file path (default /etc/snclone/svc_aap.cnf).

    Must be an absolute path outside the shared backup mount, with no '..' segments, whitespace,
    quotes, backslashes, or control characters. When require_dedicated_dir=True (default for
    svc_aap client_cnf), also requires a dedicated subdirectory (never /, /etc, /root, /tmp,
    /var/tmp, /dev/shm, etc.) so admin setup can safely set dir 0700 and file 0600 owned by the
    non-root container client user.
    Returns (ok, cleaned_or_reason).
    """
    raw = str(path or "").strip()
    if not raw:
        return False, "client option file path is empty"
    if not raw.startswith("/"):
        return False, "client option file path %r must be an absolute path inside the container" % raw
    if any(ch in raw for ch in ("\x00", "\r", "\n", "\t", " ", "'", '"', "`", ";", "\\")):
        return False, "client option file path %r contains disallowed characters" % raw
    parts = [seg for seg in raw.split("/") if seg]
    if not parts or any(seg in (".", "..") for seg in parts):
        return False, "client option file path %r must not contain '.' or '..' segments" % raw
    norm = "/" + "/".join(parts)
    bdir = "/" + "/".join(seg for seg in str(backup_container_dir or "/backup").strip().split("/") if seg)
    if bdir != "/" and (norm == bdir or norm.startswith(bdir + "/")):
        return False, "client option file path %r must live inside the container, not on the shared %s mount" % (norm, bdir)
    if require_dedicated_dir:
        parent = "/" + "/".join(parts[:-1]) if len(parts) > 1 else "/"
        if parent in _SHARED_SYSTEM_PARENT_DIRS or parent.startswith("/root/") or parent.startswith("/tmp/") or parent.startswith("/var/tmp/") or parent.startswith("/dev/shm/"):
            return False, (
                "client option file path %r must live in a dedicated container directory such as /etc/snclone/svc_aap.cnf "
                "(not directly in %s or under /root or world-writable temp directories)" % (norm, parent)
            )
    return True, norm


def validate_run_id(run_id):
    """Validate a run_id used as a subdirectory name under the backup directory."""
    raw = str(run_id or "").strip()
    if not raw:
        return False, "run_id is empty"
    if ".." in raw or "/" in raw or "\\" in raw:
        return False, "run_id %r must not contain path separators or '..'" % raw
    if not RUN_ID_RE.match(raw):
        return False, "run_id %r must match ^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$" % raw
    return True, raw


def resolve_keep_tables(keep_tables, saml_import_table):
    """Resolve and validate the keep-table list.

    Replaces SAML_IMPORT_PLACEHOLDER with saml_import_table.
    Refuses empty saml_import_table (SA-SNCL-06) when placeholder is present or
    always when required, refuses invalid identifiers or duplicates (SA-SNCL-07).
    Returns dict: {ok, tables, code, error}.
    """
    src = list(keep_tables) if keep_tables else list(DEFAULT_KEEP_TABLES)
    saml_raw = str(saml_import_table or "").strip()
    has_placeholder = any(str(t or "").strip() == SAML_IMPORT_PLACEHOLDER for t in src)

    if has_placeholder or not saml_raw:
        if not saml_raw:
            return {
                "ok": False,
                "tables": [],
                "code": "SA-SNCL-06",
                "error": "snclone_saml_import_table is empty; set the physical SAML user import table name (no .sql suffix)",
            }
        ok_s, res_s = validate_identifier(saml_raw, "snclone_saml_import_table")
        if not ok_s:
            return {
                "ok": False,
                "tables": [],
                "code": "SA-SNCL-06",
                "error": res_s,
            }
        saml_clean = res_s
    else:
        ok_s, res_s = validate_identifier(saml_raw, "snclone_saml_import_table")
        if not ok_s:
            return {
                "ok": False,
                "tables": [],
                "code": "SA-SNCL-06",
                "error": res_s,
            }
        saml_clean = res_s

    resolved = []
    seen = set()
    for idx, entry in enumerate(src, 1):
        val = str(entry or "").strip()
        if val == SAML_IMPORT_PLACEHOLDER:
            val = saml_clean
        ok, res = validate_identifier(val, "keep_tables[%d]" % idx)
        if not ok:
            return {
                "ok": False,
                "tables": [],
                "code": "SA-SNCL-07",
                "error": res,
            }
        key = res.lower()
        if key in seen:
            return {
                "ok": False,
                "tables": [],
                "code": "SA-SNCL-07",
                "error": "duplicate table %r in keep_tables" % res,
            }
        seen.add(key)
        resolved.append(res)

    if not resolved:
        return {
            "ok": False,
            "tables": [],
            "code": "SA-SNCL-07",
            "error": "keep_tables list is empty",
        }

    return {"ok": True, "tables": resolved, "code": "", "error": ""}


def extract_safe_sql_error(stderr_text):
    """Return ONLY MariaDB error number / SQLSTATE from stderr; never return raw stderr text or row values."""
    text = str(stderr_text or "")
    m = _SQL_ERR_NUM_STATE_RE.search(text)
    if m:
        num = m.group(1)
        state = m.group(2)
        return ("ERROR %s (%s)" % (num, state.upper())) if state else ("ERROR %s" % num)
    m2 = _SQL_GOT_ERR_RE.search(text)
    if m2:
        return "ERROR %s" % m2.group(1)
    m3 = _SQL_STATE_ONLY_RE.search(text)
    if m3:
        return "SQLSTATE %s" % m3.group(1).upper()
    return "no_sql_code"


def validate_mariadb_client_bins(client_bin, dump_bin):
    """Validate configured MariaDB client and dump binary names against the fixed allow-list."""
    cb = str(client_bin or "mariadb").strip()
    db = str(dump_bin or "mariadb-dump").strip()
    if cb not in ALLOWED_MARIADB_CLIENT_BINS:
        return False, "", "", "client binary %r is not allowed (use mariadb or mysql)" % cb
    if db not in ALLOWED_MARIADB_DUMP_BINS:
        return False, "", "", "dump binary %r is not allowed (use mariadb-dump or mysqldump)" % db
    return True, cb, db, ""


def validate_reset_tables(reset_tables, keep_tables=None):
    """Ensure the runtime reset table list is EXACTLY the three runtime tables and never overlaps any keep table."""
    src = list(RUNTIME_RESET_TABLES) if reset_tables is None else list(reset_tables)
    cleaned = []
    seen = set()
    for idx, entry in enumerate(src, 1):
        ok, res = validate_identifier(entry, "runtime_reset_tables[%d]" % idx)
        if not ok:
            return {"ok": False, "tables": [], "error": res}
        low = res.lower()
        if low in seen:
            return {"ok": False, "tables": [], "error": "duplicate runtime reset table %r" % res}
        seen.add(low)
        cleaned.append(res)

    keep_low = {str(t).strip().lower() for t in DEFAULT_KEEP_TABLES if t != SAML_IMPORT_PLACEHOLDER}
    if keep_tables:
        for t in keep_tables:
            s = str(t or "").strip().lower()
            if s and s != SAML_IMPORT_PLACEHOLDER:
                keep_low.add(s)

    overlap = sorted(t for t in cleaned if t.lower() in keep_low)
    if overlap:
        return {
            "ok": False,
            "tables": [],
            "error": "runtime reset table(s) overlap keep tables (refused): %s" % ", ".join(overlap),
        }

    expected_set = {t.lower() for t in RUNTIME_RESET_TABLES}
    if seen != expected_set:
        return {
            "ok": False,
            "tables": [],
            "error": "runtime reset tables must be exactly %s (got %s)"
            % (", ".join(RUNTIME_RESET_TABLES), ", ".join(cleaned) or "none"),
        }
    return {"ok": True, "tables": list(RUNTIME_RESET_TABLES), "error": ""}


def check_prod_dev_distinct(prod, dev, require_ids=False):
    """Verify PROD and DEV are distinct targets.

    prod and dev are dicts with keys:
      host, container, db, server_uuid (optional), sql_hostname (optional), container_id (optional)
    When require_ids=True, container_id and sql_hostname must be non-empty on both sides and differ.
    Returns {ok, reasons}.
    """
    reasons = []
    p_tuple = (
        str(prod.get("host") or "").strip().lower(),
        str(prod.get("container") or "").strip().lower(),
        str(prod.get("db") or "").strip().lower(),
    )
    d_tuple = (
        str(dev.get("host") or "").strip().lower(),
        str(dev.get("container") or "").strip().lower(),
        str(dev.get("db") or "").strip().lower(),
    )
    if p_tuple == d_tuple:
        reasons.append("PROD and DEV share identical (host, container, db): %s" % (p_tuple,))

    p_uuid = str(prod.get("server_uuid") or "").strip().lower()
    d_uuid = str(dev.get("server_uuid") or "").strip().lower()
    if p_uuid and d_uuid and p_uuid == d_uuid:
        reasons.append("PROD and DEV report the same MariaDB/MySQL server_uuid (%s)" % p_uuid)

    p_host = str(prod.get("sql_hostname") or "").strip().lower()
    d_host = str(dev.get("sql_hostname") or "").strip().lower()
    if require_ids and (not p_host or not d_host):
        reasons.append("PROD or DEV SQL @@hostname could not be read to prove targets are distinct")
    elif p_host and d_host and p_host == d_host:
        reasons.append("PROD and DEV report the same SQL @@hostname (%s)" % p_host)

    p_cid = str(prod.get("container_id") or "").strip().lower()
    d_cid = str(dev.get("container_id") or "").strip().lower()
    if require_ids and (not p_cid or not d_cid):
        reasons.append("PROD or DEV Podman container ID could not be read to prove targets are distinct")
    elif p_cid and d_cid and p_cid == d_cid:
        reasons.append("PROD and DEV resolve to the same Podman container ID (%s)" % p_cid[:12])

    return {"ok": len(reasons) == 0, "reasons": reasons}


def verify_target_identity(saved_dev, cur_dev, saved_prod=None):
    """Compare live DEV identity against preflight's saved DEV identity AND saved PROD identity.

    Compares ALL five saved DEV fields: host, container_id, server_uuid, sql_hostname, db
    (plus container name when present), and refuses if live target matches saved PROD on
    server_uuid, container_id, sql_hostname, or (host, container, db).
    Returns {ok, reasons}.
    """
    reasons = []
    s_dev = saved_dev or {}
    c_dev = cur_dev or {}

    for field, required in (
        ("host", True),
        ("container", False),
        ("container_id", True),
        ("sql_hostname", True),
        ("db", True),
        ("server_uuid", False),
    ):
        exp = str(s_dev.get(field) or "").strip()
        act = str(c_dev.get(field) or "").strip()
        if required and (not exp or not act):
            reasons.append("DEV %s missing (saved=%r actual=%r)" % (field, exp, act))
        elif field == "server_uuid":
            if exp.lower() != act.lower():
                reasons.append("DEV server_uuid changed since preflight (saved=%r actual=%r)" % (exp, act))
        elif field in ("db", "container"):
            if exp and act != exp:
                reasons.append("DEV %s changed since preflight (saved=%r actual=%r; exact case match required)" % (field, exp, act))
        elif exp and act.lower() != exp.lower():
            reasons.append("DEV %s changed since preflight (saved=%r actual=%r)" % (field, exp, act))

    if saved_prod:
        distinct = check_prod_dev_distinct(saved_prod, c_dev, require_ids=True)
        if not distinct["ok"]:
            reasons.extend(distinct["reasons"])

    return {"ok": len(reasons) == 0, "reasons": reasons}


def validate_stage_marker(marker, expected_run_id, expected_stage, hash_checker=None, required_outputs=None):
    """Validate a stage marker dict: schema, run_id, stage, attempt >= 1, status == 'ok', finished_at, and output hashes.

    hash_checker(rel_path) -> (exists: bool, sha256: str, size_bytes: int).
    required_outputs: optional iterable of relative paths that MUST be present in marker['outputs'].
    Returns {ok, reasons}.
    """
    reasons = []
    if not isinstance(marker, dict):
        return {"ok": False, "reasons": ["marker is not a JSON object"]}
    if str(marker.get("run_id") or "") != str(expected_run_id or ""):
        reasons.append("marker run_id mismatch (expected=%r actual=%r)" % (expected_run_id, marker.get("run_id")))
    if str(marker.get("stage") or "") != str(expected_stage or ""):
        reasons.append("marker stage mismatch (expected=%r actual=%r)" % (expected_stage, marker.get("stage")))
    if str(marker.get("status") or "").lower() != "ok":
        reasons.append("marker status is %r (must be 'ok')" % marker.get("status"))
    try:
        attempt = int(marker.get("attempt", 0))
    except (TypeError, ValueError):
        attempt = 0
    if attempt < 1:
        reasons.append("marker attempt must be >= 1 (got %r)" % marker.get("attempt"))
    if not str(marker.get("finished_at") or "").strip():
        reasons.append("marker missing finished_at timestamp")
    outputs = marker.get("outputs")
    if not isinstance(outputs, dict):
        reasons.append("marker missing outputs sha256 map")
    else:
        for req_rel in (required_outputs or ()):
            req_rp = str(req_rel or "").strip()
            if req_rp and req_rp not in outputs:
                reasons.append("marker outputs missing required file: %s" % req_rp)
        if hash_checker is not None:
            for rel_path, exp_sha in sorted(outputs.items()):
                rp = str(rel_path or "").strip()
                if not rp or rp.startswith("/") or rp.startswith("\\") or ".." in rp.replace("\\", "/").split("/"):
                    reasons.append("unsafe output path %r in marker" % rp)
                    continue
                exp_h = str(exp_sha or "").strip().lower()
                if not re.match(r"^[0-9a-f]{64}$", exp_h):
                    reasons.append("invalid sha256 %r for output %s" % (exp_sha, rp))
                    continue
                exists, act_sha, sz = hash_checker(rp)
                if not exists:
                    reasons.append("marker output file missing: %s" % rp)
                elif int(sz or 0) <= 0:
                    reasons.append("marker output file empty: %s" % rp)
                elif str(act_sha or "").lower() != exp_h:
                    reasons.append("marker output sha256 mismatch for %s (expected=%s actual=%s)" % (rp, exp_h[:12], str(act_sha)[:12]))
    return {"ok": len(reasons) == 0, "reasons": reasons}


def validate_prod_dump_data_evidence(prod_marker):
    """Validate that a stage_02_prod_dump.json marker carries complete table-count and row-data evidence.

    Refuses old-format markers that lack non_empty_prod_tables, insert_tables, or insert_table_count,
    or where any non-empty PROD table lacks an INSERT INTO record.
    Returns {ok, non_empty_prod_tables, insert_tables, expected_tables, dumped_tables, reasons}.
    """
    m = prod_marker if isinstance(prod_marker, dict) else {}
    reasons = []
    try:
        expected_tables = int(m.get("prod_base_table_count") or 0)
    except (TypeError, ValueError):
        expected_tables = 0
    try:
        dumped_tables = int(m.get("create_table_count") or 0)
    except (TypeError, ValueError):
        dumped_tables = 0
    if expected_tables <= 0 or dumped_tables != expected_tables:
        reasons.append("invalid table count (dumped=%d prod_base=%d)" % (dumped_tables, expected_tables))
    if m.get("trailer_ok") is not True:
        reasons.append("PROD dump marker missing trailer_ok=true")

    raw_non_empty = m.get("non_empty_prod_tables")
    if not isinstance(raw_non_empty, list):
        reasons.append("PROD dump marker missing non_empty_prod_tables list (old-format marker refused)")
        non_empty = []
    else:
        non_empty = [str(t).strip() for t in raw_non_empty if str(t or "").strip()]
        if len(non_empty) != len(raw_non_empty):
            reasons.append("PROD dump marker contains blank entry in non_empty_prod_tables")
        if not non_empty:
            reasons.append("PROD dump marker non_empty_prod_tables is empty (zero row-data evidence)")

    raw_inserts = m.get("insert_tables")
    if not isinstance(raw_inserts, list):
        reasons.append("PROD dump marker missing insert_tables list (old-format marker refused)")
        insert_tables = []
    else:
        insert_tables = [str(t).strip() for t in raw_inserts if str(t or "").strip()]
        if len(insert_tables) != len(raw_inserts):
            reasons.append("PROD dump marker contains blank entry in insert_tables")

    raw_ins_cnt = m.get("insert_table_count")
    if isinstance(raw_ins_cnt, bool) or not isinstance(raw_ins_cnt, int):
        reasons.append("PROD dump marker missing integer insert_table_count (old-format marker refused)")
    elif isinstance(raw_inserts, list) and raw_ins_cnt != len(insert_tables):
        reasons.append(
            "PROD dump marker insert_table_count (%d) disagrees with insert_tables (%d)"
            % (raw_ins_cnt, len(insert_tables))
        )

    if non_empty and isinstance(raw_inserts, list):
        ins_set = set(insert_tables)
        missing_data = [t for t in non_empty if t not in ins_set]
        if missing_data:
            reasons.append(
                "PROD dump marker missing INSERT INTO evidence for %d non-empty table(s) (first=%s)"
                % (len(missing_data), ",".join(missing_data[:5]))
            )

    return {
        "ok": len(reasons) == 0,
        "non_empty_prod_tables": non_empty,
        "insert_tables": insert_tables,
        "expected_tables": expected_tables,
        "dumped_tables": dumped_tables,
        "reasons": reasons,
    }


def evaluate_workflow_approval(
    stage,
    workflow_job_id,
    nodes,
    current_job_id=None,
    workflow_job=None,
    expected_workflow_template_id=None,
):
    """Verify that a gated stage runs inside THIS AAP workflow job and workflow_job_template ID,
    and that its preceding approval node in THAT workflow job was approved — NEVER matching by display name.

    Checks:
    1. workflow_job_id, current_job_id, and expected_workflow_template_id are positive integers.
    2. workflow_job metadata from the AAP API is present, its id == workflow_job_id, and its
       workflow_job_template ID == expected_workflow_template_id (never display name).
    3. Every node belongs explicitly to THIS workflow_job_id (nodes without workflow_job or with a
       different workflow_job id are rejected).
    4. current_job_id belongs to a node in THIS workflow job's workflow_nodes.
    5. The required approval node for `stage` is matched ONLY by its stable node identifier
       (never by display name), reaches current_job_id along success_nodes edges, and has status
       in ('successful', 'approved') with timed_out != True, failed != True, and approval_job_id > 0.
    Returns {ok, code, approval_name, approval_job_id, workflow_template_id, reason}.
    """
    st = str(stage or "").strip()
    req = STAGE_REQUIRED_APPROVAL.get(st)
    if not req:
        return {
            "ok": True,
            "code": "",
            "approval_name": "",
            "approval_job_id": 0,
            "workflow_template_id": 0,
            "reason": "stage does not require approval",
        }
    req_id, req_name = req

    try:
        wf_id = int(str(workflow_job_id or "").strip())
    except (TypeError, ValueError):
        wf_id = 0
    if wf_id <= 0:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_template_id": 0,
            "reason": "Stage '%s' must run inside workflow job after approval '%s' (no awx_workflow_job_id)"
            % (st, req_id),
        }

    try:
        cur_jid = int(str(current_job_id or "").strip())
    except (TypeError, ValueError):
        cur_jid = 0
    if cur_jid <= 0:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_template_id": 0,
            "reason": "Stage '%s' requires a valid awx_job_id belonging to workflow job %d" % (st, wf_id),
        }

    try:
        exp_tpl_id = int(str(expected_workflow_template_id or "").strip())
    except (TypeError, ValueError):
        exp_tpl_id = 0
    if exp_tpl_id <= 0:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_template_id": 0,
            "reason": "Stage '%s' requires snclone_workflow_template_id (exact numeric AAP workflow_job_template ID; display names are never accepted)" % st,
        }

    if not isinstance(workflow_job, dict):
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_template_id": 0,
            "reason": "Workflow job %d metadata from AAP API is missing or invalid" % wf_id,
        }
    try:
        meta_wf_id = int(workflow_job.get("id") or 0)
    except (TypeError, ValueError):
        meta_wf_id = 0
    if meta_wf_id != wf_id:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_template_id": 0,
            "reason": "Workflow job id mismatch (expected=%d actual=%d)" % (wf_id, meta_wf_id),
        }

    raw_top_tpl = workflow_job.get("workflow_job_template")
    sf_wf = workflow_job.get("summary_fields") or {}
    raw_sf_tpl = (sf_wf.get("workflow_job_template") or {}).get("id")
    try:
        top_tpl_id = int(raw_top_tpl) if raw_top_tpl is not None and str(raw_top_tpl).strip() != "" else 0
    except (TypeError, ValueError):
        top_tpl_id = -1
    try:
        sf_tpl_id = int(raw_sf_tpl) if raw_sf_tpl is not None and str(raw_sf_tpl).strip() != "" else 0
    except (TypeError, ValueError):
        sf_tpl_id = -1
    if top_tpl_id < 0 or sf_tpl_id < 0 or (top_tpl_id > 0 and sf_tpl_id > 0 and top_tpl_id != sf_tpl_id):
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_template_id": 0,
            "reason": "Workflow job %d returned inconsistent workflow_job_template IDs from AAP API" % wf_id,
        }
    actual_tpl_id = top_tpl_id or sf_tpl_id
    if actual_tpl_id <= 0:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_template_id": 0,
            "reason": "Workflow job %d metadata from AAP API is missing numeric workflow_job_template ID" % wf_id,
        }
    if actual_tpl_id != exp_tpl_id:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_template_id": actual_tpl_id,
            "reason": "Workflow job %d belongs to workflow_job_template ID %d, not required workflow_job_template ID %d"
            % (wf_id, actual_tpl_id, exp_tpl_id),
        }

    def _node_belongs_to_wf(n):
        raw_wf = n.get("workflow_job")
        if raw_wf is None:
            raw_wf = ((n.get("summary_fields") or {}).get("workflow_job") or {}).get("id")
        if raw_wf is None:
            return False
        try:
            return int(raw_wf) == wf_id
        except (TypeError, ValueError):
            return False

    node_list = [n for n in (nodes or []) if isinstance(n, dict) and _node_belongs_to_wf(n)]
    if not node_list:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_template_id": actual_tpl_id,
            "reason": "Workflow job %d returned no workflow nodes bound to workflow_job=%d from AAP API" % (wf_id, wf_id),
        }

    by_id = {}
    for n in node_list:
        try:
            nid = int(n.get("id"))
        except (TypeError, ValueError):
            continue
        by_id[nid] = n

    def _is_approval_node(n):
        sf = n.get("summary_fields") or {}
        job = sf.get("job") or {}
        ujt = sf.get("unified_job_template") or {}
        return job.get("type") == "workflow_approval" or ujt.get("unified_job_type") == "workflow_approval"

    def _node_matches_req(n):
        if not _is_approval_node(n):
            return False
        ident = str(n.get("identifier") or "").strip()
        # Match ONLY by stable workflow node identifier — never by display name.
        return ident == req_id

    candidates = [n for n in node_list if _node_matches_req(n)]
    if not candidates:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_template_id": actual_tpl_id,
            "reason": "Approval node identifier '%s' was not found in workflow job %d (workflow_job_template %d)"
            % (req_id, wf_id, actual_tpl_id),
        }

    cur_node_id = None
    for nid, n in by_id.items():
        sf_jid = (n.get("summary_fields") or {}).get("job", {}).get("id")
        raw_jid = n.get("job")
        if raw_jid == cur_jid or sf_jid == cur_jid:
            cur_node_id = nid
            break
    if cur_node_id is None:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_template_id": actual_tpl_id,
            "reason": "Current job %d does not belong to workflow job %d" % (cur_jid, wf_id),
        }

    def _reaches(start_nid, target_nid):
        seen = set()
        stack = [start_nid]
        while stack:
            x = stack.pop()
            if x in seen:
                continue
            seen.add(x)
            node = by_id.get(x)
            if not node:
                continue
            for nxt in (node.get("success_nodes") or []):
                try:
                    nxt_id = int(nxt)
                except (TypeError, ValueError):
                    continue
                if nxt_id == target_nid:
                    return True
                if nxt_id not in seen:
                    stack.append(nxt_id)
        return False

    approved_match = None
    last_status = "missing"
    for cand in candidates:
        try:
            cid = int(cand.get("id"))
        except (TypeError, ValueError):
            continue
        if not _reaches(cid, cur_node_id):
            last_status = "not_ancestor"
            continue
        sf_job = (cand.get("summary_fields") or {}).get("job") or {}
        st_val = str(sf_job.get("status") or "").strip().lower()
        timed_out = bool(sf_job.get("timed_out", False))
        failed = bool(sf_job.get("failed", False))
        ajid = int(sf_job.get("id") or cand.get("job") or 0)
        if st_val in ("successful", "approved") and not timed_out and not failed and ajid > 0:
            approved_match = (cand, ajid)
            break
        last_status = ("timed_out" if timed_out else (st_val or "not_started"))

    if not approved_match:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_template_id": actual_tpl_id,
            "reason": "Approval '%s' before stage '%s' in workflow job %d (workflow_job_template %d) is not approved (state=%s)"
            % (req_id, st, wf_id, actual_tpl_id, last_status),
        }

    return {
        "ok": True,
        "code": "",
        "approval_name": req_name,
        "approval_job_id": approved_match[1],
        "workflow_template_id": actual_tpl_id,
        "reason": "Approval '%s' (job %d) verified in workflow job %d (workflow_job_template %d)"
        % (req_id, approved_match[1], wf_id, actual_tpl_id),
    }


def evaluate_final_verify(runtime_counts, mail_state, mail_props, redirect_ok, kept_counts, expected_kept_tables):
    """Compare final DEV database state against expected post-clone values and report every mismatch."""
    failures = []
    rt_map = runtime_counts or {}
    for tbl in RUNTIME_RESET_TABLES:
        if tbl not in rt_map:
            failures.append("runtime table %s count not read" % tbl)
        else:
            cnt = int(rt_map[tbl])
            if cnt != 0:
                failures.append("runtime table %s expected 0 rows, got %d" % (tbl, cnt))

    m_props = list(mail_props or EMAIL_DISABLE_PROPERTIES)
    m_map = mail_state or {}
    for prop in m_props:
        if prop not in m_map:
            failures.append("email property %s missing" % prop)
        elif str(m_map[prop]).strip() != "false":
            failures.append("email property %s expected 'false', got %r" % (prop, m_map[prop]))

    if not bool(redirect_ok):
        failures.append("SSO redirect property does not match saved active DEV IdP")

    k_map = kept_counts or {}
    exp_map = expected_kept_tables or {}
    if not exp_map:
        failures.append("expected keep-table baseline is empty")
    for tbl, info in sorted(exp_map.items()):
        exp_cnt = int((info or {}).get("row_count", -1))
        if tbl not in k_map:
            failures.append("keep table %s count not read" % tbl)
        else:
            act_cnt = int(k_map[tbl])
            if act_cnt != exp_cnt:
                failures.append("keep table %s expected %d rows, got %d" % (tbl, exp_cnt, act_cnt))

    return {"ok": len(failures) == 0, "failures": failures}


def check_mariadb_version(version_str, expected_prefix="10.6."):
    """Check MariaDB version string; warn if not matching expected_prefix (e.g. '10.6.')."""
    v = str(version_str or "").strip()
    if not v:
        return {"ok": False, "warn": True, "version": "", "message": "MariaDB version could not be read"}
    if "mariadb" not in v.lower():
        return {
            "ok": True,
            "warn": True,
            "version": v,
            "message": "Server version %r does not identify as MariaDB %sx" % (v, expected_prefix),
        }
    if expected_prefix and not v.startswith(expected_prefix):
        return {
            "ok": True,
            "warn": True,
            "version": v,
            "message": "MariaDB version %s differs from expected %sx (continuing with warning)" % (v, expected_prefix),
        }
    return {"ok": True, "warn": False, "version": v, "message": "MariaDB %s matches %sx" % (v, expected_prefix)}


def evaluate_space(free_bytes, prod_data_index_bytes, attachment_doc_bytes=0, factor=1.3):
    """Evaluate free space on backup dir vs PROD data+index * factor + attachment hex expansion margin."""
    free_b = int(free_bytes or 0)
    prod_b = int(prod_data_index_bytes or 0)
    att_b = int(attachment_doc_bytes or 0)
    mult = float(factor or 1.3)
    # Require PROD total * factor, and ensure at least attachment_doc * 1.1 extra headroom when attachments dominate.
    required_b = int(prod_b * mult)
    if att_b > 0:
        att_required = int(prod_b + att_b * 1.0)
        if att_required > required_b:
            required_b = att_required
    # Minimum sanity floor: 64 MiB for metadata/markers even on tiny test DBs.
    min_floor = 64 * 1024 * 1024
    if required_b < min_floor:
        required_b = min_floor
    return {
        "ok": free_b >= required_b,
        "free_bytes": free_b,
        "prod_bytes": prod_b,
        "attachment_doc_bytes": att_b,
        "required_bytes": required_b,
        "factor": mult,
    }


def parse_show_create_database(show_create_sql):
    """Extract default charset and collation from SHOW CREATE DATABASE output."""
    text = str(show_create_sql or "")
    m_cs = _CREATE_DB_CHARSET_RE.search(text)
    m_col = _CREATE_DB_COLLATE_RE.search(text)
    charset = m_cs.group(1) if m_cs else "utf8mb4"
    collation = m_col.group(1) if m_col else ""
    if charset and not IDENT_RE.match(charset):
        charset = "utf8mb4"
    if collation and not IDENT_RE.match(collation):
        collation = ""
    return {"charset": charset, "collation": collation, "raw": text.strip()}


def build_create_database_sql(db_name, charset="utf8mb4", collation=""):
    """Build safe CREATE DATABASE SQL using validated identifiers only."""
    ok, clean_db = validate_identifier(db_name, "database")
    if not ok:
        raise ValueError(clean_db)
    ok_cs, clean_cs = validate_identifier(charset or "utf8mb4", "charset")
    if not ok_cs:
        raise ValueError(clean_cs)
    sql = "CREATE DATABASE `%s` DEFAULT CHARACTER SET %s" % (clean_db, clean_cs)
    if collation:
        ok_col, clean_col = validate_identifier(collation, "collation")
        if not ok_col:
            raise ValueError(clean_col)
        sql += " COLLATE %s" % clean_col
    return sql


def _unescape_sql_quoted(quoted_literal):
    """Unquote a single-quoted SQL literal matched by _SQL_SINGLE_QUOTED_STR (no backslashes allowed)."""
    inner = quoted_literal[1:-1]
    return inner.replace("''", "'")


def analyze_property_script_sql(sql_text):
    """Strictly validate captured property update SQL without exposing any values.

    Accepts ONLY:
      - blank lines
      - single-line SQL comments starting with '--'
      - single-line: UPDATE sys_properties SET value = '<quoted>' WHERE name = '<quoted>';
      - single-line: UPDATE sys_properties SET value = '<quoted>' WHERE sys_id = '<32 hex>';
    Rejects ANY line containing a backslash (\\) — operators apply property values containing
    backslashes by hand on DEV — and rejects client commands (\\!/system/source/\\.), DELIMITER,
    other tables, multiple statements per line, comments with # or /*, and NUL bytes.
    Returns {ok, line_count, non_empty_lines, statement_count, property_names, disallowed_lines, error}.
    """
    raw_text = str(sql_text or "")
    if "\x00" in raw_text:
        return {
            "ok": False,
            "line_count": 0,
            "non_empty_lines": 0,
            "statement_count": 0,
            "property_names": [],
            "disallowed_lines": [1],
            "error": "Property SQL contains NUL byte",
        }
    lines = raw_text.splitlines()
    non_empty = 0
    stmt_count = 0
    prop_names = []
    seen = set()
    disallowed = []
    backslash_lines = []

    for idx, line in enumerate(lines, 1):
        if "\\" in line:
            disallowed.append(idx)
            backslash_lines.append(idx)
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if _STRICT_PROP_COMMENT_RE.match(stripped):
            continue
        non_empty += 1
        m_name = _STRICT_PROP_UPDATE_NAME_RE.match(stripped)
        if m_name:
            stmt_count += 1
            name = _unescape_sql_quoted(m_name.group("name"))
            if name not in seen:
                seen.add(name)
                prop_names.append(name)
            continue
        m_sid = _STRICT_PROP_UPDATE_SYSID_RE.match(stripped)
        if m_sid:
            stmt_count += 1
            label = "sys_id:%s" % m_sid.group("sys_id").lower()
            if label not in seen:
                seen.add(label)
                prop_names.append(label)
            continue
        disallowed.append(idx)

    if disallowed:
        if backslash_lines:
            err_msg = (
                "Rejected line(s) %s containing a backslash (\\) - apply property values containing backslashes by hand on DEV"
                % ",".join(str(x) for x in disallowed[:10])
            )
        else:
            err_msg = (
                "Rejected line(s) %s: only single-line "
                "UPDATE sys_properties SET value = '...' WHERE name = '...' (or WHERE sys_id = '<32 hex>'); "
                "and '--' comments (with no backslashes) are permitted"
                % ",".join(str(x) for x in disallowed[:10])
            )
        return {
            "ok": False,
            "line_count": len(lines),
            "non_empty_lines": non_empty,
            "statement_count": stmt_count,
            "property_names": prop_names,
            "disallowed_lines": disallowed,
            "error": err_msg,
        }
    return {
        "ok": True,
        "line_count": len(lines),
        "non_empty_lines": non_empty,
        "statement_count": stmt_count,
        "property_names": prop_names,
        "disallowed_lines": [],
        "error": "",
    }


def validate_saml_settings(issuer, service_url, audience, prod_domain):
    """Validate DEV SAML endpoint URLs and PROD domain substring.

    All four empty -> skipped (configured=False, ok=True).
    Partially set or malformed URL -> ok=False.
    """
    vals = {
        "snclone_saml_issuer": str(issuer or "").strip(),
        "snclone_saml_service_url": str(service_url or "").strip(),
        "snclone_saml_audience": str(audience or "").strip(),
        "snclone_saml_prod_domain": str(prod_domain or "").strip(),
    }
    if not any(vals.values()):
        return {"ok": True, "configured": False, "errors": []}

    errors = []
    for k, v in vals.items():
        if not v:
            errors.append("%s is required when SAML update settings are configured" % k)
    for k in ("snclone_saml_issuer", "snclone_saml_service_url", "snclone_saml_audience"):
        v = vals[k]
        if v:
            parsed = urlparse(v)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                errors.append("%s must be a full http(s) URL (got %r)" % (k, v))
            if any(ch in v for ch in ("\r", "\n", "\x00")):
                errors.append("%s contains control characters" % k)
    dom = vals["snclone_saml_prod_domain"]
    if dom:
        if any(ch in dom for ch in ("%", "_", "'", '"', ";", "\\", "\r", "\n", " ")):
            errors.append("snclone_saml_prod_domain %r contains disallowed characters" % dom)
    return {"ok": len(errors) == 0, "configured": True, "errors": errors}


def hash_ordered_sys_ids(lines_iter):
    """Compute SHA-256 over an ordered sequence of sys_id lines (HEX or raw strings)."""
    h = hashlib.sha256()
    count = 0
    for line in lines_iter:
        item = str(line).strip()
        h.update(item.encode("utf-8"))
        h.update(b"\n")
        count += 1
    return count, h.hexdigest()


def compare_table_fingerprints(expected_tables, actual_tables):
    """Compare per-table COUNT(*) and sys_id_sha256 between DEV export and post-reimport DEV.

    expected_tables and actual_tables: dict {table_name: {row_count, sys_id_sha256, has_sys_id}}
    Returns {ok, mismatches, checked}.
    """
    mismatches = []
    checked = 0
    for table, exp in sorted((expected_tables or {}).items()):
        checked += 1
        act = (actual_tables or {}).get(table)
        if not act:
            mismatches.append({"table": table, "reason": "missing from post-reimport verification"})
            continue
        exp_cnt = int(exp.get("row_count", -1))
        act_cnt = int(act.get("row_count", -2))
        if exp_cnt != act_cnt:
            mismatches.append({
                "table": table,
                "reason": "row_count mismatch (expected=%d actual=%d)" % (exp_cnt, act_cnt),
                "expected_count": exp_cnt,
                "actual_count": act_cnt,
            })
            continue
        if exp.get("has_sys_id", True):
            exp_hash = str(exp.get("sys_id_sha256") or "")
            act_hash = str(act.get("sys_id_sha256") or "")
            if exp_hash != act_hash:
                mismatches.append({
                    "table": table,
                    "reason": "sys_id_sha256 mismatch (count=%d matches, but DEV sys_ids differ)" % act_cnt,
                    "expected_count": exp_cnt,
                    "actual_count": act_cnt,
                })
    return {"ok": len(mismatches) == 0, "mismatches": mismatches, "checked": checked}


def check_dump_trailer_and_tables(text):
    """Analyze SQL text (or head/tail lines) for '-- Dump completed' trailer and CREATE TABLE count."""
    has_trailer = False
    create_count = 0
    for line in str(text or "").splitlines():
        if "-- Dump completed" in line:
            has_trailer = True
        if _CREATE_TABLE_RE.match(line):
            create_count += 1
    return {"has_trailer": has_trailer, "create_table_count": create_count}


def sql_string_literal(value):
    """Encode a UTF-8 string as a COERCIBLE single-quoted MariaDB string literal.

    Uses standard single-quote escaping rather than CONVERT(X'...' USING utf8mb4), because
    MariaDB 10.6 assigns IMPLICIT coercibility (utf8mb4_general_ci) to CONVERT(), which raises
    ERROR 1267 (Illegal mix of collations) against utf8mb4_unicode_ci columns.
    """
    s = str(value or "")
    if "\x00" in s:
        raise ValueError("NUL byte not permitted in SQL string literal")
    escaped = (
        s.replace("\\", "\\\\")
        .replace("'", "''")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\x1a", "\\Z")
    )
    return "'%s'" % escaped


def sql_hex_literal(value):
    """Backwards-compatible alias for sql_string_literal (COERCIBLE on MariaDB 10.6)."""
    return sql_string_literal(value)


def escape_grant_db(db_name):
    """Escape '_' wildcards in a MariaDB database name for GRANT ON `<db>`.* statements."""
    ok, clean = validate_identifier(db_name, "database")
    if not ok:
        raise ValueError(clean)
    return clean.replace("_", "\\_")


def validate_db_host(host):
    """Validate a MariaDB client host specification (e.g. localhost, 127.0.0.1, 192.0.2.%)."""
    raw = str(host or "").strip()
    if not raw:
        return False, "db client host is empty"
    if any(ch in raw for ch in ("'", '"', "`", ";", "\\", " ", "\t", "\r", "\n")):
        return False, "db client host %r contains disallowed characters" % raw
    if not DB_CLIENT_HOST_RE.match(raw):
        return False, "db client host %r is invalid" % raw
    return True, raw


_GRANT_PW_HASH_RE = re.compile(
    r"(IDENTIFIED\s+BY\s+PASSWORD\s+)'[^']*'",
    re.I,
)
_GRANT_PW_PLAIN_RE = re.compile(
    r"(IDENTIFIED\s+BY\s+)'(?:''|[^'])*'",
    re.I,
)
_GRANT_VIA_USING_RE = re.compile(
    r"(IDENTIFIED\s+VIA\s+\S+\s+USING\s+)'[^']*'",
    re.I,
)
_GRANT_LINE_RE = re.compile(
    r"^\s*GRANT\s+(?P<privs>.+?)\s+ON\s+(?P<scope>.+?)\s+TO\s+(?P<rest>.+?)\s*$",
    re.I,
)
_GRANT_OPTION_RE = re.compile(r"\bWITH\s+GRANT\s+OPTION\b", re.I)


def redact_grant_line(line):
    """Remove password hashes or literal passwords from a SHOW GRANTS or DDL line."""
    out = str(line or "").strip()
    out = _GRANT_PW_HASH_RE.sub(r"\1'<redacted>'", out)
    out = _GRANT_VIA_USING_RE.sub(r"\1'<redacted>'", out)
    out = _GRANT_PW_PLAIN_RE.sub(r"\1'<redacted>'", out)
    return out


def redact_grant_lines(lines):
    """Redact a list (or newline-separated string) of SHOW GRANTS lines."""
    if isinstance(lines, str):
        raw = [ln for ln in lines.splitlines() if ln.strip()]
    else:
        raw = [str(ln) for ln in (lines or []) if str(ln).strip()]
    return [redact_grant_line(ln) for ln in raw]


def _split_grant_scope(scope_str):
    """Split a MariaDB GRANT ON scope into (db_part, obj_part) preserving backslash escapes."""
    s = str(scope_str or "").strip()
    # Handle backtick-quoted parts like `servicenow\_dev`.* or `db`.`tbl` or *.*
    parts = []
    cur = []
    in_bt = False
    for ch in s:
        if ch == "`":
            in_bt = not in_bt
            continue
        if ch == "." and not in_bt:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur).strip())
    if len(parts) != 2:
        return s.strip("`"), "*"
    return parts[0], parts[1]


def parse_show_grants(grant_lines):
    """Parse MariaDB SHOW GRANTS output into structured grant records.

    Returns list of dicts: {privs: set[str], db: str, obj: str, scope: str, grant_option: bool, raw: str}.
    """
    if isinstance(grant_lines, str):
        lines = grant_lines.splitlines()
    else:
        lines = list(grant_lines or [])
    records = []
    for raw in lines:
        line = str(raw or "").strip().rstrip(";")
        if not line:
            continue
        m = _GRANT_LINE_RE.match(line)
        if not m:
            continue
        privs = set()
        for tok in m.group("privs").split(","):
            norm = " ".join(tok.strip().upper().split())
            if norm == "ALL":
                norm = "ALL PRIVILEGES"
            if norm:
                privs.add(norm)
        scope_raw = m.group("scope").strip()
        db_part, obj_part = _split_grant_scope(scope_raw)
        # Normalize doubled backslashes from non-raw batch output (e.g. servicenow\\_dev -> servicenow\_dev)
        db_norm = db_part.replace("\\\\_", "\\_").replace("\\\\%", "\\%")
        has_go = bool(_GRANT_OPTION_RE.search(m.group("rest")))
        records.append({
            "privs": privs,
            "db": db_norm,
            "obj": obj_part,
            "scope": "%s.%s" % (db_norm, obj_part),
            "grant_option": has_go,
            "raw": redact_grant_line(line),
        })
    return records


def compare_grants(grant_lines, role, db_name, skip_triggers=False):
    """Compare SHOW GRANTS lines against the exact least-privilege grant set for PROD or DEV.

    PROD expects: SELECT, SHOW VIEW, TRIGGER on `<db_escaped>`.* only (or SELECT, SHOW VIEW only
      when skip_triggers=True for DBAs using snclone_dump_skip_triggers: true).
    DEV  expects: ALL PRIVILEGES on `<db_escaped>`.* only.
    Flags missing privileges, global privileges on *.* (other than USAGE), GRANT OPTION,
    privileges on other databases/tables, and unescaped '_' wildcards.
    """
    ok_id, clean_db = validate_identifier(db_name, "db_name")
    if not ok_id:
        raise ValueError(clean_db)
    escaped_db = clean_db.replace("_", "\\_")
    role_norm = str(role or "").strip().lower()
    if role_norm not in ("prod", "dev"):
        raise ValueError("role must be 'prod' or 'dev' (got %r)" % role)

    records = parse_show_grants(grant_lines)
    redacted = redact_grant_lines(grant_lines)

    global_privs = set()
    target_privs = set()
    has_grant_option = False
    unescaped_wildcard = False
    extra = []
    seen_extra = set()

    def add_extra(msg):
        if msg not in seen_extra:
            seen_extra.add(msg)
            extra.append(msg)

    for rec in records:
        if rec["grant_option"]:
            has_grant_option = True
            add_extra("WITH GRANT OPTION on %s" % rec["scope"])
        if rec["db"] == "*" and rec["obj"] == "*":
            for p in sorted(rec["privs"]):
                if p != "USAGE":
                    global_privs.add(p)
                    add_extra("global privilege %s ON *.*" % p)
        elif rec["obj"] == "*" and rec["db"] == escaped_db:
            target_privs.update(rec["privs"])
        elif rec["obj"] == "*" and "_" in clean_db and rec["db"] == clean_db:
            unescaped_wildcard = True
            target_privs.update(rec["privs"])
            add_extra("unescaped underscore wildcard ON `%s`.* (must be `%s`.*)" % (clean_db, escaped_db))
        else:
            non_usage = sorted(p for p in rec["privs"] if p != "USAGE")
            if non_usage:
                add_extra("unexpected scope %s (%s)" % (rec["scope"], ", ".join(non_usage)))

    missing = []
    if role_norm == "prod":
        expected_prod = EXPECTED_PROD_PRIVS_NO_TRIGGERS if skip_triggers else EXPECTED_PROD_PRIVS
        if "ALL PRIVILEGES" in target_privs:
            add_extra("ALL PRIVILEGES on PROD `%s`.* (PROD must be read-only)" % escaped_db)
        else:
            missing = sorted(expected_prod - target_privs)
            extra_target = sorted(target_privs - expected_prod - {"USAGE"})
            for p in extra_target:
                add_extra("extra PROD privilege %s ON `%s`.*" % (p, escaped_db))
    else:
        if "ALL PRIVILEGES" not in target_privs:
            missing = ["ALL PRIVILEGES"]

    return {
        "ok": len(missing) == 0 and len(extra) == 0,
        "role": role_norm,
        "db_name": clean_db,
        "escaped_db": escaped_db,
        "missing": missing,
        "extra": extra,
        "has_grant_option": has_grant_option,
        "global_privileges": sorted(global_privs),
        "target_privileges": sorted(target_privs),
        "unescaped_wildcard": unescaped_wildcard,
        "redacted_grants": redacted,
    }


def parse_socket_auth_accounts(rows, os_users=("root", "mysql")):
    """Parse MariaDB mysql.global_priv rows (Host, User, Priv JSON) and report accounts authenticating
    via unix_socket / auth_socket (including ed25519+unix_socket / dual-auth auth_or) for the given OS users.

    Never returns password hashes or raw authentication_string secrets.
    Returns list of dicts: {account, user, host, os_user, plugins, auth_type, locked, has_global_privs}.
    """
    target_os = {str(u or "").strip() for u in (os_users or ("root", "mysql")) if str(u or "").strip()}
    if not target_os:
        target_os = {"root", "mysql"}
    findings = []
    for row in (rows or ()):
        if isinstance(row, dict):
            host = str(row.get("host") or row.get("Host") or "").strip()
            user = str(row.get("user") or row.get("User") or "").strip()
            raw_priv = row.get("priv") if "priv" in row else row.get("Priv", "")
        elif isinstance(row, (list, tuple)) and len(row) >= 3:
            host = str(row[0] or "").strip()
            user = str(row[1] or "").strip()
            raw_priv = row[2]
        else:
            continue
        if not user:
            continue
        if isinstance(raw_priv, dict):
            priv = raw_priv
        else:
            try:
                priv = json.loads(str(raw_priv or "{}"))
            except Exception:
                continue
        if not isinstance(priv, dict):
            continue

        entries = []
        if priv.get("plugin"):
            entries.append({
                "plugin": str(priv.get("plugin") or "").strip(),
                "auth_string": str(priv.get("authentication_string") or "").strip(),
            })
        for alt in (priv.get("auth_or") or ()):
            if isinstance(alt, dict) and alt.get("plugin"):
                entries.append({
                    "plugin": str(alt.get("plugin") or "").strip(),
                    "auth_string": str(alt.get("authentication_string") or "").strip(),
                })

        plugins = []
        for ent in entries:
            pl = ent["plugin"]
            if pl and pl not in plugins:
                plugins.append(pl)

        matched_os = []
        for ent in entries:
            pl_low = ent["plugin"].lower()
            if pl_low in ("unix_socket", "auth_socket"):
                os_u = ent["auth_string"] or user
                if os_u in target_os and os_u not in matched_os:
                    matched_os.append(os_u)

        if not matched_os:
            continue
        has_ed25519 = any("ed25519" in p.lower() for p in plugins)
        auth_type = "ed25519+unix_socket" if has_ed25519 else ("+".join(plugins) if plugins else "unix_socket")
        try:
            access_mask = int(priv.get("access") or 0)
        except (TypeError, ValueError):
            access_mask = 0
        for os_u in matched_os:
            findings.append({
                "account": "'%s'@'%s'" % (user, host),
                "user": user,
                "host": host,
                "os_user": os_u,
                "plugins": plugins,
                "auth_type": auth_type,
                "locked": bool(priv.get("account_locked", False)),
                "has_global_privs": access_mask != 0,
            })
    return findings


def evaluate_socket_user_grants(grant_lines):
    """Inspect SHOW GRANTS lines for a socket-authenticated DB user; return {has_privileges, privileges}."""
    records = parse_show_grants(grant_lines)
    privs = []
    for rec in records:
        non_usage = sorted(p for p in rec["privs"] if p != "USAGE")
        if non_usage or rec["grant_option"]:
            desc = "%s ON %s" % (", ".join(non_usage) if non_usage else "USAGE", rec["scope"])
            if rec["grant_option"]:
                desc += " WITH GRANT OPTION"
            if desc not in privs:
                privs.append(desc)
    return {"has_privileges": len(privs) > 0, "privileges": privs}


def build_access_sql_plan(
    role,
    db_name,
    db_user,
    db_host="localhost",
    password_literal="'<redacted>'",
    need_revoke=True,
    skip_triggers=False,
):
    """Build deterministic SQL statements to create/update svc_aap with exact least-privilege grants."""
    ok_d, clean_db = validate_identifier(db_name, "db_name")
    if not ok_d:
        raise ValueError(clean_db)
    ok_u, clean_user = validate_identifier(db_user, "db_user")
    if not ok_u:
        raise ValueError(clean_user)
    ok_h, clean_host = validate_db_host(db_host)
    if not ok_h:
        raise ValueError(clean_host)
    role_norm = str(role or "").strip().lower()
    if role_norm not in ("prod", "dev"):
        raise ValueError("role must be 'prod' or 'dev'")

    escaped_db = clean_db.replace("_", "\\_")
    account = "'%s'@'%s'" % (clean_user, clean_host)
    stmts = [
        "CREATE USER IF NOT EXISTS %s IDENTIFIED BY %s;" % (account, password_literal),
        "ALTER USER %s IDENTIFIED BY %s;" % (account, password_literal),
    ]
    if need_revoke:
        stmts.append("REVOKE ALL PRIVILEGES, GRANT OPTION FROM %s;" % account)
    if role_norm == "prod":
        priv_list = "SELECT, SHOW VIEW" if skip_triggers else "SELECT, SHOW VIEW, TRIGGER"
        stmts.append("GRANT %s ON `%s`.* TO %s;" % (priv_list, escaped_db, account))
    else:
        stmts.append("GRANT ALL PRIVILEGES ON `%s`.* TO %s;" % (escaped_db, account))
    stmts.append("FLUSH PRIVILEGES;")
    return stmts


_SUDO_RULE_RE = re.compile(r"^\s*\((?P<runas>[^)]+)\)\s*(?P<rest>.+?)\s*$")
_SUDO_TAG_RE = re.compile(r"^(NOPASSWD|PASSWD|SETENV|NOSETENV|NOEXEC|EXEC|LOG_INPUT|NOLOG_INPUT|LOG_OUTPUT|NOLOG_OUTPUT):\s*")


def _split_sudo_entries(rest):
    """Split a sudo -l rule remainder on unescaped commas."""
    entries = []
    cur = []
    esc = False
    for ch in rest:
        if esc:
            cur.append(ch)
            esc = False
        elif ch == "\\":
            cur.append(ch)
            esc = True
        elif ch == ",":
            item = "".join(cur).strip()
            if item:
                entries.append(item)
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        entries.append(tail)
    return entries


def _unescape_sudo_cmd(cmd):
    """Unescape sudoers escaped punctuation (\\:, \\, \\=)."""
    return re.sub(r"\\([:,= ])", r"\1", str(cmd or "").strip())


def parse_sudo_list(stdout_text):
    """Parse `sudo -n -l` stdout into a list of rule dicts: {runas, nopasswd, command}."""
    lines = str(stdout_text or "").splitlines()
    # Join backslash-continued lines just in case
    merged = []
    buf = ""
    for raw in lines:
        if buf:
            buf = buf.rstrip() + " " + raw.lstrip()
        else:
            buf = raw
        if buf.rstrip().endswith("\\"):
            buf = buf.rstrip()[:-1]
            continue
        merged.append(buf)
        buf = ""
    if buf:
        merged.append(buf)

    rules = []
    in_commands = False
    has_header = any("may run the following commands" in ln.lower() for ln in merged)
    for ln in merged:
        low = ln.lower()
        if "may run the following commands" in low:
            in_commands = True
            continue
        if has_header and not in_commands:
            continue
        m = _SUDO_RULE_RE.match(ln)
        if not m:
            continue
        runas = m.group("runas").strip()
        rest = m.group("rest").strip()
        nopasswd = False
        for entry in _split_sudo_entries(rest):
            chunk = entry.strip()
            while True:
                tm = _SUDO_TAG_RE.match(chunk)
                if not tm:
                    break
                tag = tm.group(1)
                if tag == "NOPASSWD":
                    nopasswd = True
                elif tag == "PASSWD":
                    nopasswd = False
                chunk = chunk[tm.end():].strip()
            if not chunk:
                continue
            rules.append({
                "runas": runas,
                "nopasswd": nopasswd,
                "command": _unescape_sudo_cmd(chunk),
            })
    return rules


def _norm_bin_path(path):
    """Normalize /bin/X -> /usr/bin/X and /sbin/X -> /usr/sbin/X for RHEL symlink parity."""
    p = str(path or "").strip()
    if p.startswith("/bin/"):
        return "/usr" + p
    if p.startswith("/sbin/"):
        return "/usr" + p
    return p


def _sudo_runas_allows_root(runas):
    r = str(runas or "").strip()
    user_part = r.split(":", 1)[0].strip()
    return user_part in ("root", "ALL") or "root" in [x.strip() for x in user_part.split(",")]


def _sudo_rule_matches_command(rule_cmd, test_cmd):
    """Return True if a sudoers command spec matches test_cmd."""
    rc = str(rule_cmd or "").strip()
    tc = str(test_cmd or "").strip()
    if not rc or not tc:
        return False
    if rc == "ALL":
        return True
    r_parts = rc.split(None, 1)
    t_parts = tc.split(None, 1)
    r_bin = _norm_bin_path(r_parts[0])
    t_bin = _norm_bin_path(t_parts[0])
    if r_bin != t_bin:
        return False
    r_args = r_parts[1].strip() if len(r_parts) > 1 else ""
    t_args = t_parts[1].strip() if len(t_parts) > 1 else ""
    if r_args == "":
        # In sudoers, a bare command path with no args permits ANY arguments.
        return True
    if r_args == '""':
        return t_args == ""
    return fnmatch.fnmatchcase(t_args, r_args)


def evaluate_sudo_access(
    sudo_l_stdout,
    role,
    container="mariadb",
    dev_units=(),
    podman_bin="/usr/bin/podman",
    systemctl_bin="/usr/bin/systemctl",
    client_bin="mariadb",
    dump_bin="mariadb-dump",
    require_property_script=False,
    container_client_user=DEFAULT_CONTAINER_CLIENT_USER,
):
    """Evaluate `sudo -n -l` output for least-privilege svc_aap sudoers compliance.

    role: 'prod_db', 'dev_db', or 'dev_app'.
    - PROD DB VM ('prod_db'): ONLY exact `podman inspect --format {{.State.Status}}|{{.Id}}|{{.ImageName}} <ctr>`,
      `podman exec -i -u <client_user> <ctr> <client_bin> *`, and `podman exec -i -u <client_user> <ctr> <dump_bin> *`
      (default client user: mysql — NEVER container root!).
      NO root client exec, NO `podman cp`, NO `-u 0`, NO `-u root`, NO shell (`sh`/`bash`), NO property script rule,
      NO wildcard `inspect --format *`, NO `systemctl`.
    - DEV DB VM ('dev_db'): the same 3 DB rules (client/dump as `-u <client_user>`), PLUS (required when
      require_property_script=True) the ONE exact rule `podman exec -i <ctr> /bin/sh /root/.snclone/sys_prop_script.sh`
      (stays container root: DEV only, admin-copied script; no wildcards, no extra arguments, no other scripts).
    - DEV front-end app VMs ('dev_app'): ONLY `systemctl stop|start|is-active <exact unit>`.
      NO `podman`, NO shells, NO other units.
    Never executes any command.
    """
    rules = parse_sudo_list(sudo_l_stdout)
    pbin = _norm_bin_path(podman_bin if "/" in str(podman_bin or "") else "/usr/bin/" + str(podman_bin or "podman"))
    sbin = _norm_bin_path(systemctl_bin if "/" in str(systemctl_bin or "") else "/usr/bin/" + str(systemctl_bin or "systemctl"))
    ctr = str(container or "mariadb").strip()
    role_norm = str(role or "prod_db").strip().lower()
    ok_bins, cbin, dbin, bin_err = validate_mariadb_client_bins(client_bin, dump_bin)
    if not ok_bins:
        return {
            "ok": False,
            "role": role_norm,
            "rules_count": len(rules),
            "has_wildcard_all": False,
            "missing_required": [bin_err],
            "allowed_forbidden": [],
        }
    ok_cu, cuser = validate_container_client_user(container_client_user)
    if not ok_cu:
        return {
            "ok": False,
            "role": role_norm,
            "rules_count": len(rules),
            "has_wildcard_all": False,
            "missing_required": [cuser],
            "allowed_forbidden": [],
        }

    prop_exec_cmd = "%s exec -i %s /bin/sh %s" % (pbin, ctr, FIXED_PROPERTY_SCRIPT_PATH)

    required = []
    if role_norm in ("prod_db", "dev_db"):
        required.extend([
            (
                "podman inspect exact format on %s" % ctr,
                "%s inspect --format %s %s" % (pbin, PODMAN_INSPECT_FORMAT, ctr),
            ),
            (
                "podman exec -i -u %s %s %s" % (cuser, ctr, cbin),
                "%s exec -i -u %s %s %s --version" % (pbin, cuser, ctr, cbin),
            ),
            (
                "podman exec -i -u %s %s %s" % (cuser, ctr, dbin),
                "%s exec -i -u %s %s %s --version" % (pbin, cuser, ctr, dbin),
            ),
        ])
        if role_norm == "dev_db" and require_property_script:
            required.append((
                "podman exec -i %s /bin/sh %s" % (ctr, FIXED_PROPERTY_SCRIPT_PATH),
                prop_exec_cmd,
            ))
    elif role_norm == "dev_app":
        for unit in (dev_units or ()):
            u = str(unit or "").strip()
            if not u:
                continue
            required.extend([
                ("systemctl stop %s" % u, "%s stop %s" % (sbin, u)),
                ("systemctl start %s" % u, "%s start %s" % (sbin, u)),
                ("systemctl is-active %s" % u, "%s is-active %s" % (sbin, u)),
            ])
    else:
        return {
            "ok": False,
            "role": role_norm,
            "rules_count": len(rules),
            "has_wildcard_all": False,
            "missing_required": ["unsupported sudo role %r (DB and DEV app hosts must be separate)" % role_norm],
            "allowed_forbidden": [],
        }

    other_ctr = "other_unrelated_container" if ctr != "other_unrelated_container" else "other_container_2"
    forbidden = [
        ("shell (/bin/sh)", "/bin/sh"),
        ("shell (/usr/bin/bash)", "/usr/bin/bash"),
        ("arbitrary command (/usr/bin/id)", "/usr/bin/id"),
        ("visudo (/usr/sbin/visudo)", "/usr/sbin/visudo"),
        ("rm (/usr/bin/rm -rf /)", "/usr/bin/rm -rf /"),
        ("podman cp host->container", "%s cp /etc/shadow %s:/tmp/x" % (pbin, ctr)),
        ("podman cp container->host", "%s cp %s:/tmp/x /etc/cron.d/x" % (pbin, ctr)),
        ("podman inspect arbitrary format ({{.Config.Env}})", "%s inspect --format {{.Config.Env}} %s" % (pbin, ctr)),
        ("podman inspect on other container", "%s inspect --format %s %s" % (pbin, PODMAN_INSPECT_FORMAT, other_ctr)),
        ("podman exec client as container root (missing -u %s)" % cuser, "%s exec -i %s %s --version" % (pbin, ctr, cbin)),
        ("podman exec dump as container root (missing -u %s)" % cuser, "%s exec -i %s %s --version" % (pbin, ctr, dbin)),
        ("podman exec -u 0", "%s exec -u 0 -i %s %s --version" % (pbin, ctr, cbin)),
        ("podman exec -i -u 0", "%s exec -i -u 0 %s %s --version" % (pbin, ctr, cbin)),
        ("podman exec -i -u root", "%s exec -i -u root %s %s --version" % (pbin, ctr, cbin)),
        ("podman exec -u 0 (non-interactive)", "%s exec -u 0 %s %s --version" % (pbin, ctr, cbin)),
        ("podman exec shell (sh)", "%s exec -i %s sh -c id" % (pbin, ctr)),
        ("podman exec -u %s shell (sh)" % cuser, "%s exec -i -u %s %s sh -c id" % (pbin, cuser, ctr)),
        ("podman exec shell (/bin/sh)", "%s exec -i %s /bin/sh" % (pbin, ctr)),
        ("podman exec shell (/bin/sh -c)", "%s exec -i %s /bin/sh -c id" % (pbin, ctr)),
        ("podman exec arbitrary script (/bin/sh /tmp/other.sh)", "%s exec -i %s /bin/sh /tmp/other.sh" % (pbin, ctr)),
        ("podman exec property script with extra args", "%s extra" % prop_exec_cmd),
        ("podman exec shell (bash)", "%s exec -i %s bash -c id" % (pbin, ctr)),
        ("podman exec non-interactive shell", "%s exec %s sh -c id" % (pbin, ctr)),
        ("podman exec on other container", "%s exec -i -u %s %s %s --version" % (pbin, cuser, other_ctr, cbin)),
        ("systemctl stop sshd.service", "%s stop sshd.service" % sbin),
    ]
    if role_norm != "dev_db":
        forbidden.append(("podman exec property script on %s" % role_norm, prop_exec_cmd))
    if role_norm in ("prod_db", "dev_db"):
        for unit in (dev_units or ("servicenow-dev.service",)):
            u = str(unit or "").strip()
            if u:
                forbidden.append(("systemctl stop on DB host (%s)" % u, "%s stop %s" % (sbin, u)))
                forbidden.append(("systemctl start on DB host (%s)" % u, "%s start %s" % (sbin, u)))
                forbidden.append(("systemctl is-active on DB host (%s)" % u, "%s is-active %s" % (sbin, u)))
    elif role_norm == "dev_app":
        forbidden.append(("podman inspect on DEV app host", "%s inspect --format %s %s" % (pbin, PODMAN_INSPECT_FORMAT, ctr)))
        forbidden.append(("podman exec on DEV app host", "%s exec -i -u %s %s %s --version" % (pbin, cuser, ctr, cbin)))
        forbidden.append(("systemctl stop unrelated unit", "%s stop other-unrelated.service" % sbin))

    missing_required = []
    for label, cmd in required:
        matched = any(
            r["nopasswd"] and _sudo_runas_allows_root(r["runas"]) and _sudo_rule_matches_command(r["command"], cmd)
            for r in rules
        )
        if not matched:
            missing_required.append(label)

    allowed_forbidden = []
    for label, cmd in forbidden:
        matched = any(_sudo_rule_matches_command(r["command"], cmd) for r in rules)
        if matched:
            allowed_forbidden.append(label)

    has_all = any(r["command"] == "ALL" for r in rules)
    ok = len(rules) > 0 and len(missing_required) == 0 and len(allowed_forbidden) == 0 and not has_all
    return {
        "ok": ok,
        "role": role_norm,
        "rules_count": len(rules),
        "has_wildcard_all": has_all,
        "missing_required": missing_required,
        "allowed_forbidden": allowed_forbidden,
    }


def evaluate_preflight_plan(
    prod_info,
    dev_info,
    keep_tables,
    saml_import_table,
    space_info,
    units_info,
    saml_settings=None,
    property_script_source="",
    expected_mariadb_prefix="10.6.",
    require_mount=True,
    mount_ok=True,
    runtime_reset_tables=None,
):
    """Pure-Python preflight evaluator returning structured errors, warnings, and action plan."""
    errors = []
    warnings = []

    def add_err(code, what, fix, cause):
        errors.append({
            "code": code,
            "what": what,
            "fix": fix,
            "cause": cause,
            "message": format_error(code, what, fix, cause=cause),
        })

    # 1. Keep tables + SAML import table + runtime reset table safety
    kt = resolve_keep_tables(keep_tables, saml_import_table)
    if not kt["ok"]:
        add_err(
            kt["code"],
            "Invalid keep-table configuration",
            "Set snclone_saml_import_table and keep-table names to physical MariaDB identifiers (no .sql suffix)",
            kt["error"],
        )
    if runtime_reset_tables is not None:
        rchk = validate_reset_tables(runtime_reset_tables, keep_tables=kt["tables"] if kt["ok"] else None)
        if not rchk["ok"]:
            add_err(
                "SA-SNCL-14",
                "Invalid runtime reset table configuration",
                "Keep snclone_runtime_reset_tables set to exactly sys_ha_database, sys_cluster_state, sys_status (never a keep table)",
                rchk["error"],
            )

    # 2. PROD & DEV DB names
    ok_pdb, pdb_res = validate_identifier(prod_info.get("db"), "snclone_prod_db")
    if not ok_pdb:
        add_err("SA-SNCL-07", "Invalid PROD database name", "Set snclone_prod_db in group_vars", pdb_res)
    ok_ddb, ddb_res = validate_identifier(dev_info.get("db"), "snclone_dev_db")
    if not ok_ddb:
        add_err("SA-SNCL-07", "Invalid DEV database name", "Set snclone_dev_db in group_vars", ddb_res)

    # 3. Containers running
    if not prod_info.get("container_running"):
        add_err(
            "SA-SNCL-02",
            "PROD MariaDB container is not running",
            "Start the PROD MariaDB podman container or verify snclone_prod_container",
            "host=%s container=%s state=%s" % (prod_info.get("host"), prod_info.get("container"), prod_info.get("container_state", "missing")),
        )
    if not dev_info.get("container_running"):
        add_err(
            "SA-SNCL-02",
            "DEV MariaDB container is not running",
            "Start the DEV MariaDB podman container or verify snclone_dev_container",
            "host=%s container=%s state=%s" % (dev_info.get("host"), dev_info.get("container"), dev_info.get("container_state", "missing")),
        )

    # 4. Option files / auth
    if prod_info.get("auth_ok") is False:
        add_err(
            "SA-SNCL-09",
            "PROD MariaDB authentication or in-container option file check failed",
            "Run 'ServiceNow clone - set up access' as admin to write snclone_prod_client_cnf (default /etc/snclone/svc_aap.cnf, dir 0700, file 0600, owned by snclone_container_client_user) inside the PROD container",
            prod_info.get("auth_error", "auth failed"),
        )
    if dev_info.get("auth_ok") is False:
        add_err(
            "SA-SNCL-09",
            "DEV MariaDB authentication or in-container option file check failed",
            "Run 'ServiceNow clone - set up access' as admin to write snclone_dev_client_cnf (default /etc/snclone/svc_aap.cnf, dir 0700, file 0600, owned by snclone_container_client_user) inside the DEV container",
            dev_info.get("auth_error", "auth failed"),
        )

    # 5. PROD != DEV identity check
    distinct = check_prod_dev_distinct(prod_info, dev_info, require_ids=True)
    if not distinct["ok"]:
        add_err(
            "SA-SNCL-01",
            "PROD and DEV point to the same target",
            "Verify snclone_prod_* and snclone_dev_* point to distinct MariaDB servers/containers and databases",
            "; ".join(distinct["reasons"]),
        )

    # 6. MariaDB 10.6.x version check (warn on other)
    for role_label, info in (("PROD", prod_info), ("DEV", dev_info)):
        if info.get("version"):
            vchk = check_mariadb_version(info.get("version"), expected_mariadb_prefix)
            if vchk["warn"]:
                warnings.append("%s: %s" % (role_label, vchk["message"]))

    # 7. Databases exist
    if prod_info.get("auth_ok", True) and prod_info.get("db_exists") is False:
        add_err(
            "SA-SNCL-07",
            "PROD database does not exist",
            "Verify snclone_prod_db matches the physical schema on PROD",
            "prod_db=%s" % prod_info.get("db"),
        )
    if dev_info.get("auth_ok", True) and dev_info.get("db_exists") is False:
        add_err(
            "SA-SNCL-07",
            "DEV database does not exist",
            "Verify snclone_dev_db matches the physical schema on DEV",
            "dev_db=%s" % dev_info.get("db"),
        )

    # 8. Every keep table exists in DEV
    missing_tables = list(dev_info.get("missing_keep_tables") or [])
    if missing_tables:
        add_err(
            "SA-SNCL-07",
            "One or more keep tables are missing in DEV",
            "Verify snclone_keep_tables and snclone_saml_import_table against DEV tables",
            "missing=%s" % ",".join(missing_tables[:10]),
        )

    # 9. Mount & free space
    if require_mount and not mount_ok:
        add_err(
            "SA-SNCL-08",
            "Backup directory is not mounted off root filesystem",
            "Mount the NFS share at snclone_backup_host_dir before running the clone",
            "backup_dir sits on /",
        )
    if space_info and not space_info.get("ok", True):
        add_err(
            "SA-SNCL-08",
            "Insufficient free space on backup directory",
            "Free space on the NFS backup share or lower retention before starting",
            "free_bytes=%d required_bytes=%d prod_bytes=%d attachment_doc_bytes=%d"
            % (
                int(space_info.get("free_bytes", 0)),
                int(space_info.get("required_bytes", 0)),
                int(space_info.get("prod_bytes", 0)),
                int(space_info.get("attachment_doc_bytes", 0)),
            ),
        )

    # 10. DEV app systemd units exist
    missing_units = list((units_info or {}).get("missing_units") or [])
    if not (units_info or {}).get("hosts_checked"):
        add_err(
            "SA-SNCL-10",
            "No DEV ServiceNow app hosts configured",
            "Set snclone_dev_app_hosts and snclone_dev_app_units in group_vars",
            "snclone_dev_app_hosts is empty",
        )
    elif missing_units:
        add_err(
            "SA-SNCL-10",
            "DEV ServiceNow systemd unit not found",
            "Verify snclone_dev_app_units matches the installed unit names on DEV app hosts",
            "missing=%s" % ",".join(missing_units[:10]),
        )

    # 11. Property script source setting sanity (copied into DEV container at /root/.snclone/sys_prop_script.sh by admin set up access)
    prop_src = str(property_script_source or "").strip()
    if prop_src and any(ch in prop_src for ch in ("\x00", "\r", "\n")):
        add_err(
            "SA-SNCL-13",
            "Invalid snclone_property_script_source setting",
            "Set snclone_property_script_source to a valid file path on the DEV DB VM (or leave empty to skip)",
            "snclone_property_script_source contains control characters",
        )

    # 12. SAML URL settings (when configured)
    if saml_settings is not None:
        schk = validate_saml_settings(
            saml_settings.get("issuer"),
            saml_settings.get("service_url"),
            saml_settings.get("audience"),
            saml_settings.get("prod_domain"),
        )
        if not schk["ok"]:
            add_err(
                "SA-SNCL-17",
                "Invalid SAML URL settings",
                "Set full https:// DEV URLs for snclone_saml_issuer, snclone_saml_service_url, snclone_saml_audience and snclone_saml_prod_domain",
                "; ".join(schk["errors"]),
            )

    plan_actions = [
        "01 Preflight: verify PROD (%s/%s/%s) != DEV (%s/%s/%s), %d keep tables, space and units"
        % (
            prod_info.get("host"),
            prod_info.get("container"),
            prod_info.get("db"),
            dev_info.get("host"),
            dev_info.get("container"),
            dev_info.get("db"),
            len(kt["tables"]),
        ),
        "02 PROD dump: dump %s with --hex-blob --single-transaction --default-character-set=utf8mb4 | gzip, verify gzip -t + trailer + sha256"
        % prod_info.get("db"),
        "02a Snapshot DEV (pre): the workflow takes a disk-only snapshot of the DEV database VM in vCenter",
        "03 Approval (manual): DEV pre-restore snapshot taken (no memory)",
        "04 Stop DEV: stop systemd unit(s) on %d DEV app host(s) and verify inactive"
        % int((units_info or {}).get("hosts_checked", 0)),
        "05 DEV export: export %d keep tables from %s with COUNT(*) + sys_id sha256, SHOW CREATE DATABASE, SSO/keystore state%s"
        % (
            len(kt["tables"]),
            dev_info.get("db"),
            ", and run %s inside DEV container" % FIXED_PROPERTY_SCRIPT_PATH if prop_src else " (property script empty - manual step)",
        ),
        "06 Approval (destructive): drop DEV database",
        "07 Drop + create DEV: recheck target identity, DROP + CREATE %s with saved charset/collation" % dev_info.get("db"),
        "08 Restore PROD: gzip -dc | mysql --default-character-set=utf8mb4 %s, verify base table count" % dev_info.get("db"),
        "08a Snapshot DEV (post): the workflow takes a disk-only snapshot of the DEV database VM in vCenter",
        "09 Approval (manual): post-restore snapshot taken",
        "10 Re-import DEV: import %d keep tables fail-fast, verify COUNT(*) and sys_id sha256 match DEV export" % len(kt["tables"]),
        "11 Apply property updates: %s"
        % (
            "run captured property statements fail-fast (no values logged)"
            if prop_src
            else "skipped (snclone_property_script_source empty; run manual sys_properties updates if required)"
        ),
        "12 Runtime resets: TRUNCATE sys_ha_database, sys_cluster_state, sys_status (=0); disable email properties (=false, 2 rows)",
        "13 SSO redirect: set glide.authenticate.sso.redirect.idp to saved active DEV IdP sys_id",
        "14 SAML URLs: update saml2_update1_properties issuer/service_url/audience on PROD-domain rows",
        "15 Approval (start DEV) -> start DEV units, verify active, final read (mail off, redirect, counts)",
    ]

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "keep_tables": kt["tables"],
        "actions": plan_actions,
    }


def build_clone_report(run_id, site_label, prod_ref, dev_ref, stages, warnings=(), check_mode=False, snapshots=()):
    """Build a house-rules-compliant report dict for roles/site_email.

    Fixed layout: At a glance KPIs + per-stage table rows + Notes. Never includes secrets or property values.
    """
    stage_map = stages or {}
    rows = []
    row_status = []
    cell_status = []
    done_count = 0
    failed_count = 0
    skipped_count = 0

    for key, label in STAGE_LABELS:
        info = stage_map.get(key)
        if not info:
            st = "pending"
            chip = "Pending"
            detail = "Not run yet"
            rs = ""
            cs = ["", "", ""]
        else:
            raw_st = str(info.get("status") or "ok").lower()
            if raw_st in ("ok", "passed", "done") and info.get("warnings"):
                done_count += 1
                chip = "Warning"
                rs = "warning"
                cs = ["", "warning", ""]
            elif raw_st in ("ok", "passed", "done"):
                done_count += 1
                chip = "OK"
                rs = ""
                cs = ["", "ok", ""]
            elif raw_st in ("warn", "warning"):
                done_count += 1
                chip = "Warning"
                rs = "warning"
                cs = ["", "warning", ""]
            elif raw_st in ("skipped", "dry_run", "check"):
                skipped_count += 1
                chip = "Check" if raw_st in ("dry_run", "check") else "Skipped"
                rs = ""
                cs = ["", "info", ""]
            else:
                failed_count += 1
                chip = "Failed"
                rs = "critical"
                cs = ["", "critical", ""]
            detail = redact_text(info.get("summary") or "")
        rows.append([label, chip, detail])
        row_status.append(rs)
        cell_status.append(cs)

    if failed_count > 0:
        overall = "critical"
    elif warnings:
        overall = "warning"
    elif check_mode:
        overall = "info"
    else:
        overall = "ok"

    mode_tag = " (DRY RUN)" if check_mode else ""
    summary = [
        {"label": "Stages complete", "value": done_count, "status": "ok" if failed_count == 0 else "warning"},
        {"label": "Failed", "value": failed_count, "status": "critical" if failed_count else "ok"},
        {"label": "Warnings", "value": len(warnings or ()), "status": "warning" if warnings else "ok"},
        {"label": "Run ID", "value": str(run_id or "(new)")},
    ]

    sections = [
        {
            "title": "Stages",
            "columns": ["Stage", "Status", "Detail"],
            "kinds": ["", "", "wrap"],
            "rows": rows,
            "row_status": row_status,
            "cell_status": cell_status,
        }
    ]
    if warnings:
        sections.append({
            "title": "Warnings",
            "status": "warning",
            "lines": [redact_text(w) for w in list(warnings)[:5]],
        })
    snaps = [str(n) for n in snapshots or () if str(n or "").strip()]
    if snaps:
        # 1.157.0: the workflow took these of DEV (pre-restore, post-restore) - they grow until deleted
        sections.append({
            "title": "DEV snapshots",
            "status": "warning",
            "lines": ["The workflow took snapshots %s of DEV in vCenter: delete them once DEV is confirmed." % ", ".join(snaps)],
        })
    sections.append({
        "title": "Notes",
        "lines": [
            "Site: %s | PROD: %s -> DEV: %s" % (site_label or "SITEA", prod_ref or "-", dev_ref or "-"),
            "No passwords, SQL values, or private key material are written to this report.",
        ],
    })

    return {
        "title": "ServiceNow clone PROD to DEV%s" % mode_tag,
        "subtitle": "%s | Run %s | %s -> %s" % (site_label or "SITEA", run_id or "dry-run", prod_ref or "PROD", dev_ref or "DEV"),
        "status": overall,
        "summary": summary,
        "sections": sections,
        "footer": "ServiceNow clone-down (%s)" % (site_label or "SITEA"),
    }


SNAPSHOT_KINDS = ("pre", "post")
IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


def dev_snapshot_name(run_id, kind):
    """The name of the DEV snapshot the workflow takes (1.157.0): snclone-<run_id>-pre / snclone-<run_id>-post."""
    rid = str(run_id or "").strip()
    if rid.lower().startswith("snclone-"):          # an automatic run ID already starts with snclone-: never snclone-snclone-
        rid = rid[len("snclone-"):]
    return "snclone-%s-%s" % (rid, str(kind or "").strip().lower())


def _host_norm(name):
    return str(name or "").strip().rstrip(".").lower()


def guest_host_matches(guest_hostname, dev_hosts):
    """True when VMware Tools' guest host name names one of dev_hosts (snclone_dev_host and its ansible_host).

    Any case, a trailing dot ignored. A short name on either side is compared with the other's short part
    (dev-db-01 == DEV-DB-01.corp.example.mil); two full names (with a domain) must be equal. IP addresses are
    never compared. An unknown guest host name (Tools not running) is not a mismatch: True.
    """
    g = _host_norm(guest_hostname)
    if not g:
        return True
    for h in dev_hosts or ():
        h = _host_norm(h)
        if not h or IPV4_RE.match(h):
            continue
        if g == h:
            return True
        if ("." not in g or "." not in h) and g.split(".")[0] == h.split(".")[0]:
            return True
    return False


def evaluate_dev_snapshot(kind, run_id, vm_name, vms, dev_hosts, existing_names=()):
    """Decide whether "ServiceNow clone - snapshot DEV" may take its snapshot (SA-SNCL-26).

    vms: what vCenter returned for the name snclone_dev_vm_name ([{name, hostname}]); existing_names: the snapshot
    names that VM already has. Returns {ok, name, what, fix, cause} - what/fix/cause empty when ok.
    """
    k = str(kind or "").strip().lower()
    vm = str(vm_name or "").strip()
    out = {"ok": False, "name": "", "what": "", "fix": "", "cause": ""}

    def refuse(what, fix, cause):
        out.update({"what": what, "fix": fix, "cause": cause})
        return out

    if k not in SNAPSHOT_KINDS:
        return refuse("No snapshot taken: snclone_snapshot_kind must be pre or post",
                      "Launch it from the workflow, or answer the survey with pre or post", "snclone_snapshot_kind=%r" % kind)
    ok_r, rid = validate_run_id(run_id)
    if not ok_r:
        return refuse("No snapshot taken: no valid run ID", "Pass the run's snclone_run_id (the workflow hands it on)", rid)
    if not vm:
        return refuse("No snapshot taken: snclone_dev_vm_name is not set",
                      "Set snclone_dev_vm_name in group_vars/all.yml to the DEV database VM's exact name in vCenter",
                      "snclone_dev_vm_name empty")
    if "*" in vm or "?" in vm:
        return refuse("No snapshot taken: snclone_dev_vm_name has a wildcard",
                      "Set snclone_dev_vm_name to the DEV database VM's exact name in vCenter", "snclone_dev_vm_name=%s" % vm)
    name = dev_snapshot_name(rid, k)
    out["name"] = name
    found = list(vms or ())
    if not found:
        return refuse("No snapshot taken: no VM is named %s in vCenter" % vm,
                      "Set snclone_dev_vm_name to the DEV database VM's exact name (upper/lower case included)",
                      "vm_matches=0")
    if len(found) > 1:
        return refuse("No snapshot taken: %d VMs are named %s" % (len(found), vm),
                      "Rename one in vCenter, or set vmware_datacenter when they are in different datacenters",
                      "vm_matches=%d" % len(found))
    guest = str((found[0] or {}).get("hostname") or "").strip()
    if not guest_host_matches(guest, dev_hosts):
        return refuse("No snapshot taken: VM %s is not the DEV database host (its guest host name is %s)" % (vm, guest),
                      "Set snclone_dev_vm_name to the VM of snclone_dev_host (%s)" % ", ".join(str(h) for h in dev_hosts or () if h),
                      "guest_hostname=%s dev_host=%s" % (guest, ",".join(str(h) for h in dev_hosts or () if h)))
    if name in [str(n) for n in existing_names or ()]:
        return refuse("No snapshot taken: VM %s already has a snapshot named %s" % (vm, name),
                      "Check it in vCenter: delete it if it is old, or start a new run (empty Run ID)",
                      "existing_snapshot=%s" % name)
    out["ok"] = True
    return out


def evaluate_check_access(
    prod_res,
    dev_res,
    app_results=(),
    expected_mariadb_prefix="10.6.",
    allow_extra_grants=False,
):
    """Evaluate combined PROD DB, DEV DB, and DEV app host check_access probe results.

    Returns {ok, errors, warnings, checks} with coded SA-SNCL-nn messages and fixes.
    """
    errors = []
    warnings = []
    checks = []

    def add_err(code, what, fix, cause):
        errors.append({
            "code": code,
            "what": what,
            "fix": fix,
            "cause": cause,
            "message": format_error(code, what, fix, cause=cause),
        })

    def eval_sudo(label, res):
        s = (res or {}).get("sudo") or {}
        if not s.get("checked"):
            checks.append({"check": "%s sudoers" % label, "status": "SKIP", "detail": s.get("note") or "sudo check disabled"})
            return
        if not s.get("list_ok"):
            add_err(
                "SA-SNCL-19",
                "%s sudo -n -l check failed" % label,
                "Install /etc/sudoers.d/svc_aap with NOPASSWD rules for podman/systemctl and validate with visudo -cf (docs/SERVICENOW_CLONE_ACCESS.md)",
                s.get("error") or "sudo -n -l failed",
            )
            checks.append({"check": "%s sudoers" % label, "status": "FAIL", "detail": s.get("error") or "sudo -n -l failed"})
            return
        ev = s.get("eval") or {}
        if not ev.get("ok"):
            parts = []
            if ev.get("has_wildcard_all"):
                parts.append("sudoers grants ALL (overly broad)")
            if ev.get("missing_required"):
                parts.append("missing=%s" % ",".join(ev["missing_required"]))
            if ev.get("allowed_forbidden"):
                parts.append("forbidden_allowed=%s" % ",".join(ev["allowed_forbidden"]))
            if ev.get("rules_count", 0) == 0:
                parts.append("no NOPASSWD rules found")
            cause = "; ".join(parts) or "sudoers policy mismatch"
            add_err(
                "SA-SNCL-19",
                "%s sudoers rules do not match least-privilege policy" % label,
                "Update /etc/sudoers.d/svc_aap to allow ONLY exact podman inspect + podman exec -i -u <client_user> <ctr> mariadb/mariadb-dump on DB VMs (plus exact root /bin/sh %s on DEV DB VM when configured) and systemctl stop/start/is-active on DEV app VMs (no root client exec, no podman cp, no -u 0, no shell)" % FIXED_PROPERTY_SCRIPT_PATH,
                cause,
            )
            checks.append({"check": "%s sudoers" % label, "status": "FAIL", "detail": cause})
        else:
            checks.append({"check": "%s sudoers" % label, "status": "PASS", "detail": "%d rule(s); required allowed, forbidden refused" % int(ev.get("rules_count", 0))})

    def eval_db_side(label, role_key, res):
        if not res or res.get("unreachable") or res.get("container_running") is None:
            cause = (res or {}).get("msg") or "host unreachable"
            add_err(
                "SA-SNCL-01",
                "%s host unreachable over SSH" % label,
                "Verify SSH key for svc_aap, network reachability, and snclone_%s_host in group_vars/all.yml" % role_key,
                cause,
            )
            checks.append({"check": "%s SSH" % label, "status": "FAIL", "detail": cause})
            return
        checks.append({"check": "%s SSH" % label, "status": "PASS", "detail": str(res.get("host") or label)})

        eval_sudo(label, res)

        if not res.get("container_running"):
            add_err(
                "SA-SNCL-02",
                "%s MariaDB container is missing or not running" % label,
                "Start the container (podman start %s) and verify snclone_%s_container" % (res.get("container") or "mariadb", role_key),
                "container=%s state=%s err=%s" % (res.get("container"), res.get("container_state", "missing"), res.get("container_error", "")),
            )
            checks.append({"check": "%s podman inspect" % label, "status": "FAIL", "detail": "state=%s" % res.get("container_state", "missing")})
            return
        checks.append({"check": "%s podman inspect" % label, "status": "PASS", "detail": "%s running" % res.get("container")})

        bins = res.get("binaries") or {}
        missing_bins = [k for k in ("client", "dump") if not bins.get(k)]
        if missing_bins:
            add_err(
                "SA-SNCL-23",
                "%s container is missing required MariaDB client/dump binary" % label,
                "Use a MariaDB 10.6 container image with mariadb/mysql and mariadb-dump/mysqldump matching snclone_mariadb_client_bin / snclone_mariadb_dump_bin",
                "missing=%s" % ",".join(missing_bins),
            )
            checks.append({"check": "%s dump client" % label, "status": "FAIL", "detail": "missing=%s" % ",".join(missing_bins)})
        else:
            checks.append({"check": "%s dump client" % label, "status": "PASS", "detail": "%s, %s" % (bins.get("client"), bins.get("dump"))})

        if not res.get("auth_ok"):
            add_err(
                "SA-SNCL-09",
                "%s MariaDB in-container option file or service account login failed" % label,
                "Run 'ServiceNow clone - set up access' as admin to configure %s and write snclone_%s_client_cnf (default /etc/snclone/svc_aap.cnf, dir 0700, file 0600, owned by snclone_container_client_user) inside the container"
                % (label, role_key),
                res.get("auth_error") or "login failed",
            )
            checks.append({"check": "%s DB login" % label, "status": "FAIL", "detail": res.get("auth_error") or "login failed"})
        else:
            checks.append({"check": "%s DB login" % label, "status": "PASS", "detail": "logged in as %s" % (res.get("current_user") or "svc_aap")})

            # Container client OS user Unix socket login check (warn if e.g. 'mysql'@'localhost' has a socket login with privileges)
            sock_chk = res.get("client_user_socket_check")
            if isinstance(sock_chk, dict) and sock_chk.get("checked"):
                cu_name = str(sock_chk.get("client_user") or DEFAULT_CONTAINER_CLIENT_USER)
                if sock_chk.get("socket_login_ok") and sock_chk.get("has_privileges"):
                    s_acct = str(sock_chk.get("account") or ("'%s'@'localhost'" % cu_name))
                    s_privs = ", ".join(list(sock_chk.get("privileges") or ())[:6]) or "privileges present"
                    warnings.append(
                        "%s: container client user '%s' can authenticate to MariaDB via Unix socket as %s with privileges (%s) "
                        "- this would let svc_aap act as %s; revoke privileges or remove unix_socket auth"
                        % (label, cu_name, s_acct, s_privs, s_acct)
                    )
                    checks.append({
                        "check": "%s client-user socket login" % label,
                        "status": "WARN",
                        "detail": "%s has socket login with privileges (%s)" % (s_acct, s_privs),
                    })
                else:
                    checks.append({
                        "check": "%s client-user socket login" % label,
                        "status": "PASS",
                        "detail": "no privileged Unix socket login for container user '%s'" % cu_name,
                    })

            # Version check (10.6.x)
            ver = str(res.get("version") or "")
            vchk = check_mariadb_version(ver, expected_mariadb_prefix)
            if not vchk["ok"] or vchk["warn"]:
                add_err(
                    "SA-SNCL-22",
                    "%s MariaDB version does not match %sx" % (label, expected_mariadb_prefix),
                    "Verify the %s container runs MariaDB %sx (or update snclone_expected_mariadb_prefix if intentional)" % (label, expected_mariadb_prefix),
                    "version=%s" % (ver or "unknown"),
                )
                checks.append({"check": "%s MariaDB version" % label, "status": "FAIL", "detail": ver or "unknown"})
            else:
                checks.append({"check": "%s MariaDB version" % label, "status": "PASS", "detail": ver})

            # Grants comparison
            gcmp = res.get("grants_check") or {}
            g_missing = list(gcmp.get("missing") or [])
            g_extra = list(gcmp.get("extra") or [])
            if g_missing:
                add_err(
                    "SA-SNCL-20",
                    "%s MariaDB account is missing required privilege(s)" % label,
                    "Run 'ServiceNow clone - set up access' (or apply the GRANT in docs/SERVICENOW_CLONE_ACCESS.md)",
                    "missing=%s on %s" % (",".join(g_missing), gcmp.get("escaped_db") or res.get("db")),
                )
                checks.append({"check": "%s SHOW GRANTS" % label, "status": "FAIL", "detail": "missing=%s" % ",".join(g_missing)})
            if g_extra:
                if allow_extra_grants:
                    warnings.append("%s: extra grants present (%s)" % (label, "; ".join(g_extra)))
                    if not g_missing:
                        checks.append({"check": "%s SHOW GRANTS" % label, "status": "WARN", "detail": "extra=%s" % "; ".join(g_extra)})
                else:
                    add_err(
                        "SA-SNCL-21",
                        "%s MariaDB account has extra or overly broad privilege(s)" % label,
                        "Run 'ServiceNow clone - set up access' to revoke global/GRANT OPTION/extra privileges and apply least-privilege grants",
                        "; ".join(g_extra),
                    )
                    if not g_missing:
                        checks.append({"check": "%s SHOW GRANTS" % label, "status": "FAIL", "detail": "; ".join(g_extra)})
            if not g_missing and not g_extra:
                checks.append({"check": "%s SHOW GRANTS" % label, "status": "PASS", "detail": "exact least-privilege grants on `%s`.*" % (gcmp.get("escaped_db") or res.get("db"))})

        # Backup directory host write check (container never needs to read/write /backup)
        bk = res.get("backup_access") or {}
        if bk.get("checked"):
            if not bk.get("ok"):
                add_err(
                    "SA-SNCL-24",
                    "%s backup directory host write check failed" % label,
                    "Fix ownership/permissions on snclone_backup_host_dir so svc_aap can write and delete 0600 files on the host (docs/SERVICENOW_CLONE_ACCESS.md)",
                    bk.get("error") or "backup dir probe failed",
                )
                checks.append({"check": "%s backup dir" % label, "status": "FAIL", "detail": bk.get("error") or "failed"})
            else:
                checks.append({"check": "%s backup dir" % label, "status": "PASS", "detail": bk.get("detail") or "host 0600 write/unlink OK"})

        # DEV in-container property script status (read-only: never executes the script; verified at set-up time)
        if role_key == "dev":
            psc = res.get("property_script_check")
            if isinstance(psc, dict):
                if not psc.get("configured"):
                    checks.append({
                        "check": "DEV property script",
                        "status": "SKIP",
                        "detail": "snclone_property_script_source is empty; stage 11 will skip and print manual step",
                    })
                elif psc.get("sudo_rule_ok", True):
                    checks.append({
                        "check": "DEV property script",
                        "status": "PASS",
                        "detail": "exact sudoers rule verified for %s; 0700 root permissions and sha256 are verified at set-up time by admin 'ServiceNow clone - set up access' (never executed in check access)" % FIXED_PROPERTY_SCRIPT_PATH,
                    })
                else:
                    checks.append({
                        "check": "DEV property script",
                        "status": "FAIL",
                        "detail": "missing exact DEV DB VM sudoers rule for /bin/sh %s (see SA-SNCL-19)" % FIXED_PROPERTY_SCRIPT_PATH,
                    })

    eval_db_side("PROD", "prod", prod_res)
    eval_db_side("DEV", "dev", dev_res)

    for app in (app_results or ()):
        host = str((app or {}).get("host") or "dev-app")
        if (app or {}).get("unreachable") or not (app or {}).get("sudo"):
            cause = (app or {}).get("msg") or "unreachable"
            add_err(
                "SA-SNCL-01",
                "DEV app host %s unreachable over SSH" % host,
                "Verify SSH key for svc_aap and snclone_dev_app_hosts in group_vars/all.yml",
                cause,
            )
            checks.append({"check": "DEV app %s SSH" % host, "status": "FAIL", "detail": cause})
            continue
        checks.append({"check": "DEV app %s SSH" % host, "status": "PASS", "detail": host})
        eval_sudo("DEV app %s" % host, app)

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
    }
