# -*- coding: utf-8 -*-
"""1.143.0: Site portal deploy & check verification engine (SA-PORTAL-01..49), proxy way
resolver (A include -> B own_nginx -> C manual), secret redaction, and ANSI-free <=100-col
plain-text AAP Job Output formatter matching the approved job-output mockup.

Standard library only; Python 3.6+ safe.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import os
import re
import textwrap

SA_VERSION = "1.145.0"
MAX_COLS = 100
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# Deploy check catalog
PORTAL_CHECKS = (
    # Phase 1: Before (Preflight, Read-Only)
    {"code": "SA-PORTAL-01", "phase": "before", "blocking": True,
     "what": "Target OS or Podman too old",
     "fix": "use RHEL 8.8+/9.2+ with Podman >= 4.4 and enable linger"},
    {"code": "SA-PORTAL-02", "phase": "before", "blocking": True,
     "what": "Systemd or Quadlet dir not ready",
     "fix": "fix systemd session and Quadlet dir permissions"},
    {"code": "SA-PORTAL-03", "phase": "before", "blocking": True,
     "what": "App image missing",
     "fix": "podman load portal_image"},
    {"code": "SA-PORTAL-04", "phase": "before", "blocking": False,
     "what": "Own nginx image missing",
     "fix": "podman load portal_nginx_image"},
    {"code": "SA-PORTAL-05", "phase": "before", "blocking": True,
     "what": "Low disk space or inodes",
     "fix": "free space or extend LV before deploy"},
    {"code": "SA-PORTAL-06", "phase": "before", "blocking": True,
     "what": "Host CA bundle missing or empty",
     "fix": "install enclave CAs and run update-ca-trust extract"},
    {"code": "SA-PORTAL-07", "phase": "before", "blocking": True,
     "what": "Report folder missing",
     "fix": "create portal_reports_dir or update path"},
    {"code": "SA-PORTAL-08", "phase": "before", "blocking": True,
     "what": "Report folder SELinux :Z conflict",
     "fix": "change container mount from :Z to shared :z"},
    {"code": "SA-PORTAL-09", "phase": "before", "blocking": True,
     "what": "Core portal setting invalid",
     "fix": "fix setting syntax in all.yml or template vars"},
    {"code": "SA-PORTAL-10", "phase": "before", "blocking": True,
     "what": "Portal actions or titles invalid",
     "fix": "fix actions/titles/rules or set portal_inventory"},
    {"code": "SA-PORTAL-11", "phase": "before", "blocking": True,
     "what": "Portal logo file invalid",
     "fix": "supply PNG/JPEG/GIF/WebP <= 1 MiB or clear portal_logo"},
    {"code": "SA-PORTAL-12", "phase": "before", "blocking": False,
     "what": "Proxy Podman network missing",
     "fix": "set portal_network to nginx Podman network"},
    {"code": "SA-PORTAL-13", "phase": "before", "blocking": False,
     "what": "Proxy Podman network DNS off",
     "fix": "use a Podman network with DNS enabled"},
    {"code": "SA-PORTAL-14", "phase": "before", "blocking": False,
     "what": "Existing nginx not found",
     "fix": "start nginx, set portal_nginx_container, or use B/C"},
    {"code": "SA-PORTAL-15", "phase": "before", "blocking": False,
     "what": "Existing nginx missing mTLS or /",
     "fix": "enable ssl_verify_client or use Way B"},
    {"code": "SA-PORTAL-16", "phase": "before", "blocking": False,
     "what": "Way A include dir not mounted",
     "fix": "mount snippet dir in nginx or use Way B/C"},
    {"code": "SA-PORTAL-17", "phase": "before", "blocking": False,
     "what": "Existing /portal/ block conflict",
     "fix": "remove foreign /portal/ block or change portal_path"},
    {"code": "SA-PORTAL-18", "phase": "before", "blocking": False,
     "what": "nginx managed by stigman_stack",
     "fix": "re-run Site portal - deploy after STIG Manager deploy"},
    {"code": "SA-PORTAL-19", "phase": "before", "blocking": False,
     "what": "Pre-change nginx -t failed",
     "fix": "fix existing nginx syntax error before Way A"},
    {"code": "SA-PORTAL-20", "phase": "before", "blocking": False,
     "what": "Way B TLS files missing",
     "fix": "stage cert, key, and CA files on host"},
    {"code": "SA-PORTAL-21", "phase": "before", "blocking": False,
     "what": "Way B key encrypted, mode, or mismatch",
     "fix": "use unencrypted 0640 key matching cert"},
    {"code": "SA-PORTAL-22", "phase": "before", "blocking": False,
     "what": "Way B server cert invalid or expired",
     "fix": "replace server cert chain covering portal_server_name"},
    {"code": "SA-PORTAL-23", "phase": "before", "blocking": False,
     "what": "Way B client CA or CRL invalid",
     "fix": "supply valid client CA PEM and unexpired CRL"},
    {"code": "SA-PORTAL-24", "phase": "before", "blocking": False,
     "what": "Way B port in use or firewalld down",
     "fix": "pick unused portal_port or use Way A/C"},
    {"code": "SA-PORTAL-25", "phase": "before", "blocking": True,
     "what": "AAP API auth failed",
     "fix": "replace OAuth token or trust AAP CA"},
    {"code": "SA-PORTAL-26", "phase": "before", "blocking": True,
     "what": "Access lists invalid or conflict",
     "fix": "fix conflicting old/new access lists"},
    {"code": "SA-PORTAL-27", "phase": "before", "blocking": True,
     "what": "AD card-match rules invalid",
     "fix": "use only the 5 exact portal_ad_card_matches forms"},
    {"code": "SA-PORTAL-28", "phase": "before", "blocking": True,
     "what": "LDAPS bind failed",
     "fix": "trust DC CA or fix LDAP bind cred"},
    {"code": "SA-PORTAL-29", "phase": "before", "blocking": False,
     "what": "Optional feed preflight issue",
     "fix": "check Report DB reader, SWIS, or Wall thresholds"},
    # Phase 2: Deploy (State changes, Proxy wiring, Auto-rollback)
    {"code": "SA-PORTAL-30", "phase": "deploy", "blocking": True,
     "what": "Portal app files or config failed",
     "fix": "check root/sudo permissions and disk under portal_config_dir"},
    {"code": "SA-PORTAL-31", "phase": "deploy", "blocking": True,
     "what": "Podman secret creation failed",
     "fix": "inspect podman secret ls and Podman >= 4.4"},
    {"code": "SA-PORTAL-32", "phase": "deploy", "blocking": True,
     "what": "Quadlet unit or app start failed",
     "fix": "check journalctl -u site-portal-app -n 50"},
    {"code": "SA-PORTAL-33", "phase": "deploy", "blocking": True,
     "what": "Way A backup or include write failed",
     "fix": "verify mount and SELinux label or use B/C"},
    {"code": "SA-PORTAL-34", "phase": "deploy", "blocking": True,
     "what": "Way A nginx -t failed",
     "fix": "fix label or use B"},
    {"code": "SA-PORTAL-35", "phase": "deploy", "blocking": True,
     "what": "Way A reload or STIG / parity failed",
     "fix": "inspect nginx error log or use B/C"},
    {"code": "SA-PORTAL-36", "phase": "deploy", "blocking": False,
     "what": "Way A auto-rollback check",
     "fix": "run manual cp restore command from backup dir"},
    {"code": "SA-PORTAL-37", "phase": "deploy", "blocking": True,
     "what": "Way B own nginx deploy failed",
     "fix": "check journalctl -u site-portal-nginx and firewalld"},
    {"code": "SA-PORTAL-38", "phase": "deploy", "blocking": True,
     "what": "Way C hand-paste render failed",
     "fix": "check permissions on portal_config_dir"},
    {"code": "SA-PORTAL-39", "phase": "deploy", "blocking": True,
     "what": "Backup manifest write failed",
     "fix": "ensure portal_backup_dir is writable"},
    # Phase 3: After (Live verification, Read-Only)
    {"code": "SA-PORTAL-40", "phase": "after", "blocking": True,
     "what": "Portal app /healthz failed",
     "fix": "check journalctl -u site-portal-app -n 50"},
    {"code": "SA-PORTAL-41", "phase": "after", "blocking": True,
     "what": "Proxy URL /portal/ check failed",
     "fix": "check proxy wiring, Podman DNS, and TLS trust"},
    {"code": "SA-PORTAL-42", "phase": "after", "blocking": True,
     "what": "mTLS card login not enforced",
     "fix": "set ssl_verify_client on in nginx server block"},
    {"code": "SA-PORTAL-43", "phase": "after", "blocking": True,
     "what": "STIG Manager / baseline changed",
     "fix": "check location /portal/ sits cleanly above location /"},
    {"code": "SA-PORTAL-44", "phase": "after", "blocking": False,
     "what": "Live AAP API check failed",
     "fix": "check AAP reachability, token, and template roles"},
    {"code": "SA-PORTAL-45", "phase": "after", "blocking": False,
     "what": "AAP ALLOW_JINJA_IN_EXTRA_VARS is always",
     "fix": "set Run Jinja in extra variables to template"},
    {"code": "SA-PORTAL-46", "phase": "after", "blocking": False,
     "what": "Portal AAP account lacks Auditor role",
     "fix": "grant Organization Auditor to svc_site_portal"},
    {"code": "SA-PORTAL-47", "phase": "after", "blocking": False,
     "what": "Live AD groups sync failed",
     "fix": "fix LDAP bind/CA and re-run Site portal - deploy"},
    {"code": "SA-PORTAL-48", "phase": "after", "blocking": True,
     "what": "Wall, static, or reports failed to load",
     "fix": "check portal_reports_dir, SELinux :z, and /portal/wall"},
    {"code": "SA-PORTAL-49", "phase": "before", "blocking": False,
     "what": "Hand-written portal import configuration",
     "fix": "check the exact import locations and client_max_body_size"},
)

CHECK_BY_CODE = dict((c["code"], c) for c in PORTAL_CHECKS)

_SECRET_PATTERNS = (
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{4,}"), r"\1<REDACTED>"),
    (re.compile(r"(?i)(Authorization\s*:\s*(?:Bearer|Basic|Token)\s+)[^\s,;\"']+"), r"\1<REDACTED>"),
    (re.compile(r"(?i)\b(bind_pw|password|passwd|oauth_token|token|secret|api_key)\s*([=:])\s*([^\s,;\")'\]]+)"),
     r"\1\2<REDACTED>"),
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S),
     "<REDACTED PRIVATE KEY>"),
)


def portal_redact_text(text):
    """Strip ANSI codes, collapse excess whitespace, and redact tokens/passwords/keys."""
    if text is None:
        return ""
    s = ANSI_RE.sub("", str(text))
    for pat, repl in _SECRET_PATTERNS:
        s = pat.sub(repl, s)
    return s


def _one_line(text):
    return " ".join(portal_redact_text(text).splitlines()).strip()


def _clip(line, width=MAX_COLS):
    if len(line) <= width:
        return line
    if width <= 3:
        return line[:width]
    return line[:width - 3] + "..."


def format_error_line(code, what=None, fix=None, doc="docs/SITE_PORTAL.md"):
    """Format: SA-PORTAL-nn: <what> - <fix>. See <doc>#<code-lower> without cutting the doc link."""
    meta = CHECK_BY_CODE.get(code, {})
    w = _one_line(what if what is not None else meta.get("what", "Check failed"))
    f = _one_line(fix if fix is not None else meta.get("fix", "see docs"))
    anchor = str(code).lower()
    suffix = ". See %s#%s" % (doc, anchor)
    prefix = "%s: " % code
    budget = MAX_COLS - 2 - len(prefix) - len(suffix) - 3  # 2-space indent + ' - '
    if budget < 2:
        avail = max(0, MAX_COLS - 2 - len(prefix) - len(suffix))
        return "%s%s%s" % (prefix, w[:avail], suffix)
    if len(w) + len(f) > budget:
        half = max(1, budget // 2)
        if len(w) > half:
            w = w[:half].rstrip(" .,-") or w[:half]
        rem = max(1, budget - len(w))
        if len(f) > rem:
            f = f[:rem].rstrip(" .,-") or f[:rem]
        if len(w) + len(f) > budget:
            w_cap = max(1, budget - len(f))
            w = w[:w_cap].rstrip(" .,-") or w[:w_cap]
    return "%s%s - %s%s" % (prefix, w, f, suffix)


def format_cause_line(cause):
    """Format 'Cause: <redacted single-line real error>' clipped to fit 4-space indent <= 100 cols."""
    c = _one_line(cause or "no error detail recorded")
    return _clip("Cause: " + c, MAX_COLS - 4)


def portal_check_logo_src(src, playbook_dir="", role_path=""):
    """Resolve relative portal_logo_src like Ansible copy/playbook lookup and validate image bytes."""
    s = str(src or "").strip()
    if not s:
        return {"configured": False, "found": False, "valid": False, "path": "", "error": "", "observed": "", "checked": []}

    candidates = []
    if os.path.isabs(s):
        candidates.append(s)
    else:
        pb = str(playbook_dir or "").strip()
        rp = str(role_path or "").strip()
        rel_pb = s[10:] if s.startswith("playbooks/") else s
        rel_nf = s[6:] if s.startswith("files/") else s
        raw_cands = []
        if pb:
            raw_cands.append(os.path.join(pb, rel_pb))
            raw_cands.append(os.path.join(pb, "files", rel_nf))
        if rp:
            raw_cands.append(os.path.join(rp, "files", rel_nf))
            raw_cands.append(os.path.join(rp, "files", s))
            repo_root = os.path.normpath(os.path.join(rp, "..", ".."))
            raw_cands.append(os.path.join(repo_root, s))
            raw_cands.append(os.path.join(repo_root, "playbooks", rel_pb))
        raw_cands.append(os.path.abspath(s))
        seen = set()
        for c in raw_cands:
            norm = os.path.normpath(c)
            if norm not in seen:
                seen.add(norm)
                candidates.append(norm)

    for cand in candidates:
        if not os.path.isfile(cand):
            continue
        try:
            sz = os.path.getsize(cand)
        except OSError as exc:
            return {"configured": True, "found": True, "valid": False, "path": cand,
                    "error": "cannot stat %s: %s" % (cand, exc), "observed": "invalid " + cand, "checked": candidates}
        if sz == 0 or sz > 1024 * 1024:
            return {"configured": True, "found": True, "valid": False, "path": cand,
                    "error": "%s size=%d bytes (allowed 1..1048576)" % (cand, sz),
                    "observed": "invalid " + cand, "checked": candidates}
        try:
            with open(cand, "rb") as fh:
                hdr = fh.read(16)
        except OSError as exc:
            return {"configured": True, "found": True, "valid": False, "path": cand,
                    "error": "cannot read %s: %s" % (cand, exc), "observed": "invalid " + cand, "checked": candidates}
        ok_magic = (
            hdr.startswith(b"\x89PNG\r\n\x1a\n")
            or hdr.startswith(b"\xff\xd8\xff")
            or hdr.startswith((b"GIF87a", b"GIF89a"))
            or (hdr[:4] == b"RIFF" and hdr[8:12] == b"WEBP")
        )
        if not ok_magic:
            return {"configured": True, "found": True, "valid": False, "path": cand,
                    "error": "%s magic bytes=%r (expected PNG/JPEG/GIF/WebP)" % (cand, hdr[:8]),
                    "observed": "invalid " + cand, "checked": candidates}
        return {"configured": True, "found": True, "valid": True, "path": cand,
                "error": "", "observed": "%s (%d bytes)" % (cand, sz), "checked": candidates}

    return {"configured": True, "found": False, "valid": False, "path": "",
            "error": "", "observed": "not found on controller: " + s, "checked": candidates}


def portal_resolve_proxy_way(mode="auto", own_nginx=False, fallback=True, existing=None, gates=None):
    """Decide proxy way (A, B, C, or none) respecting upgrade safety and fallback order A -> B -> C."""
    mode = str(mode or "auto").strip().lower()
    if mode not in ("auto", "include", "own_nginx", "manual"):
        mode = "auto"
    own_nginx = bool(own_nginx)
    fallback = bool(fallback)
    existing = existing if isinstance(existing, dict) else {}
    gates = gates if isinstance(gates, dict) else {}

    # Legacy portal_own_nginx: true pins Way B unless explicitly overridden
    if own_nginx and mode == "auto":
        mode = "own_nginx"

    way_a_ok = bool(gates.get("way_a_ok"))
    way_b_ok = bool(gates.get("way_b_ok"))
    way_c_ok = bool(gates.get("way_c_ok"))
    a_reason = _one_line(gates.get("way_a_reason") or "Way A preflight gates failed")
    b_reason = _one_line(gates.get("way_b_reason") or "Way B preflight gates failed")
    c_reason = _one_line(gates.get("way_c_reason") or "Way C preflight gates failed")

    # Upgrade safety in auto mode: preserve existing installation wiring
    if mode == "auto":
        if existing.get("own_nginx_active"):
            if way_b_ok:
                return {"way": "B", "label": "B own nginx", "mode": mode, "fallback_enabled": fallback,
                        "existing_kept": False,
                        "reason": "existing site-portal-nginx active (upgrade safety)",
                        "chain": "existing B own nginx", "blocked_by": []}
            return {"way": "none", "label": "none", "mode": mode, "fallback_enabled": fallback,
                    "existing_kept": False,
                    "reason": "existing Way B active but Way B gates failed: " + b_reason,
                    "chain": "blocked (existing Way B gate failed)", "blocked_by": gates.get("way_b_failed") or []}
        if existing.get("managed_include"):
            if way_a_ok:
                return {"way": "A", "label": "A include", "mode": mode, "fallback_enabled": fallback,
                        "existing_kept": False,
                        "reason": "existing managed Way A include detected (idempotent reconcile)",
                        "chain": "existing A include -> reconcile", "blocked_by": []}
            if fallback and way_b_ok:
                return {"way": "B", "label": "B own nginx", "mode": mode, "fallback_enabled": fallback,
                        "existing_kept": False,
                        "reason": "Way A gate failed (%s) -> fallback to Way B" % a_reason,
                        "chain": "A include skipped (%s) -> B own nginx" % a_reason, "blocked_by": []}
            if fallback and way_c_ok:
                return {"way": "C", "label": "C hand-paste", "mode": mode, "fallback_enabled": fallback,
                        "existing_kept": False,
                        "reason": "Way A/B gates failed -> fallback to Way C",
                        "chain": "A include skipped -> B skipped -> C hand-paste", "blocked_by": []}
            return {"way": "none", "label": "none", "mode": mode, "fallback_enabled": fallback,
                    "existing_kept": False,
                    "reason": a_reason, "chain": "blocked in BEFORE", "blocked_by": gates.get("way_a_failed") or []}
        if existing.get("legacy_manual"):
            if way_c_ok:
                return {"way": "C", "label": "C (existing /portal/ kept)", "mode": mode, "fallback_enabled": fallback,
                        "existing_kept": True,
                        "reason": "existing /portal/ kept (nginx untouched)",
                        "chain": "existing /portal/ kept (nginx untouched)", "blocked_by": []}
            return {"way": "none", "label": "none", "mode": mode, "fallback_enabled": fallback,
                    "existing_kept": False,
                    "reason": c_reason, "chain": "blocked in BEFORE", "blocked_by": gates.get("way_c_failed") or []}

        # New site auto ladder: A -> B -> C
        if way_a_ok:
            return {"way": "A", "label": "A include", "mode": mode, "fallback_enabled": fallback,
                    "existing_kept": False,
                    "reason": "all Way A gates passed", "chain": "A include", "blocked_by": []}
        if fallback and way_b_ok:
            return {"way": "B", "label": "B own nginx", "mode": mode, "fallback_enabled": fallback,
                    "existing_kept": False,
                    "reason": "Way A unavailable (%s); fell back to Way B" % a_reason,
                    "chain": "A skipped -> B own nginx", "blocked_by": []}
        if fallback and way_c_ok:
            return {"way": "C", "label": "C hand-paste", "mode": mode, "fallback_enabled": fallback,
                    "existing_kept": False,
                    "reason": "Way A & B unavailable; fell back to Way C",
                    "chain": "A skipped -> B skipped -> C hand-paste", "blocked_by": []}
        return {"way": "none", "label": "none", "mode": mode, "fallback_enabled": fallback,
                "existing_kept": False,
                "reason": "all proxy ways blocked (%s; %s; %s)" % (a_reason, b_reason, c_reason),
                "chain": "blocked in BEFORE",
                "blocked_by": (gates.get("way_a_failed") or []) + (gates.get("way_c_failed") or [])}

    # Pinned modes
    if mode == "include":
        if way_a_ok:
            return {"way": "A", "label": "A include", "mode": mode, "fallback_enabled": False,
                    "existing_kept": False,
                    "reason": "pinned Way A include", "chain": "A include", "blocked_by": []}
        return {"way": "none", "label": "none", "mode": mode, "fallback_enabled": False,
                "existing_kept": False,
                "reason": "Way A pinned and gate failed: " + a_reason,
                "chain": "blocked in BEFORE (Way A pinned)", "blocked_by": gates.get("way_a_failed") or []}

    if mode == "own_nginx":
        if way_b_ok:
            return {"way": "B", "label": "B own nginx", "mode": mode, "fallback_enabled": False,
                    "existing_kept": False,
                    "reason": "Way B own nginx selected", "chain": "B own nginx", "blocked_by": []}
        return {"way": "none", "label": "none", "mode": mode, "fallback_enabled": False,
                "existing_kept": False,
                "reason": "Way B selected and gate failed: " + b_reason,
                "chain": "blocked in BEFORE (Way B pinned)", "blocked_by": gates.get("way_b_failed") or []}

    # mode == "manual"
    if existing.get("legacy_manual"):
        if way_c_ok:
            return {"way": "C", "label": "C (existing /portal/ kept)", "mode": mode, "fallback_enabled": False,
                    "existing_kept": True,
                    "reason": "existing /portal/ kept (nginx untouched)",
                    "chain": "existing /portal/ kept (nginx untouched)", "blocked_by": []}
        return {"way": "none", "label": "none", "mode": mode, "fallback_enabled": False,
                "existing_kept": False,
                "reason": c_reason, "chain": "blocked in BEFORE (Way C pinned)", "blocked_by": gates.get("way_c_failed") or []}
    if way_c_ok:
        return {"way": "C", "label": "C hand-paste", "mode": mode, "fallback_enabled": False,
                "existing_kept": False,
                "reason": "Way C hand-paste selected", "chain": "C hand-paste", "blocked_by": []}
    return {"way": "none", "label": "none", "mode": mode, "fallback_enabled": False,
            "existing_kept": False,
            "reason": "Way C selected and gate failed: " + c_reason,
            "chain": "blocked in BEFORE (Way C pinned)", "blocked_by": gates.get("way_c_failed") or []}


def portal_resolve_fallback_after_rollback(mode="auto", fallback=True, gates=None):
    """After Way A fails at deploy time and SA-PORTAL-36 rolls back cleanly, choose B or C if allowed."""
    mode = str(mode or "auto").strip().lower()
    gates = gates if isinstance(gates, dict) else {}
    if mode != "auto" or not bool(fallback):
        return {"way": "none", "label": "none", "reason": "fallback disabled or mode pinned"}
    if gates.get("way_b_ok"):
        return {"way": "B", "label": "B own nginx", "reason": "Way A rolled back -> fallback to Way B"}
    if gates.get("way_c_ok"):
        return {"way": "C", "label": "C hand-paste", "reason": "Way A rolled back -> fallback to Way C"}
    return {"way": "none", "label": "none", "reason": "Way A rolled back; neither Way B nor Way C gates ready"}


_WAY_A_GATES = frozenset((
    "SA-PORTAL-12", "SA-PORTAL-13", "SA-PORTAL-14", "SA-PORTAL-15",
    "SA-PORTAL-16", "SA-PORTAL-17", "SA-PORTAL-18", "SA-PORTAL-19",
))
_WAY_A_ONLY_GATES = frozenset((
    "SA-PORTAL-14", "SA-PORTAL-15", "SA-PORTAL-16", "SA-PORTAL-17",
    "SA-PORTAL-18", "SA-PORTAL-19",
))
_WAY_B_GATES = frozenset((
    "SA-PORTAL-04", "SA-PORTAL-20", "SA-PORTAL-21",
    "SA-PORTAL-22", "SA-PORTAL-23", "SA-PORTAL-24",
))
_WAY_C_GATES = frozenset(("SA-PORTAL-12", "SA-PORTAL-13"))


def _selected_way(proxy_info):
    way = str((proxy_info or {}).get("way") or "").strip().upper()
    if way in ("A", "B", "C"):
        return way
    used = str((proxy_info or {}).get("used") or "").strip().upper()
    for w in ("A", "B", "C"):
        if used == w or used.startswith(w + " "):
            return w
    return ""


def _normalize_status(raw_status):
    st = str(raw_status or "skip").strip().lower()
    if st in ("pass", "warn", "fail", "info", "skip"):
        return st
    if st in ("error", "failed"):
        return "fail"
    if st in ("warning",):
        return "warn"
    return "skip"


def portal_classify_checks(checks, proxy_info=None):
    """Reclassify checks by selected/pinned proxy way so unused-way checks are info and never block."""
    pinfo = proxy_info if isinstance(proxy_info, dict) else {}
    mode = str(pinfo.get("mode") or "auto").strip().lower()
    if bool(pinfo.get("own_nginx")) and mode == "auto":
        mode = "own_nginx"
    sel_way = _selected_way(pinfo)
    way_a_forced = (mode == "include")
    way_b_selected = (sel_way == "B") or (mode == "own_nginx")

    if sel_way == "A":
        unused_codes = _WAY_B_GATES
    elif sel_way == "B":
        unused_codes = _WAY_A_GATES
    elif sel_way == "C":
        unused_codes = _WAY_A_ONLY_GATES | _WAY_B_GATES
    elif mode == "include":
        unused_codes = _WAY_B_GATES
    elif mode == "own_nginx":
        unused_codes = _WAY_A_GATES
    elif mode == "manual":
        unused_codes = _WAY_A_ONLY_GATES | _WAY_B_GATES
    else:
        unused_codes = frozenset()

    out = []
    for item in (checks or []):
        if not isinstance(item, dict):
            continue
        row = dict(item)
        code = row.get("code")
        st = _normalize_status(row.get("status"))
        base = CHECK_BY_CODE.get(code, {})
        blocking = bool(row.get("blocking", base.get("blocking", False)))

        if code in unused_codes:
            blocking = False
            if st in ("fail", "warn"):
                st = "info"
        else:
            if code in _WAY_B_GATES:
                blocking = bool(way_b_selected) and (st == "fail")
            elif code in _WAY_A_ONLY_GATES:
                if code == "SA-PORTAL-15" and st == "warn":
                    blocking = False
                else:
                    blocking = bool(way_a_forced) and (st == "fail")
            elif code == "SA-PORTAL-46":
                blocking = False
                if st == "fail":
                    st = "warn"
            if st in ("warn", "info", "skip", "pass"):
                blocking = False

        row["status"] = st
        row["blocking"] = blocking
        out.append(row)
    return out


def portal_build_report(meta=None, checks=None, proxy_info=None, changed_items=None, after_summary=None, log_path=""):
    """Normalize checks into an ordered report model for plain-text and HTML rendering."""
    meta = dict(meta or {})
    proxy_info = dict(proxy_info or {})
    after_summary = dict(after_summary or {})
    changed_items = list(changed_items or [])

    classified = portal_classify_checks(checks, proxy_info)
    by_code = {}
    for item in classified:
        if isinstance(item, dict) and item.get("code"):
            by_code[item["code"]] = dict(item)

    ordered = []
    stages = {
        "before": {"pass": 0, "warn": 0, "fail": 0, "info": 0, "skip": 0, "note": ""},
        "deploy": {"pass": 0, "warn": 0, "fail": 0, "info": 0, "skip": 0, "note": ""},
        "after": {"pass": 0, "warn": 0, "fail": 0, "info": 0, "skip": 0, "note": ""},
    }
    failures = []
    warnings = []
    blocking_failures = []
    for base in PORTAL_CHECKS:
        code = base["code"]
        phase = base["phase"]
        got = by_code.get(code)
        if got is None:
            row = {
                "code": code,
                "phase": phase,
                "status": "skip",
                "blocking": base["blocking"],
                "what": base["what"],
                "fix": base["fix"],
                "observed": "not run",
                "cause": "",
                "doc": "docs/SITE_PORTAL.md#" + code.lower(),
            }
        else:
            st = _normalize_status(got.get("status"))
            row = {
                "code": code,
                "phase": got.get("phase") or phase,
                "status": st,
                "blocking": bool(got.get("blocking", base["blocking"])) if st == "fail" else False,
                "what": _one_line(got.get("what") or base["what"]),
                "fix": _one_line(got.get("fix") or base["fix"]),
                "observed": _one_line(got.get("observed") or ""),
                "cause": _one_line(got.get("cause") or ""),
                "doc": "docs/SITE_PORTAL.md#" + code.lower(),
            }
        ordered.append(row)
        stages[row["phase"]][row["status"]] += 1
        if row["status"] == "fail":
            row["error_line"] = format_error_line(code, row["what"], row["fix"])
            row["cause_line"] = format_cause_line(row["cause"] or row["observed"] or "check failed")
            failures.append(row)
            if row["blocking"]:
                blocking_failures.append(row)
        elif row["status"] == "warn":
            row["error_line"] = format_error_line(code, row["what"], row["fix"])
            row["cause_line"] = format_cause_line(row["cause"] or row["observed"] or "check warning")
            warnings.append(row)

    check_only = bool(meta.get("check_only"))
    hard_stop = bool(meta.get("hard_stop"))
    fallback_used = bool(proxy_info.get("fallback_used"))
    sel_way = _selected_way(proxy_info)
    unselected_gates = frozenset()
    if not hard_stop and sel_way:
        if sel_way == "A":
            unselected_gates = _WAY_B_GATES
        elif sel_way == "B":
            unselected_gates = _WAY_A_GATES
        elif sel_way == "C":
            unselected_gates = (_WAY_A_GATES - _WAY_C_GATES) | _WAY_B_GATES
    if unselected_gates:
        failures = [f for f in failures if f.get("code") not in unselected_gates]
        warnings = [w for w in warnings if w.get("code") not in unselected_gates]
        blocking_failures = [f for f in blocking_failures if f.get("code") not in unselected_gates]
    unrecovered_blocking = [
        f for f in blocking_failures
        if not (fallback_used and f.get("code") in ("SA-PORTAL-33", "SA-PORTAL-34", "SA-PORTAL-35"))
    ]

    if hard_stop:
        result_status = "FAIL"
        result_line = "FAIL - Hard stop in BEFORE (%d failure%s, 0 host changes); fix above and re-run" % (
            len(failures), "" if len(failures) == 1 else "s"
        )
    elif unrecovered_blocking:
        result_status = "FAIL"
        result_line = "FAIL - %d blocking failure%s; see FAILURES above" % (
            len(unrecovered_blocking), "" if len(unrecovered_blocking) == 1 else "s"
        )
    elif check_only:
        if failures:
            result_status = "FAIL"
            result_line = "FAIL - %d check failure%s (0 host changes; read-only check)" % (
                len(failures), "" if len(failures) == 1 else "s"
            )
        elif warnings:
            result_status = "WARN"
            url = meta.get("public_url") or ""
            result_line = "PASS WITH WARNINGS (%d warning%s; read-only)%s" % (
                len(warnings), "" if len(warnings) == 1 else "s", (" - " + url) if url else ""
            )
        else:
            result_status = "PASS"
            url = meta.get("public_url") or ""
            result_line = "PASS - All checks passed (read-only)%s" % ((" - " + url) if url else "")
    elif fallback_used:
        result_status = "PASS WITH FALLBACK"
        url = meta.get("public_url") or ""
        result_line = "PASS WITH FALLBACK (%d fail recovered) - %s" % (len(failures), url)
    elif failures or warnings:
        result_status = "WARN"
        url = meta.get("public_url") or ""
        parts = []
        if failures:
            parts.append("%d advisory fail" % len(failures))
        if warnings:
            parts.append("%d warning%s" % (len(warnings), "" if len(warnings) == 1 else "s"))
        result_line = "PASS WITH WARNINGS (%s)%s" % (", ".join(parts), (" - " + url) if url else "")
    else:
        result_status = "PASS"
        url = meta.get("public_url") or ""
        way_lbl = proxy_info.get("used") or ""
        result_line = "PASS - Portal ready at %s (%s)" % (url, way_lbl) if way_lbl else "PASS - Portal ready at %s" % url

    return {
        "version": SA_VERSION,
        "meta": meta,
        "checks": ordered,
        "failures": failures,
        "warnings": warnings,
        "blocking_failures": blocking_failures,
        "stages": stages,
        "proxy": proxy_info,
        "changed": changed_items,
        "after": after_summary,
        "log_path": str(log_path or ""),
        "result_status": result_status,
        "result_line": _clip(result_line, MAX_COLS - 10),
    }


def portal_format_job_output(report):
    """Render ANSI-free <=100-col plain-text summary matching job-output.html."""
    r = report if isinstance(report, dict) else {}
    meta = r.get("meta") or {}
    stages = r.get("stages") or {}
    proxy = r.get("proxy") or {}
    failures = r.get("failures") or []
    warnings = r.get("warnings") or []
    changed = r.get("changed") or []
    after = r.get("after") or {}

    title = "SITE PORTAL CHECK SUMMARY" if meta.get("check_only") else "SITE PORTAL DEPLOY SUMMARY"
    host = meta.get("host") or "localhost"
    job = meta.get("job") or ("Site portal - check" if meta.get("check_only") else "Site portal - deploy")
    run_id = meta.get("run_id") or ""
    hdr = "Host: %s   Job: %s   Run: %s UTC" % (host, job, run_id)

    lines = [
        "=" * MAX_COLS,
        _clip(title),
        _clip(hdr),
        "=" * MAX_COLS,
        "",
        "FAILURES (%d)" % len(failures),
    ]
    if not failures:
        lines.append("  None.")
    else:
        for f in failures:
            err_line = f.get("error_line") or format_error_line(f["code"], f.get("what"), f.get("fix"))
            if len(err_line) > MAX_COLS - 2:
                err_line = format_error_line(f["code"], f.get("what"), f.get("fix"))
            lines.append("  " + err_line)
            lines.append("    " + _clip(f.get("cause_line") or format_cause_line(f.get("cause") or f.get("observed")), MAX_COLS - 4))

    if warnings:
        lines.append("")
        lines.append("WARNINGS (%d)" % len(warnings))
        for w in warnings:
            if w["code"] == "SA-PORTAL-49":
                detail = "%s: %s: %s. See %s" % (w["code"], w["what"], w["fix"], w["doc"])
                lines.extend(textwrap.wrap(detail, MAX_COLS, initial_indent="  ", subsequent_indent="    ",
                                           break_on_hyphens=False))
            else:
                err_line = w.get("error_line") or format_error_line(w["code"], w.get("what"), w.get("fix"))
                if len(err_line) > MAX_COLS - 2:
                    err_line = format_error_line(w["code"], w.get("what"), w.get("fix"))
                lines.append("  " + err_line)
            lines.append("    " + _clip(w.get("cause_line") or format_cause_line(w.get("cause") or w.get("observed")), MAX_COLS - 4))

    lines.append("")
    lines.append("STAGES")
    stage_notes = meta.get("stage_notes") or {}
    for key, label in (("before", "BEFORE"), ("deploy", "DEPLOY"), ("after", "AFTER ")):
        st = stages.get(key) or {"pass": 0, "warn": 0, "fail": 0, "info": 0, "skip": 0}
        note = stage_notes.get(key) or ""
        w_cnt = int(st.get("warn", 0))
        i_cnt = int(st.get("info", 0))
        extra = ""
        if w_cnt:
            extra += ", %d warn" % w_cnt
        if i_cnt:
            extra += ", %d info" % i_cnt
        base = "  %s  %2d pass, %2d fail%s, %2d skip" % (label, int(st.get("pass", 0)), int(st.get("fail", 0)), extra, int(st.get("skip", 0)))
        if note:
            lines.append(_clip("%s  (%s)" % (base, _one_line(note))))
        else:
            lines.append(_clip(base))

    lines.append("")
    lines.append("PROXY WAY")
    mode_str = "%s (%s)" % (proxy.get("mode", "auto"), "fallback enabled" if proxy.get("fallback_enabled", True) else "pinned")
    lines.append(_clip("  Mode:      " + mode_str))
    lines.append(_clip("  Used:      " + _one_line(proxy.get("used") or "none")))
    lines.append(_clip("  Chain:     " + _one_line(proxy.get("chain") or "not started")))
    if proxy.get("rollback"):
        lines.append(_clip("  Rollback:  " + _one_line(proxy.get("rollback"))))

    lines.append("")
    bdir = meta.get("backup_dir") or ""
    if changed:
        lines.append(_clip("CHANGED (backup dir: %s)" % bdir) if bdir else "CHANGED")
        for c in changed:
            lines.append(_clip("  " + _one_line(c)))
    else:
        lines.append("CHANGED")
        if meta.get("check_only"):
            lines.append("  None (read-only check; 0 files written, 0 units changed).")
        else:
            lines.append("  None (hard stop in BEFORE; 0 files written, 0 units changed, 0 backups created).")

    lines.append("")
    lines.append("AFTER")
    for label, key in (
        ("URL answers:", "url"),
        ("Card login: ", "card"),
        ("AD group:   ", "ad"),
        ("Wall / rpts:", "wall_reports"),
        ("AAP / STIG: ", "aap_stig"),
        ("Next step:  ", "next_step"),
    ):
        val = after.get(key)
        if val:
            lines.append(_clip("  %s  %s" % (label, _one_line(val))))

    lines.append("")
    lines.append("-" * MAX_COLS)
    lines.append(_clip("RESULT:   " + _one_line(r.get("result_line") or "DONE")))
    lines.append(_clip("FULL LOG: " + _one_line(r.get("log_path") or "")))
    lines.append("=" * MAX_COLS)
    return "\n".join(lines)


class FilterModule(object):
    def filters(self):
        return {
            "portal_redact_text": portal_redact_text,
            "portal_format_error_line": format_error_line,
            "portal_check_logo_src": portal_check_logo_src,
            "portal_resolve_proxy_way": portal_resolve_proxy_way,
            "portal_resolve_fallback_after_rollback": portal_resolve_fallback_after_rollback,
            "portal_classify_checks": portal_classify_checks,
            "portal_build_report": portal_build_report,
            "portal_format_job_output": portal_format_job_output,
        }
