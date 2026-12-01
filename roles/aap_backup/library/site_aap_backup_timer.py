#!/usr/bin/python
# -*- coding: utf-8 -*-
"""AAP backup optional host-side systemd --user timer (1.148.3, roles/aap_backup, playbooks/aap_backup_timer.yml):
Installs or removes a systemd --user service + timer for aap_backup_user (default ansible) on the AAP host.
Runs the same CLI backup (playbooks/aap_backup.yml) and optional air-gap bundle (playbooks/aap_backup_bundle.yml)
with the existing lock (.aap-backup.lock), finally-restart guard, and retention, plus optional result mail via the
site mail relay settings (report_email_smtp_*).
OFF by default. Shell-only on the AAP host as ansible; NEVER runs from inside an AAP job.
Standard library only; Python 3.6+ compatible.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_aap_backup_timer
short_description: Install or remove the optional host-side systemd --user timer for AAP backup
description:
  - Manages a systemd --user service, timer, and runner script for aap_backup_user on the AAP host.
  - Never runs from inside an AAP job (stops with SA-AAPBK-16).
  - Requires loginctl enable-linger <backup_user> when enabled=true (stops with SA-AAPBK-16 + fix line if off).
options:
  enabled:
    description: Install and enable the timer when true; disable and remove unit + runner files when false.
    type: bool
    default: false
  on_calendar:
    description: systemd OnCalendar expression (default "Sun *-*-* 02:00:00").
    type: str
    default: "Sun *-*-* 02:00:00"
  timezone:
    description: IANA time zone appended to on_calendar when none is already present (default Europe/Berlin).
    type: str
    default: Europe/Berlin
  bundle:
    description: Also run playbooks/aap_backup_bundle.yml after a verified backup succeeds.
    type: bool
    default: false
  email_to:
    description: Optional recipient email address(es) for timer result mail via the site mail relay settings.
    type: raw
    default: []
  unit_name:
    description: Base name for systemd --user units (<name>.service, <name>.timer).
    type: str
    default: sa-aap-backup
  backup_user:
    description: Non-root AAP installation owner account (default ansible).
    type: str
    default: ansible
  backup_home:
    description: Home directory of backup_user.
    type: str
    required: true
  repo_dir:
    description: Absolute path to the local site-automation checkout on the AAP host.
    type: str
    required: true
  ansible_playbook_bin:
    description: Path or command name for ansible-playbook.
    type: str
    default: ansible-playbook
  systemctl_bin:
    description: Path or command name for systemctl.
    type: str
    default: systemctl
  loginctl_bin:
    description: Path or command name for loginctl.
    type: str
    default: loginctl
  systemd_analyze_bin:
    description: Path or command name for systemd-analyze (used to validate OnCalendar when available).
    type: str
    default: systemd-analyze
  unit_dir:
    description: Override directory for systemd --user units (default <backup_home>/.config/systemd/user).
    type: str
    default: ''
  runner_path:
    description: Override path for the helper runner script.
    type: str
    default: ''
  awx_job_id:
    description: AAP job ID if launched from AAP (causes immediate SA-AAPBK-16 stop).
    type: str
    default: ''
  smtp_host:
    description: Site mail relay host (report_email_smtp_host).
    type: str
    default: ''
  smtp_port:
    description: Site mail relay port (report_email_smtp_port).
    type: int
    default: 25
  email_from:
    description: Site mail sender address (report_email_from).
    type: str
    default: ''
  email_security:
    description: SMTP transport security (starttls, ssl, or none).
    type: str
    default: starttls
  email_ca_path:
    description: Optional CA bundle path for SMTP TLS verification (report_email_ca_path).
    type: str
    default: ''
  email_subject_prefix:
    description: Subject prefix for result mail (report_email_subject_prefix).
    type: str
    default: "[AAP]"
author: site-automation (1.148.3)
'''

import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import traceback
import uuid

try:
    from ansible.module_utils.basic import AnsibleModule
except ImportError:
    AnsibleModule = None

TZ_RE = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*$")
UNIT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]{0,63}$")
CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")

_SECRET_KV_RE = re.compile(
    r"(?i)(\b[A-Za-z0-9_.-]*(?:password|passwd|secret|token|api[_-]?key|vault[_-]?pass|private[_-]?key)[A-Za-z0-9_.-]*\s*[=:]\s*)(?:'[^']*'|\"[^\"]*\"|[^\s,;]+)"
)
_SECRET_AUTH_RE = re.compile(r"(?i)(\b(?:Bearer|Basic|Token)\s+)([^\s,;\"']+)")
_SECRET_URL_RE = re.compile(r"(?i)([a-z][a-z0-9+.-]*://[^/\s:@]+:)([^/\s@]+)(@)")


def _redact_secrets(text):
    s = str(text or "")
    if not s:
        return ""
    s = _SECRET_URL_RE.sub(r"\1<redacted>\3", s)
    s = _SECRET_AUTH_RE.sub(r"\1<redacted>", s)
    s = _SECRET_KV_RE.sub(r"\1<redacted>", s)
    return s


def _format_exception(exc):
    tb = getattr(exc, "__traceback__", None)
    if tb is None:
        tb = sys.exc_info()[2]
    loc = ""
    if tb is not None:
        try:
            frames = traceback.extract_tb(tb)
            if frames:
                last = frames[-1]
                loc = " (%s:%d)" % (os.path.basename(last.filename), last.lineno)
        except Exception:
            loc = ""
    msg_lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip()]
    last_line = _redact_secrets(msg_lines[-1]) if msg_lines else ""
    head = "%s: %s" % (type(exc).__name__, last_line) if last_line else type(exc).__name__
    return "%s%s" % (head, loc)


def _timer_stop(summary, cause, extra_text=""):
    code = "SA-AAPBK-16"
    anchor = code.lower()
    one_line = " ".join(str(summary or "").splitlines()).strip().rstrip(".")
    headline = "%s: %s. See docs/AAP_BACKUP.md#%s" % (code, one_line, anchor)
    clean_cause = " ".join(_redact_secrets(cause).splitlines()).strip()
    now_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    try:
        log_path = os.path.abspath(
            os.path.join(
                tempfile.gettempdir(),
                "sa-aap-backup-timer-%s-%d-%s.log" % (now_str, os.getpid(), uuid.uuid4().hex[:6]),
            )
        )
        lines = [
            "time=%s" % now_str,
            "code=%s" % code,
            "summary=%s" % headline,
            "cause=%s" % clean_cause,
        ]
        if extra_text:
            lines.append("--- details ---")
            lines.append(_redact_secrets(extra_text))
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        os.chmod(log_path, 0o600)
    except Exception as exc:
        log_path = "shell output (log file unavailable: %s)" % type(exc).__name__
    msg = "%s\nCause: %s | Log: %s" % (headline, clean_cause, log_path)
    return {
        "failed": True,
        "stop_code": code,
        "cause": clean_cause,
        "log_path": log_path,
        "doc_ref": "docs/AAP_BACKUP.md#%s" % anchor,
        "msg": msg,
    }


def _run_cmd(argv, timeout=30):
    try:
        proc = subprocess.run(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        return (
            proc.returncode,
            proc.stdout.decode("utf-8", "replace"),
            proc.stderr.decode("utf-8", "replace"),
        )
    except FileNotFoundError:
        return 127, "", "command not found: %s" % argv[0]
    except Exception as exc:
        return 126, "", _format_exception(exc)


def normalize_email_list(raw):
    if raw is None or raw == "":
        return []
    if isinstance(raw, (list, tuple)):
        items = [str(x).strip() for x in raw if str(x).strip()]
    else:
        items = [x.strip() for x in re.split(r"[\s,;]+", str(raw)) if x.strip()]
    out = []
    seen = set()
    for addr in items:
        if CTRL_RE.search(addr) or "@" not in addr or " " in addr:
            raise ValueError("invalid email recipient %r" % addr)
        low = addr.lower()
        if low not in seen:
            seen.add(low)
            out.append(addr)
    return out


def format_on_calendar(on_calendar, timezone="Europe/Berlin"):
    """Validate and normalize a systemd OnCalendar string with Europe/Berlin (or explicit TZ)."""
    expr = str(on_calendar or "").strip()
    if not expr or CTRL_RE.search(expr):
        raise ValueError("invalid aap_backup_timer_on_calendar %r (must be a non-empty single-line systemd OnCalendar expression)" % on_calendar)
    tz = str(timezone or "Europe/Berlin").strip()
    if not tz or not TZ_RE.match(tz):
        raise ValueError("invalid aap_backup_timer_timezone %r (use an IANA zone such as Europe/Berlin)" % timezone)
    tokens = expr.split()
    last = tokens[-1]
    has_tz = (last.upper() == "UTC") or ("/" in last and bool(TZ_RE.match(last)))
    return expr if has_tz else ("%s %s" % (expr, tz))


def _validate_calendar_with_systemd(expr, systemd_analyze_bin="systemd-analyze"):
    if not systemd_analyze_bin:
        return
    resolved = systemd_analyze_bin if os.path.isabs(systemd_analyze_bin) else shutil.which(systemd_analyze_bin)
    if not resolved or not os.access(resolved, os.X_OK):
        return
    rc, out, err = _run_cmd([resolved, "calendar", expr], timeout=15)
    if rc != 0:
        detail = (err or out or "rc=%d" % rc).strip().splitlines()[-1]
        raise ValueError("systemd-analyze calendar rejected %r: %s" % (expr, detail))


def detect_aap_job(params, env=None):
    env = os.environ if env is None else env
    for key in ("awx_job_id",):
        v = str(params.get(key) or "").strip()
        if v:
            return "%s=%s" % (key, v)
    for key in ("AWX_JOB_ID", "TOWER_JOB_ID"):
        v = str(env.get(key) or "").strip()
        if v:
            return "%s=%s" % (key, v)
    return ""


def check_linger(backup_user, loginctl_bin="loginctl"):
    """Verify systemd user linger is enabled for backup_user via loginctl show-user."""
    rc, out, err = _run_cmd([loginctl_bin, "show-user", backup_user, "-p", "Linger", "--value"], timeout=15)
    raw = out.strip()
    val = raw.lower()
    if val.startswith("linger="):
        val = val.split("=", 1)[1].strip()
    ok = (rc == 0 and val == "yes")
    return ok, rc, raw, err.strip()


def render_timer_unit(unit_name, on_calendar_expr):
    lines = [
        "# Managed by site-automation (playbooks/aap_backup_timer.yml)",
        "[Unit]",
        "Description=Scheduled AAP backup timer (site-automation)",
        "",
        "[Timer]",
        "OnCalendar=%s" % on_calendar_expr,
        "Persistent=true",
        "Unit=%s.service" % unit_name,
        "",
        "[Install]",
        "WantedBy=timers.target",
        "",
    ]
    return "\n".join(lines)


def render_service_unit(repo_dir, runner_path):
    lines = [
        "# Managed by site-automation (playbooks/aap_backup_timer.yml)",
        "[Unit]",
        "Description=Scheduled AAP backup (site-automation)",
        "After=network-online.target",
        "",
        "[Service]",
        "Type=oneshot",
        "UMask=0077",
        "WorkingDirectory=%s" % repo_dir,
        "ExecStart=/bin/bash %s" % shlex.quote(runner_path),
        "",
    ]
    return "\n".join(lines)


def render_runner_script(repo_dir, ansible_playbook_bin, bundle=False, email_cfg=None):
    q_repo = shlex.quote(repo_dir)
    q_ap = shlex.quote(ansible_playbook_bin)
    lines = [
        "#!/usr/bin/env bash",
        "# Managed by site-automation (playbooks/aap_backup_timer.yml)",
        "# Runs the same CLI backup (and optional air-gap bundle) with the existing lock, finally-restart guard and retention.",
        "set -u",
        "umask 077",
        "",
        "REPO_DIR=%s" % q_repo,
        "ANSIBLE_PLAYBOOK_BIN=%s" % q_ap,
        "RUN_LOG=$(mktemp \"${TMPDIR:-/tmp}/sa-aap-backup-run.XXXXXX\")",
        "chmod 0600 \"$RUN_LOG\" 2>/dev/null || true",
        "trap 'rm -f \"${RUN_LOG:-}\"' EXIT",
        "",
        "START_UTC=$(date -u +%Y-%m-%dT%H:%M:%SZ)",
        "cd \"$REPO_DIR\" || exit 2",
        "",
        "\"$ANSIBLE_PLAYBOOK_BIN\" -i localhost, -c local -e target=localhost playbooks/aap_backup.yml >\"$RUN_LOG\" 2>&1",
        "BACKUP_RC=$?",
        "cat \"$RUN_LOG\"",
        "",
        "BUNDLE_RC=0",
        "FINAL_RC=$BACKUP_RC",
    ]
    if bundle:
        lines += [
            "if [ \"$BACKUP_RC\" -eq 0 ]; then",
            "  printf '\\n--- AAP air-gap bundle (playbooks/aap_backup_bundle.yml) ---\\n' >>\"$RUN_LOG\"",
            "  \"$ANSIBLE_PLAYBOOK_BIN\" -i localhost, -c local -e target=localhost playbooks/aap_backup_bundle.yml >>\"$RUN_LOG\" 2>&1",
            "  BUNDLE_RC=$?",
            "  FINAL_RC=$BUNDLE_RC",
            "  tail -n 200 \"$RUN_LOG\"",
            "fi",
        ]
    lines += [
        "END_UTC=$(date -u +%Y-%m-%dT%H:%M:%SZ)",
    ]
    if email_cfg and email_cfg.get("to"):
        cfg_json = json.dumps({
            "to": email_cfg["to"],
            "from": email_cfg["from"],
            "host": email_cfg["host"],
            "port": int(email_cfg["port"]),
            "security": email_cfg["security"],
            "ca_path": email_cfg.get("ca_path") or "",
            "subject_prefix": email_cfg.get("subject_prefix") or "[AAP]",
            "bundle": bool(bundle),
        }, sort_keys=True)
        lines += [
            "",
            "# Send result email via the site mail relay settings (report_email_smtp_*)",
            "export SA_AAPBK_MAIL_CFG=%s" % shlex.quote(cfg_json),
            "export SA_AAPBK_RUN_LOG=\"$RUN_LOG\"",
            "export SA_AAPBK_START_UTC=\"$START_UTC\"",
            "export SA_AAPBK_END_UTC=\"$END_UTC\"",
            "export SA_AAPBK_BACKUP_RC=\"$BACKUP_RC\"",
            "export SA_AAPBK_BUNDLE_RC=\"$BUNDLE_RC\"",
            "export SA_AAPBK_FINAL_RC=\"$FINAL_RC\"",
            "python3 - <<'PYMAIL'",
            "import json, os, re, smtplib, socket, ssl",
            "from email.mime.text import MIMEText",
            "cfg = json.loads(os.environ['SA_AAPBK_MAIL_CFG'])",
            "host = socket.getfqdn()",
            "brc = int(os.environ.get('SA_AAPBK_BACKUP_RC', '1'))",
            "rrc = int(os.environ.get('SA_AAPBK_BUNDLE_RC', '0'))",
            "frc = int(os.environ.get('SA_AAPBK_FINAL_RC', '1'))",
            "status = 'OK' if frc == 0 else ('FAILED (rc=%d)' % frc)",
            "prefix = (cfg.get('subject_prefix') or '[AAP]').strip()",
            "subj = ('%s AAP backup %s: %s' % (prefix, status, host)).strip()",
            "try:",
            "    with open(os.environ['SA_AAPBK_RUN_LOG'], 'r', encoding='utf-8', errors='replace') as fh:",
            "        raw_lines = fh.read().splitlines()",
            "except Exception as exc:",
            "    raw_lines = ['(could not read run log: %s)' % exc]",
            "tail = '\\n'.join(raw_lines[-80:])",
            "tail = re.sub(r'(?i)(\\b[A-Za-z0-9_.-]*(?:password|passwd|secret|token|api[_-]?key|vault[_-]?pass)[A-Za-z0-9_.-]*\\s*[=:]\\s*)\\S+', r'\\1<redacted>', tail)",
            "body_lines = [",
            "    'AAP host-side scheduled backup result: %s' % status,",
            "    'Host: %s' % host,",
            "    'Started (UTC): %s' % os.environ.get('SA_AAPBK_START_UTC', ''),",
            "    'Finished (UTC): %s' % os.environ.get('SA_AAPBK_END_UTC', ''),",
            "    'Backup exit code: %d' % brc,",
            "]",
            "if cfg.get('bundle'):",
            "    body_lines.append('Bundle exit code: %d' % rrc if brc == 0 else 'Bundle: skipped (backup failed)')",
            "body_lines += ['', '--- Output tail ---', tail]",
            "msg = MIMEText('\\n'.join(body_lines) + '\\n', 'plain', 'utf-8')",
            "msg['Subject'] = subj",
            "msg['From'] = cfg['from']",
            "msg['To'] = ', '.join(cfg['to'])",
            "sec = (cfg.get('security') or 'starttls').lower()",
            "ca = cfg.get('ca_path') or None",
            "ctx = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()",
            "try:",
            "    if sec == 'ssl':",
            "        srv = smtplib.SMTP_SSL(cfg['host'], int(cfg['port']), timeout=30, context=ctx)",
            "    else:",
            "        srv = smtplib.SMTP(cfg['host'], int(cfg['port']), timeout=30)",
            "    with srv:",
            "        srv.ehlo()",
            "        if sec == 'starttls':",
            "            srv.starttls(context=ctx)",
            "            srv.ehlo()",
            "        user = os.environ.get('SMTP_USERNAME', '')",
            "        pw = os.environ.get('SMTP_PASSWORD', '')",
            "        if sec != 'none' and user and pw:",
            "            srv.login(user, pw)",
            "        srv.sendmail(cfg['from'], cfg['to'], msg.as_string())",
            "except Exception as exc:",
            "    print('WARNING: failed to send backup result mail: %s' % exc)",
            "PYMAIL",
        ]
    lines += [
        "",
        "exit \"$FINAL_RC\"",
        "",
    ]
    return "\n".join(lines)


def _atomic_write_text(path, content, mode):
    parent = os.path.dirname(path)
    if not os.path.isdir(parent):
        os.makedirs(parent, mode=0o700)
    tmp = "%s.tmp.%d.%s" % (path, os.getpid(), uuid.uuid4().hex[:6])
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _file_matches(path, content, mode):
    if not os.path.isfile(path) or os.path.islink(path):
        return False
    try:
        st = os.stat(path)
        if (st.st_mode & 0o777) != mode:
            return False
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read() == content
    except OSError:
        return False


def reconcile_timer(params, check_mode=False, env=None):
    enabled = bool(params.get("enabled", False))
    backup_user = str(params.get("backup_user") or "ansible").strip()
    if not USER_RE.match(backup_user):
        return _timer_stop(
            "Invalid aap_backup_user for host-side timer - set a valid Linux account name",
            "aap_backup_user=%r does not match safe username format" % backup_user,
        )

    # 1. Never runs from inside an AAP job
    aap_ctx = detect_aap_job(params, env=env)
    if aap_ctx:
        flag = "true" if enabled else "false"
        cli = "ansible-playbook -i localhost, -c local -e target=localhost -e aap_backup_timer_enabled=%s playbooks/aap_backup_timer.yml" % flag
        return _timer_stop(
            "Host-side backup timer cannot run from inside an AAP job - SSH to the AAP host as %s and run: %s" % (backup_user, cli),
            "Detected AAP job environment (%s); playbooks/aap_backup_timer.yml is shell-only on the AAP host" % aap_ctx,
        )

    unit_name = str(params.get("unit_name") or "sa-aap-backup").strip()
    if not UNIT_NAME_RE.match(unit_name):
        return _timer_stop(
            "Invalid aap_backup_timer_unit_name - use letters, digits, '.', '_' or '-' only",
            "unit_name=%r failed validation" % unit_name,
        )

    backup_home = str(params.get("backup_home") or "").strip()
    repo_dir = str(params.get("repo_dir") or "").strip()
    if not backup_home or not os.path.isabs(backup_home):
        return _timer_stop(
            "Invalid backup_home path for host-side timer - verify aap_backup_user account",
            "backup_home=%r is not an absolute path" % backup_home,
        )
    if enabled and (not repo_dir or not os.path.isabs(repo_dir)):
        return _timer_stop(
            "Invalid repo_dir for host-side timer - run playbooks/aap_backup_timer.yml from your local site-automation checkout",
            "repo_dir=%r is not an absolute path" % repo_dir,
        )

    unit_dir_override = str(params.get("unit_dir") or "").strip()
    unit_dir = unit_dir_override if unit_dir_override else os.path.join(backup_home, ".config", "systemd", "user")
    runner_override = str(params.get("runner_path") or "").strip()
    if runner_override:
        runner_path = runner_override
    elif unit_dir_override:
        runner_path = os.path.join(unit_dir, "%s-run.sh" % unit_name)
    else:
        runner_path = os.path.join(backup_home, ".local", "share", "site-automation", "%s-run.sh" % unit_name)

    service_unit = "%s.service" % unit_name
    timer_unit = "%s.timer" % unit_name
    service_path = os.path.join(unit_dir, service_unit)
    timer_path = os.path.join(unit_dir, timer_unit)
    systemctl_bin = str(params.get("systemctl_bin") or "systemctl").strip()
    loginctl_bin = str(params.get("loginctl_bin") or "loginctl").strip()
    systemd_analyze_bin = str(params.get("systemd_analyze_bin") or "systemd-analyze").strip()
    ap_bin = str(params.get("ansible_playbook_bin") or "ansible-playbook").strip()

    # 2. Disable / remove path (aap_backup_timer_enabled: false)
    if not enabled:
        present = [p for p in (timer_path, service_path, runner_path) if os.path.lexists(p)]
        en_rc, _, _ = _run_cmd([systemctl_bin, "--user", "is-enabled", timer_unit], timeout=15)
        act_rc, _, _ = _run_cmd([systemctl_bin, "--user", "is-active", timer_unit], timeout=15)
        unit_on = (en_rc == 0 or act_rc == 0)
        if not present and not unit_on:
            return {
                "changed": False,
                "enabled": False,
                "action_taken": "absent",
                "unit_name": unit_name,
                "paths": {"service": service_path, "timer": timer_path, "runner": runner_path},
                "msg": "Host-side AAP backup timer (%s) is already absent." % timer_unit,
            }
        if check_mode:
            return {
                "changed": True,
                "enabled": False,
                "action_taken": "would_remove",
                "unit_name": unit_name,
                "paths": {"service": service_path, "timer": timer_path, "runner": runner_path},
                "msg": "Would disable and remove host-side AAP backup timer (%s)." % timer_unit,
            }
        # Best-effort stop/disable before deleting unit files (tolerates linger already off)
        _run_cmd([systemctl_bin, "--user", "disable", "--now", timer_unit], timeout=30)
        for p in (timer_path, service_path, runner_path):
            if os.path.lexists(p):
                try:
                    os.unlink(p)
                except OSError as exc:
                    return _timer_stop(
                        "Failed to remove host-side backup timer file - check permissions for %s" % backup_user,
                        _format_exception(exc),
                        extra_text="path=%s" % p,
                    )
        _run_cmd([systemctl_bin, "--user", "daemon-reload"], timeout=30)
        return {
            "changed": True,
            "enabled": False,
            "action_taken": "removed",
            "unit_name": unit_name,
            "paths": {"service": service_path, "timer": timer_path, "runner": runner_path},
            "msg": "Disabled and removed host-side AAP backup timer (%s)." % timer_unit,
        }

    # 3. Enable / install path (aap_backup_timer_enabled: true)
    try:
        on_cal = format_on_calendar(
            params.get("on_calendar", "Sun *-*-* 02:00:00"),
            params.get("timezone", "Europe/Berlin"),
        )
        _validate_calendar_with_systemd(on_cal, systemd_analyze_bin=systemd_analyze_bin)
        email_to = normalize_email_list(params.get("email_to"))
    except ValueError as exc:
        return _timer_stop(
            "Invalid host-side backup timer setting - fix aap_backup_timer_on_calendar, timezone, or aap_backup_timer_email_to",
            _format_exception(exc),
            extra_text="".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
        )

    email_cfg = None
    if email_to:
        smtp_host = str(params.get("smtp_host") or "").strip()
        email_from = str(params.get("email_from") or "").strip()
        email_sec = str(params.get("email_security") or "starttls").strip().lower()
        smtp_port = int(params.get("smtp_port") or 25)
        email_ca = str(params.get("email_ca_path") or "").strip()
        subj_prefix = str(params.get("email_subject_prefix") or "[AAP]").strip()
        if not smtp_host or not email_from:
            return _timer_stop(
                "Timer result mail requires site mail relay settings - set report_email_smtp_host and report_email_from in playbooks/group_vars/all.yml (or leave aap_backup_timer_email_to empty)",
                "aap_backup_timer_email_to is non-empty (%d recipient(s)) but report_email_smtp_host=%r, report_email_from=%r" % (
                    len(email_to), smtp_host, email_from
                ),
            )
        if email_sec not in ("starttls", "ssl", "none"):
            return _timer_stop(
                "Invalid report_email_security for timer result mail - use starttls, ssl, or none",
                "report_email_security=%r is not one of starttls, ssl, none" % email_sec,
            )
        if smtp_port < 1 or smtp_port > 65535:
            return _timer_stop(
                "Invalid report_email_smtp_port for timer result mail - use a port between 1 and 65535",
                "report_email_smtp_port=%r is out of range" % smtp_port,
            )
        email_cfg = {
            "to": email_to,
            "from": email_from,
            "host": smtp_host,
            "port": smtp_port,
            "security": email_sec,
            "ca_path": email_ca,
            "subject_prefix": subj_prefix,
        }

    # Verify loginctl enable-linger <backup_user>
    linger_ok, lrc, lout, lerr = check_linger(backup_user, loginctl_bin=loginctl_bin)
    if not linger_ok:
        return _timer_stop(
            "systemd user linger is off for '%s' - run: sudo loginctl enable-linger %s (then rerun playbooks/aap_backup_timer.yml)" % (
                backup_user, backup_user
            ),
            'cmd="%s show-user %s -p Linger --value" returned rc=%d stdout=%r stderr=%r' % (
                loginctl_bin, backup_user, lrc, lout, lerr
            ),
        )

    bundle = bool(params.get("bundle", False))
    service_content = render_service_unit(repo_dir, runner_path)
    timer_content = render_timer_unit(unit_name, on_cal)
    runner_content = render_runner_script(repo_dir, ap_bin, bundle=bundle, email_cfg=email_cfg)

    files_ok = (
        _file_matches(service_path, service_content, 0o600)
        and _file_matches(timer_path, timer_content, 0o600)
        and _file_matches(runner_path, runner_content, 0o700)
    )
    en_rc, _, _ = _run_cmd([systemctl_bin, "--user", "is-enabled", timer_unit], timeout=15)
    act_rc, _, _ = _run_cmd([systemctl_bin, "--user", "is-active", timer_unit], timeout=15)
    timer_live = (en_rc == 0 and act_rc == 0)

    if files_ok and timer_live:
        return {
            "changed": False,
            "enabled": True,
            "action_taken": "unchanged",
            "unit_name": unit_name,
            "on_calendar": on_cal,
            "bundle": bundle,
            "email_to": email_to,
            "paths": {"service": service_path, "timer": timer_path, "runner": runner_path},
            "service_content": service_content,
            "timer_content": timer_content,
            "runner_content": runner_content,
            "msg": "Host-side AAP backup timer (%s) is already installed and active (%s)." % (timer_unit, on_cal),
        }

    existed = any(os.path.lexists(p) for p in (service_path, timer_path, runner_path))
    if check_mode:
        return {
            "changed": True,
            "enabled": True,
            "action_taken": "would_update" if existed else "would_install",
            "unit_name": unit_name,
            "on_calendar": on_cal,
            "bundle": bundle,
            "email_to": email_to,
            "paths": {"service": service_path, "timer": timer_path, "runner": runner_path},
            "service_content": service_content,
            "timer_content": timer_content,
            "runner_content": runner_content,
            "msg": "%s host-side AAP backup timer (%s, OnCalendar=%s)." % (
                "Would update" if existed else "Would install", timer_unit, on_cal
            ),
        }

    try:
        _atomic_write_text(runner_path, runner_content, 0o700)
        _atomic_write_text(service_path, service_content, 0o600)
        _atomic_write_text(timer_path, timer_content, 0o600)
    except Exception as exc:
        return _timer_stop(
            "Failed to write systemd --user timer files - verify home directory permissions for %s" % backup_user,
            _format_exception(exc),
            extra_text="unit_dir=%s runner_path=%s" % (unit_dir, runner_path),
        )

    for cmd in (
        [systemctl_bin, "--user", "daemon-reload"],
        [systemctl_bin, "--user", "enable", "--now", timer_unit],
    ):
        rc, out, err = _run_cmd(cmd, timeout=30)
        if rc != 0:
            return _timer_stop(
                "systemctl --user failed while enabling %s - verify XDG_RUNTIME_DIR and user systemd bus for %s" % (
                    timer_unit, backup_user
                ),
                'cmd="%s" rc=%d stderr=%r' % (" ".join(cmd), rc, (err or out).strip()),
                extra_text="stdout:\n%s\nstderr:\n%s" % (out, err),
            )

    return {
        "changed": True,
        "enabled": True,
        "action_taken": "updated" if existed else "installed",
        "unit_name": unit_name,
        "on_calendar": on_cal,
        "bundle": bundle,
        "email_to": email_to,
        "paths": {"service": service_path, "timer": timer_path, "runner": runner_path},
        "service_content": service_content,
        "timer_content": timer_content,
        "runner_content": runner_content,
        "msg": "%s and enabled host-side AAP backup timer (%s, OnCalendar=%s)." % (
            "Updated" if existed else "Installed", timer_unit, on_cal
        ),
    }


def main():
    module = AnsibleModule(
        argument_spec=dict(
            enabled=dict(type="bool", default=False),
            on_calendar=dict(type="str", default="Sun *-*-* 02:00:00"),
            timezone=dict(type="str", default="Europe/Berlin"),
            bundle=dict(type="bool", default=False),
            email_to=dict(type="raw", default=[]),
            unit_name=dict(type="str", default="sa-aap-backup"),
            backup_user=dict(type="str", default="ansible"),
            backup_home=dict(type="str", required=True),
            repo_dir=dict(type="str", required=True),
            ansible_playbook_bin=dict(type="str", default="ansible-playbook"),
            systemctl_bin=dict(type="str", default="systemctl"),
            loginctl_bin=dict(type="str", default="loginctl"),
            systemd_analyze_bin=dict(type="str", default="systemd-analyze"),
            unit_dir=dict(type="str", default=""),
            runner_path=dict(type="str", default=""),
            awx_job_id=dict(type="str", default=""),
            smtp_host=dict(type="str", default=""),
            smtp_port=dict(type="int", default=25),
            email_from=dict(type="str", default=""),
            email_security=dict(type="str", default="starttls"),
            email_ca_path=dict(type="str", default=""),
            email_subject_prefix=dict(type="str", default="[AAP]"),
        ),
        supports_check_mode=True,
    )
    res = reconcile_timer(module.params, check_mode=module.check_mode)
    if res.get("failed"):
        module.fail_json(**res)
    module.exit_json(**res)


if __name__ == "__main__":
    main()
