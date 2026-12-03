#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Target-side Ansible module for ServiceNow PROD -> DEV MariaDB clone-down (roles/servicenow_clone).

Security and data-safety guarantees:
- Only bounded podman operations are ever invoked for svc_aap:
    1. podman inspect --format {{.State.Status}}|{{.Id}}|{{.ImageName}} <ctr>
    2. podman exec -i -u <client_user> <ctr> <mariadb|mysql> ... (default client_user: mysql, NEVER container root)
    3. podman exec -i -u <client_user> <ctr> <mariadb-dump|mysqldump> ...
    4. (DEV DB VM only, when configured) podman exec -i <ctr> /bin/sh /root/.snclone/sys_prop_script.sh
       (stays container root: DEV only, fixed path written 0700 root by admin "set up access"; stdin closed; stdout strictly validated)
  Never uses podman cp, never runs an arbitrary shell inside the container, never uses -u 0 when use_sudo=True.
- Service credentials live inside each container at a fixed option file owned by the non-root container
  client user (default /etc/snclone/svc_aap.cnf, dir 0700, file 0600, owner mysql) written by the one-time
  admin "set up access" job using mktemp (O_EXCL|O_CREAT, 0600) in root-only /root/.snclone/tmp;
  routine clone stages pass --defaults-file=<client_cnf> (ignoring container /root/.my.cnf)
  and never write credentials to NFS.
- One per-run O_EXCL lock file (<run_dir>/.snclone.lock) is acquired at stage start and removed in
  finally; a concurrent stage of the same run refuses with SA-SNCL-11.
- Every stage deletes its own marker FIRST before validating predecessors, checksums, or identity
  (except write-once dev_export which refuses if already sealed).
- Dumps, exports, property SQL, markers, and error logs are created with umask 077 / mode 0600.
- Imports hash and stream the exact same open host file handle directly to podman exec -i stdin
  (write/flush/close errors fail the stage even if the client exits 0).
- Raw stderr is never placed in AAP output; only error number/SQLSTATE + stage + table + code are
  emitted while raw redacted stderr goes to a 0600 log file in the run directory.
- Every write stage validates predecessor markers (status=ok, run_id, output SHA-256s), re-verifies
  live DEV identity against preflight (host, container_id, server_uuid, @@hostname, db) and against
  saved PROD identity, and deletes its own marker before starting.
- Check mode changes nothing on disk or in MariaDB.
Standard library only.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
---
module: site_servicenow_clone
short_description: Safe podman MariaDB clone-down operations for ServiceNow PROD to DEV
description:
  - Runs staged MariaDB clone-down operations against a podman MariaDB container using
    strictly locked-down podman inspect / podman exec -i mariadb|mariadb-dump commands.
  - Manages signed run-directory markers and 0600 backup/export files on the shared NFS mount.
  - Supports check mode on every action (prints planned actions, writes nothing).
options:
  action:
    type: str
    required: true
    choices:
      - probe_db
      - init_run_dir
      - read_marker
      - clear_marker
      - write_marker
      - prod_dump
      - verify_dump_file
      - dev_export
      - drop_create
      - restore_prod
      - reimport_dev
      - apply_props
      - resets
      - sso
      - saml
      - final_verify
      - setup_access
      - check_access
author: site automation
'''

import collections
import datetime
import errno
import grp
import gzip
import hashlib
import io
import json
import os
import pwd
import re
import stat
import subprocess
import threading
import time
import uuid

try:
    import zoneinfo
except ImportError:  # pragma: no cover
    zoneinfo = None

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_servicenow_clone_common import (
    DEFAULT_CLIENT_CNF,
    DEFAULT_CONTAINER_CLIENT_USER,
    DEFAULT_SERVICE_USER,
    DUMP_BASE_FLAGS,
    EMAIL_DISABLE_PROPERTIES,
    FIXED_ADMIN_TMP_DIR,
    FIXED_PROPERTY_SCRIPT_DIR,
    FIXED_PROPERTY_SCRIPT_PATH,
    FIXED_PROPERTY_SCRIPT_SHA256_PATH,
    KEYSTORE_PROPERTIES,
    PODMAN_INSPECT_FORMAT,
    POST_EXPORT_STAGES,
    RUNTIME_RESET_TABLES,
    STAGE_MARKERS,
    analyze_property_script_sql,
    build_access_sql_plan,
    build_create_database_sql,
    compare_grants,
    compare_table_fingerprints,
    evaluate_final_verify,
    evaluate_socket_user_grants,
    evaluate_sudo_access,
    extract_safe_sql_error,
    format_error,
    hash_ordered_sys_ids,
    parse_show_create_database,
    parse_socket_auth_accounts,
    redact_grant_lines,
    redact_text,
    sql_string_literal,
    validate_container_client_user,
    validate_container_cnf_path,
    validate_db_host,
    validate_identifier,
    validate_mariadb_client_bins,
    validate_prod_dump_data_evidence,
    validate_reset_tables,
    validate_run_id,
    validate_saml_settings,
    validate_stage_marker,
    verify_target_identity,
)


_CREATE_TABLE_LINE_RE = re.compile(r"^\s*CREATE\s+TABLE\s+", re.I)
_INSERT_INTO_TABLE_RE = re.compile(
    r"^\s*INSERT\s+(?:IGNORE\s+)?INTO\s+(?:`([^`]+)`|\"([^\"]+)\"|([A-Za-z0-9_$]+))(?=\s|\(|$)",
    re.I,
)


class RunLockBusyError(RuntimeError):
    """Raised when another stage of the same run already holds the per-run O_EXCL lock."""


class _RunLock(object):
    """One per-run O_EXCL lock file (<run_dir>/.snclone.lock), removed in __exit__."""

    def __init__(self, run_dir, run_id, stage):
        self.run_dir = run_dir
        self.run_id = str(run_id or "")
        self.stage = str(stage or "")
        self.lock_path = os.path.join(run_dir, ".snclone.lock")
        self._acquired = False

    def __enter__(self):
        payload = json.dumps(
            {
                "run_id": self.run_id,
                "stage": self.stage,
                "pid": os.getpid(),
                "started_at": _iso_now_berlin(),
            },
            sort_keys=True,
        ) + "\n"
        try:
            fd = _open_secure_excl(self.lock_path, mode=0o600)
        except OSError as exc:
            if exc.errno == errno.EEXIST:
                holder = "lock_file_present"
                try:
                    info = _read_json(self.lock_path)
                    holder = "holder_stage=%s holder_pid=%s started=%s" % (
                        info.get("stage", "?"),
                        info.get("pid", "?"),
                        info.get("started_at", "?"),
                    )
                except Exception:
                    pass
                raise RunLockBusyError("Run %s is already locked (%s)" % (self.run_id, holder))
            raise
        self._acquired = True
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
        except Exception:
            self._release()
            raise
        return self

    def _release(self):
        if not self._acquired:
            return
        self._acquired = False
        try:
            os.unlink(self.lock_path)
        except OSError:
            pass

    def __exit__(self, exc_type, exc_val, exc_tb):
        self._release()
        return False


def _iso_now_berlin():
    if zoneinfo is not None:
        try:
            return datetime.datetime.now(zoneinfo.ZoneInfo("Europe/Berlin")).isoformat(timespec="seconds")
        except Exception:
            pass
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _ensure_secure_dir(path, mode=0o700):
    old_mask = os.umask(0o077)
    try:
        os.makedirs(path, mode=mode, exist_ok=True)
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    finally:
        os.umask(old_mask)


def _open_secure_excl(path, mode=0o600):
    old_mask = os.umask(0o077)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, mode)
        try:
            os.fchmod(fd, mode)
        except Exception:
            os.close(fd)
            raise
        return fd
    finally:
        os.umask(old_mask)


def _atomic_write_json(path, data, mode=0o600):
    parent = os.path.dirname(path)
    if parent:
        _ensure_secure_dir(parent, mode=0o700)
    tmp = "%s.tmp.%d.%s" % (path, os.getpid(), uuid.uuid4().hex[:10])
    payload = json.dumps(data, indent=2, sort_keys=True) + "\n"
    fd = _open_secure_excl(tmp, mode=mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _sha256_fh(fh):
    h = hashlib.sha256()
    size = 0
    while True:
        chunk = fh.read(1024 * 1024)
        if not chunk:
            break
        h.update(chunk)
        size += len(chunk)
    return h.hexdigest(), size


def _sha256_file(path):
    with open(path, "rb") as fh:
        return _sha256_fh(fh)


def _write_stage_error_log(run_dir, stage, stderr_text, secrets=()):
    """Persist redacted raw stderr to a 0600 log file inside run_dir (never exposed in AAP output)."""
    if not run_dir or not os.path.isdir(run_dir):
        return ""
    safe_stage = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(stage or "stage"))
    log_path = os.path.join(run_dir, "error_%s.log" % safe_stage)
    redacted = redact_text(stderr_text or "", secrets=secrets)
    entry = "[%s] stage=%s\n%s\n" % (_iso_now_berlin(), safe_stage, redacted)
    old_mask = os.umask(0o077)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(log_path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(entry)
                fh.flush()
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            return ""
    except OSError:
        return ""
    finally:
        os.umask(old_mask)
    return log_path


def _safe_cause(stage, rc=None, stderr_text="", table="", extra=""):
    """Build an AAP-safe cause string containing ONLY stage, table, rc, and MariaDB error code/SQLSTATE."""
    parts = ["stage=%s" % str(stage or "unknown")]
    if table:
        parts.append("table=%s" % str(table))
    if rc is not None:
        parts.append("rc=%d" % int(rc))
    if stderr_text:
        sql_err = extract_safe_sql_error(stderr_text)
        parts.append("sql_error=%s" % sql_err)
    if extra:
        parts.append(str(extra))
    return " ".join(parts)


def _run_cmd(argv, stdin_data=None, timeout=300, extra_env=None):
    env = None
    if extra_env:
        env = dict(os.environ)
        env.update(extra_env)
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        stdin_bytes = None
        if stdin_data is not None:
            stdin_bytes = stdin_data if isinstance(stdin_data, bytes) else stdin_data.encode("utf-8")
        out, err = proc.communicate(
            input=stdin_bytes,
            timeout=timeout,
        )
        return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.communicate()
        except Exception:
            pass
        return 124, "", "command timed out"
    except OSError as exc:
        return 127, "", exc.strerror or type(exc).__name__


def _check_mount_off_root(path, mountinfo_path="/proc/self/mountinfo"):
    """Return True if path resolves to a mount point other than '/'."""
    target = os.path.realpath(path)
    best_mp = ""
    best_fs = ""
    try:
        with open(mountinfo_path, "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split(" - ", 1)
                if len(parts) != 2:
                    continue
                left = parts[0].split()
                right = parts[1].split()
                if len(left) < 5 or len(right) < 1:
                    continue
                mp = left[4].replace("\\040", " ")
                if target == mp or (mp == "/" and target.startswith("/")) or target.startswith(mp.rstrip("/") + "/"):
                    if len(mp) > len(best_mp):
                        best_mp = mp
                        best_fs = right[0]
    except OSError:
        return False, "", ""
    return (bool(best_mp) and best_mp != "/"), best_mp, best_fs


def _fail_coded(module, code, what, fix, cause="", log_ref="", secrets=(), extra=None):
    msg = format_error(code, what, fix, cause=cause, log_ref=log_ref, secrets=secrets)
    res = {
        "failed": True,
        "snclone_failed": True,
        "changed": False,
        "error_code": code,
        "error_message": msg,
        "cause": redact_text(cause, secrets=secrets),
        "msg": msg,
    }
    if extra:
        res.update(extra)
    module.fail_json(**res)


def _hash_checker(run_dir):
    base = os.path.realpath(run_dir)

    def _check(rel_path):
        full = os.path.realpath(os.path.join(base, rel_path))
        if not (full == base or full.startswith(base + os.sep)):
            return False, "", 0
        if not os.path.isfile(full):
            return False, "", 0
        sha, sz = _sha256_file(full)
        return True, sha, sz

    return _check


def _validate_required_marker(module, run_dir, run_id, required_stage, current_stage, code="SA-SNCL-11", required_outputs=None):
    fn = STAGE_MARKERS.get(required_stage)
    if not fn:
        _fail_coded(module, "SA-SNCL-11", "Unknown predecessor stage", "Fix stage configuration", "stage=%s" % required_stage)
    mp = os.path.join(run_dir, fn)
    if not os.path.isfile(mp):
        _fail_coded(
            module,
            code,
            "Predecessor stage '%s' has not completed for run %s" % (required_stage, run_id),
            "Run stage '%s' cleanly before running '%s'" % (required_stage, current_stage),
            "stage=%s missing_predecessor=%s" % (current_stage, required_stage),
            log_ref=run_dir,
        )
    try:
        data = _read_json(mp)
    except Exception:
        _fail_coded(
            module,
            code,
            "Corrupt marker file for stage '%s'" % required_stage,
            "Rerun stage '%s' cleanly before continuing" % required_stage,
            "stage=%s corrupt_marker=%s" % (current_stage, fn),
            log_ref=mp,
        )
    eff_required = list(required_outputs or ())
    if required_stage == "preflight" and "plan.json" not in eff_required:
        eff_required.append("plan.json")
    chk = validate_stage_marker(
        data,
        run_id,
        required_stage,
        hash_checker=_hash_checker(run_dir),
        required_outputs=eff_required or None,
    )
    if not chk["ok"]:
        _fail_coded(
            module,
            code,
            "Predecessor marker '%s' failed validation" % required_stage,
            "Rerun stage '%s' cleanly before running '%s'" % (required_stage, current_stage),
            "stage=%s predecessor=%s reasons=%s" % (current_stage, required_stage, "; ".join(chk["reasons"])),
            log_ref=mp,
        )
    return data


def _begin_stage_attempt(run_dir, stage):
    """Read prior attempt number (if any) and delete this stage's own marker BEFORE checks/work."""
    fn = STAGE_MARKERS.get(stage)
    if not fn:
        return 1
    mp = os.path.join(run_dir, fn)
    prev_attempt = 0
    if os.path.isfile(mp):
        try:
            old = _read_json(mp)
            prev_attempt = int(old.get("attempt", 0))
        except Exception:
            prev_attempt = 0
        os.unlink(mp)
    return prev_attempt + 1


def _build_marker(run_id, stage, attempt, outputs=None, extra=None):
    data = dict(extra or {})
    data["run_id"] = str(run_id)
    data["stage"] = str(stage)
    data["attempt"] = int(attempt) if int(attempt or 0) >= 1 else 1
    data["status"] = "ok"
    data["outputs"] = dict(outputs or {})
    data["finished_at"] = _iso_now_berlin()
    data["completed_epoch"] = int(time.time())
    return data


def _format_client_cnf_content(svc_user, svc_password, socket_path=""):
    """Build deterministic MariaDB client option file contents for in-container /etc/snclone/svc_aap.cnf."""
    def _opt_escape(v):
        return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'

    lines = [
        "[client]",
        "user=%s" % _opt_escape(svc_user),
        "password=%s" % _opt_escape(svc_password),
    ]
    sock = str(socket_path or "").strip()
    if sock and "\n" not in sock and "\r" not in sock and "\x00" not in sock:
        lines.append("socket=%s" % _opt_escape(sock))
    return "\n".join(lines) + "\n"


def _resolve_os_user_ids(username):
    """Return (uid_or_None, set_of_gids) for a local Linux username if present in /etc/passwd."""
    uname = str(username or "").strip()
    if not uname:
        return None, set()
    try:
        pw = pwd.getpwnam(uname)
    except KeyError:
        return None, set()
    gids = {pw.pw_gid}
    try:
        for gr in grp.getgrall():
            if uname in (gr.gr_mem or ()):
                gids.add(gr.gr_gid)
    except Exception:
        pass
    return pw.pw_uid, gids


def _read_trusted_property_script_source(src_path, svc_user=DEFAULT_SERVICE_USER):
    """Safely open and read a DEV DB VM property script source with O_NOFOLLOW and strict root-only stat checks.

    Refuses:
    - Relative paths, '.' / '..' segments, or control characters
    - Symlinks at any ancestor directory OR at the source file itself (O_NOFOLLOW)
    - Any ancestor directory or source file not owned by root (uid=0)
    - Any ancestor directory or source file writable by group, others, or svc_user
    - Non-regular or empty files
    Reads bytes from the single O_NOFOLLOW file descriptor and hashes THOSE EXACT bytes.
    Returns (ok, script_bytes, sha256_hex, error_reason).
    """
    raw = str(src_path or "").strip()
    if not raw or not raw.startswith("/") or any(ch in raw for ch in ("\x00", "\r", "\n")):
        return False, b"", "", "source path must be an absolute path without control characters"
    raw_parts = [seg for seg in raw.split("/") if seg]
    if not raw_parts or any(seg in (".", "..") for seg in raw_parts):
        return False, b"", "", "source path must not contain '.' or '..' segments"
    norm_path = "/" + "/".join(raw_parts)

    svc_uid, svc_gids = _resolve_os_user_ids(svc_user)

    # 1. Verify every ancestor directory from / down to parent: non-symlink, directory, root-owned, not group/other/svc_aap writable
    ancestors = ["/"]
    cur = ""
    for seg in raw_parts[:-1]:
        cur = cur + "/" + seg
        ancestors.append(cur)
    for anc in ancestors:
        try:
            ast = os.lstat(anc)
        except OSError as exc:
            return False, b"", "", "cannot lstat ancestor directory %s (errno=%s)" % (anc, exc.errno)
        if stat.S_ISLNK(ast.st_mode):
            return False, b"", "", "ancestor directory %s must not be a symlink" % anc
        if not stat.S_ISDIR(ast.st_mode):
            return False, b"", "", "ancestor path %s is not a directory" % anc
        if ast.st_uid != 0:
            return False, b"", "", "ancestor directory %s must be owned by root (uid=0, got uid=%d)" % (anc, ast.st_uid)
        if svc_uid is not None and ast.st_uid == svc_uid:
            return False, b"", "", "ancestor directory %s must not be owned by %s" % (anc, svc_user)
        if ast.st_mode & stat.S_IWOTH:
            return False, b"", "", "ancestor directory %s must not be writable by others (mode=%04o)" % (anc, stat.S_IMODE(ast.st_mode))
        if ast.st_mode & stat.S_IWGRP:
            if ast.st_gid in svc_gids:
                return False, b"", "", "ancestor directory %s must not be writable by %s group (mode=%04o)" % (anc, svc_user, stat.S_IMODE(ast.st_mode))
            return False, b"", "", "ancestor directory %s must not be group-writable (mode=%04o)" % (anc, stat.S_IMODE(ast.st_mode))

    # 2. Open source file directly with O_NOFOLLOW (refuses symlinks without TOCTOU)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(norm_path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return False, b"", "", "source file %s must not be a symlink (O_NOFOLLOW refused)" % norm_path
        return False, b"", "", "cannot open source file %s (errno=%s)" % (norm_path, exc.errno)

    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            return False, b"", "", "source file %s is not a regular file" % norm_path
        if fst.st_uid != 0:
            return False, b"", "", "source file %s must be owned by root (uid=0, got uid=%d)" % (norm_path, fst.st_uid)
        if svc_uid is not None and fst.st_uid == svc_uid:
            return False, b"", "", "source file %s must not be owned by %s" % (norm_path, svc_user)
        if fst.st_mode & stat.S_IWOTH:
            return False, b"", "", "source file %s must not be writable by others (mode=%04o)" % (norm_path, stat.S_IMODE(fst.st_mode))
        if fst.st_mode & stat.S_IWGRP:
            if fst.st_gid in svc_gids:
                return False, b"", "", "source file %s must not be writable by %s group (mode=%04o)" % (norm_path, svc_user, stat.S_IMODE(fst.st_mode))
            return False, b"", "", "source file %s must not be group-writable (mode=%04o)" % (norm_path, stat.S_IMODE(fst.st_mode))
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            data = fh.read()
    except OSError as exc:
        return False, b"", "", "failed reading source file %s (errno=%s)" % (norm_path, exc.errno)
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass

    if not data:
        return False, b"", "", "source file %s is empty (size=0)" % norm_path
    return True, data, hashlib.sha256(data).hexdigest(), ""


def _query_non_empty_tables(client, db_name, table_names, run_dir="", stage="prod_dump"):
    """Return sorted list of tables in db_name that have at least one row (SELECT EXISTS per table, batched)."""
    ok_d, clean_db = validate_identifier(db_name, "db_name")
    if not ok_d:
        raise ValueError(clean_db)
    tables = [str(t or "").strip() for t in (table_names or ()) if str(t or "").strip()]
    if not tables:
        return []
    non_empty = []
    batch_size = 50
    for idx in range(0, len(tables), batch_size):
        chunk = tables[idx : idx + batch_size]
        selects = []
        for tbl in chunk:
            safe_tbl = tbl.replace("`", "``")
            selects.append(
                "SELECT %s, EXISTS(SELECT 1 FROM `%s`.`%s` LIMIT 1)"
                % (sql_string_literal(tbl), clean_db, safe_tbl)
            )
        sql = "\nUNION ALL\n".join(selects) + ";"
        rc, out, err = client.query(sql)
        if rc != 0:
            _write_stage_error_log(run_dir, stage, err, secrets=client.secrets)
            raise RuntimeError(_safe_cause(stage, rc=rc, stderr_text=err))
        for line in out.splitlines():
            if "\t" not in line:
                continue
            tname, flag = line.split("\t", 1)
            if flag.strip() == "1":
                non_empty.append(tname.strip())
    return sorted(set(non_empty))


def _read_preflight_keep_tables(run_dir, pref_marker):
    """Return the exact keep-table list saved at preflight (from preflight marker or verified plan.json)."""
    kt = pref_marker.get("keep_tables")
    if isinstance(kt, list) and kt:
        return [str(t).strip() for t in kt if str(t or "").strip()]
    plan_path = os.path.join(run_dir, "plan.json")
    if os.path.isfile(plan_path):
        try:
            plan = _read_json(plan_path)
            pkt = plan.get("keep_tables")
            if isinstance(pkt, list) and pkt:
                return [str(t).strip() for t in pkt if str(t or "").strip()]
        except Exception:
            pass
    return []


def _extract_insert_table(line):
    m = _INSERT_INTO_TABLE_RE.match(line)
    if not m:
        return ""
    return m.group(1) or m.group(2) or m.group(3) or ""


def _inspect_gzip_sql_fh(open_fh):
    """Inspect a rewound binary file handle as gzip SQL: count CREATE TABLE, record INSERT INTO tables, check trailer."""
    open_fh.seek(0)
    ct = 0
    insert_tables = set()
    tail = collections.deque(maxlen=25)
    try:
        with gzip.GzipFile(fileobj=open_fh, mode="rb") as gz_bin:
            for raw_line in gz_bin:
                line = raw_line.decode("utf-8", "replace")
                if _CREATE_TABLE_LINE_RE.match(line):
                    ct += 1
                else:
                    itbl = _extract_insert_table(line)
                    if itbl:
                        insert_tables.add(itbl)
                tail.append(line)
    except (OSError, EOFError, gzip.BadGzipFile):
        return {
            "ok": False,
            "create_table_count": ct,
            "insert_tables": sorted(insert_tables),
            "trailer_ok": False,
            "error": "bad_gzip",
        }
    trailer_ok = any("-- Dump completed" in ln for ln in tail)
    return {
        "ok": trailer_ok and ct > 0,
        "create_table_count": ct,
        "insert_tables": sorted(insert_tables),
        "trailer_ok": trailer_ok,
        "error": "" if (trailer_ok and ct > 0) else ("missing_trailer" if not trailer_ok else "zero_tables"),
    }


def _verify_gzip_sql_file(host_path):
    """Verify gzip integrity, compute SHA-256, count CREATE TABLE, record INSERT INTO tables, and check trailer."""
    with open(host_path, "rb") as fh:
        sha, size_b = _sha256_fh(fh)
        if size_b <= 0:
            return {
                "ok": False,
                "sha256": sha,
                "bytes": 0,
                "create_table_count": 0,
                "insert_tables": [],
                "trailer_ok": False,
                "error": "empty_file",
            }
        info = _inspect_gzip_sql_fh(fh)
    info["sha256"] = sha
    info["bytes"] = size_b
    return info


def _verify_plain_sql_file(host_path):
    """Verify plain SQL dump file size, SHA-256, CREATE TABLE >= 1, and '-- Dump completed' trailer."""
    sha, size_b = _sha256_file(host_path)
    if size_b <= 0:
        return {"ok": False, "sha256": sha, "bytes": 0, "create_table_count": 0, "trailer_ok": False}
    ct = 0
    tail = collections.deque(maxlen=25)
    with open(host_path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if _CREATE_TABLE_LINE_RE.match(line):
                ct += 1
            tail.append(line)
    trailer_ok = any("-- Dump completed" in ln for ln in tail)
    return {
        "ok": trailer_ok and ct >= 1,
        "sha256": sha,
        "bytes": size_b,
        "create_table_count": ct,
        "trailer_ok": trailer_ok,
    }


class ContainerClient(object):
    """Runs ONLY exact podman inspect + podman exec -i -u <client_user> <ctr> mariadb|mariadb-dump for svc_aap.

    Routine clone stages and check_access run inside the container as the non-root container user
    (snclone_container_client_user, default mysql) and authenticate exclusively via the fixed in-container
    option file (default /etc/snclone/svc_aap.cnf, dir 0700, file 0600, owned by that user) written by
    the admin setup job using mktemp (O_EXCL|O_CREAT, 0600) in root-only /root/.snclone/tmp.
    No host-side or NFS temporary option files are ever created.
    The ONE exception is the DEV-only admin-copied property script rule (/bin/sh /root/.snclone/sys_prop_script.sh),
    which stays container root on DEV only.
    Admin-only setup_access (admin_mode=True) authenticates via optional admin defaults file,
    process-env MYSQL_PWD (never in argv, never on NFS), or container unix_socket root.
    """

    def __init__(
        self,
        podman_bin,
        container,
        client_cnf="",
        admin_defaults_file="",
        admin_user="",
        admin_password="",
        admin_mode=False,
        timeout=300,
        use_sudo=False,
        sudo_bin="sudo",
        exec_as_root=False,
        client_bin="mariadb",
        dump_bin="mariadb-dump",
        backup_container_dir="/backup",
        container_client_user=DEFAULT_CONTAINER_CLIENT_USER,
    ):
        ok_b, clean_cb, clean_db, b_err = validate_mariadb_client_bins(client_bin, dump_bin)
        if not ok_b:
            raise ValueError(b_err)
        ok_cu, clean_cu = validate_container_client_user(container_client_user)
        if not ok_cu:
            raise ValueError(clean_cu)
        self.podman_bin = podman_bin or "podman"
        self.use_sudo = bool(use_sudo)
        self.sudo_bin = sudo_bin or "sudo"
        self.admin_mode = bool(admin_mode) and not self.use_sudo
        # svc_aap (use_sudo=True or non-admin) NEVER gets -u 0; client rules always pass -u <container_client_user>.
        self.exec_as_root = bool(exec_as_root) and self.admin_mode
        self.container_client_user = clean_cu
        self.container = container
        self.backup_container_dir = str(backup_container_dir or "/backup").strip()
        self.client_cnf = str(client_cnf or "").strip()
        self.admin_defaults_file = str(admin_defaults_file or "").strip()
        self.admin_user = str(admin_user or "").strip() if self.admin_mode else ""
        self.admin_password = str(admin_password or "") if self.admin_mode else ""
        if not self.admin_mode:
            ok_c, c_res = validate_container_cnf_path(
                self.client_cnf or DEFAULT_CLIENT_CNF,
                self.backup_container_dir,
                require_dedicated_dir=True,
            )
            if not ok_c:
                raise ValueError(c_res)
            self.client_cnf = c_res
        elif self.admin_defaults_file:
            ok_a, a_res = validate_container_cnf_path(
                self.admin_defaults_file,
                self.backup_container_dir,
                require_dedicated_dir=False,
            )
            if not ok_a:
                raise ValueError(a_res)
            self.admin_defaults_file = a_res
        self.timeout = int(timeout or 300)
        self._client_bin = clean_cb
        self._dump_bin = clean_db
        self.secrets = [s for s in (self.admin_password,) if s]

    def _podman_prefix(self):
        if self.use_sudo:
            return [self.sudo_bin, "-n", self.podman_bin]
        return [self.podman_bin]

    def _exec_interactive_prefix(self, pass_mysql_pwd=False, force_root=False):
        argv = self._podman_prefix() + ["exec"]
        if self.admin_mode:
            if self.exec_as_root or force_root:
                argv.extend(["-u", "0"])
            if pass_mysql_pwd and self.admin_password:
                # Inherit MYSQL_PWD from child env without placing the secret in argv or on disk.
                argv.extend(["-e", "MYSQL_PWD"])
            argv.extend(["-i", self.container])
        else:
            # Routine svc_aap client rules MUST NOT run as container root: always `-i -u <client_user> <ctr>`.
            argv.extend(["-i", "-u", self.container_client_user, self.container])
        return argv

    def _admin_env(self):
        if self.admin_mode and not self.admin_defaults_file and self.admin_password:
            return {"MYSQL_PWD": self.admin_password}
        return None

    def inspect_container(self):
        rc, out, err = _run_cmd(
            self._podman_prefix() + ["inspect", "--format", PODMAN_INSPECT_FORMAT, self.container],
            timeout=30,
        )
        if rc != 0:
            return {"running": False, "state": "missing", "id": "", "image": "", "rc": rc, "raw_error": err}
        parts = out.strip().split("|", 2)
        status = parts[0].strip() if len(parts) > 0 else "unknown"
        cid = parts[1].strip() if len(parts) > 1 else ""
        image = parts[2].strip() if len(parts) > 2 else ""
        return {"running": status == "running", "state": status, "id": cid, "image": image, "rc": 0, "raw_error": ""}

    def detect_binaries(self):
        """Verify allowed MariaDB client and dump binaries exist without running any shell inside the container."""
        rc_c, out_c, err_c = _run_cmd(
            self._exec_interactive_prefix() + [self._client_bin, "--version"],
            stdin_data="",
            timeout=30,
        )
        rc_d, out_d, err_d = _run_cmd(
            self._exec_interactive_prefix() + [self._dump_bin, "--version"],
            stdin_data="",
            timeout=30,
        )
        info = {
            "client": self._client_bin if rc_c == 0 else "",
            "dump": self._dump_bin if rc_d == 0 else "",
            "client_version": (out_c.strip().splitlines() or [""])[0] if rc_c == 0 else "",
            "dump_version": (out_d.strip().splitlines() or [""])[0] if rc_d == 0 else "",
        }
        err_parts = []
        if rc_c != 0:
            err_parts.append("client(%s)_rc=%d" % (self._client_bin, rc_c))
        if rc_d != 0:
            err_parts.append("dump(%s)_rc=%d" % (self._dump_bin, rc_d))
        return (rc_c == 0 and rc_d == 0), info, "; ".join(err_parts)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False

    def active_defaults_file(self):
        if self.admin_mode:
            return self.admin_defaults_file
        return self.client_cnf

    def _client_base_argv(self, db_name="", batch=True):
        use_pwd_env = self.admin_mode and not self.admin_defaults_file and bool(self.admin_password)
        argv = self._exec_interactive_prefix(pass_mysql_pwd=use_pwd_env) + [self._client_bin]
        cnf = self.active_defaults_file()
        if cnf:
            argv.append("--defaults-file=%s" % cnf)
        elif self.admin_mode and self.admin_user:
            argv.append("--user=%s" % self.admin_user)
        argv.append("--default-character-set=utf8mb4")
        if batch:
            argv.extend(["--batch", "--raw", "--skip-column-names"])
        if db_name:
            argv.extend(["--", db_name])
        return argv

    def query(self, sql, db_name="", timeout=None):
        argv = self._client_base_argv(db_name=db_name, batch=True)
        return _run_cmd(argv, stdin_data=sql + "\n", timeout=timeout or self.timeout, extra_env=self._admin_env())

    def verify_client_cnf_select1(self, cnf_path="", timeout=30):
        """Verify the in-container client option file exists and authenticates as non-root container_client_user."""
        target = str(cnf_path or self.client_cnf).strip()
        argv = self._podman_prefix() + [
            "exec",
            "-i",
            "-u",
            self.container_client_user,
            self.container,
            self._client_bin,
            "--defaults-file=%s" % target,
            "--batch",
            "--raw",
            "--skip-column-names",
            "-e",
            "SELECT 1",
        ]
        return _run_cmd(argv, stdin_data="", timeout=timeout)

    def probe_client_user_socket_login(self, socket_path="", timeout=15):
        """Read-only check: test whether container_client_user (e.g. 'mysql') has a Unix socket DB login with privileges."""
        argv = self._podman_prefix() + [
            "exec",
            "-i",
            "-u",
            self.container_client_user,
            self.container,
            self._client_bin,
            "--no-defaults",
        ]
        sock = str(socket_path or "").strip()
        if sock and "\n" not in sock and "\r" not in sock and "\x00" not in sock:
            argv.append("--socket=%s" % sock)
        argv.extend([
            "--user=%s" % self.container_client_user,
            "--batch",
            "--raw",
            "--skip-column-names",
            "-e",
            "SELECT CURRENT_USER(); SHOW GRANTS FOR CURRENT_USER();",
        ])
        rc, out, _err = _run_cmd(argv, stdin_data="", timeout=timeout)
        if rc != 0:
            return {
                "checked": True,
                "client_user": self.container_client_user,
                "socket_login_ok": False,
                "has_privileges": False,
                "account": "",
                "privileges": [],
            }
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        acct = lines[0] if lines else ("%s@localhost" % self.container_client_user)
        grant_lines = lines[1:] if len(lines) > 1 else []
        ev = evaluate_socket_user_grants(grant_lines)
        return {
            "checked": True,
            "client_user": self.container_client_user,
            "socket_login_ok": True,
            "has_privileges": ev["has_privileges"],
            "account": acct,
            "privileges": ev["privileges"],
        }

    def inspect_in_container_cnf(self, cnf_path, client_user=None, timeout=30):
        """Admin-only: inspect dir (0700) + file (0600) mode, uid, gid, and sha256 of an in-container option file."""
        if not self.admin_mode:
            raise RuntimeError("inspect_in_container_cnf requires admin_mode")
        cuser = str(client_user or self.container_client_user).strip()
        ok_cu, clean_cu = validate_container_client_user(cuser)
        if not ok_cu:
            return {"ok": False, "exists": False, "error": clean_cu}
        script = (
            "set -eu\n"
            "dst=\"$1\"; cuser=\"$2\"\n"
            "uid=$(id -u \"$cuser\"); gid=$(id -g \"$cuser\")\n"
            "if [ \"$uid\" = \"0\" ]; then echo 'ROOT_USER'; exit 0; fi\n"
            "dir=$(dirname \"$dst\")\n"
            "if [ ! -e \"$dst\" ]; then printf 'MISSING|%s|%s\\n' \"$uid\" \"$gid\"; exit 0; fi\n"
            "if [ -L \"$dir\" ] || [ ! -d \"$dir\" ] || [ -L \"$dst\" ] || [ ! -f \"$dst\" ]; then echo 'INVALID'; exit 0; fi\n"
            "ds=$(stat -c '%a|%u|%g' \"$dir\")\n"
            "fs=$(stat -c '%a|%u|%g' \"$dst\")\n"
            "sh=$(sha256sum \"$dst\" | awk '{print $1}')\n"
            "printf 'OK|%s|%s|%s|%s|%s\\n' \"$uid\" \"$gid\" \"$ds\" \"$fs\" \"$sh\"\n"
        )
        argv = self._exec_interactive_prefix(force_root=True) + ["sh", "-c", script, "--", cnf_path, clean_cu]
        rc, out, err = _run_cmd(argv, stdin_data="", timeout=timeout)
        if rc != 0:
            return {"ok": False, "exists": False, "mode": "", "uid": "", "gid": "", "sha256": "", "error": err or ("rc=%d" % rc)}
        line = (out.strip().splitlines() or [""])[0].strip()
        if line == "ROOT_USER":
            return {"ok": False, "exists": False, "error": "client_user_resolved_to_uid_0"}
        if line.startswith("MISSING|"):
            mp = line.split("|")
            return {
                "ok": True,
                "exists": False,
                "expected_uid": mp[1] if len(mp) > 1 else "",
                "expected_gid": mp[2] if len(mp) > 2 else "",
                "dir_mode": "",
                "dir_uid": "",
                "dir_gid": "",
                "mode": "",
                "uid": "",
                "gid": "",
                "sha256": "",
                "error": "",
            }
        if line == "INVALID":
            return {"ok": True, "exists": True, "dir_mode": "", "dir_uid": "", "dir_gid": "", "mode": "", "uid": "", "gid": "", "sha256": "", "error": "symlink_or_non_regular"}
        parts = line.split("|")
        if len(parts) == 10 and parts[0] == "OK":
            return {
                "ok": True,
                "exists": True,
                "expected_uid": parts[1],
                "expected_gid": parts[2],
                "dir_mode": parts[3],
                "dir_uid": parts[4],
                "dir_gid": parts[5],
                "mode": parts[6],
                "uid": parts[7],
                "gid": parts[8],
                "sha256": parts[9].lower(),
                "error": "",
            }
        return {"ok": False, "exists": False, "mode": "", "uid": "", "gid": "", "sha256": "", "error": "unexpected_stat_output"}

    def write_in_container_cnf(self, cnf_path, cnf_body, client_user=None, timeout=30):
        """Admin-only: write cnf_body via mktemp (O_EXCL|O_CREAT, 0600) in root-only /root/.snclone/tmp,
        then install into dedicated dir (0700) + file (0600) owned by non-root container_client_user."""
        if not self.admin_mode:
            raise RuntimeError("write_in_container_cnf requires admin_mode")
        cuser = str(client_user or self.container_client_user).strip()
        ok_cu, clean_cu = validate_container_client_user(cuser)
        if not ok_cu:
            return False, "", clean_cu
        script = (
            "set -eu\n"
            "umask 077\n"
            "dst=\"$1\"; cuser=\"$2\"; rdir=\"$3\"; tdir=\"$4\"\n"
            "uid=$(id -u \"$cuser\"); gid=$(id -g \"$cuser\")\n"
            "if [ \"$uid\" = \"0\" ]; then echo 'REFUSED_ROOT_CLIENT_USER' >&2; exit 2; fi\n"
            "dir=$(dirname \"$dst\")\n"
            "if [ -L \"$rdir\" ] || [ -L \"$tdir\" ] || [ -L \"$dir\" ] || [ -L \"$dst\" ]; then echo 'SYMLINK' >&2; exit 2; fi\n"
            "mkdir -p \"$rdir\" \"$tdir\"\n"
            "chown 0:0 \"$rdir\" \"$tdir\"\n"
            "chmod 0700 \"$rdir\" \"$tdir\"\n"
            "if [ \"$(stat -c '%a|%u|%g' \"$rdir\")\" != '700|0|0' ] || [ \"$(stat -c '%a|%u|%g' \"$tdir\")\" != '700|0|0' ]; then echo 'BAD_ROOT_TMPDIR' >&2; exit 3; fi\n"
            "tmp=$(mktemp \"$tdir/cnf.XXXXXXXXXX\")\n"
            "trap 'rm -f \"$tmp\"' EXIT\n"
            "chown 0:0 \"$tmp\"\n"
            "chmod 0600 \"$tmp\"\n"
            "cat > \"$tmp\"\n"
            "mkdir -p \"$dir\"\n"
            "chown \"$uid:$gid\" \"$dir\"\n"
            "chmod 0700 \"$dir\"\n"
            "chown \"$uid:$gid\" \"$tmp\"\n"
            "chmod 0600 \"$tmp\"\n"
            "mv -f \"$tmp\" \"$dst\"\n"
            "trap - EXIT\n"
            "ds=$(stat -c '%a|%u|%g' \"$dir\")\n"
            "fs=$(stat -c '%a|%u|%g' \"$dst\")\n"
            "printf 'OK|%s|%s|%s|%s\\n' \"$uid\" \"$gid\" \"$ds\" \"$fs\"\n"
        )
        argv = self._exec_interactive_prefix(force_root=True) + [
            "sh", "-c", script, "--",
            cnf_path, clean_cu, FIXED_PROPERTY_SCRIPT_DIR, FIXED_ADMIN_TMP_DIR,
        ]
        rc, out, err = _run_cmd(argv, stdin_data=cnf_body, timeout=timeout)
        if rc != 0:
            return False, "", err or ("rc=%d" % rc)
        line = (out.strip().splitlines() or [""])[-1].strip()
        parts = line.split("|")
        if len(parts) != 9 or parts[0] != "OK":
            return False, line, err or "unexpected_write_output"
        uid, gid = parts[1], parts[2]
        dir_ok = uid != "0" and parts[3:6] == ["700", uid, gid]
        file_ok = uid != "0" and parts[6:9] == ["600", uid, gid]
        stat_summary = "dir=%s file=%s" % ("|".join(parts[3:6]), "|".join(parts[6:9]))
        return (dir_ok and file_ok), stat_summary, err

    def inspect_in_container_property_script(self, timeout=30):
        """Admin-only: inspect /root/.snclone (0700 root), /root/.snclone/sys_prop_script.sh (0700 root + sha256), and .sha256."""
        if not self.admin_mode:
            raise RuntimeError("inspect_in_container_property_script requires admin_mode")
        script = (
            "set -eu\n"
            "dir=\"$1\"; dst=\"$2\"; shafile=\"$3\"\n"
            "if [ ! -e \"$dst\" ]; then echo 'MISSING'; exit 0; fi\n"
            "if [ -L \"$dir\" ] || [ ! -d \"$dir\" ] || [ -L \"$dst\" ] || [ ! -f \"$dst\" ]; then echo 'INVALID'; exit 0; fi\n"
            "ds=$(stat -c '%a|%u|%g' \"$dir\")\n"
            "fs=$(stat -c '%a|%u|%g' \"$dst\")\n"
            "sh=$(sha256sum \"$dst\" | awk '{print $1}')\n"
            "sf='MISSING'; sv=''\n"
            "if [ ! -L \"$shafile\" ] && [ -f \"$shafile\" ]; then\n"
            "  sf=$(stat -c '%a|%u|%g' \"$shafile\")\n"
            "  sv=$(awk 'NR==1{print $1}' \"$shafile\" 2>/dev/null || true)\n"
            "fi\n"
            "printf 'OK|%s|%s|%s|%s|%s\\n' \"$ds\" \"$fs\" \"$sh\" \"$sf\" \"$sv\"\n"
        )
        argv = self._exec_interactive_prefix(force_root=True) + [
            "sh", "-c", script, "--",
            FIXED_PROPERTY_SCRIPT_DIR, FIXED_PROPERTY_SCRIPT_PATH, FIXED_PROPERTY_SCRIPT_SHA256_PATH,
        ]
        rc, out, err = _run_cmd(argv, stdin_data="", timeout=timeout)
        if rc != 0:
            return {"ok": False, "exists": False, "sha256": "", "error": err or ("rc=%d" % rc)}
        line = (out.strip().splitlines() or [""])[0].strip()
        if line == "MISSING":
            return {"ok": True, "exists": False, "sha256": "", "sha_file_ok": False, "sha_file_value": "", "error": ""}
        if line == "INVALID":
            return {"ok": True, "exists": True, "dir_mode": "", "dir_uid": "", "dir_gid": "", "file_mode": "", "file_uid": "", "file_gid": "", "sha256": "", "sha_file_ok": False, "sha_file_value": "", "error": "symlink_or_non_regular"}
        parts = line.split("|")
        if len(parts) == 12 and parts[0] == "OK":
            sf_ok = parts[8] == "600" and parts[9] == "0" and parts[10] == "0"
            return {
                "ok": True,
                "exists": True,
                "dir_mode": parts[1],
                "dir_uid": parts[2],
                "dir_gid": parts[3],
                "file_mode": parts[4],
                "file_uid": parts[5],
                "file_gid": parts[6],
                "sha256": parts[7].lower(),
                "sha_file_ok": sf_ok,
                "sha_file_value": parts[11].lower(),
                "error": "",
            }
        return {"ok": False, "exists": False, "sha256": "", "sha_file_ok": False, "sha_file_value": "", "error": "unexpected_stat_output"}

    def write_in_container_property_script(self, script_bytes, expected_sha256, timeout=30):
        """Admin-only: write script_bytes via mktemp (O_EXCL|O_CREAT, 0600) in root-only /root/.snclone/tmp,
        then install to /root/.snclone/sys_prop_script.sh (dir 0700, file 0700, root:root) and save .sha256."""
        if not self.admin_mode:
            raise RuntimeError("write_in_container_property_script requires admin_mode")
        script = (
            "set -eu\n"
            "umask 077\n"
            "dir=\"$1\"; dst=\"$2\"; shafile=\"$3\"; tdir=\"$4\"\n"
            "if [ -L \"$dir\" ] || [ -L \"$tdir\" ] || [ -L \"$dst\" ] || [ -L \"$shafile\" ]; then echo 'SYMLINK' >&2; exit 2; fi\n"
            "mkdir -p \"$dir\" \"$tdir\"\n"
            "chown 0:0 \"$dir\" \"$tdir\"\n"
            "chmod 0700 \"$dir\" \"$tdir\"\n"
            "if [ \"$(stat -c '%a|%u|%g' \"$dir\")\" != '700|0|0' ] || [ \"$(stat -c '%a|%u|%g' \"$tdir\")\" != '700|0|0' ]; then echo 'BAD_ROOT_TMPDIR' >&2; exit 3; fi\n"
            "tmp=$(mktemp \"$tdir/prop.XXXXXXXXXX\")\n"
            "shatmp=$(mktemp \"$tdir/sha.XXXXXXXXXX\")\n"
            "trap 'rm -f \"$tmp\" \"$shatmp\"' EXIT\n"
            "chown 0:0 \"$tmp\" \"$shatmp\"\n"
            "chmod 0600 \"$tmp\" \"$shatmp\"\n"
            "cat > \"$tmp\"\n"
            "chmod 0700 \"$tmp\"\n"
            "mv -f \"$tmp\" \"$dst\"\n"
            "actsha=$(sha256sum \"$dst\" | awk '{print $1}')\n"
            "printf '%s  %s\\n' \"$actsha\" \"$dst\" > \"$shatmp\"\n"
            "chown 0:0 \"$shatmp\"\n"
            "chmod 0600 \"$shatmp\"\n"
            "mv -f \"$shatmp\" \"$shafile\"\n"
            "trap - EXIT\n"
            "ds=$(stat -c '%a|%u|%g' \"$dir\")\n"
            "fs=$(stat -c '%a|%u|%g' \"$dst\")\n"
            "ss=$(stat -c '%a|%u|%g' \"$shafile\")\n"
            "printf 'OK|%s|%s|%s|%s\\n' \"$ds\" \"$fs\" \"$ss\" \"$actsha\"\n"
        )
        argv = self._exec_interactive_prefix(force_root=True) + [
            "sh", "-c", script, "--",
            FIXED_PROPERTY_SCRIPT_DIR, FIXED_PROPERTY_SCRIPT_PATH, FIXED_PROPERTY_SCRIPT_SHA256_PATH, FIXED_ADMIN_TMP_DIR,
        ]
        rc, out, err = _run_cmd(argv, stdin_data=script_bytes, timeout=timeout)
        if rc != 0:
            return False, {}, err or ("rc=%d" % rc)
        line = (out.strip().splitlines() or [""])[-1].strip()
        parts = line.split("|")
        if len(parts) != 11 or parts[0] != "OK":
            return False, {"raw": line}, err or "unexpected_write_output"
        dir_ok = parts[1:4] == ["700", "0", "0"]
        file_ok = parts[4:7] == ["700", "0", "0"]
        sha_ok = parts[7:10] == ["600", "0", "0"]
        act_sha = parts[10].lower()
        info = {
            "dir_stat": "|".join(parts[1:4]),
            "file_stat": "|".join(parts[4:7]),
            "sha_file_stat": "|".join(parts[7:10]),
            "sha256": act_sha,
        }
        return (dir_ok and file_ok and sha_ok and act_sha == str(expected_sha256 or "").lower()), info, err

    def run_in_container_property_script(self, timeout=600):
        """Run the admin-installed in-container property script via the ONE exact DEV DB VM sudoers rule (stdin closed)."""
        argv = self._podman_prefix() + [
            "exec",
            "-i",
            self.container,
            "/bin/sh",
            FIXED_PROPERTY_SCRIPT_PATH,
        ]
        return _run_cmd(argv, stdin_data=None, timeout=timeout)

    def stream_dump_to_file(self, db_name, host_tmp_path, table_name="", gzip_output=False, skip_triggers=False, timeout=None):
        """Stream mariadb-dump stdout directly to a 0600 host file (optional gzip) and return (rc, raw_stderr)."""
        argv = self._exec_interactive_prefix() + [self._dump_bin]
        cnf = self.active_defaults_file()
        if cnf:
            argv.append("--defaults-file=%s" % cnf)
        argv.extend(DUMP_BASE_FLAGS)
        if skip_triggers:
            argv.append("--skip-triggers")
        argv.append("--")
        argv.append(db_name)
        if table_name:
            argv.append(table_name)

        eff_timeout = int(timeout or self.timeout)
        stderr_chunks = []

        def _drain_stderr(stream):
            try:
                while True:
                    blk = stream.read(65536)
                    if not blk:
                        break
                    stderr_chunks.append(blk)
            finally:
                try:
                    stream.close()
                except Exception:
                    pass

        fd = _open_secure_excl(host_tmp_path, mode=0o600)
        proc = None
        err_thread = None
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            err_thread = threading.Thread(target=_drain_stderr, args=(proc.stderr,), daemon=True)
            err_thread.start()
            with os.fdopen(fd, "wb") as raw_fh:
                fd = -1
                if gzip_output:
                    with gzip.GzipFile(filename="", mode="wb", fileobj=raw_fh) as gz_fh:
                        while True:
                            chunk = proc.stdout.read(1024 * 1024)
                            if not chunk:
                                break
                            gz_fh.write(chunk)
                else:
                    while True:
                        chunk = proc.stdout.read(1024 * 1024)
                        if not chunk:
                            break
                        raw_fh.write(chunk)
                raw_fh.flush()
                os.fsync(raw_fh.fileno())
            proc.stdout.close()
            rc = proc.wait(timeout=eff_timeout)
            err_thread.join(timeout=10)
            return rc, b"".join(stderr_chunks).decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            if proc is not None:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass
            return 124, "dump timed out"
        except Exception as exc:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if proc is not None:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass
            return 1, str(exc)

    def stream_fh_to_client(self, db_name, open_fh, is_gzip=False, timeout=None):
        """Stream an already-open, rewound host file handle directly to podman exec -i mariadb stdin.

        Any write, flush, or close error on the client stdin pipe fails the stage even if the client exits 0.
        """
        argv = self._client_base_argv(db_name=db_name, batch=False)
        eff_timeout = int(timeout or self.timeout)
        stdout_chunks = []
        stderr_chunks = []

        def _drain(stream, bucket):
            try:
                while True:
                    blk = stream.read(65536)
                    if not blk:
                        break
                    bucket.append(blk)
            finally:
                try:
                    stream.close()
                except Exception:
                    pass

        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        t_out = threading.Thread(target=_drain, args=(proc.stdout, stdout_chunks), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks), daemon=True)
        t_out.start()
        t_err.start()

        stream_err = ""
        try:
            if is_gzip:
                with gzip.GzipFile(fileobj=open_fh, mode="rb") as gz_fh:
                    while True:
                        chunk = gz_fh.read(1024 * 1024)
                        if not chunk:
                            break
                        proc.stdin.write(chunk)
            else:
                while True:
                    chunk = open_fh.read(1024 * 1024)
                    if not chunk:
                        break
                    proc.stdin.write(chunk)
            proc.stdin.flush()
        except (BrokenPipeError, OSError, EOFError, gzip.BadGzipFile) as exc:
            stream_err = "stdin_stream_error:%s" % type(exc).__name__
            try:
                proc.kill()
            except Exception:
                pass
        finally:
            try:
                proc.stdin.close()
            except Exception as exc:
                if not stream_err:
                    stream_err = "stdin_close_error:%s" % type(exc).__name__

        try:
            rc = proc.wait(timeout=eff_timeout)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
            rc = 124
            if not stream_err:
                stream_err = "timeout"

        t_out.join(timeout=10)
        t_err.join(timeout=10)
        raw_out = b"".join(stdout_chunks).decode("utf-8", "replace")
        raw_err = b"".join(stderr_chunks).decode("utf-8", "replace")
        if stream_err:
            if rc == 0:
                rc = 1
            raw_err = (raw_err + ("\n" if raw_err else "") + stream_err).strip()
        return rc, raw_out, raw_err


def _make_client(
    p,
    timeout=None,
    client_cnf=None,
    admin_defaults_file=None,
    admin_user=None,
    admin_password=None,
    admin_mode=False,
    exec_as_root=False,
):
    eff_cnf = p.get("client_cnf") or DEFAULT_CLIENT_CNF if client_cnf is None else client_cnf
    return ContainerClient(
        p["podman_bin"],
        p["container"],
        client_cnf=eff_cnf,
        admin_defaults_file=(p.get("defaults_file") or "") if admin_defaults_file is None else admin_defaults_file,
        admin_user=(p.get("db_user") or "") if admin_user is None else admin_user,
        admin_password=(p.get("db_password") or "") if admin_password is None else admin_password,
        admin_mode=admin_mode,
        timeout=timeout or p["command_timeout"],
        use_sudo=p.get("use_sudo", False),
        sudo_bin=p.get("sudo_bin", "sudo"),
        exec_as_root=exec_as_root or p.get("exec_as_root", False),
        client_bin=p.get("mariadb_client_bin") or "mariadb",
        dump_bin=p.get("mariadb_dump_bin") or "mariadb-dump",
        backup_container_dir=p.get("backup_container_dir") or "/backup",
        container_client_user=p.get("container_client_user") or DEFAULT_CONTAINER_CLIENT_USER,
    )


def _read_live_identity(client, host_label, container, db_name, insp):
    rc, out, err = client.query(
        "SHOW GLOBAL VARIABLES WHERE Variable_name IN ('hostname','server_uuid','server_id','version');"
    )
    if rc != 0:
        return False, {}, rc, err
    vmap = {}
    for ln in out.splitlines():
        if "\t" in ln:
            k, v = ln.split("\t", 1)
            vmap[k.strip().lower()] = v.strip()
    ident = {
        "host": str(host_label or ""),
        "container": str(container or ""),
        "db": str(db_name or ""),
        "container_id": str(insp.get("id") or ""),
        "sql_hostname": vmap.get("hostname", ""),
        "server_uuid": vmap.get("server_uuid", ""),
        "server_id": vmap.get("server_id", ""),
        "version": vmap.get("version", ""),
    }
    return True, ident, 0, ""


def _enforce_dev_identity(module, host_run_dir, run_id, stage, client, p, insp, dev_db):
    """Re-read live DEV identity and verify ALL 5 fields match preflight and differ from saved PROD."""
    pref = _validate_required_marker(module, host_run_dir, run_id, "preflight", stage, code="SA-SNCL-11")
    ok_id, cur_dev, rc_v, err_v = _read_live_identity(client, p["host_label"], p["container"], dev_db, insp)
    if not ok_id:
        log_path = _write_stage_error_log(host_run_dir, stage, err_v, secrets=client.secrets)
        _fail_coded(
            module,
            "SA-SNCL-09",
            "Failed to verify DEV identity before %s" % stage,
            "Check DEV credentials and MariaDB connectivity",
            _safe_cause(stage, rc=rc_v, stderr_text=err_v),
            log_ref=log_path or host_run_dir,
            secrets=client.secrets,
        )
    saved_dev = pref.get("dev_identity") or {}
    saved_prod = pref.get("prod_identity") or {}
    chk = verify_target_identity(saved_dev, cur_dev, saved_prod=saved_prod)
    if not chk["ok"]:
        _fail_coded(
            module,
            "SA-SNCL-01",
            "DEV target identity mismatch or matches PROD - refusing %s" % stage,
            "Verify DEV target host, container, server_uuid, hostname, and db match preflight",
            "stage=%s %s" % (stage, "; ".join(chk["reasons"])),
            log_ref=host_run_dir,
        )
    return pref, cur_dev


def _fail_lock_busy(module, run_id, stage, exc, run_dir):
    _fail_coded(
        module,
        "SA-SNCL-11",
        "Another clone stage is already running for run %s" % run_id,
        "Wait for the active stage to finish (never run two stages concurrently on the same run_id); remove stale .snclone.lock only after confirming no clone job is running",
        "stage=%s lock_busy=true %s" % (stage, str(exc)),
        log_ref=run_dir,
    )


def _get_table_fingerprint(client, db_name, table_name, run_dir="", stage=""):
    """Return {row_count, has_sys_id, sys_id_sha256} for one validated table."""
    ok_d, clean_db = validate_identifier(db_name, "db_name")
    ok_t, clean_t = validate_identifier(table_name, "table")
    if not ok_d or not ok_t:
        raise ValueError("Invalid identifier")

    rc, out, err = client.query("SELECT COUNT(*) FROM `%s`.`%s`;" % (clean_db, clean_t))
    if rc != 0:
        _write_stage_error_log(run_dir, stage or "fingerprint", err, secrets=client.secrets)
        raise RuntimeError(_safe_cause(stage or "fingerprint", rc=rc, stderr_text=err, table=clean_t))
    row_count = int((out.strip().splitlines() or ["0"])[0])

    rc_c, out_c, err_c = client.query(
        "SELECT COUNT(*) FROM information_schema.columns "
        "WHERE BINARY table_schema = %s AND table_name = %s AND column_name = 'sys_id';"
        % (sql_string_literal(clean_db), sql_string_literal(clean_t))
    )
    if rc_c != 0:
        _write_stage_error_log(run_dir, stage or "fingerprint", err_c, secrets=client.secrets)
        raise RuntimeError(_safe_cause(stage or "fingerprint", rc=rc_c, stderr_text=err_c, table=clean_t))
    has_sys_id = int((out_c.strip().splitlines() or ["0"])[0]) > 0

    sys_id_sha = ""
    if has_sys_id:
        rc_s, out_s, err_s = client.query(
            "SELECT IFNULL(HEX(sys_id), 'NULL') FROM `%s`.`%s` ORDER BY BINARY sys_id;" % (clean_db, clean_t)
        )
        if rc_s != 0:
            _write_stage_error_log(run_dir, stage or "fingerprint", err_s, secrets=client.secrets)
            raise RuntimeError(_safe_cause(stage or "fingerprint", rc=rc_s, stderr_text=err_s, table=clean_t))
        lines = [ln for ln in out_s.splitlines() if ln != ""]
        _cnt, sys_id_sha = hash_ordered_sys_ids(lines)

    return {
        "row_count": row_count,
        "has_sys_id": has_sys_id,
        "sys_id_sha256": sys_id_sha,
    }


def _action_probe_db(module, p):
    role = p["probe_role"]
    db_name = p["db_name"]
    try:
        client = _make_client(p, timeout=60)
    except ValueError as exc:
        _fail_coded(module, "SA-SNCL-23", "Invalid MariaDB binary setting", "Set mariadb/mysql and mariadb-dump/mysqldump", str(exc))

    insp = client.inspect_container()
    result = {
        "changed": False,
        "host": p["host_label"],
        "container": p["container"],
        "db": db_name,
        "container_running": insp["running"],
        "container_state": insp["state"],
        "container_id": insp["id"],
        "container_image": insp["image"],
        "auth_ok": False,
        "auth_error": "",
        "version": "",
        "sql_hostname": "",
        "server_uuid": "",
        "server_id": "",
        "db_exists": False,
        "data_index_bytes": 0,
        "attachment_doc_bytes": 0,
        "base_table_count": 0,
        "missing_keep_tables": [],
        "free_bytes": 0,
        "mount_ok": True,
        "mount_point": "",
        "mount_fstype": "",
    }

    if not insp["running"]:
        result["auth_error"] = "container state=%s rc=%d" % (insp["state"], insp["rc"])
        module.exit_json(**result)

    ok_bins, bins, bin_err = client.detect_binaries()
    result["binaries"] = bins
    if not ok_bins or not bins.get("client") or not bins.get("dump"):
        result["auth_error"] = "Missing MariaDB client/dump binaries in container (%s)" % bin_err
        module.exit_json(**result)

    # Check backup dir free space and mount status on DEV host
    if role == "dev" and p["backup_host_dir"]:
        bdir = p["backup_host_dir"]
        probe_dir = bdir if os.path.isdir(bdir) else os.path.dirname(bdir.rstrip("/")) or "/"
        try:
            st = os.statvfs(probe_dir)
            result["free_bytes"] = int(st.f_bavail) * int(st.f_frsize)
        except OSError:
            result["free_bytes"] = 0
        m_ok, mp, fs = _check_mount_off_root(probe_dir, p["mountinfo_path"])
        result["mount_ok"] = m_ok
        result["mount_point"] = mp
        result["mount_fstype"] = fs

    try:
        with client:
            ok_id, ident, rc_v, err_v = _read_live_identity(client, p["host_label"], p["container"], db_name, insp)
            if not ok_id:
                result["auth_ok"] = False
                result["auth_error"] = _safe_cause("probe_db", rc=rc_v, stderr_text=err_v)
                module.exit_json(**result)
            result["auth_ok"] = True
            result["version"] = ident["version"]
            result["sql_hostname"] = ident["sql_hostname"]
            result["server_uuid"] = ident["server_uuid"]
            result["server_id"] = ident["server_id"]

            ok_dbid, clean_db = validate_identifier(db_name, "db_name")
            if ok_dbid:
                rc_db, out_db, _ = client.query(
                    "SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE BINARY SCHEMA_NAME = %s;"
                    % sql_string_literal(clean_db)
                )
                result["db_exists"] = rc_db == 0 and int((out_db.strip().splitlines() or ["0"])[0]) > 0

                if result["db_exists"]:
                    rc_sz, out_sz, _ = client.query(
                        "SELECT IFNULL(SUM(data_length + index_length), 0), COUNT(*) "
                        "FROM information_schema.tables "
                        "WHERE BINARY table_schema = %s AND table_type = 'BASE TABLE';"
                        % sql_string_literal(clean_db)
                    )
                    if rc_sz == 0 and out_sz.strip():
                        parts = out_sz.strip().splitlines()[0].split("\t")
                        result["data_index_bytes"] = int(parts[0])
                        result["base_table_count"] = int(parts[1]) if len(parts) > 1 else 0

                    rc_att, out_att, _ = client.query(
                        "SELECT IFNULL(SUM(data_length + index_length), 0) "
                        "FROM information_schema.tables "
                        "WHERE BINARY table_schema = %s AND table_name = 'sys_attachment_doc';"
                        % sql_string_literal(clean_db)
                    )
                    if rc_att == 0 and out_att.strip():
                        result["attachment_doc_bytes"] = int(out_att.strip().splitlines()[0])

                    if role == "dev" and p["keep_tables"]:
                        rc_t, out_t, _ = client.query(
                            "SELECT table_name FROM information_schema.tables "
                            "WHERE BINARY table_schema = %s AND table_type = 'BASE TABLE';"
                            % sql_string_literal(clean_db)
                        )
                        existing = set(ln.strip() for ln in out_t.splitlines() if ln.strip())
                        existing_low = set(t.lower() for t in existing)
                        missing = [t for t in p["keep_tables"] if t not in existing and t.lower() not in existing_low]
                        result["missing_keep_tables"] = missing
    except Exception as exc:
        result["auth_ok"] = False
        result["auth_error"] = "probe_error:%s" % type(exc).__name__

    module.exit_json(**result)


def _action_init_run_dir(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Provide a valid alphanumeric run_id", run_id)

    run_dir = os.path.join(p["backup_host_dir"], run_id)

    def _refuse_if_existing_run_sealed():
        if not os.path.isdir(run_dir):
            return
        later_found = [
            st for st, fn in STAGE_MARKERS.items()
            if st != "preflight" and os.path.exists(os.path.join(run_dir, fn))
        ]
        if os.path.exists(os.path.join(run_dir, ".drop_started")):
            later_found.append(".drop_started")
        if later_found:
            _fail_coded(
                module,
                "SA-SNCL-11",
                "Preflight refused: run %s already has later-stage marker(s) (%s) - preflight identity is write-once"
                % (run_id, ", ".join(later_found[:6])),
                "Leave snclone_run_id empty to start a brand-new run, or resume from the next incomplete stage without re-running preflight",
                "stage=preflight run_id=%s existing_later_stages=%s" % (run_id, ",".join(later_found)),
                log_ref=run_dir,
            )
        pref_path = os.path.join(run_dir, STAGE_MARKERS["preflight"])
        if os.path.exists(pref_path):
            _fail_coded(
                module,
                "SA-SNCL-11",
                "Preflight refused: preflight marker already exists for run %s (identity is write-once)" % run_id,
                "Leave snclone_run_id empty to start a brand-new run, or resume from stage 02 using the existing run_id",
                "stage=preflight run_id=%s existing_marker=%s" % (run_id, STAGE_MARKERS["preflight"]),
                log_ref=pref_path,
            )

    if module.check_mode:
        _refuse_if_existing_run_sealed()
        module.exit_json(
            changed=False,
            check_mode=True,
            run_id=run_id,
            run_dir=run_dir,
            msg="CHECK MODE: would create %s (mode 0700) and write plan.json + %s" % (run_dir, STAGE_MARKERS["preflight"]),
        )

    try:
        _ensure_secure_dir(run_dir, mode=0o700)
        with _RunLock(run_dir, run_id, "preflight"):
            _refuse_if_existing_run_sealed()
            plan_path = os.path.join(run_dir, "plan.json")
            marker_path = os.path.join(run_dir, STAGE_MARKERS["preflight"])
            _atomic_write_json(plan_path, p["plan_data"] or {}, mode=0o600)
            plan_sha, _plan_sz = _sha256_file(plan_path)
            marker = _build_marker(
                run_id,
                "preflight",
                1,
                outputs={"plan.json": plan_sha},
                extra=p["marker_data"] or {},
            )
            _atomic_write_json(marker_path, marker, mode=0o600)
    except RunLockBusyError as exc:
        _fail_lock_busy(module, run_id, "preflight", exc, run_dir)
    except OSError as exc:
        _fail_coded(
            module,
            "SA-SNCL-08",
            "Cannot write run directory or preflight marker",
            "Verify permissions and mount health on snclone_backup_host_dir",
            "stage=preflight errno=%s" % exc.errno,
            log_ref=run_dir,
        )

    module.exit_json(changed=True, run_id=run_id, run_dir=run_dir, plan_path=plan_path, marker_path=marker_path, attempt=1)


def _action_read_marker(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    if not ok_r:
        _fail_coded(
            module,
            "SA-SNCL-11",
            "Missing or invalid run_id",
            "Run preflight first or pass the existing snclone_run_id in the survey to resume",
            run_id,
        )
    run_dir = os.path.join(p["backup_host_dir"], run_id)
    if not os.path.isdir(run_dir):
        _fail_coded(
            module,
            "SA-SNCL-11",
            "Run directory does not exist",
            "Run preflight first or verify snclone_run_id and snclone_backup_host_dir",
            "missing_dir=%s" % run_dir,
            log_ref=run_dir,
        )

    stage = p["stage"] or "stage"
    attempt = 1

    def _do_read():
        nonlocal attempt
        # Every stage (except write-once dev_export) FIRST deletes its own marker before checking predecessors.
        if not module.check_mode and p.get("clear_own_marker", False) and stage in STAGE_MARKERS and stage != "dev_export":
            attempt = _begin_stage_attempt(run_dir, stage)
        _validate_required_marker(module, run_dir, run_id, "preflight", stage, code="SA-SNCL-11")
        pred = p["predecessor_stage"]
        if pred and pred != "preflight":
            _validate_required_marker(module, run_dir, run_id, pred, stage, code="SA-SNCL-11")

        markers = {}
        for st_name, fn in STAGE_MARKERS.items():
            fp = os.path.join(run_dir, fn)
            if os.path.isfile(fp):
                try:
                    markers[st_name] = _read_json(fp)
                except Exception:
                    _fail_coded(
                        module,
                        "SA-SNCL-11",
                        "Corrupt marker file %s" % fn,
                        "Inspect the run directory and rerun from the damaged stage",
                        "corrupt_marker=%s" % fn,
                        log_ref=fp,
                    )
        return markers

    if not module.check_mode and p.get("clear_own_marker", False):
        try:
            with _RunLock(run_dir, run_id, stage):
                markers = _do_read()
        except RunLockBusyError as exc:
            _fail_lock_busy(module, run_id, stage, exc, run_dir)
    else:
        markers = _do_read()

    module.exit_json(changed=False, run_id=run_id, run_dir=run_dir, markers=markers, attempt=attempt)


def _action_clear_marker(module, p):
    """Delete this stage's own marker BEFORE executing work, returning the incremented attempt number."""
    ok_r, run_id = validate_run_id(p["run_id"])
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Provide valid snclone_run_id", run_id)
    st = p["stage"]
    if st not in STAGE_MARKERS:
        _fail_coded(module, "SA-SNCL-11", "Unknown stage name", "Check stage parameter", "stage=%s" % st)
    run_dir = os.path.join(p["backup_host_dir"], run_id)
    if module.check_mode:
        module.exit_json(changed=False, check_mode=True, stage=st, attempt=1)
    if not os.path.isdir(run_dir):
        _fail_coded(module, "SA-SNCL-11", "Run directory does not exist", "Run preflight first", "missing_dir=%s" % run_dir)
    try:
        with _RunLock(run_dir, run_id, st):
            attempt = _begin_stage_attempt(run_dir, st)
    except RunLockBusyError as exc:
        _fail_lock_busy(module, run_id, st, exc, run_dir)
    module.exit_json(changed=True, stage=st, attempt=attempt)


def _action_write_marker(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Provide a valid snclone_run_id", run_id)
    st = p["stage"]
    fn = STAGE_MARKERS.get(st)
    if not fn:
        _fail_coded(module, "SA-SNCL-11", "Unknown stage name", "Check stage parameter", "stage=%s" % st)
    run_dir = os.path.join(p["backup_host_dir"], run_id)
    marker_path = os.path.join(run_dir, fn)
    if module.check_mode:
        module.exit_json(changed=False, check_mode=True, marker_path=marker_path)
    raw = dict(p["marker_data"] or {})
    attempt = int(p.get("attempt") or raw.get("attempt") or 1)
    outputs = dict(raw.pop("outputs", {}) or {})
    data = _build_marker(run_id, st, attempt, outputs=outputs, extra=raw)
    try:
        with _RunLock(run_dir, run_id, st):
            _atomic_write_json(marker_path, data, mode=0o600)
    except RunLockBusyError as exc:
        _fail_lock_busy(module, run_id, st, exc, run_dir)
    module.exit_json(changed=True, marker_path=marker_path, marker=data)


def _action_prod_dump(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    ok_d, prod_db = validate_identifier(p["db_name"], "snclone_prod_db")
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Run preflight first", run_id)
    if not ok_d:
        _fail_coded(module, "SA-SNCL-07", "Invalid PROD database name", "Check snclone_prod_db", prod_db)

    dump_name = "prod_%s.sql.gz" % prod_db
    host_run_dir = os.path.join(p["backup_host_dir"], run_id)
    host_final = os.path.join(host_run_dir, dump_name)
    host_tmp = os.path.join(host_run_dir, "%s.tmp.%d.%s" % (dump_name, os.getpid(), uuid.uuid4().hex[:8]))
    skip_triggers = bool(p.get("dump_skip_triggers", False))

    if module.check_mode:
        module.exit_json(
            changed=False,
            check_mode=True,
            dump_filename=dump_name,
            host_path=host_final,
            skip_triggers=skip_triggers,
            msg="CHECK MODE: would stream mariadb-dump%s of PROD %s to 0600 %s, verify gzip/trailer/sha256, match PROD base-table count, and verify INSERT INTO row data for every non-empty PROD table"
            % (" --skip-triggers" if skip_triggers else "", prod_db, host_final),
        )

    _ensure_secure_dir(host_run_dir, mode=0o700)
    try:
        with _RunLock(host_run_dir, run_id, "prod_dump"):
            # FIRST delete own marker before any check
            _begin_stage_attempt(host_run_dir, "prod_dump")

            client = _make_client(p, timeout=p["command_timeout"])
            insp = client.inspect_container()
            if not insp["running"]:
                _fail_coded(
                    module,
                    "SA-SNCL-02",
                    "PROD MariaDB container is not running",
                    "Start PROD container and retry stage 02",
                    "stage=prod_dump container=%s state=%s" % (p["container"], insp["state"]),
                    log_ref=host_run_dir,
                )
            ok_bins, bins, bin_err = client.detect_binaries()
            if not ok_bins or not bins.get("dump") or not bins.get("client"):
                _fail_coded(
                    module,
                    "SA-SNCL-04",
                    "Required MariaDB client or dump binary missing in PROD container",
                    "Verify snclone_mariadb_client_bin / snclone_mariadb_dump_bin inside the PROD container",
                    "stage=prod_dump %s" % bin_err,
                    log_ref=host_run_dir,
                )

            try:
                with client:
                    # Read exact PROD base-table list and which tables contain rows right at dump time.
                    rc_tbls, out_tbls, err_tbls = client.query(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE BINARY table_schema = %s AND table_type = 'BASE TABLE' "
                        "ORDER BY table_name;"
                        % sql_string_literal(prod_db)
                    )
                    if rc_tbls != 0:
                        log_path = _write_stage_error_log(host_run_dir, "prod_dump", err_tbls, secrets=client.secrets)
                        _fail_coded(
                            module,
                            "SA-SNCL-04",
                            "Failed to read PROD base tables before dump",
                            "Check PROD MariaDB connectivity, in-container option file, and grants",
                            _safe_cause("prod_dump", rc=rc_tbls, stderr_text=err_tbls),
                            log_ref=log_path or host_run_dir,
                            secrets=client.secrets,
                        )
                    prod_tables = [ln.strip() for ln in out_tbls.splitlines() if ln.strip()]
                    prod_base_tables = len(prod_tables)
                    if prod_base_tables <= 0:
                        _fail_coded(
                            module,
                            "SA-SNCL-04",
                            "PROD database reports zero base tables - refusing empty dump",
                            "Verify snclone_prod_db and PROD schema contents",
                            "stage=prod_dump prod_base_table_count=%d" % prod_base_tables,
                            log_ref=host_run_dir,
                        )

                    non_empty_prod_tables = _query_non_empty_tables(
                        client, prod_db, prod_tables, run_dir=host_run_dir, stage="prod_dump"
                    )

                    dump_rc, dump_err = client.stream_dump_to_file(
                        prod_db,
                        host_tmp,
                        gzip_output=True,
                        skip_triggers=skip_triggers,
                        timeout=p["command_timeout"],
                    )
                    if dump_rc != 0:
                        try:
                            os.unlink(host_tmp)
                        except OSError:
                            pass
                        log_path = _write_stage_error_log(host_run_dir, "prod_dump", dump_err, secrets=client.secrets)
                        _fail_coded(
                            module,
                            "SA-SNCL-04",
                            "PROD mariadb-dump failed",
                            "Check PROD MariaDB connectivity, grants, and disk space, then retry stage 02",
                            _safe_cause("prod_dump", rc=dump_rc, stderr_text=dump_err),
                            log_ref=log_path or host_run_dir,
                            secrets=client.secrets,
                        )

                    vinfo = _verify_gzip_sql_file(host_tmp)
                    dumped_insert_set = set(vinfo.get("insert_tables") or [])
                    missing_data_tables = [t for t in non_empty_prod_tables if t not in dumped_insert_set]
                    if not vinfo["ok"] or vinfo["create_table_count"] != prod_base_tables or missing_data_tables:
                        try:
                            os.unlink(host_tmp)
                        except OSError:
                            pass
                        _fail_coded(
                            module,
                            "SA-SNCL-04",
                            "PROD dump failed integrity, table-count, or row-data verification",
                            "Retry stage 02 and verify the dump contains row data (INSERT INTO) for every non-empty PROD table",
                            "stage=prod_dump bytes=%d trailer=%s dumped_tables=%d expected_prod_tables=%d missing_data_tables=%d first_missing=%s error=%s"
                            % (
                                vinfo["bytes"],
                                vinfo["trailer_ok"],
                                vinfo["create_table_count"],
                                prod_base_tables,
                                len(missing_data_tables),
                                ",".join(missing_data_tables[:5]) or "none",
                                vinfo["error"] or ("schema_only_or_missing_rows" if missing_data_tables else ""),
                            ),
                            log_ref=host_run_dir,
                        )

                    os.chmod(host_tmp, 0o600)
                    os.replace(host_tmp, host_final)
            except Exception as exc:
                try:
                    os.unlink(host_tmp)
                except OSError:
                    pass
                log_path = _write_stage_error_log(host_run_dir, "prod_dump", str(exc), secrets=client.secrets)
                _fail_coded(
                    module,
                    "SA-SNCL-09",
                    "PROD dump authentication or I/O error",
                    "Verify PROD in-container option file (snclone_prod_client_cnf) and backup mount permissions",
                    "stage=prod_dump error=%s" % type(exc).__name__,
                    log_ref=log_path or host_run_dir,
                    secrets=client.secrets,
                )
    except RunLockBusyError as exc:
        _fail_lock_busy(module, run_id, "prod_dump", exc, host_run_dir)

    module.exit_json(
        changed=True,
        dump_filename=dump_name,
        host_path=host_final,
        bytes=vinfo["bytes"],
        sha256=vinfo["sha256"],
        create_table_count=vinfo["create_table_count"],
        prod_base_table_count=prod_base_tables,
        non_empty_prod_tables=non_empty_prod_tables,
        insert_tables=list(vinfo.get("insert_tables") or []),
        insert_table_count=len(vinfo.get("insert_tables") or []),
        skip_triggers=skip_triggers,
        trailer_ok=True,
        dump_rc=0,
        gzip_rc=0,
    )


def _action_verify_dump_file(module, p):
    """Verify from DEV host that the PROD dump file on shared NFS exists, matches sha256, and has row data."""
    ok_r, run_id = validate_run_id(p["run_id"])
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Provide valid snclone_run_id", run_id)
    fname = os.path.basename(str(p["dump_filename"] or "").strip())
    if not fname:
        _fail_coded(module, "SA-SNCL-04", "Missing dump filename", "Rerun stage 02", "dump_filename is empty")
    host_path = os.path.join(p["backup_host_dir"], run_id, fname)
    if not os.path.isfile(host_path):
        _fail_coded(
            module,
            "SA-SNCL-04",
            "PROD dump file is not visible on DEV backup directory",
            "Verify PROD and DEV share the same NFS mount at snclone_backup_host_dir",
            "missing=%s" % host_path,
            log_ref=host_path,
        )
    vinfo = _verify_gzip_sql_file(host_path)
    if vinfo["bytes"] <= 0:
        _fail_coded(module, "SA-SNCL-04", "PROD dump file is empty on DEV mount", "Rerun stage 02", "size=0", log_ref=host_path)
    if p["expected_sha256"] and vinfo["sha256"] != p["expected_sha256"]:
        _fail_coded(
            module,
            "SA-SNCL-04",
            "PROD dump SHA-256 mismatch on DEV mount",
            "File was modified or truncated; rerun stage 02",
            "expected=%s actual=%s" % (p["expected_sha256"], vinfo["sha256"]),
            log_ref=host_path,
        )
    req_non_empty = [str(t).strip() for t in (p.get("non_empty_prod_tables") or []) if str(t or "").strip()]
    insert_set = set(vinfo.get("insert_tables") or [])
    missing_data = [t for t in req_non_empty if t not in insert_set]
    if not vinfo["ok"] or missing_data:
        _fail_coded(
            module,
            "SA-SNCL-04",
            "PROD dump failed gzip/trailer/table/data verification on DEV mount",
            "Archive is corrupt, truncated, or missing row data; rerun stage 02",
            "error=%s tables=%d trailer=%s missing_data=%d" % (vinfo["error"], vinfo["create_table_count"], vinfo["trailer_ok"], len(missing_data)),
            log_ref=host_path,
        )
    module.exit_json(
        changed=False,
        host_path=host_path,
        sha256=vinfo["sha256"],
        bytes=vinfo["bytes"],
        create_table_count=vinfo["create_table_count"],
        insert_table_count=len(insert_set),
        gzip_ok=True,
    )


def _action_dev_export(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    ok_d, dev_db = validate_identifier(p["db_name"], "snclone_dev_db")
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Run preflight first", run_id)
    if not ok_d:
        _fail_coded(module, "SA-SNCL-07", "Invalid DEV database name", "Check snclone_dev_db", dev_db)

    tables = []
    for t in p["keep_tables"] or []:
        ok_t, clean_t = validate_identifier(t, "keep_table")
        if not ok_t:
            _fail_coded(module, "SA-SNCL-07", "Invalid keep table identifier", "Remove .sql or illegal characters", clean_t)
        tables.append(clean_t)
    if not tables:
        _fail_coded(module, "SA-SNCL-07", "Keep-table list is empty", "Check snclone_keep_tables", "keep_tables=[]")

    host_run_dir = os.path.join(p["backup_host_dir"], run_id)
    host_exp_dir = os.path.join(host_run_dir, "dev_exports")
    if not os.path.isdir(host_run_dir):
        _fail_coded(module, "SA-SNCL-11", "Run directory does not exist", "Run preflight first", "missing_dir=%s" % host_run_dir)

    def _run_dev_export():
        # Write-once per run: never allow re-export after sealed export or after drop/restore!
        drop_sentinel = os.path.join(host_run_dir, ".drop_started")
        if os.path.exists(drop_sentinel):
            _fail_coded(
                module,
                "SA-SNCL-03",
                "DEV export refused: DROP DATABASE has already started for this run",
                "Never re-export after drop/restore (would overwrite DEV rows with PROD rows); start a new run_id only after restoring DEV",
                "stage=dev_export sentinel=.drop_started",
                log_ref=host_run_dir,
            )
        for later in POST_EXPORT_STAGES:
            later_path = os.path.join(host_run_dir, STAGE_MARKERS[later])
            if os.path.exists(later_path):
                _fail_coded(
                    module,
                    "SA-SNCL-03",
                    "DEV export refused: stage '%s' already exists for run %s" % (later, run_id),
                    "Never re-export PROD rows as DEV under an existing run_id",
                    "stage=dev_export existing_later_stage=%s" % later,
                    log_ref=later_path,
                )
        existing_exp_marker = os.path.join(host_run_dir, STAGE_MARKERS["dev_export"])
        if os.path.exists(existing_exp_marker):
            _fail_coded(
                module,
                "SA-SNCL-03",
                "DEV export is write-once per run: a sealed DEV export already exists for run %s" % run_id,
                "Reuse the sealed DEV export for downstream stages, or start a brand-new run_id",
                "stage=dev_export existing_marker=%s" % STAGE_MARKERS["dev_export"],
                log_ref=existing_exp_marker,
            )

        # Validate predecessor markers (preflight + stop_dev) and verify keep_tables matches preflight
        pref_m = _validate_required_marker(module, host_run_dir, run_id, "preflight", "dev_export", code="SA-SNCL-11")
        _validate_required_marker(module, host_run_dir, run_id, "stop_dev", "dev_export", code="SA-SNCL-11")
        saved_keep = _read_preflight_keep_tables(host_run_dir, pref_m)
        if saved_keep and set(tables) != set(saved_keep):
            _fail_coded(
                module,
                "SA-SNCL-03",
                "Keep-table list changed since preflight - refusing DEV export",
                "Keep snclone_keep_tables and snclone_saml_import_table identical to preflight, or start a new run_id",
                "stage=dev_export preflight_count=%d current_count=%d" % (len(saved_keep), len(tables)),
                log_ref=host_run_dir,
            )

        prop_enabled = bool(p.get("property_script_enabled", False))
        if module.check_mode:
            module.exit_json(
                changed=False,
                check_mode=True,
                run_id=run_id,
                table_count=len(tables),
                property_script_enabled=prop_enabled,
                msg="CHECK MODE: would export %d DEV keep tables from %s into 0600 files under %s, capture SHOW CREATE DATABASE + SSO/keystore state%s"
                % (
                    len(tables),
                    dev_db,
                    host_exp_dir,
                    ", and run in-container %s" % FIXED_PROPERTY_SCRIPT_PATH if prop_enabled else " (property script not configured; manual step)",
                ),
            )

        client = _make_client(p, timeout=p["command_timeout"])
        insp = client.inspect_container()
        if not insp["running"]:
            _fail_coded(
                module,
                "SA-SNCL-02",
                "DEV MariaDB container is not running",
                "Start DEV container and retry stage 05",
                "stage=dev_export container=%s state=%s" % (p["container"], insp["state"]),
                log_ref=host_run_dir,
            )
        ok_bins, bins, bin_err = client.detect_binaries()
        if not ok_bins or not bins.get("dump") or not bins.get("client"):
            _fail_coded(
                module,
                "SA-SNCL-03",
                "MariaDB client or dump binary missing in DEV container",
                "Verify snclone_mariadb_client_bin / snclone_mariadb_dump_bin",
                "stage=dev_export %s" % bin_err,
                log_ref=host_run_dir,
            )

        exports = {}
        outputs_map = {}
        show_create_info = {}
        redirect_idp = ""
        active_idps = []
        keystores = {}
        prop_info = {"configured": False, "file": "", "sha256": "", "line_count": 0, "statement_count": 0, "property_names": []}

        try:
            with client:
                _enforce_dev_identity(module, host_run_dir, run_id, "dev_export", client, p, insp, dev_db)
                _ensure_secure_dir(host_exp_dir, mode=0o700)

                for tbl in tables:
                    fname = "dev_%s.sql" % tbl
                    host_tmp = os.path.join(host_exp_dir, "%s.tmp.%d.%s" % (fname, os.getpid(), uuid.uuid4().hex[:8]))
                    host_final = os.path.join(host_exp_dir, fname)

                    dump_rc, dump_err = client.stream_dump_to_file(
                        dev_db,
                        host_tmp,
                        table_name=tbl,
                        gzip_output=False,
                        timeout=p["command_timeout"],
                    )
                    if dump_rc != 0:
                        try:
                            os.unlink(host_tmp)
                        except OSError:
                            pass
                        log_path = _write_stage_error_log(host_run_dir, "dev_export", dump_err, secrets=client.secrets)
                        _fail_coded(
                            module,
                            "SA-SNCL-03",
                            "DEV export dump client failed for table %s" % tbl,
                            "Check DEV MariaDB table %s and backup disk, then retry stage 05" % tbl,
                            _safe_cause("dev_export", rc=dump_rc, stderr_text=dump_err, table=tbl),
                            log_ref=log_path or host_run_dir,
                            secrets=client.secrets,
                        )

                    vinfo = _verify_plain_sql_file(host_tmp)
                    if not vinfo["ok"]:
                        try:
                            os.unlink(host_tmp)
                        except OSError:
                            pass
                        _fail_coded(
                            module,
                            "SA-SNCL-03",
                            "DEV export failed proof for table %s" % tbl,
                            "Check DEV MariaDB table %s and backup disk, then retry stage 05" % tbl,
                            "stage=dev_export table=%s bytes=%d create_table=%d trailer=%s"
                            % (tbl, vinfo["bytes"], vinfo["create_table_count"], vinfo["trailer_ok"]),
                            log_ref=host_run_dir,
                        )

                    os.chmod(host_tmp, 0o600)
                    os.replace(host_tmp, host_final)

                    fp = _get_table_fingerprint(client, dev_db, tbl, run_dir=host_run_dir, stage="dev_export")
                    rel = os.path.join("dev_exports", fname)
                    exports[tbl] = {
                        "file": rel,
                        "bytes": vinfo["bytes"],
                        "sha256": vinfo["sha256"],
                        "row_count": fp["row_count"],
                        "has_sys_id": fp["has_sys_id"],
                        "sys_id_sha256": fp["sys_id_sha256"],
                    }
                    outputs_map[rel] = vinfo["sha256"]

                rc_sc, out_sc, err_sc = client.query("SHOW CREATE DATABASE `%s`;" % dev_db)
                if rc_sc != 0 or not out_sc.strip():
                    log_path = _write_stage_error_log(host_run_dir, "dev_export", err_sc, secrets=client.secrets)
                    _fail_coded(
                        module,
                        "SA-SNCL-03",
                        "Failed to read DEV SHOW CREATE DATABASE",
                        "Verify DEV DB privileges and retry stage 05",
                        _safe_cause("dev_export", rc=rc_sc, stderr_text=err_sc),
                        log_ref=log_path or host_run_dir,
                        secrets=client.secrets,
                    )
                sc_parts = out_sc.strip().splitlines()[0].split("\t", 1)
                show_create_info = parse_show_create_database(sc_parts[1] if len(sc_parts) > 1 else sc_parts[0])

                sso_prop = p["sso_redirect_property"] or "glide.authenticate.sso.redirect.idp"
                rc_idp, out_idp, err_idp = client.query(
                    "SELECT IFNULL(value, '') FROM `%s`.`sys_properties` WHERE name = %s;"
                    % (dev_db, sql_string_literal(sso_prop))
                )
                if rc_idp != 0:
                    log_path = _write_stage_error_log(host_run_dir, "dev_export", err_idp, secrets=client.secrets)
                    _fail_coded(
                        module,
                        "SA-SNCL-03",
                        "Failed to read %s from DEV sys_properties" % sso_prop,
                        "Verify sys_properties is readable on DEV",
                        _safe_cause("dev_export", rc=rc_idp, stderr_text=err_idp, table="sys_properties"),
                        log_ref=log_path or host_run_dir,
                        secrets=client.secrets,
                    )
                idp_lines = [ln.strip() for ln in out_idp.splitlines()]
                redirect_idp = idp_lines[0] if idp_lines else ""

                rc_sso, out_sso, _err_sso = client.query(
                    "SELECT IFNULL(sys_id,''), IFNULL(name,'') FROM `%s`.`sso_properties` WHERE active = 1 ORDER BY BINARY sys_id;"
                    % dev_db
                )
                if rc_sso == 0:
                    for line in out_sso.splitlines():
                        parts = line.split("\t", 1)
                        if parts and parts[0].strip():
                            active_idps.append({"sys_id": parts[0].strip(), "name": parts[1].strip() if len(parts) > 1 else ""})

                ks_props = list(p["keystore_properties"] or KEYSTORE_PROPERTIES)
                if ks_props:
                    in_list = ",".join(sql_string_literal(k) for k in ks_props)
                    rc_ks, out_ks, _ = client.query(
                        "SELECT name, IFNULL(sys_id,''), IFNULL(value,'') FROM `%s`.`sys_properties` WHERE name IN (%s) ORDER BY name;"
                        % (dev_db, in_list)
                    )
                    if rc_ks == 0:
                        for line in out_ks.splitlines():
                            parts = line.split("\t")
                            if len(parts) >= 3:
                                val = parts[2].strip()
                                keystores[parts[0].strip()] = {
                                    "sys_id": parts[1].strip(),
                                    "value_present": bool(val),
                                    "value_sha256": hashlib.sha256(val.encode("utf-8")).hexdigest() if val else "",
                                }

                if prop_enabled:
                    rc_ps, out_ps, err_ps = client.run_in_container_property_script(timeout=600)
                    if rc_ps != 0:
                        log_path = _write_stage_error_log(host_run_dir, "dev_export_props", err_ps, secrets=client.secrets)
                        _fail_coded(
                            module,
                            "SA-SNCL-13",
                            "In-container property update script failed or is missing (%s)" % FIXED_PROPERTY_SCRIPT_PATH,
                            "Run 'ServiceNow clone - set up access' as admin to copy snclone_property_script_source to %s (0700 root), inspect the 0600 error log, or clear snclone_property_script_source to skip and run manually" % FIXED_PROPERTY_SCRIPT_PATH,
                            _safe_cause("dev_export", rc=rc_ps, stderr_text=err_ps, table="sys_properties"),
                            log_ref=log_path or host_run_dir,
                            secrets=client.secrets,
                        )
                    analysis = analyze_property_script_sql(out_ps)
                    if not analysis["ok"]:
                        _fail_coded(
                            module,
                            "SA-SNCL-13",
                            "Property update script emitted disallowed SQL, client command, or backslash",
                            "Emit only single-line UPDATE sys_properties SET value = '...' WHERE name = '...' (or WHERE sys_id = '<32 hex>'); and '--' comments with no backslashes (apply backslash values by hand)",
                            "stage=dev_export %s" % analysis["error"],
                            log_ref=host_run_dir,
                        )
                    host_prop_tmp = os.path.join(host_run_dir, "dev_sys_prop_updates.sql.tmp.%d.%s" % (os.getpid(), uuid.uuid4().hex[:8]))
                    host_prop_final = os.path.join(host_run_dir, "dev_sys_prop_updates.sql")
                    fd_p = _open_secure_excl(host_prop_tmp, mode=0o600)
                    try:
                        with os.fdopen(fd_p, "w", encoding="utf-8") as fh_p:
                            fh_p.write(out_ps)
                            fh_p.flush()
                            os.fsync(fh_p.fileno())
                        p_sha, p_sz = _sha256_file(host_prop_tmp)
                        os.replace(host_prop_tmp, host_prop_final)
                    except Exception:
                        try:
                            os.unlink(host_prop_tmp)
                        except OSError:
                            pass
                        raise
                    prop_info = {
                        "configured": True,
                        "container_script": FIXED_PROPERTY_SCRIPT_PATH,
                        "file": "dev_sys_prop_updates.sql",
                        "bytes": p_sz,
                        "sha256": p_sha,
                        "line_count": analysis["line_count"],
                        "non_empty_lines": analysis["non_empty_lines"],
                        "statement_count": analysis["statement_count"],
                        "property_names": analysis["property_names"],
                    }
        except Exception as exc:
            log_path = _write_stage_error_log(host_run_dir, "dev_export", str(exc), secrets=client.secrets)
            _fail_coded(
                module,
                "SA-SNCL-03",
                "DEV export failed",
                "Check DEV container connectivity and in-container option file, then retry stage 05",
                "stage=dev_export error=%s" % type(exc).__name__,
                log_ref=log_path or host_run_dir,
                secrets=client.secrets,
            )

        manifest_hash_src = "\n".join("%s:%s:%d:%s" % (t, exports[t]["sha256"], exports[t]["row_count"], exports[t]["sys_id_sha256"]) for t in tables)
        manifest_sha256 = hashlib.sha256(manifest_hash_src.encode("utf-8")).hexdigest()

        marker = _build_marker(
            run_id,
            "dev_export",
            attempt=1,
            outputs=outputs_map,
            extra={
                "sealed": True,
                "dev_db": dev_db,
                "table_order": tables,
                "tables": exports,
                "manifest_sha256": manifest_sha256,
                "show_create_database": show_create_info,
                "redirect_idp": redirect_idp,
                "active_idps": active_idps,
                "keystores": keystores,
                "property_updates": prop_info,
                "summary": "Exported %d keep tables (%d rows, manifest=%s); charset=%s"
                % (len(tables), sum(e["row_count"] for e in exports.values()), manifest_sha256[:12], show_create_info.get("charset", "utf8mb4")),
            },
        )
        _atomic_write_json(existing_exp_marker, marker, mode=0o600)

        module.exit_json(
            changed=True,
            run_id=run_id,
            table_count=len(tables),
            total_rows=sum(e["row_count"] for e in exports.values()),
            manifest_sha256=manifest_sha256,
            charset=show_create_info.get("charset", "utf8mb4"),
            collation=show_create_info.get("collation", ""),
            redirect_idp_set=bool(redirect_idp),
            active_idp_count=len(active_idps),
            keystore_count=len(keystores),
            property_updates=prop_info,
            table_counts={t: exports[t]["row_count"] for t in tables},
        )

    if module.check_mode:
        _run_dev_export()
    else:
        try:
            with _RunLock(host_run_dir, run_id, "dev_export"):
                _run_dev_export()
        except RunLockBusyError as exc:
            _fail_lock_busy(module, run_id, "dev_export", exc, host_run_dir)


def _action_drop_create(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    ok_d, dev_db = validate_identifier(p["db_name"], "snclone_dev_db")
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Provide valid snclone_run_id", run_id)
    if not ok_d:
        _fail_coded(module, "SA-SNCL-07", "Invalid DEV database name", "Check snclone_dev_db", dev_db)

    configured_tables = []
    for t in p["keep_tables"] or []:
        ok_t, clean_t = validate_identifier(t, "keep_table")
        if not ok_t:
            _fail_coded(module, "SA-SNCL-07", "Invalid keep table identifier", "Fix snclone_keep_tables", clean_t)
        configured_tables.append(clean_t)
    if not configured_tables:
        _fail_coded(module, "SA-SNCL-07", "Keep-table list is empty before DROP", "Pass resolved snclone_keep_tables to drop_create", "keep_tables=[]")

    host_run_dir = os.path.join(p["backup_host_dir"], run_id)
    if not os.path.isdir(host_run_dir):
        _fail_coded(module, "SA-SNCL-11", "Run directory does not exist", "Run preflight first", "missing_dir=%s" % host_run_dir)

    def _run_drop_create():
        attempt = int(p.get("attempt") or 1)
        if not module.check_mode:
            # FIRST delete own marker before any check
            attempt = max(attempt, _begin_stage_attempt(host_run_dir, "drop_create"))

        pref_m = _validate_required_marker(module, host_run_dir, run_id, "preflight", "drop_create", code="SA-SNCL-11")
        saved_keep_tables = _read_preflight_keep_tables(host_run_dir, pref_m)
        if not saved_keep_tables:
            _fail_coded(
                module,
                "SA-SNCL-03",
                "Preflight saved keep-table list is missing - refusing DROP DATABASE",
                "Rerun stage 01 preflight before dropping DEV",
                "stage=drop_create saved_keep_tables=[]",
                log_ref=host_run_dir,
            )
        saved_set = set(saved_keep_tables)
        cfg_set = set(configured_tables)
        if cfg_set != saved_set:
            _fail_coded(
                module,
                "SA-SNCL-03",
                "Current keep-table settings differ from the keep-table list saved at preflight - refusing DROP DATABASE",
                "Do not change snclone_keep_tables or snclone_saml_import_table mid-run; start a fresh run_id",
                "stage=drop_create missing_vs_preflight=%s extra_vs_preflight=%s"
                % (",".join(sorted(saved_set - cfg_set)[:10]), ",".join(sorted(cfg_set - saved_set)[:10])),
                log_ref=host_run_dir,
            )

        # Validate prod_dump marker and require its dump file is present in outputs & SHA-256 re-verified
        prod_raw = _validate_required_marker(module, host_run_dir, run_id, "prod_dump", "drop_create", code="SA-SNCL-04")
        dump_fname = os.path.basename(str(prod_raw.get("dump_filename") or "").strip())
        if not dump_fname:
            _fail_coded(module, "SA-SNCL-04", "PROD dump marker missing dump_filename - refusing DROP DATABASE", "Rerun stage 02", "stage=drop_create dump_filename=empty", log_ref=host_run_dir)
        prod_m = _validate_required_marker(
            module, host_run_dir, run_id, "prod_dump", "drop_create", code="SA-SNCL-04", required_outputs=[dump_fname]
        )
        if str((prod_m.get("outputs") or {}).get(dump_fname) or "").lower() != str(prod_m.get("sha256") or "").lower():
            _fail_coded(
                module,
                "SA-SNCL-04",
                "PROD dump sha256 metadata disagrees with outputs map - refusing DROP DATABASE",
                "Rerun stage 02 before dropping DEV",
                "stage=drop_create dump_filename=%s" % dump_fname,
                log_ref=host_run_dir,
            )

        # Require EVERY expected DEV export file present in outputs with saved sha256 re-verified on disk
        required_dev_outputs = [os.path.join("dev_exports", "dev_%s.sql" % t) for t in saved_keep_tables]
        exp_m = _validate_required_marker(
            module, host_run_dir, run_id, "dev_export", "drop_create", code="SA-SNCL-03", required_outputs=required_dev_outputs
        )

        # Exported schema and keep-table set MUST equal the preflight-saved list (exact case)
        if str(exp_m.get("dev_db") or "") != dev_db:
            _fail_coded(
                module,
                "SA-SNCL-03",
                "DEV export schema does not match target DEV database",
                "Refusing to drop DEV; check snclone_dev_db and run_id",
                "stage=drop_create export_db=%s target_db=%s" % (exp_m.get("dev_db"), dev_db),
                log_ref=host_run_dir,
            )
        exp_tables = exp_m.get("tables") or {}
        exp_set = set(exp_tables.keys())
        if exp_set != saved_set or set(exp_m.get("table_order") or []) != saved_set:
            missing_in_exp = sorted(saved_set - exp_set)
            extra_in_exp = sorted(exp_set - saved_set)
            _fail_coded(
                module,
                "SA-SNCL-03",
                "DEV export keep-table set does not equal preflight keep-table list - refusing DROP DATABASE",
                "Verify snclone_keep_tables and start a fresh run_id before dropping DEV",
                "stage=drop_create missing=%s extra=%s" % (",".join(missing_in_exp[:10]), ",".join(extra_in_exp[:10])),
                log_ref=host_run_dir,
            )
        exp_outputs = exp_m.get("outputs") or {}
        for tbl in saved_keep_tables:
            rel = os.path.join("dev_exports", "dev_%s.sql" % tbl)
            tinfo = exp_tables.get(tbl) or {}
            if tinfo.get("file") != rel or str(tinfo.get("sha256") or "").lower() != str(exp_outputs.get(rel) or "").lower():
                _fail_coded(
                    module,
                    "SA-SNCL-03",
                    "DEV export manifest entry for %s disagrees with verified outputs - refusing DROP DATABASE" % tbl,
                    "Inspect dev_export marker and start a fresh run_id",
                    "stage=drop_create table=%s" % tbl,
                    log_ref=host_run_dir,
                )
        prop_meta = exp_m.get("property_updates") or {}
        if prop_meta.get("configured"):
            prop_path = os.path.join(host_run_dir, os.path.basename(prop_meta.get("file", "dev_sys_prop_updates.sql")))
            if not os.path.isfile(prop_path):
                _fail_coded(module, "SA-SNCL-13", "Property updates SQL file missing before DROP", "Start a fresh run_id", "stage=drop_create missing=dev_sys_prop_updates.sql", log_ref=host_run_dir)
            p_sha, p_sz = _sha256_file(prop_path)
            if p_sz <= 0 or p_sha != str(prop_meta.get("sha256") or ""):
                _fail_coded(module, "SA-SNCL-13", "Property updates SQL SHA-256 mismatch before DROP", "Start a fresh run_id", "stage=drop_create prop_sha_mismatch=true", log_ref=host_run_dir)

        prod_ev = validate_prod_dump_data_evidence(prod_m)
        if not prod_ev["ok"]:
            _fail_coded(
                module,
                "SA-SNCL-04",
                "PROD dump marker failed table-count or row-data evidence validation - refusing DROP DATABASE",
                "Rerun stage 02 (PROD dump) so complete INSERT-per-non-empty-table data evidence is recorded before dropping DEV",
                "stage=drop_create %s" % "; ".join(prod_ev["reasons"][:4]),
                log_ref=host_run_dir,
            )

        client = _make_client(p, timeout=p["command_timeout"])
        insp = client.inspect_container()
        if not insp["running"]:
            _fail_coded(module, "SA-SNCL-02", "DEV container is not running", "Start DEV container", "stage=drop_create state=%s" % insp["state"])
        ok_bins, _bins, bin_err = client.detect_binaries()
        if not ok_bins:
            _fail_coded(module, "SA-SNCL-23", "MariaDB client missing in DEV container", "Check DEV container", "stage=drop_create %s" % bin_err)

        sc = exp_m.get("show_create_database") or {}
        create_sql = build_create_database_sql(dev_db, sc.get("charset", "utf8mb4"), sc.get("collation", ""))

        try:
            with client:
                _enforce_dev_identity(module, host_run_dir, run_id, "drop_create", client, p, insp, dev_db)

                # Right before DROP, verify live DEV keep-table counts + sys_id hashes equal the sealed export
                live_tables = {}
                for tbl in saved_keep_tables:
                    live_tables[tbl] = _get_table_fingerprint(client, dev_db, tbl, run_dir=host_run_dir, stage="drop_create")
                live_cmp = compare_table_fingerprints(exp_tables, live_tables)
                if not live_cmp["ok"]:
                    first = live_cmp["mismatches"][0]
                    _fail_coded(
                        module,
                        "SA-SNCL-03",
                        "Live DEV keep-table rows changed since stage 05 export - refusing DROP DATABASE",
                        "Confirm DEV ServiceNow writers are stopped and start a new run_id to capture current DEV rows",
                        "stage=drop_create mismatches=%d first_table=%s reason=%s"
                        % (len(live_cmp["mismatches"]), first["table"], first["reason"]),
                        log_ref=host_run_dir,
                    )

                if module.check_mode:
                    module.exit_json(
                        changed=False,
                        check_mode=True,
                        drop_sql="DROP DATABASE `%s`" % dev_db,
                        create_sql=create_sql,
                        verified_keep_tables=len(live_tables),
                        msg="CHECK MODE: target identity, preflight keep-table set, all export hashes, and live DEV keep-table fingerprints verified; would run DROP DATABASE `%s` and %s"
                        % (dev_db, create_sql),
                    )

                sentinel_path = os.path.join(host_run_dir, ".drop_started")
                if not os.path.exists(sentinel_path):
                    fd_s = _open_secure_excl(sentinel_path, mode=0o600)
                    with os.fdopen(fd_s, "w", encoding="utf-8") as fh_s:
                        fh_s.write("%s\n" % _iso_now_berlin())
                        fh_s.flush()
                        os.fsync(fh_s.fileno())

                rc_drop, _od, err_drop = client.query("DROP DATABASE `%s`;" % dev_db)
                if rc_drop != 0:
                    log_path = _write_stage_error_log(host_run_dir, "drop_create", err_drop, secrets=client.secrets)
                    _fail_coded(
                        module,
                        "SA-SNCL-04",
                        "DROP DATABASE failed on DEV",
                        "Inspect 0600 error log, DEV MariaDB permissions, and active sessions",
                        _safe_cause("drop_create", rc=rc_drop, stderr_text=err_drop),
                        log_ref=log_path or host_run_dir,
                        secrets=client.secrets,
                    )
                rc_cr, _oc, err_cr = client.query(create_sql + ";")
                if rc_cr != 0:
                    log_path = _write_stage_error_log(host_run_dir, "drop_create", err_cr, secrets=client.secrets)
                    _fail_coded(
                        module,
                        "SA-SNCL-04",
                        "CREATE DATABASE failed on DEV",
                        "Recreate DEV schema manually or restore pre-restore snapshot",
                        _safe_cause("drop_create", rc=rc_cr, stderr_text=err_cr),
                        log_ref=log_path or host_run_dir,
                        secrets=client.secrets,
                    )
                rc_chk, out_chk, _ = client.query(
                    "SELECT COUNT(*) FROM information_schema.tables WHERE BINARY table_schema = %s AND table_type = 'BASE TABLE';"
                    % sql_string_literal(dev_db)
                )
                tbl_cnt = int((out_chk.strip().splitlines() or ["-1"])[0]) if rc_chk == 0 else -1
                if tbl_cnt != 0:
                    _fail_coded(
                        module,
                        "SA-SNCL-04",
                        "Recreated DEV database is not empty",
                        "Inspect DEV database state before restoring PROD",
                        "stage=drop_create table_count=%d" % tbl_cnt,
                        log_ref=host_run_dir,
                    )
        except Exception as exc:
            log_path = _write_stage_error_log(host_run_dir, "drop_create", str(exc), secrets=client.secrets)
            _fail_coded(
                module,
                "SA-SNCL-04",
                "Drop/create DEV database failed",
                "Check 0600 error log and DEV MariaDB logs",
                "stage=drop_create error=%s" % type(exc).__name__,
                log_ref=log_path or host_run_dir,
                secrets=client.secrets,
            )

        marker = _build_marker(
            run_id,
            "drop_create",
            attempt=attempt,
            outputs={},
            extra={
                "dev_db": dev_db,
                "charset": sc.get("charset", "utf8mb4"),
                "collation": sc.get("collation", ""),
                "create_sql": create_sql,
                "summary": "Dropped and recreated empty %s (charset=%s)" % (dev_db, sc.get("charset", "utf8mb4")),
            },
        )
        _atomic_write_json(os.path.join(host_run_dir, STAGE_MARKERS["drop_create"]), marker, mode=0o600)
        module.exit_json(changed=True, dev_db=dev_db, create_sql=create_sql, attempt=attempt)

    if module.check_mode:
        _run_drop_create()
    else:
        try:
            with _RunLock(host_run_dir, run_id, "drop_create"):
                _run_drop_create()
        except RunLockBusyError as exc:
            _fail_lock_busy(module, run_id, "drop_create", exc, host_run_dir)


def _action_restore_prod(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    ok_d, dev_db = validate_identifier(p["db_name"], "snclone_dev_db")
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Provide valid snclone_run_id", run_id)
    if not ok_d:
        _fail_coded(module, "SA-SNCL-07", "Invalid DEV database name", "Check snclone_dev_db", dev_db)

    host_run_dir = os.path.join(p["backup_host_dir"], run_id)
    if not os.path.isdir(host_run_dir):
        _fail_coded(module, "SA-SNCL-11", "Run directory does not exist", "Run preflight first", "missing_dir=%s" % host_run_dir)

    def _run_restore_prod():
        attempt = int(p.get("attempt") or 1)
        if not module.check_mode:
            # FIRST delete own marker BEFORE predecessor, checksum, gzip/data, container, or identity checks!
            attempt = max(attempt, _begin_stage_attempt(host_run_dir, "restore_prod"))

        _validate_required_marker(module, host_run_dir, run_id, "preflight", "restore_prod", code="SA-SNCL-11")
        prod_raw = _validate_required_marker(module, host_run_dir, run_id, "prod_dump", "restore_prod", code="SA-SNCL-04")
        dump_fname = os.path.basename(str(prod_raw.get("dump_filename") or "").strip())
        if not dump_fname:
            _fail_coded(module, "SA-SNCL-04", "PROD dump file missing from marker", "Rerun stage 02", "stage=restore_prod dump_filename=empty")
        prod_m = _validate_required_marker(
            module, host_run_dir, run_id, "prod_dump", "restore_prod", code="SA-SNCL-04", required_outputs=[dump_fname]
        )
        _validate_required_marker(module, host_run_dir, run_id, "drop_create", "restore_prod", code="SA-SNCL-11")

        host_dump = os.path.join(host_run_dir, dump_fname)
        if not os.path.isfile(host_dump):
            _fail_coded(module, "SA-SNCL-04", "PROD dump file missing", "Rerun stage 02", "stage=restore_prod missing=%s" % host_dump)

        prod_ev = validate_prod_dump_data_evidence(prod_m)
        if not prod_ev["ok"]:
            _fail_coded(
                module,
                "SA-SNCL-04",
                "PROD dump marker failed table-count or row-data evidence validation - refusing restore",
                "Rerun stage 02 so complete INSERT-per-non-empty-table data evidence is recorded",
                "stage=restore_prod %s" % "; ".join(prod_ev["reasons"][:4]),
                log_ref=host_run_dir,
            )
        expected_tables = prod_ev["expected_tables"]
        non_empty_prod_tables = prod_ev["non_empty_prod_tables"]

        client = _make_client(p, timeout=p["command_timeout"])
        insp = client.inspect_container()
        if not insp["running"]:
            _fail_coded(module, "SA-SNCL-02", "DEV container is not running", "Start DEV container", "stage=restore_prod state=%s" % insp["state"])
        ok_bins, _bins, bin_err = client.detect_binaries()
        if not ok_bins:
            _fail_coded(module, "SA-SNCL-23", "MariaDB client missing in DEV container", "Check DEV container", "stage=restore_prod %s" % bin_err)

        try:
            # Open host_dump ONCE, hash + validate gzip/CREATE TABLE/INSERT INTO on this handle, rewind, and stream THAT handle!
            with open(host_dump, "rb") as dump_fh:
                sha, sz = _sha256_fh(dump_fh)
                if sz <= 0 or sha != prod_m.get("sha256"):
                    _fail_coded(
                        module,
                        "SA-SNCL-04",
                        "PROD dump SHA-256 mismatch - refusing restore",
                        "Dump file is corrupt or truncated; rerun stage 02 and stage 07 before restoring",
                        "stage=restore_prod expected=%s actual=%s size=%d" % (prod_m.get("sha256"), sha, sz),
                        log_ref=host_run_dir,
                    )
                ginfo = _inspect_gzip_sql_fh(dump_fh)
                insert_set = set(ginfo.get("insert_tables") or [])
                missing_data = [t for t in non_empty_prod_tables if t not in insert_set]
                if not ginfo["ok"] or ginfo["create_table_count"] != expected_tables or missing_data:
                    _fail_coded(
                        module,
                        "SA-SNCL-04",
                        "PROD dump failed gzip, table-count, or row-data verification - refusing restore",
                        "Dump archive is corrupt, truncated, or schema-only (missing INSERT INTO for non-empty PROD tables); rerun stage 02",
                        "stage=restore_prod error=%s dumped_tables=%d expected_tables=%d missing_data_tables=%d first_missing=%s"
                        % (
                            ginfo["error"] or ("missing_insert_data" if missing_data else ""),
                            ginfo["create_table_count"],
                            expected_tables,
                            len(missing_data),
                            ",".join(missing_data[:5]) or "none",
                        ),
                        log_ref=host_run_dir,
                    )

                with client:
                    _enforce_dev_identity(module, host_run_dir, run_id, "restore_prod", client, p, insp, dev_db)

                    if module.check_mode:
                        module.exit_json(
                            changed=False,
                            check_mode=True,
                            dump_filename=dump_fname,
                            sha256=sha,
                            expected_tables=expected_tables,
                            msg="CHECK MODE: verified DEV identity, row data, and %s (sha256=%s); would stream directly to podman exec -i %s %s"
                            % (host_dump, sha[:12], p["container"], dev_db),
                        )

                    dump_fh.seek(0)
                    rc, _out, err = client.stream_fh_to_client(
                        dev_db,
                        dump_fh,
                        is_gzip=True,
                        timeout=p["command_timeout"],
                    )
                    if rc != 0:
                        log_path = _write_stage_error_log(host_run_dir, "restore_prod", err, secrets=client.secrets)
                        _fail_coded(
                            module,
                            "SA-SNCL-04",
                            "Base load is partial - hold DEV and seek approval for a clean reload or rollback",
                            "Recreate empty DEV (stage 07) and retry stage 08, or restore the pre-restore snapshot",
                            _safe_cause("restore_prod", rc=rc, stderr_text=err),
                            log_ref=log_path or host_run_dir,
                            secrets=client.secrets,
                        )

                    rc_cnt, out_cnt, err_cnt = client.query(
                        "SELECT COUNT(*) FROM information_schema.tables WHERE BINARY table_schema = %s AND table_type = 'BASE TABLE';"
                        % sql_string_literal(dev_db)
                    )
                    if rc_cnt != 0:
                        log_path = _write_stage_error_log(host_run_dir, "restore_prod", err_cnt, secrets=client.secrets)
                        _fail_coded(
                            module,
                            "SA-SNCL-04",
                            "Failed to verify restored table count",
                            "Inspect 0600 error log and DEV MariaDB",
                            _safe_cause("restore_prod", rc=rc_cnt, stderr_text=err_cnt),
                            log_ref=log_path or host_run_dir,
                            secrets=client.secrets,
                        )
                    restored_tables = int((out_cnt.strip().splitlines() or ["0"])[0])
                    if restored_tables <= 0 or restored_tables != expected_tables:
                        _fail_coded(
                            module,
                            "SA-SNCL-04",
                            "Restored table count does not match PROD schema count",
                            "Hold DEV; recreate empty DEV and reload, or restore pre-restore snapshot",
                            "stage=restore_prod restored_tables=%d expected_prod_tables=%d" % (restored_tables, expected_tables),
                            log_ref=host_run_dir,
                        )
                    if non_empty_prod_tables:
                        restored_non_empty = set(
                            _query_non_empty_tables(client, dev_db, non_empty_prod_tables, run_dir=host_run_dir, stage="restore_prod")
                        )
                        empty_after_restore = [t for t in non_empty_prod_tables if t not in restored_non_empty]
                        if empty_after_restore:
                            _fail_coded(
                                module,
                                "SA-SNCL-04",
                                "Restored DEV tables are missing row data present in PROD",
                                "Hold DEV; recreate empty DEV and reload, or restore pre-restore snapshot",
                                "stage=restore_prod empty_after_restore=%d first=%s" % (len(empty_after_restore), ",".join(empty_after_restore[:5])),
                                log_ref=host_run_dir,
                            )
        except Exception as exc:
            log_path = _write_stage_error_log(host_run_dir, "restore_prod", str(exc), secrets=client.secrets)
            _fail_coded(
                module,
                "SA-SNCL-04",
                "PROD restore into DEV failed",
                "Hold DEV and inspect 0600 error log",
                "stage=restore_prod error=%s" % type(exc).__name__,
                log_ref=log_path or host_run_dir,
                secrets=client.secrets,
            )

        marker = _build_marker(
            run_id,
            "restore_prod",
            attempt=attempt,
            outputs={},
            extra={
                "dev_db": dev_db,
                "dump_filename": dump_fname,
                "sha256": sha,
                "restored_table_count": restored_tables,
                "expected_table_count": expected_tables,
                "verified_non_empty_tables": len(non_empty_prod_tables),
                "summary": "Restored %s (%d/%d base tables, %d non-empty tables verified, sha256=%s)"
                % (dump_fname, restored_tables, expected_tables, len(non_empty_prod_tables), sha[:12]),
            },
        )
        _atomic_write_json(os.path.join(host_run_dir, STAGE_MARKERS["restore_prod"]), marker, mode=0o600)
        module.exit_json(changed=True, restored_table_count=restored_tables, expected_table_count=expected_tables, sha256=sha, attempt=attempt)

    if module.check_mode:
        _run_restore_prod()
    else:
        try:
            with _RunLock(host_run_dir, run_id, "restore_prod"):
                _run_restore_prod()
        except RunLockBusyError as exc:
            _fail_lock_busy(module, run_id, "restore_prod", exc, host_run_dir)


def _action_reimport_dev(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    ok_d, dev_db = validate_identifier(p["db_name"], "snclone_dev_db")
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Provide valid snclone_run_id", run_id)
    if not ok_d:
        _fail_coded(module, "SA-SNCL-07", "Invalid DEV database name", "Check snclone_dev_db", dev_db)

    host_run_dir = os.path.join(p["backup_host_dir"], run_id)
    if not os.path.isdir(host_run_dir):
        _fail_coded(module, "SA-SNCL-11", "Run directory does not exist", "Run preflight first", "missing_dir=%s" % host_run_dir)

    def _run_reimport_dev():
        attempt = int(p.get("attempt") or 1)
        if not module.check_mode:
            # FIRST delete own marker before any checks
            attempt = max(attempt, _begin_stage_attempt(host_run_dir, "reimport_dev"))

        pref_m = _validate_required_marker(module, host_run_dir, run_id, "preflight", "reimport_dev", code="SA-SNCL-11")
        saved_keep = _read_preflight_keep_tables(host_run_dir, pref_m)
        req_outputs = [os.path.join("dev_exports", "dev_%s.sql" % t) for t in saved_keep] if saved_keep else None
        exp_m = _validate_required_marker(
            module, host_run_dir, run_id, "dev_export", "reimport_dev", code="SA-SNCL-03", required_outputs=req_outputs
        )
        _validate_required_marker(module, host_run_dir, run_id, "restore_prod", "reimport_dev", code="SA-SNCL-11")

        table_order = list(exp_m.get("table_order") or [])
        exp_tables = exp_m.get("tables") or {}
        if not table_order or (saved_keep and set(table_order) != set(saved_keep)):
            _fail_coded(module, "SA-SNCL-03", "DEV export marker keep-table list does not match preflight", "Inspect dev_export marker", "stage=reimport_dev table_order_mismatch=true")

        client = _make_client(p, timeout=p["command_timeout"])
        insp = client.inspect_container()
        if not insp["running"]:
            _fail_coded(module, "SA-SNCL-02", "DEV container is not running", "Start DEV container", "stage=reimport_dev state=%s" % insp["state"])
        ok_bins, _bins, bin_err = client.detect_binaries()
        if not ok_bins:
            _fail_coded(module, "SA-SNCL-23", "MariaDB client missing in DEV container", "Check DEV container", "stage=reimport_dev %s" % bin_err)

        actual_tables = {}
        try:
            with client:
                _enforce_dev_identity(module, host_run_dir, run_id, "reimport_dev", client, p, insp, dev_db)

                if module.check_mode:
                    module.exit_json(
                        changed=False,
                        check_mode=True,
                        table_count=len(table_order),
                        msg="CHECK MODE: verified DEV identity and %d DEV export file hashes; would stream each to podman exec -i and verify COUNT(*) + sys_id sha256"
                        % len(table_order),
                    )

                for tbl in table_order:
                    info = exp_tables.get(tbl) or {}
                    host_file = os.path.join(host_run_dir, info.get("file", ""))
                    if not os.path.isfile(host_file):
                        _fail_coded(module, "SA-SNCL-03", "DEV export file missing (%s)" % tbl, "Hold DEV and verify backup directory", "stage=reimport_dev table=%s missing=true" % tbl)
                    with open(host_file, "rb") as tfh:
                        sha, sz = _sha256_fh(tfh)
                        if sz <= 0 or sha != info.get("sha256"):
                            _fail_coded(
                                module,
                                "SA-SNCL-03",
                                "DEV export SHA-256 mismatch (%s)" % tbl,
                                "Hold DEV; export file is damaged",
                                "stage=reimport_dev table=%s expected=%s actual=%s" % (tbl, info.get("sha256"), sha),
                                log_ref=host_run_dir,
                            )
                        tfh.seek(0)
                        rc_i, _oi, err_i = client.stream_fh_to_client(
                            dev_db,
                            tfh,
                            is_gzip=False,
                            timeout=p["command_timeout"],
                        )
                        if rc_i != 0:
                            log_path = _write_stage_error_log(host_run_dir, "reimport_dev", err_i, secrets=client.secrets)
                            _fail_coded(
                                module,
                                "SA-SNCL-05",
                                "DEV table re-import failed for %s" % tbl,
                                "Keep DEV stopped, inspect the 0600 error log, and restore from the post-restore snapshot before retrying",
                                _safe_cause("reimport_dev", rc=rc_i, stderr_text=err_i, table=tbl),
                                log_ref=log_path or host_run_dir,
                                secrets=client.secrets,
                            )

                for tbl in table_order:
                    actual_tables[tbl] = _get_table_fingerprint(client, dev_db, tbl, run_dir=host_run_dir, stage="reimport_dev")
        except Exception as exc:
            log_path = _write_stage_error_log(host_run_dir, "reimport_dev", str(exc), secrets=client.secrets)
            _fail_coded(
                module,
                "SA-SNCL-05",
                "DEV re-import or verification error",
                "Keep DEV stopped and inspect 0600 error log",
                "stage=reimport_dev error=%s" % type(exc).__name__,
                log_ref=log_path or host_run_dir,
                secrets=client.secrets,
            )

        cmp_res = compare_table_fingerprints(exp_tables, actual_tables)
        if not cmp_res["ok"]:
            first = cmp_res["mismatches"][0]
            _fail_coded(
                module,
                "SA-SNCL-05",
                "DEV row identity differs after re-import",
                "Keep the app stopped and check the sealed DEV export",
                "stage=reimport_dev mismatches=%d table=%s detail=%s" % (len(cmp_res["mismatches"]), first["table"], first["reason"]),
                log_ref=host_run_dir,
            )

        marker = _build_marker(
            run_id,
            "reimport_dev",
            attempt=attempt,
            outputs={},
            extra={
                "dev_db": dev_db,
                "verified_tables": cmp_res["checked"],
                "total_rows": sum(v["row_count"] for v in actual_tables.values()),
                "summary": "Re-imported and verified %d keep tables (%d rows; COUNT(*) and sys_id SHA-256 match)"
                % (cmp_res["checked"], sum(v["row_count"] for v in actual_tables.values())),
            },
        )
        _atomic_write_json(os.path.join(host_run_dir, STAGE_MARKERS["reimport_dev"]), marker, mode=0o600)
        module.exit_json(changed=True, verified_tables=cmp_res["checked"], total_rows=marker["total_rows"], attempt=attempt)

    if module.check_mode:
        _run_reimport_dev()
    else:
        try:
            with _RunLock(host_run_dir, run_id, "reimport_dev"):
                _run_reimport_dev()
        except RunLockBusyError as exc:
            _fail_lock_busy(module, run_id, "reimport_dev", exc, host_run_dir)


def _action_apply_props(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    ok_d, dev_db = validate_identifier(p["db_name"], "snclone_dev_db")
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Provide valid snclone_run_id", run_id)
    if not ok_d:
        _fail_coded(module, "SA-SNCL-07", "Invalid DEV database name", "Check snclone_dev_db", dev_db)

    host_run_dir = os.path.join(p["backup_host_dir"], run_id)
    if not os.path.isdir(host_run_dir):
        _fail_coded(module, "SA-SNCL-11", "Run directory does not exist", "Run preflight first", "missing_dir=%s" % host_run_dir)

    def _run_apply_props():
        attempt = int(p.get("attempt") or 1)
        if not module.check_mode:
            # FIRST delete own marker before any checks
            attempt = max(attempt, _begin_stage_attempt(host_run_dir, "apply_props"))

        _validate_required_marker(module, host_run_dir, run_id, "preflight", "apply_props", code="SA-SNCL-11")
        exp_m = _validate_required_marker(module, host_run_dir, run_id, "dev_export", "apply_props", code="SA-SNCL-03")
        _validate_required_marker(module, host_run_dir, run_id, "reimport_dev", "apply_props", code="SA-SNCL-11")
        prop_meta = exp_m.get("property_updates") or {}

        if not prop_meta.get("configured"):
            skip_msg = (
                "No property update script configured (skipped) - run site sys_properties updates manually "
                "inside the DEV container after stage 10 if required"
            )
            if not module.check_mode:
                marker = _build_marker(
                    run_id,
                    "apply_props",
                    attempt=attempt,
                    outputs={},
                    extra={
                        "skipped": True,
                        "line_count": 0,
                        "property_names": [],
                        "summary": skip_msg,
                    },
                )
                _atomic_write_json(os.path.join(host_run_dir, STAGE_MARKERS["apply_props"]), marker, mode=0o600)
            module.exit_json(changed=False, skipped=True, line_count=0, property_names=[], msg=skip_msg)

        rel_file = os.path.basename(prop_meta.get("file", "dev_sys_prop_updates.sql"))
        host_file = os.path.join(host_run_dir, rel_file)

        if not os.path.isfile(host_file):
            _fail_coded(module, "SA-SNCL-13", "Property statements file missing", "Check backup directory and run state", "stage=apply_props missing=%s" % rel_file, log_ref=host_run_dir)

        with open(host_file, "rb") as pfh:
            raw_bytes = pfh.read()
        sha = hashlib.sha256(raw_bytes).hexdigest()
        if sha != prop_meta.get("sha256"):
            _fail_coded(
                module,
                "SA-SNCL-13",
                "Property statements file SHA-256 changed since stage 05",
                "Refusing to apply modified SQL file; inspect backup dir",
                "stage=apply_props expected=%s actual=%s" % (prop_meta.get("sha256"), sha),
                log_ref=host_run_dir,
            )
        sql_text = raw_bytes.decode("utf-8", "replace")
        analysis = analyze_property_script_sql(sql_text)
        if not analysis["ok"]:
            _fail_coded(
                module,
                "SA-SNCL-13",
                "Property statements file contains disallowed SQL, client commands, or backslashes",
                "Only single-line UPDATE sys_properties SET value = '...' WHERE name = '...' (or sys_id = '<32 hex>'); and '--' comments with no backslashes are allowed (apply backslash values by hand)",
                "stage=apply_props %s" % analysis["error"],
                log_ref=host_run_dir,
            )

        client = _make_client(p, timeout=p["command_timeout"])
        insp = client.inspect_container()
        if not insp["running"]:
            _fail_coded(module, "SA-SNCL-02", "DEV container is not running", "Start DEV container", "stage=apply_props state=%s" % insp["state"])
        ok_bins, _bins, bin_err = client.detect_binaries()
        if not ok_bins:
            _fail_coded(module, "SA-SNCL-23", "MariaDB client missing in DEV container", "Check DEV container", "stage=apply_props %s" % bin_err)

        file_removed = False
        try:
            with client:
                _enforce_dev_identity(module, host_run_dir, run_id, "apply_props", client, p, insp, dev_db)

                if module.check_mode:
                    module.exit_json(
                        changed=False,
                        check_mode=True,
                        line_count=analysis["line_count"],
                        statement_count=analysis["statement_count"],
                        property_names=analysis["property_names"],
                        sha256=sha,
                        msg="CHECK MODE: verified DEV identity and %d line(s) (%d strict UPDATEs touching %d property name(s))"
                        % (analysis["line_count"], analysis["statement_count"], len(analysis["property_names"])),
                    )

                rc_a, _oa, err_a = client.stream_fh_to_client(
                    dev_db,
                    io.BytesIO(raw_bytes),
                    is_gzip=False,
                    timeout=600,
                )
                if rc_a != 0:
                    log_path = _write_stage_error_log(host_run_dir, "apply_props", err_a, secrets=client.secrets)
                    _fail_coded(
                        module,
                        "SA-SNCL-13",
                        "Applying property update statements failed",
                        "Inspect the 0600 error log on the DEV host (values never printed in AAP output)",
                        _safe_cause("apply_props", rc=rc_a, stderr_text=err_a, table="sys_properties"),
                        log_ref=log_path or host_run_dir,
                        secrets=client.secrets,
                    )

                try:
                    os.unlink(host_file)
                    file_removed = True
                except OSError as exc:
                    try:
                        os.chmod(host_file, 0o600)
                    except OSError:
                        pass
                    _fail_coded(
                        module,
                        "SA-SNCL-13",
                        "Property updates applied, but failed to remove temporary property SQL file",
                        "Remove dev_sys_prop_updates.sql manually and verify backup dir permissions",
                        "stage=apply_props unlink_errno=%s" % exc.errno,
                        log_ref=host_run_dir,
                    )
        except Exception as exc:
            log_path = _write_stage_error_log(host_run_dir, "apply_props", str(exc), secrets=client.secrets)
            _fail_coded(
                module,
                "SA-SNCL-13",
                "Property statements execution error",
                "Inspect 0600 error log and DEV MariaDB logs",
                "stage=apply_props error=%s" % type(exc).__name__,
                log_ref=log_path or host_run_dir,
                secrets=client.secrets,
            )

        marker = _build_marker(
            run_id,
            "apply_props",
            attempt=attempt,
            outputs={},
            extra={
                "skipped": False,
                "sha256": sha,
                "file_removed": file_removed,
                "line_count": analysis["line_count"],
                "statement_count": analysis["statement_count"],
                "property_names": analysis["property_names"],
                "summary": "Applied %d lines (%d UPDATEs touching %d property name(s), sha256=%s, file_removed=%s)"
                % (analysis["line_count"], analysis["statement_count"], len(analysis["property_names"]), sha[:12], file_removed),
            },
        )
        _atomic_write_json(os.path.join(host_run_dir, STAGE_MARKERS["apply_props"]), marker, mode=0o600)
        module.exit_json(
            changed=True,
            skipped=False,
            sha256=sha,
            file_removed=file_removed,
            line_count=analysis["line_count"],
            statement_count=analysis["statement_count"],
            property_names=analysis["property_names"],
            attempt=attempt,
        )

    if module.check_mode:
        _run_apply_props()
    else:
        try:
            with _RunLock(host_run_dir, run_id, "apply_props"):
                _run_apply_props()
        except RunLockBusyError as exc:
            _fail_lock_busy(module, run_id, "apply_props", exc, host_run_dir)


def _action_resets(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    ok_d, dev_db = validate_identifier(p["db_name"], "snclone_dev_db")
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Provide valid snclone_run_id", run_id)
    if not ok_d:
        _fail_coded(module, "SA-SNCL-07", "Invalid DEV database name", "Check snclone_dev_db", dev_db)

    host_run_dir = os.path.join(p["backup_host_dir"], run_id)
    if not os.path.isdir(host_run_dir):
        _fail_coded(module, "SA-SNCL-11", "Run directory does not exist", "Run preflight first", "missing_dir=%s" % host_run_dir)

    def _run_resets():
        attempt = int(p.get("attempt") or 1)
        if not module.check_mode:
            attempt = max(attempt, _begin_stage_attempt(host_run_dir, "resets"))

        _validate_required_marker(module, host_run_dir, run_id, "preflight", "resets", code="SA-SNCL-11")
        exp_m = _validate_required_marker(module, host_run_dir, run_id, "dev_export", "resets", code="SA-SNCL-03")
        _validate_required_marker(module, host_run_dir, run_id, "apply_props", "resets", code="SA-SNCL-11")

        raw_resets = p["runtime_reset_tables"] if p["runtime_reset_tables"] else list(RUNTIME_RESET_TABLES)
        rchk = validate_reset_tables(raw_resets, keep_tables=exp_m.get("table_order") or p.get("keep_tables"))
        if not rchk["ok"]:
            _fail_coded(
                module,
                "SA-SNCL-14",
                "Refusing runtime reset: invalid or keep-table-overlapping reset list",
                "snclone_runtime_reset_tables must be exactly sys_ha_database, sys_cluster_state, sys_status",
                "stage=resets %s" % rchk["error"],
                log_ref=host_run_dir,
            )
        reset_tables = rchk["tables"]

        mail_props = list(p["email_disable_properties"] or list(EMAIL_DISABLE_PROPERTIES))
        client = _make_client(p, timeout=120)
        insp = client.inspect_container()
        if not insp["running"]:
            _fail_coded(module, "SA-SNCL-02", "DEV container is not running", "Start DEV container", "stage=resets state=%s" % insp["state"])
        ok_bins, _bins, bin_err = client.detect_binaries()
        if not ok_bins:
            _fail_coded(module, "SA-SNCL-23", "MariaDB client missing in DEV container", "Check DEV container", "stage=resets %s" % bin_err)

        in_mail = ",".join(sql_string_literal(m) for m in mail_props)
        post_counts = {}
        mail_state = {}

        try:
            with client:
                _enforce_dev_identity(module, host_run_dir, run_id, "resets", client, p, insp, dev_db)

                rc_mc, out_mc, err_mc = client.query(
                    "SELECT COUNT(*) FROM `%s`.`sys_properties` WHERE name IN (%s);" % (dev_db, in_mail)
                )
                if rc_mc != 0:
                    log_path = _write_stage_error_log(host_run_dir, "resets", err_mc, secrets=client.secrets)
                    _fail_coded(
                        module,
                        "SA-SNCL-15",
                        "Failed to query email properties",
                        "Check DEV sys_properties and 0600 error log",
                        _safe_cause("resets", rc=rc_mc, stderr_text=err_mc, table="sys_properties"),
                        log_ref=log_path or host_run_dir,
                        secrets=client.secrets,
                    )
                mail_count = int((out_mc.strip().splitlines() or ["0"])[0])
                if mail_count != len(mail_props):
                    _fail_coded(
                        module,
                        "SA-SNCL-15",
                        "Expected exactly %d email properties in sys_properties (found %d)" % (len(mail_props), mail_count),
                        "Keep DEV stopped and verify glide.email.read.active and glide.email.smtp.active rows exist once each",
                        "stage=resets table=sys_properties expected=%d actual=%d" % (len(mail_props), mail_count),
                        log_ref=host_run_dir,
                    )

                if module.check_mode:
                    pre_counts = {}
                    for tbl in reset_tables:
                        rc_p, out_p, _ = client.query("SELECT COUNT(*) FROM `%s`.`%s`;" % (dev_db, tbl))
                        pre_counts[tbl] = int((out_p.strip().splitlines() or ["-1"])[0]) if rc_p == 0 else -1
                    module.exit_json(
                        changed=False,
                        check_mode=True,
                        pre_counts=pre_counts,
                        mail_rows_found=mail_count,
                        msg="CHECK MODE: verified DEV identity; would TRUNCATE %s and set %s='false' (%d rows found)"
                        % (", ".join(reset_tables), ", ".join(mail_props), mail_count),
                    )

                for tbl in reset_tables:
                    rc_tr, _ot, err_tr = client.query("TRUNCATE TABLE `%s`.`%s`;" % (dev_db, tbl))
                    if rc_tr != 0:
                        log_path = _write_stage_error_log(host_run_dir, "resets", err_tr, secrets=client.secrets)
                        _fail_coded(
                            module,
                            "SA-SNCL-14",
                            "TRUNCATE TABLE failed on %s" % tbl,
                            "Keep DEV stopped and inspect 0600 error log",
                            _safe_cause("resets", rc=rc_tr, stderr_text=err_tr, table=tbl),
                            log_ref=log_path or host_run_dir,
                            secrets=client.secrets,
                        )
                    rc_c, out_c, _ = client.query("SELECT COUNT(*) FROM `%s`.`%s`;" % (dev_db, tbl))
                    cnt = int((out_c.strip().splitlines() or ["-1"])[0]) if rc_c == 0 else -1
                    if cnt != 0:
                        _fail_coded(
                            module,
                            "SA-SNCL-14",
                            "Runtime table %s is not empty after TRUNCATE" % tbl,
                            "Verify no ServiceNow nodes are running and retry stage 12",
                            "stage=resets table=%s count=%d" % (tbl, cnt),
                            log_ref=host_run_dir,
                        )
                    post_counts[tbl] = cnt

                rc_up, _ou, err_up = client.query(
                    "UPDATE `%s`.`sys_properties` SET value = 'false' WHERE name IN (%s);" % (dev_db, in_mail)
                )
                if rc_up != 0:
                    log_path = _write_stage_error_log(host_run_dir, "resets", err_up, secrets=client.secrets)
                    _fail_coded(
                        module,
                        "SA-SNCL-15",
                        "Failed to disable email properties",
                        "Keep DEV stopped and inspect 0600 error log",
                        _safe_cause("resets", rc=rc_up, stderr_text=err_up, table="sys_properties"),
                        log_ref=log_path or host_run_dir,
                        secrets=client.secrets,
                    )

                rc_mv, out_mv, _ = client.query(
                    "SELECT name, IFNULL(value,'') FROM `%s`.`sys_properties` WHERE name IN (%s) ORDER BY name;"
                    % (dev_db, in_mail)
                )
                for line in out_mv.splitlines():
                    parts = line.split("\t", 1)
                    if len(parts) == 2:
                        mail_state[parts[0].strip()] = parts[1].strip()
                if len(mail_state) != len(mail_props) or any(v != "false" for v in mail_state.values()):
                    _fail_coded(
                        module,
                        "SA-SNCL-15",
                        "Email properties did not verify as 'false'",
                        "Keep DEV stopped and check sys_properties mail rows",
                        "stage=resets table=sys_properties matched=%d" % len(mail_state),
                        log_ref=host_run_dir,
                    )
        except Exception as exc:
            log_path = _write_stage_error_log(host_run_dir, "resets", str(exc), secrets=client.secrets)
            _fail_coded(
                module,
                "SA-SNCL-14",
                "Runtime resets / email disable failed",
                "Keep DEV stopped and inspect 0600 error log",
                "stage=resets error=%s" % type(exc).__name__,
                log_ref=log_path or host_run_dir,
                secrets=client.secrets,
            )

        marker = _build_marker(
            run_id,
            "resets",
            attempt=attempt,
            outputs={},
            extra={
                "runtime_table_counts": post_counts,
                "email_properties": mail_state,
                "summary": "Truncated %d runtime tables (=0); disabled %d email properties (=false)"
                % (len(post_counts), len(mail_state)),
            },
        )
        _atomic_write_json(os.path.join(host_run_dir, STAGE_MARKERS["resets"]), marker, mode=0o600)
        module.exit_json(changed=True, runtime_table_counts=post_counts, email_properties=mail_state, attempt=attempt)

    if module.check_mode:
        _run_resets()
    else:
        try:
            with _RunLock(host_run_dir, run_id, "resets"):
                _run_resets()
        except RunLockBusyError as exc:
            _fail_lock_busy(module, run_id, "resets", exc, host_run_dir)


def _action_sso(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    ok_d, dev_db = validate_identifier(p["db_name"], "snclone_dev_db")
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Provide valid snclone_run_id", run_id)
    if not ok_d:
        _fail_coded(module, "SA-SNCL-07", "Invalid DEV database name", "Check snclone_dev_db", dev_db)

    host_run_dir = os.path.join(p["backup_host_dir"], run_id)
    if not os.path.isdir(host_run_dir):
        _fail_coded(module, "SA-SNCL-11", "Run directory does not exist", "Run preflight first", "missing_dir=%s" % host_run_dir)

    def _run_sso():
        attempt = int(p.get("attempt") or 1)
        if not module.check_mode:
            attempt = max(attempt, _begin_stage_attempt(host_run_dir, "sso"))

        _validate_required_marker(module, host_run_dir, run_id, "preflight", "sso", code="SA-SNCL-11")
        exp_m = _validate_required_marker(module, host_run_dir, run_id, "dev_export", "sso", code="SA-SNCL-03")
        _validate_required_marker(module, host_run_dir, run_id, "resets", "sso", code="SA-SNCL-11")

        saved_idp = str(exp_m.get("redirect_idp") or "").strip()
        sso_prop = p["sso_redirect_property"] or "glide.authenticate.sso.redirect.idp"

        if not saved_idp:
            _fail_coded(
                module,
                "SA-SNCL-16",
                "Saved DEV SSO redirect IdP is empty - refusing to guess an active IdP",
                "Set glide.authenticate.sso.redirect.idp in DEV or follow the SSO troubleshooting SQL before starting DEV",
                "stage=sso saved_redirect_idp=empty",
                log_ref=host_run_dir,
            )

        client = _make_client(p, timeout=120)
        insp = client.inspect_container()
        if not insp["running"]:
            _fail_coded(module, "SA-SNCL-02", "DEV container is not running", "Start DEV container", "stage=sso state=%s" % insp["state"])
        ok_bins, _bins, bin_err = client.detect_binaries()
        if not ok_bins:
            _fail_coded(module, "SA-SNCL-23", "MariaDB client missing in DEV container", "Check DEV container", "stage=sso %s" % bin_err)

        warnings = []
        idp_name = ""
        try:
            with client:
                _enforce_dev_identity(module, host_run_dir, run_id, "sso", client, p, insp, dev_db)

                rc_s, out_s, err_s = client.query(
                    "SELECT sys_id, IFNULL(active, 0), IFNULL(name, '') FROM `%s`.`sso_properties` WHERE sys_id = %s;"
                    % (dev_db, sql_string_literal(saved_idp))
                )
                if rc_s != 0:
                    log_path = _write_stage_error_log(host_run_dir, "sso", err_s, secrets=client.secrets)
                    _fail_coded(
                        module,
                        "SA-SNCL-16",
                        "Failed to query sso_properties",
                        "Inspect 0600 error log and DEV MariaDB",
                        _safe_cause("sso", rc=rc_s, stderr_text=err_s, table="sso_properties"),
                        log_ref=log_path or host_run_dir,
                        secrets=client.secrets,
                    )
                rows = [ln.split("\t") for ln in out_s.splitlines() if ln.strip()]
                if len(rows) != 1:
                    _fail_coded(
                        module,
                        "SA-SNCL-16",
                        "Saved DEV IdP sys_id not found uniquely in sso_properties (never picks first active row)",
                        "Verify sso_properties on DEV using the SSO troubleshooting query in docs/SERVICENOW_CLONE.md",
                        "stage=sso table=sso_properties matched_rows=%d" % len(rows),
                        log_ref=host_run_dir,
                    )
                active_val = str(rows[0][1]).strip().lower()
                idp_name = rows[0][2].strip() if len(rows[0]) > 2 else ""
                if active_val not in ("1", "true"):
                    _fail_coded(
                        module,
                        "SA-SNCL-16",
                        "Saved DEV IdP exists in sso_properties but is not active (active=%s)" % active_val,
                        "Activate the desired DEV IdP in sso_properties (never auto-picked) and retry stage 13",
                        "stage=sso table=sso_properties idp_name=%s active=%s" % (idp_name, active_val),
                        log_ref=host_run_dir,
                    )

                rc_pc, out_pc, _ = client.query(
                    "SELECT COUNT(*) FROM `%s`.`sys_properties` WHERE name = %s;"
                    % (dev_db, sql_string_literal(sso_prop))
                )
                prop_cnt = int((out_pc.strip().splitlines() or ["0"])[0]) if rc_pc == 0 else 0
                if prop_cnt != 1:
                    _fail_coded(
                        module,
                        "SA-SNCL-16",
                        "Expected exactly 1 %s row in sys_properties (found %d)" % (sso_prop, prop_cnt),
                        "Verify sys_properties before starting DEV",
                        "stage=sso table=sys_properties count=%d" % prop_cnt,
                        log_ref=host_run_dir,
                    )

                if module.check_mode:
                    module.exit_json(
                        changed=False,
                        check_mode=True,
                        idp_name=idp_name,
                        idp_active=True,
                        msg="CHECK MODE: verified DEV identity and active saved DEV IdP (%s); would set %s" % (idp_name or "unnamed", sso_prop),
                    )

                rc_u, _ou, err_u = client.query(
                    "UPDATE `%s`.`sys_properties` SET value = %s WHERE name = %s;"
                    % (dev_db, sql_string_literal(saved_idp), sql_string_literal(sso_prop))
                )
                if rc_u != 0:
                    log_path = _write_stage_error_log(host_run_dir, "sso", err_u, secrets=client.secrets)
                    _fail_coded(
                        module,
                        "SA-SNCL-16",
                        "Failed to update %s" % sso_prop,
                        "Check 0600 error log and DEV MariaDB",
                        _safe_cause("sso", rc=rc_u, stderr_text=err_u, table="sys_properties"),
                        log_ref=log_path or host_run_dir,
                        secrets=client.secrets,
                    )

                rc_v, out_v, _ = client.query(
                    "SELECT p.value, s.sys_id, IFNULL(s.active, 0) "
                    "FROM `%s`.`sys_properties` p "
                    "LEFT JOIN `%s`.`sso_properties` s ON s.sys_id = p.value "
                    "WHERE p.name = %s;"
                    % (dev_db, dev_db, sql_string_literal(sso_prop))
                )
                vrows = [ln.split("\t") for ln in out_v.splitlines() if ln.strip()]
                if len(vrows) != 1 or vrows[0][0].strip() != saved_idp or vrows[0][1].strip() != saved_idp or str(vrows[0][2]).strip() not in ("1", "true"):
                    _fail_coded(
                        module,
                        "SA-SNCL-16",
                        "SSO redirect post-update verification failed",
                        "Check glide.authenticate.sso.redirect.idp and sso_properties on DEV",
                        "stage=sso table=sys_properties joined_rows=%d" % len(vrows),
                        log_ref=host_run_dir,
                    )

                saved_ks = exp_m.get("keystores") or {}
                ks_props = list(p["keystore_properties"] or list(KEYSTORE_PROPERTIES))
                if ks_props and saved_ks:
                    in_ks = ",".join(sql_string_literal(k) for k in ks_props)
                    rc_ks, out_ks, _ = client.query(
                        "SELECT name, IFNULL(value,'') FROM `%s`.`sys_properties` WHERE name IN (%s);" % (dev_db, in_ks)
                    )
                    cur_ks = {}
                    if rc_ks == 0:
                        for ln in out_ks.splitlines():
                            parts = ln.split("\t", 1)
                            if len(parts) == 2:
                                v = parts[1].strip()
                                cur_ks[parts[0].strip()] = hashlib.sha256(v.encode("utf-8")).hexdigest() if v else ""
                    for kname, sinfo in saved_ks.items():
                        if sinfo.get("value_sha256") and cur_ks.get(kname, "") != sinfo.get("value_sha256"):
                            warnings.append("Keystore property %s differs from pre-drop DEV value; verify with keystore troubleshooting query" % kname)
        except Exception as exc:
            log_path = _write_stage_error_log(host_run_dir, "sso", str(exc), secrets=client.secrets)
            _fail_coded(
                module,
                "SA-SNCL-16",
                "SSO redirect stage failed",
                "Inspect 0600 error log and DEV SSO settings",
                "stage=sso error=%s" % type(exc).__name__,
                log_ref=log_path or host_run_dir,
                secrets=client.secrets,
            )

        marker = _build_marker(
            run_id,
            "sso",
            attempt=attempt,
            outputs={},
            extra={
                "idp_name": idp_name,
                "idp_active": True,
                "redirect_verified": True,
                "warnings": warnings,
                "summary": "Verified active saved DEV IdP (%s) and updated %s" % (idp_name or "unnamed", sso_prop),
            },
        )
        _atomic_write_json(os.path.join(host_run_dir, STAGE_MARKERS["sso"]), marker, mode=0o600)
        module.exit_json(changed=True, idp_name=idp_name, idp_active=True, redirect_verified=True, warnings=warnings, attempt=attempt)

    if module.check_mode:
        _run_sso()
    else:
        try:
            with _RunLock(host_run_dir, run_id, "sso"):
                _run_sso()
        except RunLockBusyError as exc:
            _fail_lock_busy(module, run_id, "sso", exc, host_run_dir)


def _action_saml(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    ok_d, dev_db = validate_identifier(p["db_name"], "snclone_dev_db")
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Provide valid snclone_run_id", run_id)
    if not ok_d:
        _fail_coded(module, "SA-SNCL-07", "Invalid DEV database name", "Check snclone_dev_db", dev_db)

    host_run_dir = os.path.join(p["backup_host_dir"], run_id)
    if not os.path.isdir(host_run_dir):
        _fail_coded(module, "SA-SNCL-11", "Run directory does not exist", "Run preflight first", "missing_dir=%s" % host_run_dir)

    def _run_saml():
        attempt = int(p.get("attempt") or 1)
        if not module.check_mode:
            attempt = max(attempt, _begin_stage_attempt(host_run_dir, "saml"))

        _validate_required_marker(module, host_run_dir, run_id, "preflight", "saml", code="SA-SNCL-11")
        _validate_required_marker(module, host_run_dir, run_id, "sso", "saml", code="SA-SNCL-11")

        chk = validate_saml_settings(p["saml_issuer"], p["saml_service_url"], p["saml_audience"], p["saml_prod_domain"])
        if not chk["ok"]:
            _fail_coded(
                module,
                "SA-SNCL-17",
                "Invalid SAML URL settings",
                "Configure full https:// DEV URLs and snclone_saml_prod_domain",
                "stage=saml %s" % "; ".join(chk["errors"]),
                log_ref=host_run_dir,
            )
        if not chk["configured"]:
            if not module.check_mode:
                marker = _build_marker(
                    run_id,
                    "saml",
                    attempt=attempt,
                    outputs={},
                    extra={
                        "skipped": True,
                        "matched_counts": {"issuer": 0, "service_url": 0, "audience": 0},
                        "summary": "SAML URL settings not configured (skipped)",
                    },
                )
                _atomic_write_json(os.path.join(host_run_dir, STAGE_MARKERS["saml"]), marker, mode=0o600)
            module.exit_json(changed=False, skipped=True, matched_counts={"issuer": 0, "service_url": 0, "audience": 0}, msg="SAML URL settings not configured; skipped")

        client = _make_client(p, timeout=120)
        insp = client.inspect_container()
        if not insp["running"]:
            _fail_coded(module, "SA-SNCL-02", "DEV container is not running", "Start DEV container", "stage=saml state=%s" % insp["state"])
        ok_bins, _bins, bin_err = client.detect_binaries()
        if not ok_bins:
            _fail_coded(module, "SA-SNCL-23", "MariaDB client missing in DEV container", "Check DEV container", "stage=saml %s" % bin_err)

        pattern_lit = sql_string_literal("%" + p["saml_prod_domain"].strip() + "%")
        col_targets = (
            ("issuer", p["saml_issuer"].strip()),
            ("service_url", p["saml_service_url"].strip()),
            ("audience", p["saml_audience"].strip()),
        )
        matched = {}
        try:
            with client:
                _enforce_dev_identity(module, host_run_dir, run_id, "saml", client, p, insp, dev_db)

                for col, _url in col_targets:
                    rc_c, out_c, err_c = client.query(
                        "SELECT COUNT(*) FROM `%s`.`saml2_update1_properties` WHERE `%s` LIKE %s;"
                        % (dev_db, col, pattern_lit)
                    )
                    if rc_c != 0:
                        log_path = _write_stage_error_log(host_run_dir, "saml", err_c, secrets=client.secrets)
                        _fail_coded(
                            module,
                            "SA-SNCL-17",
                            "Failed to query saml2_update1_properties.%s" % col,
                            "Inspect 0600 error log and DEV table",
                            _safe_cause("saml", rc=rc_c, stderr_text=err_c, table="saml2_update1_properties"),
                            log_ref=log_path or host_run_dir,
                            secrets=client.secrets,
                        )
                    matched[col] = int((out_c.strip().splitlines() or ["0"])[0])

                if module.check_mode:
                    module.exit_json(
                        changed=False,
                        check_mode=True,
                        matched_counts=matched,
                        msg="CHECK MODE: verified DEV identity; matched PROD-domain rows in saml2_update1_properties: issuer=%d, service_url=%d, audience=%d"
                        % (matched["issuer"], matched["service_url"], matched["audience"]),
                    )

                for col, url in col_targets:
                    if matched[col] > 0:
                        rc_u, _ou, err_u = client.query(
                            "UPDATE `%s`.`saml2_update1_properties` SET `%s` = %s WHERE `%s` LIKE %s;"
                            % (dev_db, col, sql_string_literal(url), col, pattern_lit)
                        )
                        if rc_u != 0:
                            log_path = _write_stage_error_log(host_run_dir, "saml", err_u, secrets=client.secrets)
                            _fail_coded(
                                module,
                                "SA-SNCL-17",
                                "Failed to update saml2_update1_properties.%s" % col,
                                "Check 0600 error log and DEV MariaDB logs",
                                _safe_cause("saml", rc=rc_u, stderr_text=err_u, table="saml2_update1_properties"),
                                log_ref=log_path or host_run_dir,
                                secrets=client.secrets,
                            )
        except Exception as exc:
            log_path = _write_stage_error_log(host_run_dir, "saml", str(exc), secrets=client.secrets)
            _fail_coded(
                module,
                "SA-SNCL-17",
                "SAML URL update failed",
                "Inspect 0600 error log and saml2_update1_properties on DEV",
                "stage=saml error=%s" % type(exc).__name__,
                log_ref=log_path or host_run_dir,
                secrets=client.secrets,
            )

        total_matched = sum(matched.values())
        note = "DEV rows already right (0 rows matched PROD domain)" if total_matched == 0 else (
            "Updated PROD-domain rows: issuer=%d, service_url=%d, audience=%d"
            % (matched["issuer"], matched["service_url"], matched["audience"])
        )
        marker = _build_marker(
            run_id,
            "saml",
            attempt=attempt,
            outputs={},
            extra={
                "skipped": False,
                "matched_counts": matched,
                "note": note,
                "summary": note,
            },
        )
        _atomic_write_json(os.path.join(host_run_dir, STAGE_MARKERS["saml"]), marker, mode=0o600)
        module.exit_json(changed=total_matched > 0, matched_counts=matched, note=note, attempt=attempt)

    if module.check_mode:
        _run_saml()
    else:
        try:
            with _RunLock(host_run_dir, run_id, "saml"):
                _run_saml()
        except RunLockBusyError as exc:
            _fail_lock_busy(module, run_id, "saml", exc, host_run_dir)


def _action_final_verify(module, p):
    ok_r, run_id = validate_run_id(p["run_id"])
    ok_d, dev_db = validate_identifier(p["db_name"], "snclone_dev_db")
    if not ok_r:
        _fail_coded(module, "SA-SNCL-11", "Invalid run_id", "Provide valid snclone_run_id", run_id)
    if not ok_d:
        _fail_coded(module, "SA-SNCL-07", "Invalid DEV database name", "Check snclone_dev_db", dev_db)

    host_run_dir = os.path.join(p["backup_host_dir"], run_id)
    if not os.path.isdir(host_run_dir):
        _fail_coded(module, "SA-SNCL-11", "Run directory does not exist", "Run preflight first", "missing_dir=%s" % host_run_dir)

    def _run_final_verify():
        attempt = int(p.get("attempt") or 1)
        if not module.check_mode:
            attempt = max(attempt, _begin_stage_attempt(host_run_dir, "start_dev"))

        _validate_required_marker(module, host_run_dir, run_id, "preflight", "start_dev", code="SA-SNCL-11")
        exp_m = _validate_required_marker(module, host_run_dir, run_id, "dev_export", "start_dev", code="SA-SNCL-03")
        _validate_required_marker(module, host_run_dir, run_id, "saml", "start_dev", code="SA-SNCL-11")

        saved_idp = str(exp_m.get("redirect_idp") or "").strip()
        sso_prop = p["sso_redirect_property"] or "glide.authenticate.sso.redirect.idp"
        mail_props = list(p["email_disable_properties"] or list(EMAIL_DISABLE_PROPERTIES))
        table_order = list(exp_m.get("table_order") or [])
        exp_tables = exp_m.get("tables") or {}

        client = _make_client(p, timeout=120)
        insp = client.inspect_container()
        if not insp["running"]:
            _fail_coded(module, "SA-SNCL-18", "DEV container is not running during final verification", "Check DEV container", "stage=start_dev state=%s" % insp["state"])
        ok_bins, _bins, bin_err = client.detect_binaries()
        if not ok_bins:
            _fail_coded(module, "SA-SNCL-23", "MariaDB client missing in DEV container", "Check DEV container", "stage=start_dev %s" % bin_err)

        mail_state = {}
        redirect_ok = False
        runtime_counts = {}
        kept_counts = {}

        try:
            with client:
                _enforce_dev_identity(module, host_run_dir, run_id, "start_dev", client, p, insp, dev_db)

                for rtbl in RUNTIME_RESET_TABLES:
                    rc_rt, out_rt, err_rt = client.query("SELECT COUNT(*) FROM `%s`.`%s`;" % (dev_db, rtbl))
                    if rc_rt != 0:
                        log_path = _write_stage_error_log(host_run_dir, "start_dev", err_rt, secrets=client.secrets)
                        _fail_coded(
                            module,
                            "SA-SNCL-18",
                            "Final runtime table count read failed for %s" % rtbl,
                            "Check DEV MariaDB and 0600 error log",
                            _safe_cause("start_dev", rc=rc_rt, stderr_text=err_rt, table=rtbl),
                            log_ref=log_path or host_run_dir,
                            secrets=client.secrets,
                        )
                    runtime_counts[rtbl] = int((out_rt.strip().splitlines() or ["-1"])[0])

                in_mail = ",".join(sql_string_literal(m) for m in mail_props)
                rc_m, out_m, err_m = client.query(
                    "SELECT name, IFNULL(value,'') FROM `%s`.`sys_properties` WHERE name IN (%s) ORDER BY name;"
                    % (dev_db, in_mail)
                )
                if rc_m != 0:
                    log_path = _write_stage_error_log(host_run_dir, "start_dev", err_m, secrets=client.secrets)
                    _fail_coded(
                        module,
                        "SA-SNCL-18",
                        "Final mail flags read failed",
                        "Check DEV MariaDB and 0600 error log",
                        _safe_cause("start_dev", rc=rc_m, stderr_text=err_m, table="sys_properties"),
                        log_ref=log_path or host_run_dir,
                        secrets=client.secrets,
                    )
                for ln in out_m.splitlines():
                    parts = ln.split("\t", 1)
                    if len(parts) == 2:
                        mail_state[parts[0].strip()] = parts[1].strip()

                rc_v, out_v, _ = client.query(
                    "SELECT p.value, s.sys_id, IFNULL(s.active, 0) "
                    "FROM `%s`.`sys_properties` p "
                    "LEFT JOIN `%s`.`sso_properties` s ON s.sys_id = p.value "
                    "WHERE p.name = %s;"
                    % (dev_db, dev_db, sql_string_literal(sso_prop))
                )
                vrows = [ln.split("\t") for ln in out_v.splitlines() if ln.strip()]
                redirect_ok = (
                    len(vrows) == 1
                    and bool(saved_idp)
                    and vrows[0][0].strip() == saved_idp
                    and vrows[0][1].strip() == saved_idp
                    and str(vrows[0][2]).strip() in ("1", "true")
                )

                for tbl in table_order:
                    rc_c, out_c, err_c = client.query("SELECT COUNT(*) FROM `%s`.`%s`;" % (dev_db, tbl))
                    if rc_c != 0:
                        log_path = _write_stage_error_log(host_run_dir, "start_dev", err_c, secrets=client.secrets)
                        _fail_coded(
                            module,
                            "SA-SNCL-18",
                            "Final kept-table count read failed for %s" % tbl,
                            "Check DEV MariaDB and 0600 error log",
                            _safe_cause("start_dev", rc=rc_c, stderr_text=err_c, table=tbl),
                            log_ref=log_path or host_run_dir,
                            secrets=client.secrets,
                        )
                    kept_counts[tbl] = int((out_c.strip().splitlines() or ["-1"])[0])
        except Exception as exc:
            log_path = _write_stage_error_log(host_run_dir, "start_dev", str(exc), secrets=client.secrets)
            _fail_coded(
                module,
                "SA-SNCL-18",
                "Final DEV database verification failed",
                "Check 0600 error log and DEV MariaDB",
                "stage=start_dev error=%s" % type(exc).__name__,
                log_ref=log_path or host_run_dir,
                secrets=client.secrets,
            )

        fv = evaluate_final_verify(
            runtime_counts=runtime_counts,
            mail_state=mail_state,
            mail_props=mail_props,
            redirect_ok=redirect_ok,
            kept_counts=kept_counts,
            expected_kept_tables=exp_tables,
        )
        mail_ok = len(mail_state) == len(mail_props) and all(v == "false" for v in mail_state.values())

        if not module.check_mode:
            if not fv["ok"]:
                _fail_coded(
                    module,
                    "SA-SNCL-18",
                    "Final verification failed: DEV database does not match expected post-clone state",
                    "Stop DEV immediately and inspect mismatched runtime tables, email flags, SSO redirect, or kept table counts",
                    "stage=start_dev %s" % "; ".join(fv["failures"][:8]),
                    log_ref=host_run_dir,
                )

            if p.get("write_final_marker", True):
                marker = _build_marker(
                    run_id,
                    "start_dev",
                    attempt=attempt,
                    outputs={},
                    extra={
                        "mail_off": True,
                        "redirect_ok": True,
                        "runtime_table_counts": runtime_counts,
                        "kept_table_counts": kept_counts,
                        "summary": "DEV units active; runtime=0; mail_off=true; redirect_ok=true; %d kept tables match export" % len(kept_counts),
                    },
                )
                _atomic_write_json(os.path.join(host_run_dir, STAGE_MARKERS["start_dev"]), marker, mode=0o600)

        all_markers = {}
        for st_name, fn in STAGE_MARKERS.items():
            fp = os.path.join(host_run_dir, fn)
            if os.path.isfile(fp):
                try:
                    all_markers[st_name] = _read_json(fp)
                except Exception:
                    pass

        module.exit_json(
            changed=(not module.check_mode) and bool(p.get("write_final_marker", True)),
            mail_off=mail_ok,
            mail_state=mail_state,
            redirect_ok=redirect_ok,
            runtime_table_counts=runtime_counts,
            kept_table_counts=kept_counts,
            verify_ok=fv["ok"],
            verify_failures=fv["failures"],
            all_markers=all_markers,
        )

    if module.check_mode:
        _run_final_verify()
    else:
        try:
            with _RunLock(host_run_dir, run_id, "start_dev"):
                _run_final_verify()
        except RunLockBusyError as exc:
            _fail_lock_busy(module, run_id, "start_dev", exc, host_run_dir)


def _action_setup_access(module, p):
    """Admin-only: idempotently create/update svc_aap grants, write in-container option file
    (default /etc/snclone/svc_aap.cnf, dir 0700, file 0600, owned by non-root snclone_container_client_user)
    via mktemp in root-only /root/.snclone/tmp, report mysql.global_priv unix_socket / ed25519+unix_socket
    accounts for OS users root and mysql, and (on DEV when snclone_property_script_source is set) copy the
    root-owned property script with O_NOFOLLOW into /root/.snclone/sys_prop_script.sh (dir 0700, file 0700,
    owner root) and record/verify its sha256.

    Supports probe_only=True so setup_access.yml can read both PROD and DEV identities FIRST
    and prove PROD != DEV (server_uuid, @@hostname, container_id) BEFORE touching either side.
    """
    role = str(p.get("access_role") or "prod").strip().lower()
    if role in ("prod_db", "prod"):
        role = "prod"
    elif role in ("dev_db", "dev"):
        role = "dev"
    else:
        _fail_coded(module, "SA-SNCL-01", "Invalid access_role for setup_access", "Use 'prod' or 'dev'", "access_role=%s" % role)

    if p.get("use_sudo", False):
        _fail_coded(
            module,
            "SA-SNCL-09",
            "Admin setup_access cannot run through svc_aap restricted sudoers",
            "Run 'ServiceNow clone - set up access' as a Linux/Podman admin (snclone_setup_become: true or direct podman access)",
            "stage=setup_access use_sudo=true",
        )

    ok_d, db_name = validate_identifier(p.get("db_name"), "db_name")
    if not ok_d:
        _fail_coded(module, "SA-SNCL-07", "Invalid database name", "Set snclone_prod_db and snclone_dev_db in group_vars/all.yml", db_name)

    svc_user_raw = str(p.get("service_user") or DEFAULT_SERVICE_USER).strip()
    ok_u, svc_user = validate_identifier(svc_user_raw, "service_user")
    if not ok_u:
        _fail_coded(module, "SA-SNCL-09", "Invalid service account name", "Use letters, digits and underscores only (e.g. svc_aap)", svc_user)

    svc_host_raw = str(p.get("service_host") or "localhost").strip()
    ok_h, svc_host = validate_db_host(svc_host_raw)
    if not ok_h:
        _fail_coded(module, "SA-SNCL-09", "Invalid service account host", "Use localhost (container-exec) or a valid host/subnet pattern", svc_host)

    ok_cu, container_client_user = validate_container_client_user(p.get("container_client_user") or DEFAULT_CONTAINER_CLIENT_USER)
    if not ok_cu:
        _fail_coded(module, "SA-SNCL-09", "Invalid container client user", "Set snclone_container_client_user to a non-root container user (default: mysql)", container_client_user)

    ok_cnf, client_cnf_path = validate_container_cnf_path(
        p.get("client_cnf") or DEFAULT_CLIENT_CNF,
        p.get("backup_container_dir") or "/backup",
        require_dedicated_dir=True,
    )
    if not ok_cnf:
        _fail_coded(module, "SA-SNCL-09", "Invalid in-container client option file path", "Set snclone_prod_client_cnf / snclone_dev_client_cnf to a dedicated directory inside the container (default /etc/snclone/svc_aap.cnf)", client_cnf_path)

    probe_only = bool(p.get("probe_only", False))
    svc_password = str(p.get("service_password") or "")
    if not probe_only and not svc_password:
        _fail_coded(
            module,
            "SA-SNCL-09",
            "Missing target service account password for %s" % role.upper(),
            "Attach the 'ServiceNow clone %s database' AAP credential (username=%s, password) to 'ServiceNow clone - set up access'"
            % (role.upper(), svc_user),
            "service_password is empty for %s@%s" % (svc_user, svc_host),
        )

    skip_triggers = bool(p.get("dump_skip_triggers", False))
    admin_defaults = str(p.get("defaults_file") or "").strip()
    admin_user = str(p.get("db_user") or "").strip()
    admin_pw = str(p.get("db_password") or "")
    use_unix_socket = not admin_defaults and not admin_pw

    try:
        admin_client = _make_client(
            p,
            timeout=60,
            admin_defaults_file=admin_defaults,
            admin_user="" if use_unix_socket else (admin_user or "root"),
            admin_password="" if use_unix_socket else admin_pw,
            admin_mode=True,
            exec_as_root=use_unix_socket or bool(p.get("exec_as_root", False)),
        )
        svc_client = _make_client(
            p,
            timeout=30,
            client_cnf=client_cnf_path,
            admin_mode=False,
        )
    except ValueError as exc:
        _fail_coded(module, "SA-SNCL-09", "Invalid client configuration for setup_access", "Verify binary and option file settings", str(exc))

    all_secrets = tuple(s for s in (admin_pw, svc_password) if s)

    insp = admin_client.inspect_container()
    if not insp["running"]:
        _fail_coded(
            module,
            "SA-SNCL-02",
            "%s MariaDB container is missing or not running" % role.upper(),
            "Start the MariaDB container and verify snclone_%s_container" % role,
            "stage=setup_access container=%s state=%s" % (p["container"], insp["state"]),
            secrets=all_secrets,
        )
    ok_bins, bins, bin_err = admin_client.detect_binaries()
    if not ok_bins or not bins.get("client"):
        _fail_coded(
            module,
            "SA-SNCL-23",
            "MariaDB client binary missing in %s container" % role.upper(),
            "Verify snclone_mariadb_client_bin inside the container",
            "stage=setup_access %s" % bin_err,
            secrets=all_secrets,
        )

    account_sql = "'%s'@'%s'" % (svc_user, svc_host)
    user_exists = False
    before_raw_lines = []
    before_grants = []
    after_grants = []

    try:
        with admin_client:
            rc_a, out_a, err_a = admin_client.query("SELECT CURRENT_USER();")
            if rc_a != 0:
                hint = (
                    "Attach the 'ServiceNow clone %s DB admin' credential (or run with admin become root and unix_socket)" % role.upper()
                    if use_unix_socket
                    else "Verify the 'ServiceNow clone %s DB admin' credential or admin option file" % role.upper()
                )
                _fail_coded(
                    module,
                    "SA-SNCL-09",
                    "%s MariaDB admin login failed" % role.upper(),
                    hint,
                    _safe_cause("setup_access", rc=rc_a, stderr_text=err_a),
                    secrets=all_secrets,
                )
            admin_ident = (out_a.strip().splitlines() or [""])[0]

            ok_id, ident, rc_id, err_id = _read_live_identity(admin_client, p["host_label"], p["container"], db_name, insp)
            if not ok_id:
                _fail_coded(
                    module,
                    "SA-SNCL-01",
                    "Failed to read %s MariaDB server identity" % role.upper(),
                    "Check admin connectivity to %s" % role.upper(),
                    _safe_cause("setup_access", rc=rc_id, stderr_text=err_id),
                    secrets=all_secrets,
                )

            if probe_only:
                if role == "dev":
                    probe_prop_src = str(p.get("property_script_source") or "").strip()
                    if probe_prop_src:
                        ok_src, _pb, _psha, src_err = _read_trusted_property_script_source(
                            probe_prop_src,
                            svc_user=svc_user,
                        )
                        if not ok_src:
                            _fail_coded(
                                module,
                                "SA-SNCL-13",
                                "Property script source failed root-only / O_NOFOLLOW safety checks on DEV DB VM",
                                "Place snclone_property_script_source in a root-owned non-writable directory (e.g. /root/generate_sys_prop_updates.sh, mode 0700 root:root, no symlinks), or leave empty to skip",
                                "stage=setup_access source=%s reason=%s" % (probe_prop_src, src_err),
                                secrets=all_secrets,
                            )
                module.exit_json(
                    changed=False,
                    probe_only=True,
                    role=role,
                    admin_user=admin_ident,
                    identity=ident,
                )

            rc_db, out_db, _ = admin_client.query(
                "SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE BINARY SCHEMA_NAME = %s;"
                % sql_string_literal(db_name)
            )
            if rc_db != 0 or int((out_db.strip().splitlines() or ["0"])[0]) == 0:
                _fail_coded(
                    module,
                    "SA-SNCL-07",
                    "%s database '%s' does not exist" % (role.upper(), db_name),
                    "Verify snclone_%s_db matches the physical MariaDB schema (exact case)" % role,
                    "stage=setup_access db_name=%s" % db_name,
                    secrets=all_secrets,
                )

            rc_g, out_g, err_g = admin_client.query("SHOW GRANTS FOR %s;" % account_sql)
            if rc_g == 0:
                user_exists = True
                before_raw_lines = [ln for ln in out_g.splitlines() if ln.strip()]
                before_grants = redact_grant_lines(before_raw_lines)
            elif "no such grant" in err_g.lower() or "1141" in err_g:
                user_exists = False
                before_raw_lines = []
                before_grants = []
            else:
                _fail_coded(
                    module,
                    "SA-SNCL-09",
                    "Failed to read existing grants for %s on %s" % (account_sql, role.upper()),
                    "Verify admin account has SELECT on mysql.* / SHOW GRANTS privilege",
                    _safe_cause("setup_access", rc=rc_g, stderr_text=err_g),
                    secrets=all_secrets,
                )

            before_cmp = (
                compare_grants(before_raw_lines, role, db_name, skip_triggers=skip_triggers)
                if user_exists
                else {"ok": False, "missing": ["user"], "extra": []}
            )

            rc_sock, out_sock, _err_sock = admin_client.query("SELECT IFNULL(@@socket, '');")
            server_socket = (out_sock.strip().splitlines() or [""])[0].strip() if rc_sock == 0 else ""

            # Report DB accounts authenticating via unix_socket / ed25519+unix_socket for OS users root and mysql (or container_client_user).
            socket_auth_accounts = []
            rc_gp, out_gp, _err_gp = admin_client.query(
                "SELECT Host, User, Priv FROM mysql.global_priv ORDER BY User, Host;"
            )
            if rc_gp == 0 and out_gp:
                gp_rows = []
                for ln in out_gp.splitlines():
                    parts = ln.split("\t", 2)
                    if len(parts) == 3:
                        gp_rows.append((parts[0], parts[1], parts[2]))
                socket_auth_accounts = parse_socket_auth_accounts(
                    gp_rows,
                    os_users=("root", "mysql", container_client_user),
                )

            cnf_body = _format_client_cnf_content(svc_user, svc_password, socket_path=server_socket)
            expected_cnf_sha = hashlib.sha256(cnf_body.encode("utf-8")).hexdigest()
            cnf_info = admin_client.inspect_in_container_cnf(client_cnf_path, client_user=container_client_user, timeout=30)
            exp_uid = str(cnf_info.get("expected_uid") or "")
            exp_gid = str(cnf_info.get("expected_gid") or "")
            cnf_mode_ok = (
                cnf_info["ok"]
                and cnf_info["exists"]
                and bool(exp_uid)
                and exp_uid != "0"
                and cnf_info.get("dir_mode") == "700"
                and cnf_info.get("dir_uid") == exp_uid
                and cnf_info.get("dir_gid") == exp_gid
                and cnf_info["mode"] == "600"
                and cnf_info["uid"] == exp_uid
                and cnf_info["gid"] == exp_gid
            )
            cnf_content_ok = cnf_mode_ok and cnf_info["sha256"] == expected_cnf_sha

            password_ok = False
            if user_exists and cnf_content_ok and svc_host in ("localhost", "127.0.0.1", "%"):
                rc_p, out_p, _ep = svc_client.verify_client_cnf_select1(client_cnf_path, timeout=20)
                password_ok = rc_p == 0 and (out_p.strip().splitlines() or [""])[0].strip() == "1"

            # DEV optional property script: open with O_NOFOLLOW + strict root-only stat checks on source and ancestors,
            # hash the exact copied bytes, and install into /root/.snclone/sys_prop_script.sh (dir 0700, file 0700, root:root).
            prop_script_src = str(p.get("property_script_source") or "").strip() if role == "dev" else ""
            prop_script_bytes = b""
            expected_prop_sha = ""
            prop_current_sha = ""
            prop_script_compliant = True
            if prop_script_src:
                ok_src, prop_script_bytes, expected_prop_sha, src_err = _read_trusted_property_script_source(
                    prop_script_src,
                    svc_user=svc_user,
                )
                if not ok_src:
                    _fail_coded(
                        module,
                        "SA-SNCL-13",
                        "Property script source failed root-only / O_NOFOLLOW safety checks on DEV DB VM",
                        "Place snclone_property_script_source in a root-owned non-writable directory (e.g. /root/generate_sys_prop_updates.sh, mode 0700 root:root, no symlinks), or leave empty to skip",
                        "stage=setup_access source=%s reason=%s" % (prop_script_src, src_err),
                        secrets=all_secrets,
                    )
                prop_insp = admin_client.inspect_in_container_property_script(timeout=30)
                prop_current_sha = prop_insp.get("sha256", "")
                prop_script_compliant = (
                    prop_insp.get("ok")
                    and prop_insp.get("exists")
                    and prop_insp.get("dir_mode") == "700"
                    and prop_insp.get("dir_uid") == "0"
                    and prop_insp.get("dir_gid") == "0"
                    and prop_insp.get("file_mode") == "700"
                    and prop_insp.get("file_uid") == "0"
                    and prop_insp.get("file_gid") == "0"
                    and prop_current_sha == expected_prop_sha
                    and prop_insp.get("sha_file_ok")
                    and prop_insp.get("sha_file_value") == expected_prop_sha
                )

            db_compliant = user_exists and before_cmp["ok"] and password_ok
            cnf_compliant = cnf_content_ok and password_ok
            already_compliant = db_compliant and cnf_compliant and prop_script_compliant

            if db_compliant:
                planned_redacted = []
                exec_stmts = []
            else:
                need_revoke = user_exists and not before_cmp["ok"]
                planned_redacted = build_access_sql_plan(
                    role,
                    db_name,
                    svc_user,
                    svc_host,
                    password_literal="'<redacted>'",
                    need_revoke=need_revoke,
                    skip_triggers=skip_triggers,
                )
                exec_stmts = build_access_sql_plan(
                    role,
                    db_name,
                    svc_user,
                    svc_host,
                    password_literal=sql_string_literal(svc_password),
                    need_revoke=need_revoke,
                    skip_triggers=skip_triggers,
                )

            os_note = (
                "MariaDB + in-container %s (dir 0700, file 0600, owner %s) + optional DEV %s (0700 root) only: this job does NOT create Linux users, SSH keys, "
                "/etc/sudoers.d/svc_aap, or host backup directory permissions (follow docs/SERVICENOW_CLONE_ACCESS.md for OS setup)."
                % (client_cnf_path, container_client_user, FIXED_PROPERTY_SCRIPT_PATH)
            )

            if module.check_mode:
                module.exit_json(
                    changed=not already_compliant,
                    check_mode=True,
                    role=role,
                    host=p["host_label"],
                    container=p["container"],
                    db=db_name,
                    account="%s@%s" % (svc_user, svc_host),
                    admin_user=admin_ident,
                    identity=ident,
                    user_exists=user_exists,
                    already_compliant=already_compliant,
                    container_client_user=container_client_user,
                    client_cnf_path=client_cnf_path,
                    client_cnf_dir_mode="0700",
                    client_cnf_mode="0600",
                    client_cnf_owner=container_client_user,
                    client_cnf_compliant=cnf_compliant,
                    socket_auth_accounts=socket_auth_accounts,
                    property_script_configured=bool(prop_script_src),
                    property_script_source=prop_script_src,
                    property_script_path=FIXED_PROPERTY_SCRIPT_PATH if prop_script_src else "",
                    property_script_sha256_path=FIXED_PROPERTY_SCRIPT_SHA256_PATH if prop_script_src else "",
                    property_script_sha256=expected_prop_sha,
                    property_script_current_sha256=prop_current_sha,
                    property_script_dir_mode="0700" if prop_script_src else "",
                    property_script_file_mode="0700" if prop_script_src else "",
                    property_script_owner="root:root" if prop_script_src else "",
                    property_script_compliant=prop_script_compliant,
                    property_script_changed=(not prop_script_compliant) if prop_script_src else False,
                    before_grants=before_grants,
                    after_grants=before_grants,
                    planned_sql=planned_redacted,
                    os_note=os_note,
                    msg=(
                        "CHECK MODE: %s@%s, %s (dir 0700, file 0600, owner %s)%s on %s (%s) already match expected least-privilege state"
                        % (
                            svc_user,
                            svc_host,
                            client_cnf_path,
                            container_client_user,
                            (", and %s (0700 root, sha256=%s)" % (FIXED_PROPERTY_SCRIPT_PATH, expected_prop_sha)) if prop_script_src else "",
                            role.upper(),
                            db_name,
                        )
                        if already_compliant
                        else "CHECK MODE: would run %d SQL statement(s), %s %s (dir 0700, file 0600, owner %s)%s on %s (%s)"
                        % (
                            len(planned_redacted),
                            "keep" if cnf_compliant else "write",
                            client_cnf_path,
                            container_client_user,
                            (", and %s %s (0700 root, sha256=%s)" % ("keep" if prop_script_compliant else "copy", FIXED_PROPERTY_SCRIPT_PATH, expected_prop_sha)) if prop_script_src else "",
                            role.upper(),
                            db_name,
                        )
                    ),
                )

            if not db_compliant:
                ddl_sql = (
                    "SET SESSION sql_mode = REPLACE(@@SESSION.sql_mode, 'NO_BACKSLASH_ESCAPES', '');\n"
                    + "\n".join(exec_stmts)
                )
                rc_x, _ox, err_x = admin_client.query(ddl_sql)
                if rc_x != 0:
                    _fail_coded(
                        module,
                        "SA-SNCL-09",
                        "Failed to create/grant %s on %s MariaDB" % (account_sql, role.upper()),
                        "Verify the admin account has CREATE USER and GRANT OPTION privileges on MariaDB",
                        _safe_cause("setup_access", rc=rc_x, stderr_text=err_x),
                        secrets=all_secrets,
                    )

            if not cnf_compliant:
                ok_w, stat_str, err_w = admin_client.write_in_container_cnf(
                    client_cnf_path,
                    cnf_body,
                    client_user=container_client_user,
                    timeout=30,
                )
                if not ok_w:
                    _fail_coded(
                        module,
                        "SA-SNCL-09",
                        "Failed to write 0600 (%s) option file %s inside %s container" % (container_client_user, client_cnf_path, role.upper()),
                        "Verify admin Podman access to container %s, that user '%s' exists in the container, and that %s is writable" % (p["container"], container_client_user, client_cnf_path),
                        "stage=setup_access role=%s stat=%s err=%s" % (role, stat_str or "missing", redact_text(err_w, secrets=all_secrets)),
                        secrets=all_secrets,
                    )

            if prop_script_src and not prop_script_compliant:
                ok_ps, ps_info, err_ps = admin_client.write_in_container_property_script(
                    prop_script_bytes,
                    expected_prop_sha,
                    timeout=30,
                )
                if not ok_ps:
                    _fail_coded(
                        module,
                        "SA-SNCL-13",
                        "Failed to copy property script into DEV container at %s" % FIXED_PROPERTY_SCRIPT_PATH,
                        "Verify admin Podman access to DEV container %s and that %s is writable inside the container" % (p["container"], FIXED_PROPERTY_SCRIPT_DIR),
                        "stage=setup_access role=dev info=%s err=%s" % (ps_info, redact_text(err_ps, secrets=all_secrets)),
                        secrets=all_secrets,
                    )

            rc_ga, out_ga, err_ga = admin_client.query("SHOW GRANTS FOR %s;" % account_sql)
            if rc_ga != 0:
                _fail_coded(
                    module,
                    "SA-SNCL-09",
                    "Failed to verify grants after setup for %s on %s" % (account_sql, role.upper()),
                    "Inspect MariaDB user table",
                    _safe_cause("setup_access", rc=rc_ga, stderr_text=err_ga),
                    secrets=all_secrets,
                )
            after_raw = [ln for ln in out_ga.splitlines() if ln.strip()]
            after_grants = redact_grant_lines(after_raw)
            after_cmp = compare_grants(after_raw, role, db_name, skip_triggers=skip_triggers)
            if not after_cmp["ok"]:
                _fail_coded(
                    module,
                    "SA-SNCL-20" if after_cmp["missing"] else "SA-SNCL-21",
                    "Post-setup SHOW GRANTS did not match expected least-privilege grants on %s" % role.upper(),
                    "Inspect SHOW GRANTS output and rerun 'ServiceNow clone - set up access'",
                    "missing=%s extra=%s" % (",".join(after_cmp["missing"]), "; ".join(after_cmp["extra"])),
                    secrets=all_secrets,
                )

            # Verify dir 0700 + file 0600 owned by non-root container_client_user, and `podman exec -i -u <user> ... SELECT 1`
            post_cnf = admin_client.inspect_in_container_cnf(client_cnf_path, client_user=container_client_user, timeout=30)
            p_uid = str(post_cnf.get("expected_uid") or "")
            p_gid = str(post_cnf.get("expected_gid") or "")
            post_cnf_ok = (
                post_cnf["ok"]
                and post_cnf["exists"]
                and bool(p_uid)
                and p_uid != "0"
                and post_cnf.get("dir_mode") == "700"
                and post_cnf.get("dir_uid") == p_uid
                and post_cnf.get("dir_gid") == p_gid
                and post_cnf["mode"] == "600"
                and post_cnf["uid"] == p_uid
                and post_cnf["gid"] == p_gid
                and post_cnf["sha256"] == expected_cnf_sha
            )
            if not post_cnf_ok:
                _fail_coded(
                    module,
                    "SA-SNCL-09",
                    "In-container option file %s failed dir 0700 / file 0600 (%s) verification on %s" % (client_cnf_path, container_client_user, role.upper()),
                    "Rerun 'ServiceNow clone - set up access' as admin",
                    "stage=setup_access dir=%s:%s:%s file=%s:%s:%s expected_uid=%s"
                    % (
                        post_cnf.get("dir_mode"), post_cnf.get("dir_uid"), post_cnf.get("dir_gid"),
                        post_cnf.get("mode"), post_cnf.get("uid"), post_cnf.get("gid"), p_uid,
                    ),
                    secrets=all_secrets,
                )
            rc_s1, out_s1, err_s1 = svc_client.verify_client_cnf_select1(client_cnf_path, timeout=20)
            if rc_s1 != 0 or (out_s1.strip().splitlines() or [""])[0].strip() != "1":
                _fail_coded(
                    module,
                    "SA-SNCL-09",
                    "In-container option file %s failed SELECT 1 login verification as container user '%s' on %s" % (client_cnf_path, container_client_user, role.upper()),
                    "Verify container user '%s' can read %s and that %s@%s password matches" % (container_client_user, client_cnf_path, svc_user, svc_host),
                    _safe_cause("setup_access", rc=rc_s1, stderr_text=err_s1),
                    secrets=all_secrets,
                )

            if prop_script_src:
                post_prop = admin_client.inspect_in_container_property_script(timeout=30)
                post_prop_ok = (
                    post_prop.get("ok")
                    and post_prop.get("exists")
                    and post_prop.get("dir_mode") == "700"
                    and post_prop.get("dir_uid") == "0"
                    and post_prop.get("dir_gid") == "0"
                    and post_prop.get("file_mode") == "700"
                    and post_prop.get("file_uid") == "0"
                    and post_prop.get("file_gid") == "0"
                    and post_prop.get("sha256") == expected_prop_sha
                    and post_prop.get("sha_file_ok")
                    and post_prop.get("sha_file_value") == expected_prop_sha
                )
                if not post_prop_ok:
                    _fail_coded(
                        module,
                        "SA-SNCL-13",
                        "In-container property script %s failed 0700 root or sha256 verification on DEV" % FIXED_PROPERTY_SCRIPT_PATH,
                        "Rerun 'ServiceNow clone - set up access' as admin",
                        "stage=setup_access dir=%s:%s:%s file=%s:%s:%s sha_match=%s"
                        % (
                            post_prop.get("dir_mode"), post_prop.get("dir_uid"), post_prop.get("dir_gid"),
                            post_prop.get("file_mode"), post_prop.get("file_uid"), post_prop.get("file_gid"),
                            post_prop.get("sha256") == expected_prop_sha,
                        ),
                        secrets=all_secrets,
                    )
    except Exception as exc:
        _fail_coded(
            module,
            "SA-SNCL-09",
            "MariaDB access setup failed on %s" % role.upper(),
            "Verify container health and admin credentials",
            "stage=setup_access role=%s error=%s" % (role, type(exc).__name__),
            secrets=all_secrets,
        )

    module.exit_json(
        changed=not already_compliant,
        check_mode=False,
        role=role,
        host=p["host_label"],
        container=p["container"],
        db=db_name,
        account="%s@%s" % (svc_user, svc_host),
        admin_user=admin_ident,
        identity=ident,
        user_exists=user_exists,
        already_compliant=already_compliant,
        container_client_user=container_client_user,
        client_cnf_path=client_cnf_path,
        client_cnf_dir_mode="0700",
        client_cnf_mode="0600",
        client_cnf_owner=container_client_user,
        client_cnf_compliant=True,
        socket_auth_accounts=socket_auth_accounts,
        property_script_configured=bool(prop_script_src),
        property_script_source=prop_script_src,
        property_script_path=FIXED_PROPERTY_SCRIPT_PATH if prop_script_src else "",
        property_script_sha256_path=FIXED_PROPERTY_SCRIPT_SHA256_PATH if prop_script_src else "",
        property_script_sha256=expected_prop_sha,
        property_script_dir_mode="0700" if prop_script_src else "",
        property_script_file_mode="0700" if prop_script_src else "",
        property_script_owner="root:root" if prop_script_src else "",
        property_script_compliant=True,
        property_script_changed=(not prop_script_compliant) if prop_script_src else False,
        before_grants=before_grants,
        after_grants=after_grants,
        planned_sql=planned_redacted,
        os_note=os_note,
    )


def _action_check_access(module, p):
    """Read-only verification of sudoers, podman inspect, in-container option file login, SHOW GRANTS, 10.6.x, dump client, and host backup dir."""
    access_role = str(p.get("access_role") or "prod_db").strip().lower()
    result = {
        "changed": False,
        "host": p["host_label"],
        "access_role": access_role,
        "container": p["container"],
        "db": p["db_name"],
        "sudo": {"checked": False, "list_ok": True, "error": "", "eval": {}, "note": "sudo check disabled"},
    }

    # 1. Sudoers check (parse `sudo -n -l` without executing anything harmful)
    prop_enabled = access_role == "dev_db" and bool(p.get("property_script_enabled", False))
    if p.get("check_sudo"):
        rc_s, out_s, _err_s = _run_cmd([p.get("sudo_bin") or "sudo", "-n", "-l"], timeout=20)
        if rc_s != 0:
            result["sudo"] = {
                "checked": True,
                "list_ok": False,
                "error": "sudo -n -l returned rc=%d" % rc_s,
                "eval": {"ok": False},
                "note": "",
            }
        else:
            ev = evaluate_sudo_access(
                out_s,
                role=access_role,
                container=p["container"],
                dev_units=p.get("dev_units") or (),
                podman_bin=p["podman_bin"],
                systemctl_bin=p.get("systemctl_bin") or "/usr/bin/systemctl",
                client_bin=p.get("mariadb_client_bin") or "mariadb",
                dump_bin=p.get("mariadb_dump_bin") or "mariadb-dump",
                require_property_script=prop_enabled,
                container_client_user=p.get("container_client_user") or DEFAULT_CONTAINER_CLIENT_USER,
            )
            result["sudo"] = {
                "checked": True,
                "list_ok": True,
                "error": "",
                "eval": ev,
                "note": "",
            }

    if access_role == "dev_db":
        prop_sudo_ok = True
        if prop_enabled and p.get("check_sudo"):
            ev_map = (result["sudo"].get("eval") or {})
            miss = list(ev_map.get("missing_required") or ())
            prop_sudo_ok = bool(result["sudo"].get("list_ok")) and not any(FIXED_PROPERTY_SCRIPT_PATH in m for m in miss)
        result["property_script_check"] = {
            "configured": prop_enabled,
            "container_path": FIXED_PROPERTY_SCRIPT_PATH,
            "sudo_rule_ok": prop_sudo_ok,
            "verification_scope": "set_up_time_only",
        }

    if access_role == "dev_app":
        module.exit_json(**result)

    # 2. DB host checks (prod_db, dev_db)
    db_role = "prod" if access_role == "prod_db" else "dev"
    db_name = p["db_name"]
    skip_triggers = bool(p.get("dump_skip_triggers", False))
    try:
        client = _make_client(p, timeout=60)
    except ValueError as exc:
        result.update({
            "container_running": False,
            "container_state": "invalid_config",
            "auth_ok": False,
            "auth_error": str(exc),
        })
        module.exit_json(**result)

    insp = client.inspect_container()
    result.update({
        "container_running": insp["running"],
        "container_state": insp["state"],
        "container_id": insp["id"],
        "container_image": insp["image"],
        "container_error": ("rc=%d" % insp["rc"]) if insp["rc"] != 0 else "",
        "client_cnf": client.client_cnf,
        "container_client_user": client.container_client_user,
        "binaries": {},
        "auth_ok": False,
        "auth_error": "",
        "version": "",
        "current_user": "",
        "session_user": "",
        "grants_check": {},
        "client_user_socket_check": {"checked": False, "client_user": client.container_client_user, "socket_login_ok": False, "has_privileges": False, "account": "", "privileges": []},
        "backup_access": {"checked": False, "ok": True, "detail": "", "error": ""},
    })

    if not insp["running"]:
        module.exit_json(**result)

    ok_bins, bins, bin_err = client.detect_binaries()
    result["binaries"] = bins
    if not ok_bins:
        result["auth_error"] = bin_err

    # 3. Verify in-container option file exists & authenticates (`mariadb --defaults-file=... -e 'SELECT 1'`),
    #    then read version and exact SHOW GRANTS as svc_aap.
    if bins.get("client"):
        try:
            with client:
                rc_s1, out_s1, err_s1 = client.verify_client_cnf_select1(timeout=20)
                if rc_s1 != 0 or (out_s1.strip().splitlines() or [""])[0].strip() != "1":
                    result["auth_ok"] = False
                    result["auth_error"] = "client_cnf=%s %s" % (client.client_cnf, _safe_cause("check_access", rc=rc_s1, stderr_text=err_s1))
                else:
                    rc_v, out_v, err_v = client.query("SELECT VERSION(), CURRENT_USER(), USER(), IFNULL(@@socket, '');")
                    if rc_v != 0:
                        result["auth_ok"] = False
                        result["auth_error"] = _safe_cause("check_access", rc=rc_v, stderr_text=err_v)
                    else:
                        result["auth_ok"] = True
                        parts = (out_v.strip().splitlines() or [""])[0].split("\t")
                        result["version"] = parts[0].strip() if len(parts) > 0 else ""
                        result["current_user"] = parts[1].strip() if len(parts) > 1 else ""
                        result["session_user"] = parts[2].strip() if len(parts) > 2 else ""
                        server_socket = parts[3].strip() if len(parts) > 3 else ""

                        rc_g, out_g, err_g = client.query("SHOW GRANTS FOR CURRENT_USER();")
                        if rc_g != 0:
                            result["grants_check"] = {
                                "ok": False,
                                "missing": ["SHOW GRANTS failed (%s)" % _safe_cause("check_access", rc=rc_g, stderr_text=err_g)],
                                "extra": [],
                                "redacted_grants": [],
                            }
                        else:
                            ok_id, clean_db = validate_identifier(db_name, "db_name")
                            if ok_id:
                                result["grants_check"] = compare_grants(out_g, db_role, clean_db, skip_triggers=skip_triggers)
                            else:
                                result["grants_check"] = {
                                    "ok": False,
                                    "missing": [clean_db],
                                    "extra": [],
                                    "redacted_grants": redact_grant_lines(out_g),
                                }

                        # Warn if container client OS user (default 'mysql') has a Unix socket login with privileges.
                        result["client_user_socket_check"] = client.probe_client_user_socket_login(
                            socket_path=server_socket,
                            timeout=15,
                        )
        except Exception as exc:
            result["auth_ok"] = False
            result["auth_error"] = "check_access_error:%s" % type(exc).__name__

    # 4. Host backup directory write/unlink check (container never reads or writes /backup; safe with NFS root_squash).
    b_host = str(p.get("backup_host_dir") or "").strip()
    if b_host:
        result["backup_access"]["checked"] = True
        fname = ".snclone_probe_%d_%s.tmp" % (os.getpid(), uuid.uuid4().hex[:10])
        h_probe = os.path.join(b_host, fname)
        bk_errs = []
        bk_details = []
        created = False
        try:
            if not os.path.isdir(b_host):
                bk_errs.append("backup_host_dir %s does not exist" % b_host)
            else:
                fd_pr = _open_secure_excl(h_probe, mode=0o600)
                created = True
                with os.fdopen(fd_pr, "w", encoding="utf-8") as fh_pr:
                    fh_pr.write("ok\n")
                    fh_pr.flush()
                    os.fsync(fh_pr.fileno())
                bk_details.append("host 0600 write/unlink OK")
        except OSError as exc:
            bk_errs.append("host cannot write %s (errno=%s)" % (b_host, exc.errno))
        finally:
            if created:
                try:
                    os.unlink(h_probe)
                except OSError as exc:
                    bk_errs.append("failed to delete backup probe %s (errno=%s)" % (fname, exc.errno))

        result["backup_access"]["ok"] = len(bk_errs) == 0
        result["backup_access"]["error"] = "; ".join(bk_errs)
        result["backup_access"]["detail"] = ", ".join(bk_details)

    module.exit_json(**result)


def main():
    os.umask(0o077)
    module = AnsibleModule(
        argument_spec=dict(
            action=dict(
                type="str",
                required=True,
                choices=[
                    "probe_db",
                    "init_run_dir",
                    "read_marker",
                    "clear_marker",
                    "write_marker",
                    "prod_dump",
                    "verify_dump_file",
                    "dev_export",
                    "drop_create",
                    "restore_prod",
                    "reimport_dev",
                    "apply_props",
                    "resets",
                    "sso",
                    "saml",
                    "final_verify",
                    "setup_access",
                    "check_access",
                ],
            ),
            podman_bin=dict(type="str", default="podman"),
            use_sudo=dict(type="bool", default=False),
            sudo_bin=dict(type="str", default="sudo"),
            exec_as_root=dict(type="bool", default=False),
            mariadb_client_bin=dict(type="str", default="mariadb"),
            mariadb_dump_bin=dict(type="str", default="mariadb-dump"),
            dump_skip_triggers=dict(type="bool", default=False),
            container=dict(type="str", default="mariadb"),
            container_client_user=dict(type="str", default=DEFAULT_CONTAINER_CLIENT_USER),
            host_label=dict(type="str", default=""),
            probe_role=dict(type="str", default="dev"),
            probe_only=dict(type="bool", default=False),
            db_name=dict(type="str", default=""),
            client_cnf=dict(type="str", default=DEFAULT_CLIENT_CNF),
            defaults_file=dict(type="str", default=""),
            db_user=dict(type="str", default=""),
            db_password=dict(type="str", default="", no_log=True),
            service_user=dict(type="str", default=DEFAULT_SERVICE_USER),
            service_password=dict(type="str", default="", no_log=True),
            service_host=dict(type="str", default="localhost"),
            access_role=dict(type="str", default="prod_db"),
            dev_units=dict(type="list", elements="str", default=[]),
            systemctl_bin=dict(type="str", default="systemctl"),
            check_sudo=dict(type="bool", default=False),
            expected_mariadb_prefix=dict(type="str", default="10.6."),
            allow_extra_grants=dict(type="bool", default=False),
            backup_container_dir=dict(type="str", default="/backup"),
            backup_host_dir=dict(type="str", default="/mnt/nfs_share/mariadb_backup"),
            run_id=dict(type="str", default=""),
            stage=dict(type="str", default=""),
            predecessor_stage=dict(type="str", default=""),
            clear_own_marker=dict(type="bool", default=False),
            attempt=dict(type="int", default=1),
            write_final_marker=dict(type="bool", default=True),
            keep_tables=dict(type="list", elements="str", default=[]),
            non_empty_prod_tables=dict(type="list", elements="str", default=[]),
            property_script_source=dict(type="str", default=""),
            property_script_enabled=dict(type="bool", default=False),
            runtime_reset_tables=dict(type="list", elements="str", default=[]),
            email_disable_properties=dict(type="list", elements="str", default=[]),
            sso_redirect_property=dict(type="str", default="glide.authenticate.sso.redirect.idp"),
            keystore_properties=dict(type="list", elements="str", default=[]),
            saml_issuer=dict(type="str", default=""),
            saml_service_url=dict(type="str", default=""),
            saml_audience=dict(type="str", default=""),
            saml_prod_domain=dict(type="str", default=""),
            marker_data=dict(type="dict", default={}),
            plan_data=dict(type="dict", default={}),
            expected_sha256=dict(type="str", default=""),
            dump_filename=dict(type="str", default=""),
            mountinfo_path=dict(type="str", default="/proc/self/mountinfo"),
            command_timeout=dict(type="int", default=14400),
        ),
        supports_check_mode=True,
    )

    p = module.params
    dispatch = {
        "probe_db": _action_probe_db,
        "init_run_dir": _action_init_run_dir,
        "read_marker": _action_read_marker,
        "clear_marker": _action_clear_marker,
        "write_marker": _action_write_marker,
        "prod_dump": _action_prod_dump,
        "verify_dump_file": _action_verify_dump_file,
        "dev_export": _action_dev_export,
        "drop_create": _action_drop_create,
        "restore_prod": _action_restore_prod,
        "reimport_dev": _action_reimport_dev,
        "apply_props": _action_apply_props,
        "resets": _action_resets,
        "sso": _action_sso,
        "saml": _action_saml,
        "final_verify": _action_final_verify,
        "setup_access": _action_setup_access,
        "check_access": _action_check_access,
    }
    dispatch[p["action"]](module, p)


if __name__ == "__main__":
    main()
