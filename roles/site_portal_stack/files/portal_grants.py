# -*- coding: utf-8 -*-
"""1.154.0: Live portal access grants, append-only audit log,
rate-limited LDAP directory search, and effective-access provenance."""
import collections
import datetime
import json
import logging
import os
import re
import stat
import struct
import tempfile
import threading
import time
import uuid

try:
    import site_ad_groups
except ImportError:
    site_ad_groups = None

LDAP_REFUSED = ("LDAP bind refused - the LDAP Bind Account password may have been rotated: "
                "run Site portal - refresh LDAP login")
ROLES = ("view", "run", "approve", "admin")
ROLE_LABELS = {"view": "View", "run": "Run", "approve": "Approve", "admin": "Admin"}
EXPIRY_SECONDS = {"8h": 8 * 3600, "1d": 24 * 3600, "7d": 7 * 24 * 3600, "none": None}
EXPIRY_LABELS = {"8h": "8 hours", "1d": "1 day", "7d": "7 days", "none": "None"}
SELF_GRANT_RESTRICTED_ROLES = frozenset(ROLES)
MAX_BYTES = 1024 * 1024
STORE_LIMIT_CODE = "GRANT_STORE_LIMIT_EXCEEDED"
AMBIGUOUS_ACCOUNT_CODE = "AMBIGUOUS_AD_ACCOUNT"
GROUP_TOO_LARGE_CODE = "GROUP_TOO_LARGE"
MAX_GROUP_MEMBERS = 2000
MAX_GROUP_DEPTH = 10
MAX_DN_LEN = 4096
IN_CHAIN = "1.2.840.113556.1.4.1941"
_NOBODY = "__portal_nobody__"
# 1.159.0: a grant may be scoped to chosen AAP templates ("Only these templates"). Such grants are kept in their own list
# ("template_grants") that 1.157.0 never reads, give rights on individual templates or pages only (never Admin or any
# portal-wide role) and match a person with exactly the same identity rules as a portal-wide grant.
TEMPLATE_KEY_RE = re.compile(r"^(jt|wf)_[1-9][0-9]{0,11}$")
TEMPLATE_ROLES = ("view", "run", "approve")
MAX_TEMPLATES_PER_GRANT = 400
MAX_UNTIL_DAYS = 366
MAX_CONTROLLER = 2048          # re-gate 1590 #1: a longer AAP controller id is refused / dropped, never cut


class GrantSaveError(OSError):
    """Raised when saving portal-grants.json fails (including temp write, replace, or directory fsync)."""


class GrantStoreLimitError(ValueError):
    """Raised when portal-grants.json exceeds or would exceed the store size limit."""

    code = STORE_LIMIT_CODE

    def __init__(self, message=None, max_bytes=MAX_BYTES, actual_bytes=None):
        self.code = STORE_LIMIT_CODE
        self.max_bytes = int(max_bytes)
        self.actual_bytes = int(actual_bytes) if actual_bytes is not None else None
        if message:
            msg = message if STORE_LIMIT_CODE in message else ("%s: %s" % (STORE_LIMIT_CODE, message))
        else:
            size_part = ("%d bytes" % self.actual_bytes) if self.actual_bytes is not None else "limit exceeded"
            msg = (
                "%s: portal-grants.json exceeds the %d-byte limit (%s). "
                "Remove unused grants before adding more." % (STORE_LIMIT_CODE, self.max_bytes, size_part)
            )
        super().__init__(msg)


class AmbiguousAccountError(ValueError):
    """Raised when AD returns multiple accounts or multiple EDIPIs for a target."""

    code = AMBIGUOUS_ACCOUNT_CODE

    def __init__(self, message=None):
        self.code = AMBIGUOUS_ACCOUNT_CODE
        msg = str(message or "Multiple AD accounts matched; specify one unique account.")
        if AMBIGUOUS_ACCOUNT_CODE not in msg:
            msg = "%s: %s" % (AMBIGUOUS_ACCOUNT_CODE, msg)
        super().__init__(msg)


class GroupTooLargeError(ValueError):
    """Raised when nested AD group expansion exceeds total member or depth bounds."""

    code = GROUP_TOO_LARGE_CODE

    def __init__(self, message=None, max_members=MAX_GROUP_MEMBERS, max_depth=MAX_GROUP_DEPTH,
                 member_count=None, depth=None):
        self.code = GROUP_TOO_LARGE_CODE
        self.max_members = int(max_members)
        self.max_depth = int(max_depth)
        self.member_count = member_count
        self.depth = depth
        if message:
            msg = message if GROUP_TOO_LARGE_CODE in message else ("%s: %s" % (GROUP_TOO_LARGE_CODE, message))
        elif depth is not None and depth > self.max_depth:
            msg = (
                "%s: AD group nesting exceeds the maximum depth of %d levels (group is too large to expand)."
                % (GROUP_TOO_LARGE_CODE, self.max_depth)
            )
        else:
            msg = (
                "%s: AD group exceeds the maximum of %d nested members (group is too large to expand)."
                % (GROUP_TOO_LARGE_CODE, self.max_members)
            )
        super().__init__(msg)


class SearchRateLimitError(RuntimeError):
    """Raised when an LDAP directory search or effective-access lookup exceeds rate limits."""

    def __init__(self, retry_after):
        self.retry_after = max(1, int(retry_after))
        super().__init__("Too many AD searches: wait %d seconds." % self.retry_after)


def _iso_utc(ts=None):
    val = time.time() if ts is None else float(ts)
    return datetime.datetime.fromtimestamp(val, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _human_utc(iso_str):
    if not iso_str:
        return ""
    s = str(iso_str)
    if len(s) >= 16 and "T" in s:
        return "%s %s UTC" % (s[:10], s[11:16])
    return s


def _clean_text(value, limit=500):
    s = " ".join(str(value or "").split()).strip()
    if not s or len(s) > limit:
        return ""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in s):
        return ""
    return s


def escape_ldap_filter(value):
    """RFC 4515 LDAP search filter escaping (backslash escaped first)."""
    raw = str(value if value is not None else "")
    out = []
    for b in raw.encode("utf-8", "replace"):
        if b == 0x5C:        # \
            out.append("\\5c")
        elif b == 0x2A:      # *
            out.append("\\2a")
        elif b == 0x28:      # (
            out.append("\\28")
        elif b == 0x29:      # )
            out.append("\\29")
        elif b == 0x00:      # NUL
            out.append("\\00")
        elif b < 0x20 or b >= 0x7F:
            out.append("\\%02x" % b)
        else:
            out.append(chr(b))
    return "".join(out)


def extract_edipi(value):
    """Extract 10-digit EDIPI from a card CN, UPN, or sAMAccountName if present."""
    s = str(value or "").strip()
    if not s:
        return ""
    m = re.search(r"(?:^|\.)([0-9]{10})$", s, re.ASCII)
    if m:
        return m.group(1)
    m = re.match(r"^([0-9]{10})(?:[0-9]{6})?@", s, re.ASCII)
    if m:
        return m.group(1)
    m = re.match(r"^([0-9]{10})\.(?:ctr|civ|mil)$", s, re.ASCII | re.IGNORECASE)
    if m:
        return m.group(1)
    return ""


def classify_account(sam="", display_name="", dn="", target_type="person"):
    """Classify an AD target as 'group', 'sa' (SA admin account), or 'standard'."""
    if target_type == "group":
        return "group"
    s = str(sam or "").strip().lower()
    d = str(display_name or "").strip().lower()
    dn_l = str(dn or "").strip().lower()
    if (
        re.search(r"(?:^|[._-])(sa|adm|admin)$", s)
        or re.match(r"^(?:sa|adm|admin)[._-]", s)
        or "(sa)" in d
        or "(admin)" in d
        or "ou=sa," in dn_l
        or "ou=admin" in dn_l
        or "ou=privileged" in dn_l
    ):
        return "sa"
    return "standard"


def account_label_for(kind, member_count=None):
    if kind == "group":
        return ("AD Group · %d" % member_count) if isinstance(member_count, int) and member_count >= 0 else "AD Group"
    if kind == "sa":
        return "SA admin account"
    return "Standard"


def _guid_str(value):
    """Normalize an AD objectGUID (16-byte little-endian or '{...}' string) to 32-char lowercase hex."""
    if site_ad_groups is not None and hasattr(site_ad_groups, "_guid"):
        return site_ad_groups._guid(value)
    v = value[0] if isinstance(value, (list, tuple)) and value else value
    if isinstance(v, (bytes, bytearray)):
        return uuid.UUID(bytes_le=bytes(v)).hex if len(v) == 16 else ""
    t = str(v or "").strip().strip("{}").replace("-", "").lower()
    return t if re.fullmatch(r"[0-9a-f]{32}", t, re.ASCII) else ""


def _guid_filter(value):
    """Format an AD objectGUID as RFC 4515 escaped 16-byte little-endian LDAP filter octets."""
    if site_ad_groups is not None and hasattr(site_ad_groups, "_guid_filter"):
        return site_ad_groups._guid_filter(value)
    h = _guid_str(value)
    if not h:
        return ""
    return "".join("\\%02x" % b for b in uuid.UUID(hex=h).bytes_le)


def _sid_str(value):
    """Normalize an AD objectSid (binary bytes or 'S-1-...' text) to canonical SID text."""
    v = value[0] if isinstance(value, (list, tuple)) and value else value
    if isinstance(v, (bytes, bytearray)):
        if len(v) < 8:
            return ""
        rev, count = v[0], v[1]
        if len(v) < 8 + 4 * count:
            return ""
        auth = int.from_bytes(v[2:8], "big")
        subs = struct.unpack("<%dI" % count, v[8:8 + 4 * count]) if count else ()
        return "S-%d-%d" % (rev, auth) + "".join("-%d" % s for s in subs)
    t = str(v or "").strip()
    return t if re.fullmatch(r"S-[0-9]+-[0-9]+(?:-[0-9]+)*", t, re.ASCII) else ""


def _actor_ad_identity(cfg, actor_cn, check_ad=True):
    """Return (actor_dn_cf, actor_guid) from AD cache/lookup when available.
    When check_ad=False, only inspects already-cached AD lookups and never opens LDAP."""
    actor_dn_cf = ""
    actor_guid = ""
    ad = getattr(cfg, "ad_groups", None) if cfg is not None else None
    if ad is None or not actor_cn:
        return actor_dn_cf, actor_guid
    if not check_ad:
        try:
            lock = getattr(ad, "lock", None)
            if lock is not None:
                with lock:
                    hit = (ad.__dict__.get("_accts") or {}).get(actor_cn)
            else:
                hit = (ad.__dict__.get("_accts") or {}).get(actor_cn)
            if isinstance(hit, tuple) and len(hit) >= 3 and isinstance(hit[2], tuple) and hit[2] and hit[2][0]:
                acct = hit[2]
                actor_dn_cf = str(acct[0]).strip().casefold()
                if len(acct) >= 3 and acct[2]:
                    actor_guid = _guid_str(acct[2])
        except Exception:  # noqa: BLE001
            pass
        return actor_dn_cf, actor_guid
    try:
        acct = ad.account(actor_cn)
        if isinstance(acct, tuple) and acct and acct[0]:
            actor_dn_cf = str(acct[0]).strip().casefold()
            if len(acct) >= 3 and acct[2]:
                actor_guid = _guid_str(acct[2])
    except Exception:  # noqa: BLE001
        pass
    return actor_dn_cf, actor_guid


def _member_matches_actor(actor_cn, actor_edipi, actor_dn_cf, actor_guid, member):
    """True when an AD group member dict refers to the signed-in admin (standard or SA account)."""
    if not isinstance(member, dict):
        return False
    mdn = str(member.get("dn") or "").strip()
    if actor_dn_cf and mdn and mdn.casefold() == actor_dn_cf:
        return True
    mguid = _guid_str(member.get("guid") or member.get("objectGUID"))
    if actor_guid and mguid and mguid == actor_guid:
        return True
    if actor_edipi:
        if site_ad_groups is not None:
            try:
                if actor_edipi in site_ad_groups.entry_edipis(site_ad_groups.ALL_FORMS, member):
                    return True
            except Exception:  # noqa: BLE001
                pass
        for attr in ("userPrincipalName", "sAMAccountName", "cn", "upn", "sam"):
            vals = member.get(attr)
            items = vals if isinstance(vals, (list, tuple)) else ([vals] if vals else [])
            for v in items:
                s = str(v or "").strip()
                if s and (s.casefold() == str(actor_cn).strip().casefold() or extract_edipi(s) == actor_edipi):
                    return True
    actor_cf = str(actor_cn or "").strip().casefold()
    if actor_cf and mdn and _short_cn_from_dn(mdn).casefold() == actor_cf:
        return True
    return False


def _actor_ad_identity_strict(cfg, actor_cn):
    """Resolve signed-in admin's canonical (actor_dn, actor_guid) from AD.
    Returns (actor_dn, actor_guid, no_account_bool, error_why).
    Distinguishes 'no AD account matches this card' from errors/timeouts/ambiguity (which fail closed)."""
    ad = getattr(cfg, "ad_groups", None) if cfg is not None else None
    if ad is None or not actor_cn:
        return "", "", False, "AD directory is not configured"
    if ad.held() or getattr(getattr(ad, "reader", None), "refused", False):
        return "", "", False, LDAP_REFUSED
    try:
        acct = ad.account(actor_cn)
    except Exception as exc:  # noqa: BLE001
        return "", "", False, str(exc) or "AD account lookup failed"
    if isinstance(acct, tuple) and len(acct) >= 3 and acct[0] and acct[2]:
        dn = str(acct[0]).strip()
        guid = _guid_str(acct[2])
        if dn and guid:
            return dn, guid, False, ""
        return "", "", False, "admin AD account missing DN or objectGUID"
    if isinstance(acct, tuple) and len(acct) >= 2 and acct[0] is None:
        why = str(acct[1] or "")
        if why == "no AD account matches this card" or (site_ad_groups is not None and why == getattr(site_ad_groups, "BAD_CARD", "")):
            return "", "", True, ""
        return "", "", False, why or "AD account lookup failed"
    return "", "", False, "could not resolve admin AD identity"


def _check_admin_in_group_ad(cfg, actor_cn, target, *, limiter=None, skip_limiter=False):
    """Ask AD directly (one IN_CHAIN query per target group) whether the admin is transitively in the target group.
    1.154.0: advisory warning only (self-grant enforcement happens at use time via granted_by).
    Returns (in_group_bool, warning_str)."""
    actor_dn, actor_guid, no_account, err_why = _actor_ad_identity_strict(cfg, actor_cn)
    if no_account:
        return False, ""
    if err_why:
        return False, "Could not verify whether you are in this AD group (%s)." % err_why
    reader = _reader_for(cfg)
    has_ad = reader is not None and bool(getattr(reader, "opener", None) or (reader.o.get("user") and reader.o.get("password")))
    if not has_ad or reader.refused:
        return False, "Could not verify whether you are in this AD group (AD unavailable)."
    if not skip_limiter:
        lim = limiter if limiter is not None else getattr(cfg, "ad_search_limiter", None)
        if lim is not None:
            ok, retry = lim.allow(actor_cn)
            if not ok:
                raise SearchRateLimitError(retry)

    c, _srv, err = reader.open(card=True)
    if c is None:
        reason = site_ad_groups.short_reason(err) if site_ad_groups else "AD did not answer"
        return False, "Could not verify whether you are in this AD group (%s)." % (reason or "AD did not answer")
    try:
        g_bases = reader.group_bases(c)
        if not g_bases:
            return False, "Could not verify whether you are in this AD group (no AD group base DN configured)."
        target_guid = _guid_str(target.get("object_guid") or target.get("guid"))
        if target_guid:
            if hasattr(reader, "group_lookup"):
                target_dn, resolved_guid, why = reader.group_lookup(c, g_bases, target_guid)
            else:
                target_dn, why = reader.group_dn(c, g_bases, target_guid)
                resolved_guid = target_guid if target_dn else ""
            if not target_dn or (resolved_guid and resolved_guid != target_guid):
                return False, "Could not verify whether you are in this AD group (%s)." % (why or "group not resolved")
        else:
            g_ref = str(target.get("dn") or target.get("subject") or target.get("cn") or target.get("sam") or "").strip()
            if not g_ref:
                return False, "Could not verify whether you are in this AD group (missing group identity)."
            if hasattr(reader, "group_lookup"):
                target_dn, resolved_guid, why = reader.group_lookup(c, g_bases, g_ref)
            else:
                target_dn, why = reader.group_dn(c, g_bases, g_ref)
                resolved_guid = ""
            if not target_dn or (hasattr(reader, "group_lookup") and not resolved_guid):
                return False, "Could not verify whether you are in this AD group (%s)." % (why or "group not resolved")
        flt = "(&(objectGUID=%s)(memberOf:%s:=%s))" % (
            _guid_filter(actor_guid),
            IN_CHAIN,
            escape_ldap_filter(target_dn),
        )
        rows = reader.search(c, actor_dn, flt, ["objectGUID", "distinguishedName"], scope="base", missing_ok=False)
        for e in rows:
            a = e.get("attributes") or {}
            rguid = _guid_str(a.get("objectGUID"))
            if not rguid or rguid == actor_guid:
                return True, "You are a member of this AD group."
        return False, ""
    except SearchRateLimitError:
        raise
    except Exception as exc:  # noqa: BLE001
        reason = site_ad_groups.short_reason(reader.scrub(str(exc))) if site_ad_groups else "AD query failed"
        return False, "Could not verify whether you are in this AD group (%s)." % (reason or "AD query failed")
    finally:
        try:
            c.unbind()
        except Exception:  # noqa: BLE001
            pass


def check_self_target_warning(cfg, actor_cn, target, *, group_members=None, check_ad=True,
                              limiter=None, skip_limiter=False):
    """Return (is_self_bool, warning_str) for UI / grant-time advisory warnings.
    Never blocks grants; actual self-grant enforcement happens at use time via granted_by."""
    if not actor_cn or not isinstance(target, dict):
        return False, ""
    ttype = str(target.get("target_type") or "person").strip().lower()
    actor_cf = str(actor_cn).strip().casefold()
    actor_edipi = extract_edipi(actor_cn)

    if ttype == "group":
        if check_ad:
            return _check_admin_in_group_ad(cfg, actor_cn, target, limiter=limiter, skip_limiter=skip_limiter)
        actor_dn_cf, actor_guid = _actor_ad_identity(cfg, actor_cn, check_ad=False)
        if group_members is not None:
            hit = any(_member_matches_actor(actor_cn, actor_edipi, actor_dn_cf, actor_guid, m) for m in group_members)
            return hit, ("You are a member of this AD group." if hit else "")
        tguid = _guid_str(target.get("object_guid"))
        ad = getattr(cfg, "ad_groups", None) if cfg is not None else None
        if ad is None or ad.held():
            return False, ""
        cached_entries = []
        snap = getattr(ad, "last", None)
        if isinstance(snap, dict) and ad.fresh(snap):
            for batch in (snap.get("groups") or {}).values():
                for gx in batch or ():
                    if isinstance(gx, dict):
                        cached_entries.append(gx)
        if hasattr(ad, "fresh_grant_groups"):
            for gx in ad.fresh_grant_groups():
                if isinstance(gx, dict):
                    cached_entries.append(gx)
        for gx in cached_entries:
            gx_guid = _guid_str(gx.get("guid"))
            if tguid and gx_guid and gx_guid == tguid:
                if any(_member_matches_actor(actor_cn, actor_edipi, actor_dn_cf, actor_guid, m) for m in (gx.get("keys") or ())):
                    return True, "You are a member of this AD group."
            elif not tguid:
                g_ids = {str(gx.get(k) or "").strip().casefold() for k in ("dn", "setting", "name") if str(gx.get(k) or "").strip()}
                t_ids = {str(target.get(f) or "").strip().casefold() for f in ("dn", "subject", "cn", "sam", "name") if str(target.get(f) or "").strip()}
                if (g_ids & t_ids) and any(_member_matches_actor(actor_cn, actor_edipi, actor_dn_cf, actor_guid, m) for m in (gx.get("keys") or ())):
                    return True, "You are a member of this AD group."
        return False, ""

    if ttype != "person":
        return False, ""
    actor_dn_cf, actor_guid = _actor_ad_identity(cfg, actor_cn, check_ad=check_ad)
    for field in ("subject", "cn", "sam", "upn"):
        val = str(target.get(field) or "").strip()
        if not val:
            continue
        if val.casefold() == actor_cf:
            return True, "This target is your own account."
        if actor_edipi and extract_edipi(val) == actor_edipi:
            return True, "This target is your own account."
    tguid = _guid_str(target.get("object_guid"))
    if actor_guid and tguid and tguid == actor_guid:
        return True, "This target is your own account."
    tdn = str(target.get("dn") or "").strip()
    if tdn and actor_dn_cf and actor_dn_cf == tdn.casefold():
        return True, "This target is your own account."
    return False, ""


def is_self_target(cfg, actor_cn, target, *, group_members=None, check_ad=True,
                   limiter=None, skip_limiter=False, max_members=None, max_depth=None, member_budget=None):
    """True when `target` refers to the signed-in admin's own identity (standard or SA)
    OR any AD group the admin transitively belongs to (advisory check)."""
    hit, _warn = check_self_target_warning(
        cfg, actor_cn, target, group_members=group_members, check_ad=check_ad,
        limiter=limiter, skip_limiter=skip_limiter,
    )
    return hit


def _grant_made_by_user(grant, cn_str, acct_guid="", extra_ids=()):
    """True when `grant` was created by the person identified by `cn_str` / `acct_guid` / `extra_ids`."""
    maker = str(grant.get("granted_by") or "").strip()
    maker_guid = _guid_str(grant.get("granted_by_guid"))
    if maker_guid and acct_guid and maker_guid == acct_guid:
        return True
    if not maker:
        return False
    maker_cf = maker.casefold()
    maker_edipi = extract_edipi(maker)
    for cand in (cn_str, *(extra_ids or ())):
        s = str(cand or "").strip()
        if not s:
            continue
        if s.casefold() == maker_cf:
            return True
        if maker_edipi and extract_edipi(s) == maker_edipi:
            return True
    return False


def grant_effective_roles(grant, allow_self, cn_str, acct_guid="", extra_ids=()):
    """Return the roles `grant` gives to `cn_str`.
    When self-grant is off, a grant the person made gives them nothing at all
    (View, Run, Approve, or Admin), direct or via a group grant they made."""
    raw_roles = list(grant.get("roles") or ())
    if not allow_self and _grant_made_by_user(grant, cn_str, acct_guid=acct_guid, extra_ids=extra_ids):
        return []
    return raw_roles


def _issuer_ad_context(cfg, actor_cn):
    """Resolve issuer AD identity and current AD admin/grant-group memberships before taking the store lock."""
    actor_dn_cf = ""
    actor_guid = ""
    actor_ad_ambiguous = False
    all_yml_ad_admin = False
    actor_grant_group_hits = set()
    ad = getattr(cfg, "ad_groups", None) if cfg is not None else None
    cn_str = str(actor_cn or "").strip()
    if ad is None or not cn_str:
        return actor_dn_cf, actor_guid, actor_ad_ambiguous, all_yml_ad_admin, actor_grant_group_hits
    try:
        acct = ad.account(cn_str)
        if isinstance(acct, tuple) and len(acct) >= 3 and acct[0] and acct[2]:
            actor_dn_cf = str(acct[0]).strip().casefold()
            actor_guid = _guid_str(acct[2])
        elif isinstance(acct, tuple) and len(acct) >= 2 and acct[0] is None:
            why = str(acct[1] or "").lower()
            if "more than one" in why or "another edipi" in why:
                actor_ad_ambiguous = True
    except Exception:  # noqa: BLE001
        pass
    try:
        if getattr(cfg, "admin_groups", None) and ad.has("admins", cn_str):
            all_yml_ad_admin = True
    except Exception:  # noqa: BLE001
        pass
    try:
        for grp_id, _attr in ad.group_matches("grants", cn_str):
            gg = _guid_str(grp_id)
            if gg:
                actor_grant_group_hits.add(gg)
    except Exception:  # noqa: BLE001
        pass
    return actor_dn_cf, actor_guid, actor_ad_ambiguous, all_yml_ad_admin, actor_grant_group_hits


def format_remaining(expires_at_ts, now=None):
    """Return (display_text, is_expiring_soon) for a grant expiry timestamp."""
    if expires_at_ts is None:
        return "No expiry", False
    cur = time.time() if now is None else float(now)
    rem = float(expires_at_ts) - cur
    if rem <= 0:
        return "Expired", True
    exp_dt = datetime.datetime.fromtimestamp(float(expires_at_ts), datetime.timezone.utc)
    if rem < 3600:
        mins = max(1, int(rem // 60))
        return "%dm left (%s UTC)" % (mins, exp_dt.strftime("%H:%M")), True
    if rem < 48 * 3600:
        hrs = max(1, int(round(rem / 3600.0)))
        return "%dh left (%s UTC)" % (hrs, exp_dt.strftime("%H:%M")), rem <= 24 * 3600
    days = max(1, int(rem // 86400))
    return "%dd left (%s)" % (days, exp_dt.strftime("%Y-%m-%d")), False


def _norm_roles(roles):
    if isinstance(roles, str):
        roles = [roles]
    if not isinstance(roles, (list, tuple, set)):
        raise ValueError("Roles must be a list.")
    want = {str(r).strip().lower() for r in roles if str(r).strip()}
    unknown = want - set(ROLES)
    if unknown:
        raise ValueError("Unknown portal role: %s" % ", ".join(sorted(unknown)))
    ordered = [r for r in ROLES if r in want]
    if not ordered:
        raise ValueError("Select at least one portal role (View, Run, Approve, or Admin).")
    return ordered


def _norm_expiry(expiry):
    raw = str(expiry if expiry is not None else "8h").strip().lower()
    aliases = {
        "8h": "8h", "8 hours": "8h", "8 hour": "8h",
        "1d": "1d", "1 day": "1d", "24h": "1d",
        "7d": "7d", "7 days": "7d", "7 day": "7d",
        "none": "none", "never": "none", "no expiry": "none", "": "none",
    }
    key = aliases.get(raw)
    if key is None:
        raise ValueError("Expiry must be 8h, 1d, 7d, or none.")
    return key


def clean_templates(items, strict=False):
    """[{key, name, view, run, approve}] of a template-scoped grant -> the clean list (keys jt_<id> / wf_<id>, one entry
    per key, Approve only on a workflow). strict=True raises on anything odd (what a person sent); a stored file is
    cleaned quietly (an odd entry is dropped - it never widens)."""
    if not isinstance(items, (list, tuple)):
        if strict:
            raise ValueError("Pick at least one template.")
        return []
    out, seen = [], set()
    for it in items:
        if not isinstance(it, dict):
            if strict:
                raise ValueError("Invalid template entry.")
            continue
        key = str(it.get("key") or "").strip()
        name = str(it.get("name") or "").strip()
        if not TEMPLATE_KEY_RE.match(key) or not name or len(name) > 512 or any(ord(ch) < 0x20 for ch in name):
            if strict:
                raise ValueError("Invalid template entry (%s)." % (key or "no key"))
            continue
        view = it.get("view") is True
        run = it.get("run") is True
        approve = it.get("approve") is True
        if approve and not key.startswith("wf_"):
            if strict:
                raise ValueError("Approve is only for a workflow with an approval step (%s)." % name)
            approve = False
        if not (view or run or approve):
            if strict:
                raise ValueError("Tick View, Run or Approve on %s." % name)
            continue
        if key in seen:
            if strict:
                raise ValueError("A template is listed twice (%s)." % name)
            continue
        seen.add(key)
        out.append({"key": key, "name": name, "run": run, "approve": approve, **({"view": True} if view else {})})
        if len(out) > MAX_TEMPLATES_PER_GRANT:
            if strict:
                raise ValueError("At most %d templates on one grant." % MAX_TEMPLATES_PER_GRANT)
            return out[:MAX_TEMPLATES_PER_GRANT]
    if strict and not out:
        raise ValueError("Pick at least one template, with Run or Approve.")
    return out


def clean_scoped(items, strict=False):
    """Page ticks share the scoped grant lifecycle. Their keys never match AAP template keys."""
    import portal_access
    if not isinstance(items, (list, tuple)):
        return clean_templates(items, strict)
    pages, templates = {}, []
    for row in items:
        key = str(row.get("key")) if isinstance(row, dict) else ""
        if not key.startswith("page_"):
            templates.append(row)
            continue
        page = portal_access.PAGES.get(key[5:])
        allowed = {lvl.lower() for lvl in page["levels"]} if page else set()
        rights = {r: True for r in ("view", "edit", "pin", "hide", "sources") if row.get(r) is True}
        if not page or not rights or key in pages or set(rights) - allowed:
            if strict:
                raise ValueError("Invalid page right.")
            continue
        pages[key] = dict(key=key, name=page["label"], **rights)
    return clean_templates(templates, strict and bool(templates)) + list(pages.values())


def controller_of(cfg):
    """The normalized AAP controller this portal talks to (as access.json is bound to it), "" when not known."""
    try:
        import portal_access
        return str(portal_access.controller_id(getattr(cfg, "aap_url", "") or "") or "")
    except Exception:  # noqa: BLE001
        return ""


def template_roles_of(templates):
    """The roles a template grant can give (for the audit and the role filter): run / approve, in order."""
    want = set()
    for t in templates or ():
        if t.get("view") or t.get("edit") or t.get("pin") or t.get("hide") or t.get("sources"):
            want.add("view")
        if t.get("run"):
            want.add("run")
        if t.get("approve"):
            want.add("approve")
    return [r for r in TEMPLATE_ROLES if r in want]


def until_ts_of(date_text, tz=None, now=None):
    """1.159.0: an expiry date (YYYY-MM-DD) -> the end of that day (23:59:59) in the portal's time zone, as a UTC
    timestamp. Refused when it is not a date, already over, or more than MAX_UNTIL_DAYS away."""
    raw = str(date_text or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", raw)
    if not m:
        raise ValueError("Expiry date must be YYYY-MM-DD.")
    try:
        day = datetime.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), 23, 59, 59,
                                tzinfo=tz or datetime.timezone.utc)
    except ValueError:
        raise ValueError("Expiry date is not a real date.") from None
    ts = day.timestamp()
    cur = float(time.time() if now is None else now)
    if ts <= cur:
        raise ValueError("Expiry date is in the past.")
    if ts - cur > MAX_UNTIL_DAYS * 86400:
        raise ValueError("Expiry date is more than %d days away." % MAX_UNTIL_DAYS)
    return ts


class AuditLog(object):
    """Append-only JSONL audit log for portal access grants, removals, expiries, blocks, and policy changes."""

    def __init__(self, path, portal_log=None):
        self.path = path
        self.portal_log = portal_log
        self.lock = threading.RLock()

    def append(self, record):
        entry = dict(record)
        entry.setdefault("id", os.urandom(12).hex())
        entry.setdefault("at", _iso_utc())
        line = (json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with self.lock:
            parent = os.path.dirname(self.path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
            try:
                view = memoryview(line)
                written = 0
                while written < len(view):
                    n = os.write(fd, view[written:])
                    if n <= 0:
                        raise OSError("Short write to portal-grants audit log")
                    written += n
                os.fsync(fd)
            finally:
                os.close(fd)
        if self.portal_log is not None:
            try:
                self.portal_log.add(dict(entry))
            except Exception:  # noqa: BLE001
                pass
        return entry

    def append_many(self, records):
        """Append multiple JSONL audit records with a single fsync."""
        entries = []
        chunks = []
        for record in records:
            entry = dict(record)
            entry.setdefault("id", os.urandom(12).hex())
            entry.setdefault("at", _iso_utc())
            entries.append(entry)
            chunks.append((json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        if not chunks:
            return []
        blob = b"".join(chunks)
        with self.lock:
            parent = os.path.dirname(self.path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
            try:
                view = memoryview(blob)
                written = 0
                while written < len(view):
                    n = os.write(fd, view[written:])
                    if n <= 0:
                        raise OSError("Short write to portal-grants audit log")
                    written += n
                os.fsync(fd)
            finally:
                os.close(fd)
        if self.portal_log is not None:
            for entry in entries:
                try:
                    self.portal_log.add(dict(entry))
                except Exception:  # noqa: BLE001
                    pass
        return entries

    def read_raw(self):
        """Return every raw JSONL record in chronological order (oldest first)."""
        with self.lock:
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    rows = []
                    for raw in fh:
                        raw = raw.strip()
                        if not raw:
                            continue
                        try:
                            rec = json.loads(raw)
                        except ValueError:
                            continue
                        if isinstance(rec, dict):
                            rows.append(rec)
                    return rows
            except FileNotFoundError:
                return []
            except OSError:
                return []

    def read(self, limit=200):
        """Return append-only audit entries newest-first (for human display only; never used for grants)."""
        rows = self.read_raw()
        if limit and limit > 0:
            return list(reversed(rows[-int(limit):]))
        return list(reversed(rows))

    def count(self):
        return len(self.read(limit=0))


class GrantStore(object):
    """Durable store for live portal access grants.
    1.154.0: portal-grants.json is the single source of truth; the audit log is strictly append-only
    for people and is never read to decide grants. Startup never writes portal-grants.json."""

    def __init__(self, folder, portal_log=None, on_groups_changed=None, now_fn=None, max_bytes=MAX_BYTES):
        self.folder = folder
        self.path = os.path.join(folder, "portal-grants.json")
        self.max_bytes = max(1024, int(max_bytes))
        self.lock = threading.RLock()
        self.now_fn = now_fn or time.time
        self.on_groups_changed = on_groups_changed
        self.audit = AuditLog(os.path.join(folder, "portal-grants-audit.jsonl"), portal_log=portal_log)
        self.stamp = object()
        self.state = self._empty_state()
        self.read_only = False
        self.warning = ""
        self.warning_code = ""
        self.disk_bytes = 0
        try:
            self.reload()
        except (OSError, ValueError):
            pass

    @staticmethod
    def _empty_state():
        return {
            "schema_version": 1,
            "saves": 0,
            "grants": [],
            "template_grants": [],
        }

    def _next_state(self, grants=None, template_grants=None):
        """The state to write next: both lists (each as now unless given) and saves + 1."""
        return {
            "schema_version": 1,
            "saves": int(self.state.get("saves") or 0) + 1,
            "grants": list(self.state["grants"] if grants is None else grants),
            "template_grants": list(self.state.get("template_grants") or [] if template_grants is None else template_grants),
        }

    def _validate_state(self, doc):
        if not isinstance(doc, dict) or doc.get("schema_version") != 1:
            raise ValueError("Invalid portal-grants.json schema.")
        grants = doc.get("grants")
        if not isinstance(grants, list):
            raise ValueError("Invalid grants list in portal-grants.json.")
        clean_grants = [c for c in (self._clean_grant(g) for g in grants) if c is not None]
        # 1.159.0: template-scoped grants - Run / Approve on the listed templates only. Anything odd in one is dropped
        # (never read as a portal-wide grant); a list that is not a list drops them all.
        tgrants = doc.get("template_grants")
        clean_t = []
        for g in (tgrants if isinstance(tgrants, list) else []):
            if not isinstance(g, dict):
                continue
            try:
                raw_roles = g.get("roles") or []
                if not isinstance(raw_roles, list) or any(str(r).strip().lower() not in TEMPLATE_ROLES for r in raw_roles):
                    continue
                c = self._clean_grant(g)
            except (TypeError, ValueError):
                continue
            if c is None or not c.get("object_guid"):
                continue                          # gate 1590 #5: a template grant names one AD object - never a CN fallback
            ctl = g.get("controller")
            if not isinstance(ctl, str) or not ctl or len(ctl) > MAX_CONTROLLER:
                logging.getLogger(__name__).warning("portal-grants.json: template grant %s dropped - no usable AAP controller id",
                                                    str(g.get("id") or "?")[:64])
                continue                          # gate 1590 #1: bound to the AAP controller it was made for (never truncated)
            c["controller"] = ctl
            tpl = clean_scoped(g.get("templates"))
            if not tpl or not set(template_roles_of(tpl)).issubset(c["roles"]):
                continue
            c["templates"] = tpl
            c["roles"] = template_roles_of(tpl)
            c["scope"] = "templates"
            clean_t.append(c)
        return {
            "schema_version": 1,
            "saves": int(doc.get("saves") or 0),
            "grants": clean_grants,
            "template_grants": clean_t,
        }

    @staticmethod
    def _clean_grant(g):
        if not isinstance(g, dict):
            return None
        gid = str(g.get("id") or "").strip()
        ttype = str(g.get("target_type") or "person")
        subj = str(g.get("subject") or "").strip()
        if not gid or ttype not in ("person", "group") or not subj:
            return None
        roles = _norm_roles(g.get("roles") or [])
        exp = _norm_expiry(g.get("expiry") or "none")
        exp_ts = g.get("expires_at_ts")
        if exp_ts is not None:
            exp_ts = float(exp_ts)
        g_clean = {
            "id": gid[:64],
            "target_type": ttype,
            "account_kind": str(g.get("account_kind") or ("group" if ttype == "group" else "standard"))[:32],
            "subject": subj[:256],
            "display_name": str(g.get("display_name") or subj)[:256],
            "cn": str(g.get("cn") or "")[:256],
            "sam": str(g.get("sam") or "")[:256],
            "upn": str(g.get("upn") or "")[:256],
            "dn": str(g.get("dn") or "")[:MAX_DN_LEN],
            "email": str(g.get("email") or "")[:256],
            "object_guid": _guid_str(g.get("object_guid")),
            "object_sid": _sid_str(g.get("object_sid")),
            "member_count": int(g["member_count"]) if isinstance(g.get("member_count"), int) else None,
            "roles": roles,
            "expiry": exp,
            "expires_at_ts": exp_ts,
            "expires_at": str(g.get("expires_at") or "")[:64],
            "reason": str(g.get("reason") or "")[:500],
            "granted_by": str(g.get("granted_by") or "")[:256],
            "granted_at": str(g.get("granted_at") or "")[:64],
            "self_grant": bool(g.get("self_grant")),
        }
        g_by_guid = _guid_str(g.get("granted_by_guid"))
        if g_by_guid:
            g_clean["granted_by_guid"] = g_by_guid
        until = str(g.get("until") or "")[:10]
        if until and exp_ts is not None:
            g_clean["until"] = until            # 1.159.0: an expiry date (shown); expires_at_ts decides
        return g_clean

    def _set_oversized_warning(self, actual_bytes):
        size = int(actual_bytes)
        self.read_only = True
        self.disk_bytes = size
        self.warning_code = STORE_LIMIT_CODE
        self.warning = (
            "%s: portal-grants.json is %d bytes (limit %d bytes) and loaded read-only. "
            "Remove grants or let expired grants prune below %d bytes to restore writes."
            % (STORE_LIMIT_CODE, size, self.max_bytes, self.max_bytes)
        )

    def _clear_oversized_warning(self, actual_bytes=0):
        self.read_only = False
        self.disk_bytes = int(actual_bytes)
        self.warning_code = ""
        self.warning = ""

    def _encode_state(self, new_state, allow_shrink_from=None):
        raw = json.dumps(new_state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > self.max_bytes:
            if allow_shrink_from is not None and len(raw) < int(allow_shrink_from):
                return raw
            raise GrantStoreLimitError(max_bytes=self.max_bytes, actual_bytes=len(raw))
        return raw

    def _commit(self, new_state, records, allow_shrink=None):
        encoded = self._encode_state(new_state, allow_shrink_from=allow_shrink)
        change_id = uuid.uuid4().hex
        if isinstance(records, list):
            self.audit.append_many([dict(rec, change_id=change_id) for rec in records])
        else:
            self.audit.append(dict(records, change_id=change_id))
        try:
            self._write_state(new_state, encoded=encoded, allow_shrink_from=allow_shrink)
        except OSError:
            # 1.185.0 gate: the file may hold the change already (a directory fsync fails after the rename) - say what is on disk
            try:
                with open(self.path, "rb") as fh:
                    applied = fh.read() == encoded
            except OSError:
                applied = False
            try:
                if applied:
                    self.audit.append({"event": "portal_grant_unconfirmed", "change_id": change_id,
                                       "action": "change %s stored, but the disk did not confirm the save" % change_id})
                else:
                    self.audit.append({"event": "portal_grant_not_applied", "change_id": change_id,
                                       "action": "change %s not applied" % change_id})
            except OSError:
                pass
            self._notify_groups()
            raise

    def _write_state(self, new_state, encoded=None, allow_shrink_from=None):
        """Atomic write: temp file -> fsync -> rename -> fsync dir.
        On any error (including directory fsync), reloads the file from disk and raises GrantSaveError."""
        raw = encoded if encoded is not None else self._encode_state(new_state, allow_shrink_from=allow_shrink_from)
        if len(raw) > self.max_bytes and not (allow_shrink_from is not None and len(raw) < int(allow_shrink_from)):
            raise GrantStoreLimitError(max_bytes=self.max_bytes, actual_bytes=len(raw))
        os.makedirs(self.folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=".portal-grants-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
            dfd = os.open(self.folder, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
            st = os.lstat(self.path)
        except OSError as exc:
            try:
                self.stamp = object()
                self._reload_locked()
            except Exception:  # noqa: BLE001
                pass
            raise GrantSaveError("Not saved - check again (%s)" % exc) from exc
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        self.stamp = (st.st_ino, st.st_ctime_ns, st.st_size)
        self.state = new_state
        if len(raw) > self.max_bytes:
            self._set_oversized_warning(len(raw))
        else:
            self._clear_oversized_warning(len(raw))

    def _reload_locked(self):
        try:
            st = os.lstat(self.path)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("portal-grants.json is not a regular file")
            stamp = (st.st_ino, st.st_ctime_ns, st.st_size)
            if stamp == self.stamp:
                return
            with open(self.path, "rb") as fh:
                raw = fh.read()
            self.state = self._validate_state(json.loads(raw.decode("utf-8")))
            self.stamp = stamp
            if len(raw) > self.max_bytes:
                self._set_oversized_warning(len(raw))
            else:
                self._clear_oversized_warning(len(raw))
        except FileNotFoundError:
            self.stamp = None
            self.state = self._empty_state()
            self._clear_oversized_warning(0)

    def reload(self):
        """Force a read-only reload of portal-grants.json from disk (never writes the file)."""
        with self.lock:
            self.stamp = object()
            self._reload_locked()
            grants = list(self.state["grants"])
        self._notify_groups()
        return grants

    def _group_refs_from(self, grants):
        """Return unique active grant group objectGUIDs (never DNs or truncated DNs)."""
        refs = []
        seen = set()
        for g in grants:
            if g.get("target_type") == "group":
                ref = _guid_str(g.get("object_guid"))
                if ref and ref not in seen:
                    seen.add(ref)
                    refs.append(ref)
        return sorted(refs)

    def _all_grants(self):
        """Every stored grant, portal-wide and template-scoped (for the AD group reads only)."""
        return list(self.state["grants"]) + list(self.state.get("template_grants") or [])

    def _notify_groups(self, grants=None):
        """Tell the AD reader which grant groups to read: those of BOTH lists (1.159.0: a template grant's group too)."""
        if callable(self.on_groups_changed):
            try:
                self.on_groups_changed(self._group_refs_from(self._all_grants()))
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _audit_record(g, event, action, actor, at_iso, reason=None, extra=None):
        rec = {
            "event": event,
            "action": action,
            "actor": actor,
            "at": at_iso,
            "grant_id": g["id"],
            "target_type": g["target_type"],
            "account_kind": g["account_kind"],
            "subject": g["subject"],
            "display_name": g["display_name"],
            "cn": g["cn"],
            "sam": g["sam"],
            "dn": g.get("dn") or "",
            "object_guid": g.get("object_guid") or "",
            "object_sid": g.get("object_sid") or "",
            "roles": list(g["roles"]),
            "expiry": g["expiry"],
            "reason": g["reason"] if reason is None else reason,
            "self_grant": bool(g.get("self_grant")),
        }
        if g.get("until"):
            rec["until"] = g["until"]
        if g.get("scope") == "templates":
            rec["scope"] = "templates"
            rec["templates"] = [dict(t) for t in g.get("templates") or ()]
        if extra:
            rec.update(extra)
        return rec

    def prune_expired(self, now=None):
        """Remove elapsed grants (both lists) from portal-grants.json and append SYSTEM expiry audit records."""
        cur = float(self.now_fn() if now is None else now)
        expired = []
        with self.lock:
            self._reload_locked()
            kept = {}
            for list_key in ("grants", "template_grants"):
                keep = []
                for g in self.state.get(list_key) or []:
                    exp_ts = g.get("expires_at_ts")
                    if exp_ts is not None and cur >= float(exp_ts):
                        expired.append(g)
                    else:
                        keep.append(g)
                kept[list_key] = keep
            if not expired:
                return []
            new_state = self._next_state(kept["grants"], kept["template_grants"])
            allow_shrink = self.disk_bytes if self.read_only else None
            at_iso = _iso_utc(cur)
            records = [self._audit_record(g, "portal_grant_expired", "expired", "SYSTEM", at_iso) for g in expired]
            try:
                self._commit(new_state, records, allow_shrink)
            except (GrantStoreLimitError, OSError):
                # Keep enforcing expiry in memory (read() filters cur >= expires_at_ts).
                return []
        self._notify_groups()
        return expired

    def read(self, now=None, prune=True):
        cur = float(self.now_fn() if now is None else now)
        with self.lock:
            self._reload_locked()
            if prune:
                self.prune_expired(now=cur)
            self._notify_groups()

            def _live(rows):
                return [dict(g) for g in rows if g.get("expires_at_ts") is None or cur < float(g["expires_at_ts"])]
            return {
                "schema_version": self.state["schema_version"],
                "saves": self.state["saves"],
                "grants": _live(self.state["grants"]),
                "template_grants": _live(self.state.get("template_grants") or []),
                "read_only": self.read_only,
                "warning": self.warning,
                "warning_code": self.warning_code,
            }

    def active_grants(self, now=None):
        """Portal-wide grants only (View / Run / Approve / Admin on the whole portal)."""
        return self.read(now=now)["grants"]

    def active_template_grants(self, now=None):
        """Live scoped grants only, including page ticks."""
        return self.read(now=now)["template_grants"]

    def revision(self, now=None):
        """The store's save counter: a sheet saved against an older one is refused (another change came first)."""
        return int(self.read(now=now)["saves"])

    def active_group_refs(self, now=None):
        doc = self.read(now=now)
        return self._group_refs_from(doc["grants"] + doc["template_grants"])

    def policy_state(self, cfg):
        """Return read-only deploy policy status for self-grant and self-approval settings."""
        sg_base = bool(getattr(cfg, "access_allow_self_grant", False)) if cfg is not None else False
        sa_base = bool(getattr(cfg, "self_approval", False)) if cfg is not None else False
        return {
            "portal_access_allow_self_grant": {
                "setting": "portal_access_allow_self_grant",
                "effective": sg_base,
                "baseline": sg_base,
                "read_only": True,
                "source": "set in all.yml + Site portal - deploy",
            },
            "portal_allow_self_approval": {
                "setting": "portal_allow_self_approval",
                "effective": sa_base,
                "baseline": sa_base,
                "read_only": True,
                "source": "set in all.yml + Site portal - deploy",
            },
        }

    def _issuer_is_admin_locked(self, cfg, actor_cn, cur, *, actor_dn_cf="", actor_guid="",
                                actor_ad_ambiguous=False, all_yml_ad_admin=False, actor_grant_group_hits=()):
        """Check whether `actor_cn` is still Admin from all.yml + the re-read grant store. Caller holds self.lock."""
        cn_str = str(actor_cn or "").strip()
        if not cn_str or cfg is None:
            return False
        admins = getattr(cfg, "admins", None) or ()
        if cn_str != _NOBODY:
            if isinstance(admins, list) and list.__contains__(admins, cn_str):
                return True
            if not isinstance(admins, list) and cn_str in admins:
                return True
        if all_yml_ad_admin:
            return True
        allow_self = bool(getattr(cfg, "access_allow_self_grant", False))
        cn_cf = cn_str.casefold()
        for g in self.state["grants"]:
            exp_ts = g.get("expires_at_ts")
            if exp_ts is not None and cur >= float(exp_ts):
                continue
            eff_roles = grant_effective_roles(g, allow_self, cn_str, acct_guid=actor_guid)
            if "admin" not in eff_roles:
                continue
            if g.get("target_type") == "person":
                g_guid = _guid_str(g.get("object_guid"))
                if g_guid:
                    if actor_guid and g_guid == actor_guid:
                        return True
                elif not actor_ad_ambiguous:
                    for field in ("cn", "subject"):
                        val = str(g.get(field) or "").strip()
                        if val and val.casefold() == cn_cf:
                            return True
                    if actor_guid and actor_dn_cf and str(g.get("dn") or "").strip().casefold() == actor_dn_cf:
                        return True
            elif g.get("target_type") == "group":
                g_guid = _guid_str(g.get("object_guid"))
                if g_guid and g_guid in actor_grant_group_hits:
                    return True
        return False

    def _resolve_target(self, cfg, actor_cn, target):
        """Selector + search-picked objectGUID (+ optional shown name) -> the AD-resolved target (canonical fields from AD)."""
        if not isinstance(target, dict):
            raise ValueError("Select a person or AD group.")
        ttype = str(target.get("target_type") or "person").strip().lower()
        if ttype not in ("person", "group"):
            raise ValueError("Target type must be person or group.")
        raw_guid = str(target.get("object_guid") or "").strip()
        if not raw_guid:
            raise ValueError("Missing AD objectGUID; pick the account from the search list again "
                             "(a row from all.yml has none: search its name above and pick the AD result).")
        target_guid = _guid_str(raw_guid)
        if not target_guid:
            raise ValueError("Invalid AD objectGUID.")
        selector = _clean_text(target.get("subject"), MAX_DN_LEN)
        if not selector:
            raise ValueError("Select a valid target CN, sAMAccountName, or AD group.")
        expected_name = _clean_text(target.get("expected_name"), MAX_DN_LEN)
        res_tuple = _resolve_grant_target(
            cfg, ttype, selector, actor_cn=actor_cn,
            object_guid=target_guid, expected_name=expected_name,
        )
        if len(res_tuple) == 3:
            resolved, group_members, read_start = res_tuple
        else:
            resolved, group_members = res_tuple
            read_start = None
        return ttype, resolved, group_members, read_start

    def _new_record(self, ttype, resolved, roles, clean_expiry, exp_ts, until, reason, actor_cn, actor_guid, at_iso, self_hit,
                    templates=None, controller=""):
        grant = {
            "id": "g_" + os.urandom(8).hex(),
            "target_type": ttype,
            "account_kind": resolved["account_kind"],
            "subject": resolved["subject"],
            "display_name": resolved["display_name"],
            "cn": resolved["cn"],
            "sam": resolved["sam"],
            "upn": resolved["upn"],
            "dn": resolved["dn"],
            "email": resolved["email"],
            "object_guid": resolved["object_guid"],
            "object_sid": resolved["object_sid"],
            "member_count": resolved["member_count"],
            "roles": list(roles),
            "expiry": clean_expiry,
            "expires_at_ts": exp_ts,
            "expires_at": _iso_utc(exp_ts) if exp_ts is not None else "",
            "reason": reason,
            "granted_by": str(actor_cn or "")[:256],
            "granted_at": at_iso,
            "self_grant": bool(self_hit),
        }
        if until:
            grant["until"] = until
        if actor_guid:
            grant["granted_by_guid"] = actor_guid
        if templates is not None:
            grant["templates"] = [dict(t) for t in templates]
            grant["scope"] = "templates"
            grant["controller"] = controller or ""
        return grant

    @staticmethod
    def _expiry_of(expiry, until_ts, cur):
        """(stored expiry key, expires_at_ts, until date) - an expiry date is kept as 'none' + expires_at_ts (a 1.157.0
        reader still stops it on time) and its date for display."""
        if until_ts is not None:
            ts = float(until_ts)
            if ts <= cur:
                raise ValueError("Expiry date is in the past.")
            return "none", ts, _iso_utc(ts)[:10]
        clean_expiry = _norm_expiry(expiry)
        ttl = EXPIRY_SECONDS[clean_expiry]
        return clean_expiry, ((cur + ttl) if ttl is not None else None), ""

    def add_grant(self, cfg, actor_cn, target, roles, expiry, reason, now=None, templates=None, until_ts=None):
        """A portal-wide grant (roles), or - with templates - a template-scoped one: Run / Approve on those templates only
        (1.159.0; the caller checked each template against AAP's current list)."""
        scoped = templates is not None
        if scoped and (not controller_of(cfg) or len(controller_of(cfg)) > MAX_CONTROLLER):
            raise ValueError("Not saved: the portal's AAP controller address (portal_aap_url) is missing or longer than %d characters." % MAX_CONTROLLER)
        if scoped:
            clean_tpl = clean_templates(templates, strict=True)
            clean_roles = template_roles_of(clean_tpl)
        else:
            clean_tpl = None
            clean_roles = _norm_roles(roles)
        clean_reason = _clean_text(reason, 500)
        if not clean_reason:
            raise ValueError("Reason is required to grant portal access.")
        if until_ts is None:
            _norm_expiry(expiry)

        cur = float(self.now_fn() if now is None else now)
        at_iso = _iso_utc(cur)

        ttype, resolved, group_members, read_start = self._resolve_target(cfg, actor_cn, target)

        # 1.154.0: LDAP in-chain check at grant time is an advisory warning only;
        # self-grant restriction (all roles) is enforced at USE time via grant_effective_roles.
        self_hit, self_warn = check_self_target_warning(cfg, actor_cn, resolved, skip_limiter=True)
        actor_dn_cf, actor_guid, actor_ad_ambiguous, all_yml_ad_admin, actor_grant_group_hits = _issuer_ad_context(cfg, actor_cn)

        with self.lock:
            self._reload_locked()
            if now is None:
                cur = float(self.now_fn())
                at_iso = _iso_utc(cur)
            self.prune_expired(now=cur)
            if not self._issuer_is_admin_locked(
                cfg, actor_cn, cur,
                actor_dn_cf=actor_dn_cf, actor_guid=actor_guid,
                actor_ad_ambiguous=actor_ad_ambiguous, all_yml_ad_admin=all_yml_ad_admin,
                actor_grant_group_hits=actor_grant_group_hits,
            ):
                raise PermissionError("Admin access is no longer active; grant not saved.")
            if self.read_only:
                raise GrantStoreLimitError(max_bytes=self.max_bytes, actual_bytes=self.disk_bytes)

            clean_expiry, exp_ts, until = self._expiry_of(expiry, until_ts, cur)
            grant = self._new_record(ttype, resolved, clean_roles, clean_expiry, exp_ts, until, clean_reason,
                                     actor_cn, actor_guid, at_iso, self_hit, templates=clean_tpl, controller=controller_of(cfg))
            if scoped:
                new_state = self._next_state(template_grants=[grant] + list(self.state.get("template_grants") or []))
            else:
                new_state = self._next_state(grants=[grant] + list(self.state["grants"]))
            rec = self._audit_record(grant, "portal_grant_added", "granted", str(actor_cn or ""), at_iso,
                                     extra={"expires_at": grant["expires_at"]})
            self._commit(new_state, rec)
        if ttype == "group":
            self._notify_groups()
            ad = getattr(cfg, "ad_groups", None) if cfg is not None else None
            obj_guid = resolved["object_guid"]
            if ad is not None and group_members is not None and obj_guid and read_start is not None and hasattr(ad, "seed_grant_group"):
                ad.seed_grant_group(obj_guid, resolved["dn"], group_members, at=read_start,
                                    name=resolved["display_name"] or resolved["subject"])
        out = dict(grant)
        if self_warn:
            out["self_grant_warning"] = self_warn
        return out

    def remove_grant(self, grant_id, actor_cn, reason="", now=None, cfg=None):
        gid = str(grant_id or "").strip()
        if not gid:
            raise ValueError("Missing grant id.")
        cur = float(self.now_fn() if now is None else now)
        at_iso = _iso_utc(cur)
        clean_reason = _clean_text(reason, 500) or "Removed manually from Access tab"
        if cfg is not None:
            actor_dn_cf, actor_guid, actor_ad_ambiguous, all_yml_ad_admin, actor_grant_group_hits = _issuer_ad_context(cfg, actor_cn)
        with self.lock:
            self._reload_locked()
            if now is None:
                cur = float(self.now_fn())
                at_iso = _iso_utc(cur)
            self.prune_expired(now=cur)
            if cfg is not None and not self._issuer_is_admin_locked(
                cfg, actor_cn, cur,
                actor_dn_cf=actor_dn_cf, actor_guid=actor_guid,
                actor_ad_ambiguous=actor_ad_ambiguous, all_yml_ad_admin=all_yml_ad_admin,
                actor_grant_group_hits=actor_grant_group_hits,
            ):
                raise PermissionError("Admin access is no longer active; grant not removed.")
            grants = list(self.state["grants"])
            tgrants = list(self.state.get("template_grants") or [])
            idx = next((i for i, g in enumerate(grants) if g.get("id") == gid), -1)
            if idx >= 0:
                removed = grants.pop(idx)
            else:
                idx = next((i for i, g in enumerate(tgrants) if g.get("id") == gid), -1)
                if idx < 0:
                    raise ValueError("Grant not found or already expired.")
                removed = tgrants.pop(idx)
            new_state = self._next_state(grants, tgrants)
            allow_shrink = self.disk_bytes if self.read_only else None
            rec = self._audit_record(removed, "portal_grant_removed", "removed", str(actor_cn or ""),
                                     at_iso, reason=clean_reason)
            self._commit(new_state, rec, allow_shrink)
        if removed.get("target_type") == "group":
            self._notify_groups()
        return dict(removed)

    def save_sheet(self, cfg, actor_cn, target, adds, drops, expiry, reason, revision, now=None, until_ts=None):
        """Apply an AD person's or group's scoped ticks and removals in one revision-checked write."""
        clean_reason = _clean_text(reason, 500)
        if not clean_reason:
            raise ValueError("Reason is required to change access.")
        adds = clean_scoped(adds, strict=True) if adds else []
        if not isinstance(drops, (list, tuple)):
            raise ValueError("Invalid change list.")
        clean_drops = []
        for d in drops:
            if not isinstance(d, dict):
                raise ValueError("Invalid change list.")
            gid = str(d.get("grant_id") or "").strip()
            key = str(d.get("key") or "").strip()
            role = str(d.get("role") or "").strip().lower()
            if not gid or not ((TEMPLATE_KEY_RE.match(key) and role in TEMPLATE_ROLES)
                               or (key.startswith("page_") and role in ("view", "edit", "pin", "hide", "sources"))):
                raise ValueError("Invalid change list.")
            clean_drops.append((gid, key, role))
        if not adds and not clean_drops:
            raise ValueError("No changes to save.")
        controller = controller_of(cfg) if any(TEMPLATE_KEY_RE.match(t["key"]) for t in adds) else "pages"
        if not controller or len(controller) > MAX_CONTROLLER:
            raise ValueError("Not saved: the portal's AAP controller address (portal_aap_url) is missing or longer than %d characters." % MAX_CONTROLLER)
        if until_ts is None:
            _norm_expiry(expiry)
        ttype, resolved, group_members, read_start = self._resolve_target(cfg, actor_cn, target)
        self_hit, self_warn = check_self_target_warning(cfg, actor_cn, resolved, group_members=group_members, skip_limiter=True)
        actor_dn_cf, actor_guid, actor_ad_ambiguous, all_yml_ad_admin, actor_grant_group_hits = _issuer_ad_context(cfg, actor_cn)
        target_guid = _guid_str(resolved.get("object_guid"))
        with self.lock:
            self._reload_locked()
            cur = float(self.now_fn() if now is None else now)
            at_iso = _iso_utc(cur)
            self.prune_expired(now=cur)
            if not self._issuer_is_admin_locked(
                cfg, actor_cn, cur,
                actor_dn_cf=actor_dn_cf, actor_guid=actor_guid,
                actor_ad_ambiguous=actor_ad_ambiguous, all_yml_ad_admin=all_yml_ad_admin,
                actor_grant_group_hits=actor_grant_group_hits,
            ):
                raise PermissionError("Admin access is no longer active; changes not saved.")
            if self.read_only:
                raise GrantStoreLimitError(max_bytes=self.max_bytes, actual_bytes=self.disk_bytes)
            if str(revision) != str(int(self.state.get("saves") or 0)):
                raise ValueError("Access changed since this sheet was drawn. Reload it and review the changes again.")
            tgrants = [dict(g, templates=[dict(t) for t in g.get("templates") or ()]) for g in self.state.get("template_grants") or []]
            records = []
            for gid, key, role in clean_drops:
                g = next((x for x in tgrants if x.get("id") == gid), None)
                if g is None:
                    raise ValueError("A grant on this sheet is gone (removed or expired). Reload the sheet.")
                if g.get("target_type") != ttype or not target_guid or _guid_str(g.get("object_guid")) != target_guid:
                    raise ValueError("That grant is not this person's or group's.")
                if not key.startswith("page_") and g.get("controller") != controller_of(cfg):
                    raise ValueError("That grant is for another AAP controller - it is not changed here.")
                t = next((x for x in g["templates"] if x["key"] == key), None)
                if t is None or not t.get(role):
                    raise ValueError("That tick is not on this grant any more. Reload the sheet.")
                before = [dict(x) for x in g["templates"]]
                t[role] = False
                g["templates"] = [x for x in g["templates"] if template_roles_of([x])]
                g["roles"] = template_roles_of(g["templates"])
                gone = {"key": key, "name": t["name"], "role": role}
                if g["templates"]:
                    records.append(self._audit_record(g, "portal_grant_changed", "changed", str(actor_cn or ""), at_iso,
                                                      reason=clean_reason, extra={"dropped": gone, "templates_before": before}))
                else:
                    tgrants = [x for x in tgrants if x.get("id") != gid]
                    g_rm = dict(g, templates=before, roles=template_roles_of(before))
                    records.append(self._audit_record(g_rm, "portal_grant_removed", "removed", str(actor_cn or ""), at_iso,
                                                      reason=clean_reason, extra={"dropped": gone}))
            new_grant = None
            if adds:
                clean_expiry, exp_ts, until = self._expiry_of(expiry, until_ts, cur)
                new_grant = self._new_record(ttype, resolved, template_roles_of(adds), clean_expiry, exp_ts, until, clean_reason,
                                             actor_cn, actor_guid, at_iso, self_hit, templates=adds, controller=controller)
                tgrants.insert(0, new_grant)
                records.append(self._audit_record(new_grant, "portal_grant_added", "granted", str(actor_cn or ""), at_iso,
                                                  extra={"expires_at": new_grant["expires_at"]}))
            new_state = self._next_state(template_grants=tgrants)
            allow_shrink = self.disk_bytes if (self.read_only and not adds) else None
            self._commit(new_state, records, allow_shrink)
        if ttype == "group":
            self._notify_groups()
            ad = getattr(cfg, "ad_groups", None) if cfg is not None else None
            obj_guid = resolved["object_guid"]
            if ad is not None and group_members is not None and obj_guid and read_start is not None and hasattr(ad, "seed_grant_group"):
                ad.seed_grant_group(obj_guid, resolved["dn"], group_members, at=read_start,
                                    name=resolved["display_name"] or resolved["subject"])
        return {"added": dict(new_grant) if new_grant else None, "changes": len(records), "self_grant": bool(self_hit),
                "self_grant_warning": self_warn}

    def _match_pool(self, cfg, cn, grants, role=None, extra_ids=(), use_ad=True,
                    include_self_suppressed=False, acct_guid_hint=""):
        """The grants of `grants` that apply to signed-in `cn` - ONE identity rule for portal-wide and template grants:
        a person grant with an objectGUID matches only after an AD account read gave that GUID (AD down: no match); one
        without (a card CN, 1.154.0 rows) matches on the CN; an ambiguous AD account matches neither; a group grant
        matches only through the AD group read. Self-grant off: a grant gives its maker nothing (grant_effective_roles)."""
        if not cn and not extra_ids:
            return []
        cn_str = str(cn or "").strip()
        ident_cfs = {cn_str.casefold()} if cn_str else set()
        for eid in extra_ids:
            s = str(eid or "").strip()
            if s:
                ident_cfs.add(s.casefold())
        want_role = str(role).strip().lower() if role else None
        if not grants or (want_role and not any(want_role in (g.get("roles") or ()) for g in grants)):
            return []
        allow_self = bool(getattr(cfg, "access_allow_self_grant", False)) if cfg is not None else False
        out = []
        ad = getattr(cfg, "ad_groups", None) if (cfg is not None and use_ad) else None
        acct_dn_cf = ""
        acct_guid = _guid_str(acct_guid_hint) if acct_guid_hint else ""
        ad_ambiguous = False
        group_hits_cf = set()
        if ad is not None and cn_str:
            try:
                acct = ad.account(cn_str)
                if isinstance(acct, tuple) and len(acct) >= 3 and acct[0] and acct[2]:
                    acct_dn_cf = str(acct[0]).strip().casefold()
                    acct_guid = _guid_str(acct[2])
                elif isinstance(acct, tuple) and len(acct) >= 2 and acct[0] is None:
                    why = str(acct[1] or "").lower()
                    if "more than one" in why or "another edipi" in why:
                        ad_ambiguous = True
                        acct_guid = ""
            except Exception:  # noqa: BLE001
                pass
            refs = {
                _guid_str(x.get("object_guid"))
                for x in grants
                if x.get("target_type") == "group" and (not want_role or want_role in (x.get("roles") or ()))
            }
            refs.discard("")
            if refs:
                try:
                    for grp_id, _attr in ad.group_matches("grants", cn_str, refs):
                        gg = _guid_str(grp_id)
                        if gg:
                            group_hits_cf.add(gg)
                except Exception:  # noqa: BLE001
                    pass

        for g in grants:
            raw_roles = list(g.get("roles") or ())
            if want_role and want_role not in raw_roles:
                continue
            matched = False
            if g.get("target_type") == "person":
                g_guid = _guid_str(g.get("object_guid"))
                if g_guid:
                    # A grant applies to exactly one AD object (objectGUID); never authorize by EDIPI fallback.
                    if acct_guid and g_guid == acct_guid:
                        matched = True
                elif not ad_ambiguous:
                    for field in ("cn", "subject"):
                        val = str(g.get(field) or "").strip()
                        if val and val.casefold() in ident_cfs:
                            matched = True
                            break
                    if not matched and acct_guid and acct_dn_cf and str(g.get("dn") or "").strip().casefold() == acct_dn_cf:
                        matched = True
            elif g.get("target_type") == "group" and ad is not None:
                g_guid = _guid_str(g.get("object_guid"))
                if g_guid and g_guid in group_hits_cf:
                    matched = True
            if not matched:
                continue
            eff_roles = (
                raw_roles if include_self_suppressed
                else grant_effective_roles(g, allow_self, cn_str, acct_guid=acct_guid, extra_ids=extra_ids)
            )
            if want_role:
                if want_role not in eff_roles:
                    continue
            elif not eff_roles:
                continue
            out.append(dict(g, roles=eff_roles))
        return out

    def matching_grants(self, cfg, cn, role=None, now=None, extra_ids=(), use_ad=True,
                        include_self_suppressed=False, acct_guid_hint=""):
        """Return active PORTAL-WIDE grants applying to signed-in `cn` (optionally filtered to `role`). Template-scoped
        grants (1.159.0) are never returned here - see matching_template_grants.
        When portal_access_allow_self_grant is off, a grant gives NOTHING AT ALL (View/Run/Approve/Admin)
        to the person who made it (direct or via a group grant they made), enforced via grant_effective_roles."""
        if not cn and not extra_ids:
            return []
        return self._match_pool(cfg, cn, self.active_grants(now=now), role=role, extra_ids=extra_ids, use_ad=use_ad,
                                include_self_suppressed=include_self_suppressed, acct_guid_hint=acct_guid_hint)

    def matching_template_grants(self, cfg, cn, role=None, now=None, extra_ids=(), use_ad=True,
                                 include_self_suppressed=False, acct_guid_hint=""):
        """1.159.0: active template-scoped grants applying to `cn` (same identity rule as matching_grants). role: run /
        approve - only grants with at least one template ticked for it. The caller decides WHICH template (key + name
        against AAP's current list) - see template_grant_keys."""
        if not cn and not extra_ids:
            return []
        if role and str(role).strip().lower() not in TEMPLATE_ROLES:
            return []
        scoped = self.active_template_grants(now=now)
        if str(role).strip().lower() == "view":
            # Keep implicit View out of storage so dropping Run does not leave a new grant behind.
            scoped = [dict(g, roles=list(dict.fromkeys(["view", *g["roles"]]))) for g in scoped
                      if any(TEMPLATE_KEY_RE.match(t["key"]) for t in g["templates"])]
        return self._match_pool(cfg, cn, scoped, role=role, extra_ids=extra_ids, use_ad=use_ad,
                                include_self_suppressed=include_self_suppressed, acct_guid_hint=acct_guid_hint)

    def template_grant_keys(self, cfg, cn, role, now=None):
        """{template key: [stored template names]} that `cn` holds `role` (run / approve) on through template grants.
        A grant whose maker is this person gives nothing (self-grant off), as any grant."""
        role = str(role or "").strip().lower()
        out = {}
        here = controller_of(cfg)
        for g in self.matching_template_grants(cfg, cn, role=role, now=now):
            if role not in (g.get("roles") or ()) or not here or g.get("controller") != here:
                continue                          # gate 1590 #1: made for another AAP controller - gives nothing here
            for t in g.get("templates") or ():
                if TEMPLATE_KEY_RE.match(t["key"]) and (t.get(role) or (role == "view" and (t.get("run") or t.get("approve")))):
                    out.setdefault(t["key"], []).append(t["name"])
        return out

    def has_role(self, cfg, role, cn, now=None):
        return bool(self.matching_grants(cfg, cn, role=role, now=now))


class SearchRateLimiter(object):
    """Per-admin and global sliding-window rate limiter for read-only AD searches."""

    def __init__(self, max_per_user=20, max_global=60, window_s=60.0, now_fn=None):
        self.max_per_user = max(1, int(max_per_user))
        self.max_global = max(1, int(max_global))
        self.window_s = max(1.0, float(window_s))
        self.now_fn = now_fn or time.monotonic
        self.lock = threading.Lock()
        self.by_user = collections.defaultdict(collections.deque)
        self.all_calls = collections.deque()

    def allow(self, actor_cn):
        now = float(self.now_fn())
        cutoff = now - self.window_s
        key = str(actor_cn or "").casefold()
        with self.lock:
            while self.all_calls and self.all_calls[0] <= cutoff:
                self.all_calls.popleft()
            uq = self.by_user[key]
            while uq and uq[0] <= cutoff:
                uq.popleft()
            if len(uq) >= self.max_per_user:
                retry = max(1, int(self.window_s - (now - uq[0])) + 1)
                return False, retry
            if len(self.all_calls) >= self.max_global:
                retry = max(1, int(self.window_s - (now - self.all_calls[0])) + 1)
                return False, retry
            uq.append(now)
            self.all_calls.append(now)
            return True, 0


def _word_filter(query, fields):
    return "".join("(|" + "".join("(%s=*%s*)" % (field, escape_ldap_filter(word)) for field in fields) + ")"
                   for word in query.split())


def build_user_filter(query, rules=None):
    fields = ("cn", "displayName", "givenName", "sn", "sAMAccountName", "userPrincipalName", "mail")
    terms = _word_filter(query, fields)
    if re.fullmatch(r"[0-9]{10}", query) and site_ad_groups:
        rules = rules if rules is not None else site_ad_groups.DEFAULT_CARD_MATCHES
        if not rules:
            return "(!(objectClass=*))"
        terms = "(|" + "".join("(%s=%s)" % (r["attribute"], r["match"].replace("{edipi}", query).replace("{digits6}", "*"))
                              for r in rules if r in site_ad_groups.ALL_FORMS) + ")"
    return "(&(objectCategory=person)(objectClass=user)(!(userAccountControl:1.2.840.113556.1.4.803:=2))%s)" % terms


def build_group_filter(query):
    return "(&(objectCategory=group)%s)" % _word_filter(query, ("cn", "sAMAccountName", "displayName"))


def cached_memberships(cfg, subjects):
    """Enrich editor rows from the portal's nested AD reads, without issuing a lookup per row."""
    ad = getattr(cfg, "ad_groups", None)
    if not ad or not hasattr(ad, "fresh") or ad.held():
        return
    people = {s["object_guid"]: s for s in subjects if s.get("object_guid") and s["target_type"] == "person"}
    if not people:
        return
    snap = ad.last
    groups = list(ad.fresh_grant_groups())
    if ad.fresh(snap):
        groups.extend(g for batch in snap["groups"].values() for g in batch)
    for group in groups:
        for entry in group.get("keys") or ():
            person = people.get(entry.get("guid"))
            if not person:
                continue
            if group.get("guid"):
                ids = person.setdefault("group_ids", [])
                if group["guid"] not in ids:
                    ids.append(group["guid"])
            name = group.get("setting") or group.get("name")
            names = person.setdefault("groups", [])
            if name and name not in names:
                names.append(name)


def local_match(row, query):
    text = " ".join(str(row.get(k) or "") for k in ("name", "cn", "sam", "upn", "email", "dn", "givenName", "sn")).casefold()
    return all(word in text for word in query.casefold().split())


def _attr_str(attrs, name):
    v = (attrs or {}).get(name)
    if isinstance(v, (list, tuple)):
        v = v[0] if v else ""
    if isinstance(v, (bytes, bytearray)):
        try:
            v = v.decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            v = ""
    return str(v or "").strip()


def _attr_list(attrs, name):
    v = (attrs or {}).get(name)
    items = v if isinstance(v, (list, tuple)) else ([v] if v not in (None, "") else [])
    return [str(x).strip() for x in items if str(x or "").strip()]


def _short_cn_from_dn(dn):
    m = re.match(r"(?i)^\s*cn=((?:\\,|[^,])+)", str(dn or ""))
    return m.group(1).replace("\\,", ",") if m else str(dn or "").strip()


def _reader_for(cfg):
    ad = getattr(cfg, "ad_groups", None)
    if ad is not None and getattr(ad, "reader", None) is not None:
        return ad.reader
    opts = getattr(cfg, "ldap_opts", None)
    if site_ad_groups is not None and isinstance(opts, dict) and (opts.get("user") or opts.get("servers") or opts.get("domain")):
        try:
            return site_ad_groups.Reader(opts)
        except Exception:  # noqa: BLE001
            return None
    return None


def _local_known_entries(cfg):
    """Build local known person/group targets from all.yml + live grants when LDAP is unavailable or as supplements."""
    items = []
    seen = set()

    def add_item(item):
        og = _guid_str(item.get("object_guid"))
        key = (item["target_type"], ("guid:" + og) if og else (item.get("dn") or item.get("sam") or item.get("cn") or item["subject"]).casefold())
        if key in seen:
            return
        seen.add(key)
        items.append(item)

    ad = getattr(cfg, "ad_groups", None)
    snap = ad.last if ad is not None else None
    group_counts = {}
    if snap and snap.get("ok"):
        for batch in (snap.get("groups") or {}).values():
            for g in batch:
                if isinstance(g, dict):
                    nm = str(g.get("setting") or g.get("name") or "").strip()
                    if nm:
                        group_counts[nm.casefold()] = g.get("count") if g.get("found") else None

    for attr, label in (("readers", "portal_viewers"), ("requesters", "portal_runners"),
                        ("approvers", "portal_approvers"), ("admins", "portal_admins")):
        seq = getattr(cfg, attr, None)
        raw_list = seq.named() if hasattr(seq, "named") else (list(seq) if seq else [])
        for cn_val in raw_list:
            if not cn_val or cn_val == _NOBODY:
                continue
            kind = classify_account(cn_val, cn_val, "", "person")
            add_item({
                "id": "loc_p_" + cn_val,
                "target_type": "person",
                "account_kind": kind,
                "account_label": account_label_for(kind),
                "name": cn_val,
                "cn": cn_val,
                "sam": "",
                "upn": "",
                "dn": "",
                "email": "",
                "groups": [],
                "member_count": None,
                "source_hint": label,
            })

    for attr, label in (("reader_groups", "portal_view_groups"), ("requester_groups", "portal_run_groups"),
                        ("approver_groups", "portal_approve_groups"), ("admin_groups", "portal_admin_groups")):
        for grp in getattr(cfg, attr, None) or []:
            if not grp:
                continue
            cnt = group_counts.get(grp.casefold())
            add_item({
                "id": "loc_g_" + grp,
                "target_type": "group",
                "account_kind": "group",
                "account_label": account_label_for("group", cnt),
                "name": grp,
                "cn": grp,
                "sam": grp,
                "upn": "",
                "dn": grp if (site_ad_groups and site_ad_groups.is_dn(grp)) else "",
                "email": "",
                "groups": [],
                "member_count": cnt,
                "source_hint": label,
            })

    store = getattr(cfg, "grant_store", None)
    if store is not None:
        for g in store.active_grants():
            add_item({
                "id": g["id"],
                "target_type": g["target_type"],
                "account_kind": g["account_kind"],
                "account_label": account_label_for(g["account_kind"], g.get("member_count")),
                "name": g["display_name"],
                "cn": g["cn"] or g["subject"],
                "sam": g["sam"],
                "upn": g.get("upn") or "",
                "dn": g["dn"],
                "object_guid": g.get("object_guid") or "",
                "email": g["email"],
                "groups": [],
                "member_count": g.get("member_count"),
                "source_hint": "portal grant",
            })
    return items


def _ldap_search_limited(reader, c, base, flt, attrs, max_entries=25):
    """Single-page bounded read-only LDAP search."""
    try:
        import ldap3
        sc = ldap3.SUBTREE
    except ImportError:
        sc = "sub"
    c.search(base, flt, sc, attributes=attrs, paged_size=max_entries)
    res = c.result or {}
    code = res.get("result")
    if code not in (0, 4, None):  # 4 = sizeLimitExceeded (still returns partial page cleanly)
        raise LookupError(("%s %s" % (res.get("description") or "search failed", res.get("message") or "")).strip())
    return [e for e in (c.response or []) if e.get("type") == "searchResEntry"][:max_entries]


def _ldap_search_bounded(reader, c, base, flt, attrs, max_entries, strict=False, partitions=()):
    """Paged read-only LDAP search that stops as soon as more than `max_entries` entries are seen.
    Returns (entries[:max_entries], truncated_bool)."""
    try:
        import ldap3
        sc = ldap3.SUBTREE
    except ImportError:
        sc = "sub"
    limit = max(0, int(max_entries))
    out = []
    cookie = None
    while True:
        page_size = min(500, max(1, (limit - len(out)) + 1))
        kw = {"paged_size": page_size}
        if cookie is not None:
            kw["paged_cookie"] = cookie
        c.search(base, flt, sc, attributes=attrs, **kw)
        page = [e for e in (c.response or []) if e.get("type") == "searchResEntry"]
        if strict and site_ad_groups is not None and hasattr(site_ad_groups, "_unfollowed_referrals"):
            bad_refs = site_ad_groups._unfollowed_referrals(c.response, partitions)
            if bad_refs:
                raise site_ad_groups.ReferralError(base, bad_refs)
        res = c.result or {}
        code = res.get("result")
        if strict and code == 10:  # referral
            raise LookupError("the search returned a referral - not complete")
        if code == 4:  # sizeLimitExceeded
            out.extend(page)
            return out[:limit], True
        if (strict and code != 0) or (not strict and code not in (0, None)):
            err = LookupError(("%s %s" % (res.get("description") or "search failed (%s)" % code, res.get("message") or "")).strip())
            err.base = str(base or "")
            raise err
        out.extend(page)
        if len(out) > limit:
            return out[:limit], True
        raw = (res.get("controls") or {}).get("1.2.840.113556.1.4.319")
        if strict and not (isinstance(raw, dict) and isinstance(raw.get("value"), dict) and "cookie" in raw["value"]):
            err = LookupError("the paged search ended without its end marker - not complete")
            err.base = str(base or "")
            raise err
        ctl = (raw or {}).get("value") or {} if isinstance(raw, dict) else {}
        cookie = ctl.get("cookie") if isinstance(ctl, dict) else None
        if not cookie:
            return out, False


def _fetch_group_members_bounded(reader, c, member_bases, group_dn, forest="", max_members=MAX_GROUP_MEMBERS):
    """Fetch transitive enabled user members of `group_dn` via AD's IN_CHAIN rule, enforcing a strict
    member count bound (`GroupTooLargeError`) and keying/deduplicating every member by objectGUID."""
    lim_members = max(1, int(max_members))
    u_attrs = list(dict.fromkeys((getattr(reader, "attributes", None) or ["userPrincipalName", "sAMAccountName"])
                                 + ["userAccountControl", "objectGUID"]))
    m_bases = site_ad_groups.normalize_bases(member_bases) if site_ad_groups else list(member_bases or ())
    esc_dn = escape_ldap_filter(str(group_dn).strip())
    user_flt = (
        "(&(objectCategory=person)(objectClass=user)"
        "(memberOf:%s:=%s)(!(userAccountControl:1.2.840.113556.1.4.803:=2)))" % (IN_CHAIN, esc_dn)
    )
    out = []
    seen_guids = set()
    for b in m_bases:
        rem = lim_members - len(out)
        partitions = site_ad_groups._base_partitions(b, forest) if (site_ad_groups and hasattr(site_ad_groups, "_base_partitions")) else ()
        rows, truncated = _ldap_search_bounded(reader, c, b, user_flt, u_attrs, max_entries=rem, strict=True, partitions=partitions)
        for e in rows:
            a = e.get("attributes") or {}
            uac = a.get("userAccountControl")
            uac = uac[0] if isinstance(uac, (list, tuple)) and uac else uac
            try:
                if uac in (None, "") or (int(uac) & 0x2):
                    continue
            except (TypeError, ValueError):
                continue
            mguid = _guid_str(a.get("objectGUID"))
            if not mguid or mguid in seen_guids:
                continue
            mdn = str(e.get("dn") or "")
            member = {"dn": mdn, "guid": mguid}
            for attr in (getattr(reader, "attributes", None) or ["userPrincipalName", "sAMAccountName"]):
                v = a.get(attr)
                vals = [str(x) for x in (v if isinstance(v, (list, tuple)) else [v]) if x not in (None, "")]
                if vals:
                    member[attr] = vals
            if len(out) >= lim_members:
                raise GroupTooLargeError(max_members=lim_members, member_count=len(out) + 1)
            seen_guids.add(mguid)
            out.append(member)
        if truncated:
            raise GroupTooLargeError(max_members=lim_members, member_count=len(out) + 1)
    return out


def _incomplete_reason(reader, exc):
    """1.156.1: why a strict AD read stopped, in a few words for the Access tab (password scrubbed)."""
    text = str(getattr(reader, "scrub", lambda t: t)(str(exc)))
    low = text.lower()
    if "reference it does not follow" in low or "referral" in low:
        return "AD answered with a referral the portal does not follow: " + text[:300]
    if "end marker" in low:
        return "AD's paged answer had no end marker"
    if "timelimit" in low or "time limit" in low:
        return "AD time limit reached (reading the group's nested members took too long)"
    if "adminlimit" in low:
        return "AD admin limit reached"
    if "sizelimit" in low or "size limit" in low:
        return "AD size limit reached"
    return text[:300] or "not complete"


def _name_matches_resolved(expected, candidates):
    """Case-insensitive exact match of a shown/submitted target name against AD-resolved identity values."""
    exp = str(expected or "").strip()
    if not exp:
        return True
    exp_cf = exp.casefold()
    return any(str(v or "").strip().casefold() == exp_cf for v in candidates if str(v or "").strip())


def _verify_group_dn_matches_guid(reader, c, canon_dn, obj_guid):
    """Re-verify on the same LDAP connection that `canon_dn` still resolves to `obj_guid`."""
    if hasattr(reader, "_verify_group_dn_guid"):
        return bool(reader._verify_group_dn_guid(c, canon_dn, obj_guid))
    rows = reader.search(c, canon_dn, "(objectClass=group)", ["distinguishedName", "objectGUID"], "base", missing_ok=True)
    if len(rows) != 1:
        return False
    a = rows[0].get("attributes") or {}
    row_guid = _guid_str(a.get("objectGUID"))
    row_dn = str(rows[0].get("dn") or _attr_str(a, "distinguishedName") or "").strip()
    return bool(row_guid and row_guid == obj_guid and (not row_dn or row_dn.casefold() == canon_dn.casefold()))


def _resolve_grant_target(cfg, target_type, selector, actor_cn="", limiter=None, skip_limiter=False,
                          max_members=None, max_depth=None, object_guid="", expected_name=""):
    """Resolve one canonical AD object (CN + objectGUID) server-side from AD.
    When `object_guid` is supplied (from the AD search picker), resolves strictly by objectGUID and verifies
    it still matches the shown name / selector. Enforces the shared rate limiter, refuses size-limited/partial
    or ambiguous/multi-EDIPI accounts with AmbiguousAccountError, bounds group member fetching with
    GroupTooLargeError, and re-verifies the group DN->objectGUID after reading members.
    Returns (canonical_dict, group_members_or_None, read_start_or_None)."""
    q = _clean_text(selector, MAX_DN_LEN)
    if not q:
        raise ValueError("Select a valid target CN, sAMAccountName, or AD group.")
    raw_guid = str(object_guid or "").strip()
    req_guid = _guid_str(raw_guid) if raw_guid else ""
    if raw_guid and not req_guid:
        raise ValueError("Invalid AD objectGUID.")
    exp_name = _clean_text(expected_name, MAX_DN_LEN)
    reader = _reader_for(cfg)
    ad = getattr(cfg, "ad_groups", None) if cfg is not None else None
    has_ad = reader is not None and bool(getattr(reader, "opener", None) or (reader.o.get("user") and reader.o.get("password")))

    if not has_ad:
        if req_guid:
            raise ValueError("AD directory lookup is not configured; cannot verify selected objectGUID.")
        if target_type == "group":
            raise ValueError("AD directory lookup is not configured; cannot verify AD group.")
        kind = classify_account(q, q, "", "person")
        return {
            "target_type": "person",
            "account_kind": kind,
            "subject": q[:256],
            "display_name": q[:256],
            "cn": q[:256],
            "sam": "",
            "upn": "",
            "dn": "",
            "email": "",
            "object_guid": "",
            "object_sid": "",
            "member_count": None,
        }, None, None

    if reader.refused or (ad is not None and ad.held()):
        raise ValueError(LDAP_REFUSED)

    if not skip_limiter:
        lim = limiter if limiter is not None else getattr(cfg, "ad_search_limiter", None)
        if lim is not None:
            ok, retry = lim.allow(actor_cn)
            if not ok:
                raise SearchRateLimitError(retry)

    c, _srv, err = reader.open(card=True)
    if c is None:
        reason = site_ad_groups.short_reason(err) if site_ad_groups else "AD did not answer"
        raise ValueError("AD unavailable (%s); cannot verify target identity." % (reason or "not reached"))

    try:
        if target_type == "group":
            g_bases = reader.group_bases(c)
            if not g_bases:
                raise ValueError("No AD group base DN configured.")
            member_bases = reader.member_bases(c)
            forest = reader.roots(c)[1] if any(b.casefold().startswith("dc=") for b in g_bases + member_bases) else ""
            attrs = ["cn", "displayName", "sAMAccountName", "distinguishedName", "objectGUID", "objectSid", "mail"]
            if req_guid or (site_ad_groups and not site_ad_groups.is_dn(q) and not _guid_str(q)):
                if req_guid:
                    flt = "(&(objectCategory=group)(objectGUID=%s))" % _guid_filter(req_guid)
                else:
                    name = escape_ldap_filter(site_ad_groups.account_name(q))
                    flt = "(&(objectCategory=group)(|(cn=%s)(sAMAccountName=%s)))" % (name, name)
                by_key = {}
                for b in g_bases:
                    partitions = site_ad_groups._base_partitions(b, forest) if (site_ad_groups and hasattr(site_ad_groups, "_base_partitions")) else ()
                    rows, truncated = _ldap_search_bounded(reader, c, b, flt, attrs, max_entries=5, strict=True, partitions=partitions)
                    if truncated:
                        raise AmbiguousAccountError(
                            "AD group search for '%s' was size-limited or partial (ambiguous); refusing grant." % q
                        )
                    for row in rows:
                        a = row.get("attributes") or {}
                        rguid = _guid_str(a.get("objectGUID"))
                        rdn = str(row.get("dn") or _attr_str(a, "distinguishedName")).strip()
                        if rdn and (not req_guid or rguid == req_guid):
                            by_key[(rdn.casefold(), rguid)] = (rdn, a, rguid)
                if len(by_key) > 1:
                    raise AmbiguousAccountError(
                        "Multiple AD groups (%d) matched the selection for '%s'; refusing grant." % (len(by_key), q)
                    )
                if not by_key:
                    raise ValueError("Selected AD group for '%s' was not found; search again." % q)
                canon_dn, a, obj_guid = next(iter(by_key.values()))
            else:
                if hasattr(reader, "group_lookup"):
                    dn, lookup_guid, why = reader.group_lookup(c, g_bases, q)
                else:
                    dn, why = reader.group_dn(c, g_bases, q)
                    lookup_guid = ""
                if not dn:
                    if "groups have this name" in str(why or "").lower():
                        raise AmbiguousAccountError("Multiple AD groups match '%s'; specify its DN." % q)
                    raise ValueError("AD group '%s' could not be resolved (%s)." % (q, why or "not found in AD"))
                rows = reader.search(c, dn, "(objectClass=group)", attrs, "base", missing_ok=True)
                if not rows:
                    raise ValueError("AD group '%s' could not be resolved (not found or renamed during lookup)." % q)
                a = rows[0].get("attributes") or {}
                canon_dn = str(rows[0].get("dn") or _attr_str(a, "distinguishedName") or dn).strip()
                row_guid = _guid_str(a.get("objectGUID"))
                lk_guid = _guid_str(lookup_guid)
                if lk_guid and row_guid and row_guid != lk_guid:
                    raise ValueError("AD group '%s' identity changed during lookup." % q)
                obj_guid = row_guid or lk_guid
            if not obj_guid:
                raise ValueError("AD group '%s' is missing objectGUID; cannot bind grant to one AD object." % q)
            short = _short_cn_from_dn(canon_dn)
            cn_val = _attr_str(a, "cn") or short
            sam_val = _attr_str(a, "sAMAccountName") or cn_val or short
            display_name = _attr_str(a, "displayName") or cn_val or sam_val or short
            email_val = _attr_str(a, "mail")
            obj_sid = _sid_str(a.get("objectSid"))
            name_cands = (canon_dn, cn_val, sam_val, display_name, short)
            if req_guid and not _name_matches_resolved(q, name_cands):
                raise ValueError(
                    "Selected AD group changed since search (expected '%s', objectGUID now resolves to '%s'). Search again."
                    % (q, display_name or cn_val or canon_dn)
                )
            if exp_name:
                exp_check = site_ad_groups.account_name(exp_name) if (not req_guid and site_ad_groups) else exp_name
                if not _name_matches_resolved(exp_name, name_cands) and not _name_matches_resolved(exp_check, name_cands):
                    raise ValueError(
                        "Selected AD group name changed since search (expected '%s', objectGUID now resolves to '%s'). Search again."
                        % (exp_name, display_name or cn_val or canon_dn)
                    )
            lim_members = MAX_GROUP_MEMBERS if max_members is None else max_members
            read_start = time.time()
            members = _fetch_group_members_bounded(
                reader, c, member_bases, canon_dn, forest=forest, max_members=lim_members,
            )
            if not _verify_group_dn_matches_guid(reader, c, canon_dn, obj_guid):
                raise ValueError("AD group '%s' DN changed or was reassigned during member lookup; refusing grant." % q)
            return {
                "target_type": "group",
                "account_kind": "group",
                "subject": (sam_val or cn_val or canon_dn)[:256],
                "display_name": display_name[:256],
                "cn": cn_val[:256],
                "sam": sam_val[:256],
                "upn": "",
                "dn": canon_dn[:MAX_DN_LEN],
                "email": email_val[:256],
                "object_guid": obj_guid,
                "object_sid": obj_sid,
                "member_count": len(members),
            }, members, read_start

        # Person resolution: strictly single canonical AD object (objectGUID), enabled accounts only.
        attrs = ["cn", "displayName", "sAMAccountName", "userPrincipalName", "mail",
                 "distinguishedName", "objectGUID", "objectSid", "userAccountControl"]
        u_bases = reader.user_bases(c)
        forest = reader.roots(c)[1] if any(b.casefold().startswith("dc=") for b in u_bases) else ""
        raw_rows = []
        if req_guid:
            flt = (
                "(&(objectCategory=person)(objectClass=user)"
                "(!(userAccountControl:1.2.840.113556.1.4.803:=2))(objectGUID=%s))" % _guid_filter(req_guid)
            )
            for b in u_bases:
                partitions = site_ad_groups._base_partitions(b, forest) if (site_ad_groups and hasattr(site_ad_groups, "_base_partitions")) else ()
                rows, truncated = _ldap_search_bounded(reader, c, b, flt, attrs, max_entries=5, strict=True, partitions=partitions)
                if truncated:
                    raise AmbiguousAccountError(
                        "AD search for '%s' was size-limited or partial (ambiguous); refusing grant." % q
                    )
                raw_rows.extend(rows)
        elif site_ad_groups is not None and site_ad_groups.is_dn(q):
            flt = "(&(objectCategory=person)(objectClass=user)(!(userAccountControl:1.2.840.113556.1.4.803:=2)))"
            raw_rows = reader.search(c, q, flt, attrs, "base", missing_ok=True)
        else:
            eq = escape_ldap_filter(q)
            terms = ["(cn=%s)" % eq, "(sAMAccountName=%s)" % eq, "(userPrincipalName=%s)" % eq]
            ed = extract_edipi(q)
            if ed:
                matches = getattr(reader, "matches", None) or [{"attribute": "userPrincipalName", "match": "{edipi}@mil"}]
                for rule in matches:
                    key = rule["match"].replace("{edipi}", ed).replace("{digits6}", "*")
                    terms.append("(%s=%s)" % (rule["attribute"], "*".join(escape_ldap_filter(p) for p in key.split("*"))))
            flt = (
                "(&(objectCategory=person)(objectClass=user)"
                "(!(userAccountControl:1.2.840.113556.1.4.803:=2))"
                "(|%s))" % "".join(dict.fromkeys(terms))
            )
            for b in u_bases:
                partitions = site_ad_groups._base_partitions(b, forest) if (site_ad_groups and hasattr(site_ad_groups, "_base_partitions")) else ()
                rows, truncated = _ldap_search_bounded(reader, c, b, flt, attrs, max_entries=10, strict=True, partitions=partitions)
                if truncated:
                    raise AmbiguousAccountError(
                        "AD search for '%s' was size-limited or partial (ambiguous); refusing grant." % q
                    )
                raw_rows.extend(rows)

        # Deduplicate enabled AD entries by (dn, objectGUID)
        by_key = {}
        for row in raw_rows:
            a = row.get("attributes") or {}
            uac = a.get("userAccountControl")
            uac = uac[0] if isinstance(uac, (list, tuple)) and uac else uac
            try:
                if uac not in (None, "") and (int(uac) & 0x2):
                    continue
            except (TypeError, ValueError):
                continue
            dn = str(row.get("dn") or _attr_str(a, "distinguishedName")).strip()
            oguid = _guid_str(a.get("objectGUID"))
            osid = _sid_str(a.get("objectSid"))
            k = (dn.casefold(), oguid or osid)
            if not dn and not oguid:
                continue
            by_key[k] = (dn, a, oguid, osid)

        def _entry_eds(a, upn_v, sam_v, cn_v):
            if site_ad_groups is not None:
                return site_ad_groups.entry_edipis(site_ad_groups.ALL_FORMS, a)
            eds = set()
            for cand_v in (upn_v, sam_v, cn_v):
                ce = extract_edipi(cand_v)
                if ce:
                    eds.add(ce)
            return eds

        q_cf = q.casefold()
        ed = extract_edipi(q)
        matched_hits = []
        for dn, a, oguid, osid in by_key.values():
            cn_v = _attr_str(a, "cn")
            sam_v = _attr_str(a, "sAMAccountName")
            upn_v = _attr_str(a, "userPrincipalName")
            entry_eds = _entry_eds(a, upn_v, sam_v, cn_v)
            if req_guid:
                if oguid == req_guid:
                    matched_hits.append((dn, a, oguid, osid, entry_eds))
                continue
            if q_cf in (dn.casefold(), sam_v.casefold(), upn_v.casefold(), cn_v.casefold()):
                matched_hits.append((dn, a, oguid, osid, entry_eds))
                continue
            if ed and ed in entry_eds:
                matched_hits.append((dn, a, oguid, osid, entry_eds))

        if len(matched_hits) > 1:
            raise AmbiguousAccountError(
                "Multiple AD accounts (%d) match '%s'; a grant must resolve to exactly one AD object."
                % (len(matched_hits), q)
            )
        if not matched_hits:
            if req_guid:
                raise ValueError("Selected AD account (objectGUID) for '%s' was not found or is disabled; search again." % q)
            raise ValueError("AD account '%s' was not found (or is disabled)." % q)

        dn, a, oguid, osid, entry_eds = matched_hits[0]
        if len(entry_eds) > 1:
            raise AmbiguousAccountError(
                "AD account '%s' carries multiple EDIPIs across card attributes; refusing ambiguous grant." % q
            )
        if not oguid:
            raise ValueError("AD account '%s' is missing objectGUID; cannot bind grant to one AD object." % q)
        cn_val = _attr_str(a, "cn") or _short_cn_from_dn(dn)
        sam_val = _attr_str(a, "sAMAccountName")
        upn_val = _attr_str(a, "userPrincipalName")
        dname = _attr_str(a, "displayName") or cn_val or sam_val
        name_cands = (dn, cn_val, sam_val, upn_val, dname)
        if req_guid and not _name_matches_resolved(q, name_cands):
            raise ValueError(
                "Selected AD account changed since search (expected '%s', objectGUID now resolves to '%s'). Search again."
                % (q, dname or cn_val or sam_val)
            )
        if exp_name and not _name_matches_resolved(exp_name, name_cands):
            raise ValueError(
                "Selected AD account name changed since search (expected '%s', objectGUID now resolves to '%s'). Search again."
                % (exp_name, dname or cn_val or sam_val)
            )
        email_val = _attr_str(a, "mail") or (upn_val if "@" in upn_val else "")
        kind = classify_account(sam_val, dname, dn, "person")
        subj = cn_val or sam_val or dn
        return {
            "target_type": "person",
            "account_kind": kind,
            "subject": subj[:256],
            "display_name": dname[:256],
            "cn": cn_val[:256],
            "sam": sam_val[:256],
            "upn": upn_val[:256],
            "dn": dn[:MAX_DN_LEN],
            "email": email_val[:256],
            "object_guid": oguid,
            "object_sid": osid,
            "member_count": None,
        }, None, None
    except (ValueError, SearchRateLimitError):
        raise
    except Exception as exc:  # noqa: BLE001
        exc_l = str(exc).lower()
        if isinstance(exc, LookupError) and any(
            k in exc_l for k in ("sizelimit", "size limit", "timelimit", "time limit", "adminlimit", "not complete")
        ):
            # 1.156.1: say which - a referral, a missing page end marker or an AD limit - not one word for all
            raise AmbiguousAccountError(
                "AD search for '%s' did not complete (%s); refusing grant." % (q, _incomplete_reason(reader, exc))
            )
        reason = site_ad_groups.short_reason(reader.scrub(str(exc))) if site_ad_groups else "AD lookup failed"
        raise ValueError("Could not resolve target '%s' in AD (%s)." % (q, reason or "lookup failed"))
    finally:
        try:
            c.unbind()
        except Exception:  # noqa: BLE001
            pass


def search_directory(cfg, query, limit=20, actor_cn="", limiter=None, raise_on_limit=False, skip_limiter=False):
    """Read-only, injection-escaped AD lookup over existing portal_ldap_* bind & bases."""
    q = _clean_text(query, 120)
    if "\x00" in str(query or ""):
        return {"ok": False, "ad_live": False, "status": "Invalid search text.", "results": []}
    if not q or len(q) < 2:
        local = _local_known_entries(cfg)[:limit]
        return {"ok": True, "ad_live": bool(_reader_for(cfg)), "status": "Showing configured entries (type 2+ characters to search AD).", "results": local}

    reader = _reader_for(cfg)
    if reader is None or (not getattr(reader, "opener", None) and not (reader.o.get("user") and reader.o.get("password"))):
        q_cf = q.casefold()
        local = [x for x in _local_known_entries(cfg)
                 if local_match(x, q_cf)][:limit]
        return {"ok": True, "ad_live": False, "status": "AD directory lookup not configured; showing configured/local entries.", "results": local}

    if reader.refused:
        q_cf = q.casefold()
        local = [x for x in _local_known_entries(cfg)
                 if local_match(x, q_cf)][:limit]
        return {"ok": False, "ad_live": False, "status": LDAP_REFUSED, "results": local}

    if not skip_limiter:
        lim = limiter if limiter is not None else getattr(cfg, "ad_search_limiter", None)
        if lim is not None:
            ok, retry = lim.allow(actor_cn)
            if not ok:
                if raise_on_limit:
                    raise SearchRateLimitError(retry)
                q_cf = q.casefold()
                local = [x for x in _local_known_entries(cfg)
                         if local_match(x, q_cf)][:limit]
                return {"ok": False, "ad_live": False, "rate_limited": True, "retry_after": retry,
                        "status": "Too many AD searches: wait %d seconds." % retry, "results": local}

    c, _srv, err = reader.open(card=True)
    if c is None:
        reason = site_ad_groups.short_reason(err) if site_ad_groups else "AD did not answer"
        q_cf = q.casefold()
        local = [x for x in _local_known_entries(cfg)
                 if local_match(x, q_cf)][:limit]
        return {"ok": False, "ad_live": False, "status": "AD unavailable (%s)." % (reason or "not reached"), "results": local}

    results = []
    seen = set()
    rules = getattr(reader, "matches", None)
    user_flt = build_user_filter(q, rules)
    edipi = q if re.fullmatch(r"[0-9]{10}", q) else ""
    group_flt = build_group_filter(q)
    user_attrs = ["cn", "displayName", "givenName", "sn", "sAMAccountName", "userPrincipalName", "mail", "memberOf", "distinguishedName", "objectGUID", "objectSid"]
    group_attrs = ["cn", "displayName", "sAMAccountName", "mail", "member", "distinguishedName", "objectGUID", "objectSid"]
    try:
        u_bases = reader.user_bases(c)
        g_bases = reader.group_bases(c)
        for b in u_bases:
            rows = _ldap_search_limited(reader, c, b, user_flt, user_attrs, max_entries=15)
            for row in rows:
                a = row.get("attributes") or {}
                dn = str(row.get("dn") or _attr_str(a, "distinguishedName")).strip()
                cn_val = _attr_str(a, "cn")
                sam = _attr_str(a, "sAMAccountName")
                upn = _attr_str(a, "userPrincipalName")
                dname = _attr_str(a, "displayName") or cn_val or sam
                email = _attr_str(a, "mail") or (upn if "@" in upn else "")
                mof = [_short_cn_from_dn(x) for x in _attr_list(a, "memberOf")]
                oguid = _guid_str(a.get("objectGUID"))
                ids = site_ad_groups.entry_edipis(site_ad_groups.ALL_FORMS, a)
                matched = site_ad_groups.entry_edipis(rules if rules is not None else site_ad_groups.DEFAULT_CARD_MATCHES, a)
                if edipi and edipi not in matched:
                    continue
                kind = classify_account(sam, dname, dn, "person")
                subj = cn_val or sam or upn or dn
                key = ("person", ("guid:" + oguid) if oguid else (dn or subj).casefold())
                if not subj or key in seen:
                    continue
                seen.add(key)
                results.append({
                    "card_matched": bool(matched and len(ids) == 1),
                    "ambiguous": len(ids) > 1,
                    "id": "ad_p_" + str(len(results)),
                    "target_type": "person",
                    "account_kind": kind,
                    "account_label": account_label_for(kind),
                    "name": dname,
                    "cn": cn_val or subj,
                    "sam": sam,
                    "upn": upn,
                    "dn": dn,
                    "object_guid": oguid,
                    "email": email,
                    "groups": mof,
                    "member_count": None,
                })
                if len(results) >= limit:
                    break
            if len(results) >= limit:
                break

        for b in ([] if edipi else g_bases):
            if len(results) >= limit:
                break
            rows = _ldap_search_limited(reader, c, b, group_flt, group_attrs, max_entries=10)
            for row in rows:
                a = row.get("attributes") or {}
                dn = str(row.get("dn") or _attr_str(a, "distinguishedName")).strip()
                cn_val = _attr_str(a, "cn")
                sam = _attr_str(a, "sAMAccountName") or cn_val
                dname = _attr_str(a, "displayName") or cn_val or sam
                email = _attr_str(a, "mail")
                oguid = _guid_str(a.get("objectGUID"))
                members = _attr_list(a, "member")
                subj = sam or cn_val or dn
                key = ("group", ("guid:" + oguid) if oguid else (dn or subj).casefold())
                if not subj or key in seen:
                    continue
                seen.add(key)
                results.append({
                    "id": "ad_g_" + str(len(results)),
                    "target_type": "group",
                    "account_kind": "group",
                    "account_label": account_label_for("group", len(members) if members else None),
                    "name": dname,
                    "cn": dn or subj,
                    "sam": sam,
                    "upn": "",
                    "dn": dn,
                    "object_guid": oguid,
                    "email": email,
                    "groups": [],
                    "member_count": len(members) if members else None,
                })
                if len(results) >= limit:
                    break
        cached_memberships(cfg, results)
        # A card with several candidate accounts is not a unique match.
        by_card = {}
        for result in results:
            if result.get("card_matched"):
                card = extract_edipi(result["upn"]) or extract_edipi(result["sam"])
                by_card.setdefault(card, []).append(result)
        for group in by_card.values():
            if len(group) > 1:
                for result in group:
                    result["card_matched"] = False
        status = "Found %d AD match%s." % (len(results), "" if len(results) == 1 else "es") if results else "No AD users or groups matched."
        return {"ok": True, "ad_live": True, "status": status, "results": results}
    except Exception as exc:  # noqa: BLE001
        reason = site_ad_groups.short_reason(reader.scrub(str(exc))) if site_ad_groups else "AD search failed"
        return {"ok": False, "ad_live": False, "status": "AD search error (%s)." % (reason or "lookup failed"), "results": []}
    finally:
        try:
            c.unbind()
        except Exception:  # noqa: BLE001
            pass


def baseline_entries(cfg):
    """Build read-only 'from all.yml' rows for the unified Access table."""
    ad = getattr(cfg, "ad_groups", None)
    snap = ad.last if (ad is not None and ad.fresh(ad.last)) else None
    group_counts = {}
    if snap and snap.get("ok"):
        for batch in (snap.get("groups") or {}).values():
            for g in batch:
                if isinstance(g, dict):
                    key = str(g.get("setting") or g.get("name") or "").strip().casefold()
                    if key:
                        group_counts[key] = g.get("count") if g.get("found") else None

    specs = (
        ("view", "group", "reader_groups", "portal_view_groups"),
        ("view", "person", "readers", "portal_viewers"),
        ("run", "group", "requester_groups", "portal_run_groups"),
        ("run", "person", "requesters", "portal_runners"),
        ("approve", "group", "approver_groups", "portal_approve_groups"),
        ("approve", "person", "approvers", "portal_approvers"),
        ("admin", "group", "admin_groups", "portal_admin_groups"),
        ("admin", "person", "admins", "portal_admins"),
    )
    rows = []
    for role, kind_type, attr, var_name in specs:
        seq = getattr(cfg, attr, None)
        vals = seq.named() if hasattr(seq, "named") else (list(seq) if seq else [])
        for val in vals:
            s = str(val or "").strip()
            if not s or s == _NOBODY:
                continue
            if kind_type == "group":
                cnt = group_counts.get(s.casefold())
                acct_kind = "group"
                acct_label = account_label_for("group", cnt)
                short = site_ad_groups.short_name(s) if site_ad_groups else s
            else:
                acct_kind = classify_account(s, s, "", "person")
                acct_label = "Card CN · SA" if acct_kind == "sa" else "Card CN · Standard"
                short = s
            rows.append({
                "id": "yml_%s_%s" % (var_name, s),
                "source": "allyml",
                "name": short,
                "subject": s,
                "target_type": kind_type,
                "account_kind": acct_kind,
                "account_label": acct_label,
                "roles": [role],
                "var_name": var_name,
            })
    return rows


def effective_access(cfg, query, actor_cn="", now=None, limiter=None, raise_on_limit=False, skip_limiter=False):
    """Explain effective View / Run / Approve / Admin access for a queried person with exact sources."""
    q = _clean_text(query, 200)
    if not q:
        q = str(actor_cn or "").strip()

    rate_limited = False
    rate_retry = 0
    lim = None if skip_limiter else (limiter if limiter is not None else getattr(cfg, "ad_search_limiter", None))
    if lim is not None:
        ok, retry = lim.allow(actor_cn)
        if not ok:
            if raise_on_limit:
                raise SearchRateLimitError(retry)
            rate_limited = True
            rate_retry = retry

    resolved = None
    # 1) Exact or partial match in local configured / granted people
    for item in _local_known_entries(cfg):
        if item["target_type"] != "person":
            continue
        hay = " ".join([item["name"], item["cn"], item["sam"], item["email"]]).casefold()
        if q.casefold() in (item["cn"].casefold(), item["sam"].casefold(), item["name"].casefold()) or q.casefold() in hay:
            resolved = item
            break

    # 2) If not found locally, or to enrich AD details, try read-only AD lookup through the shared rate limiter
    if not rate_limited and (resolved is None or not resolved.get("sam")) and len(q) >= 2:
        ad_res = search_directory(
            cfg, q, limit=5, actor_cn=actor_cn, limiter=limiter,
            raise_on_limit=raise_on_limit, skip_limiter=True,
        )
        for item in ad_res.get("results") or []:
            if item.get("target_type") == "person":
                resolved = item
                break

    if resolved is None:
        kind = classify_account(q, q, "", "person")
        resolved = {
            "id": "eff_q",
            "target_type": "person",
            "account_kind": kind,
            "account_label": account_label_for(kind),
            "name": q or "Unknown person",
            "cn": q,
            "sam": "",
            "upn": "",
            "dn": "",
            "email": "",
            "groups": [],
        }

    check_cn = (resolved.get("cn") or resolved.get("subject") or q).strip()
    extra_ids = tuple(x for x in (resolved.get("sam"), resolved.get("upn"), resolved.get("dn")) if x)
    target_edipi = ""
    for cand in (check_cn, *extra_ids):
        target_edipi = extract_edipi(cand)
        if target_edipi:
            break
    is_self = is_self_target(cfg, actor_cn, resolved, check_ad=not rate_limited)
    store = getattr(cfg, "grant_store", None)
    ad = getattr(cfg, "ad_groups", None)
    ad_ok = bool((not rate_limited) and ad is not None and ad.fresh(ad.last) and not ad.held())
    ad_ambiguous = False
    if ad_ok and check_cn:
        try:
            acct_chk = ad.account(check_cn)
            if isinstance(acct_chk, tuple) and len(acct_chk) >= 2 and acct_chk[0] is None:
                why_l = str(acct_chk[1] or "").lower()
                if "more than one" in why_l or "another edipi" in why_l:
                    ad_ambiguous = True
        except Exception:  # noqa: BLE001
            pass

    def _named_hit(attr):
        seq = getattr(cfg, attr, None)
        vals = seq.named() if hasattr(seq, "named") else (list(seq) if seq else [])
        for v in vals:
            if not v or v == _NOBODY:
                continue
            if v.casefold() == check_cn.casefold() or any(v.casefold() == e.casefold() for e in extra_ids):
                return v
            if target_edipi and extract_edipi(v) == target_edipi:
                return v
        return ""

    def _ad_role_groups(role_key, cfg_groups_attr):
        hits = []
        seen_g = set()
        if ad_ambiguous:
            return hits
        if ad_ok:
            for grp, _a in ad.group_matches(role_key, check_cn):
                if grp.casefold() not in seen_g:
                    seen_g.add(grp.casefold())
                    hits.append(grp)
            dn_cf = str(resolved.get("dn") or "").strip().casefold()
            if dn_cf or target_edipi:
                snap = getattr(ad, "last", None) or {}
                for gx in (snap.get("groups") or {}).get(role_key) or []:
                    gname = str(gx.get("setting") or gx.get("name") or "").strip()
                    if not gname or gname.casefold() in seen_g:
                        continue
                    for m in gx.get("keys") or []:
                        if not isinstance(m, dict):
                            continue
                        if dn_cf and str(m.get("dn") or "").strip().casefold() == dn_cf:
                            seen_g.add(gname.casefold())
                            hits.append(gname)
                            break
                        if target_edipi and site_ad_groups and site_ad_groups.entry_edipis(site_ad_groups.ALL_FORMS, m) == {target_edipi}:
                            seen_g.add(gname.casefold())
                            hits.append(gname)
                            break
        # Also match direct memberOf group names from AD search against configured all.yml group names
        member_of_cf = {str(g).strip().casefold() for g in (resolved.get("groups") or ()) if g}
        if member_of_cf and (ad_ok or ad is None):
            for cfg_g in getattr(cfg, cfg_groups_attr, None) or []:
                short_g = site_ad_groups.short_name(cfg_g) if site_ad_groups else cfg_g
                if (cfg_g.casefold() in member_of_cf or short_g.casefold() in member_of_cf) and cfg_g.casefold() not in seen_g:
                    seen_g.add(cfg_g.casefold())
                    hits.append(cfg_g)
        return hits

    # Evaluate each role strictly using live portal semantics
    named_view = _named_hit("readers")
    named_run = _named_hit("requesters")
    named_app = _named_hit("approvers")
    named_adm = _named_hit("admins")

    ad_view = _ad_role_groups("readers", "reader_groups")
    ad_run = _ad_role_groups("requesters", "requester_groups")
    ad_app = _ad_role_groups("approvers", "approver_groups")
    ad_adm = _ad_role_groups("admins", "admin_groups")

    tpl_run = [g for _k, g, _a in (cfg.template_groups_for(check_cn, "run_groups") if (not rate_limited and not ad_ambiguous and hasattr(cfg, "template_groups_for")) else ())]
    tpl_app = [g for _k, g, _a in (cfg.template_groups_for(check_cn, "approve_groups") if (not rate_limited and not ad_ambiguous and hasattr(cfg, "template_groups_for")) else ())]

    eff_guid = _guid_str(resolved.get("object_guid")) if not ad_ambiguous else ""
    grants_by_role = {
        r: (store.matching_grants(
            cfg, check_cn, role=r, now=now, extra_ids=extra_ids,
            use_ad=not rate_limited, acct_guid_hint=eff_guid,
        ) if store else [])
        for r in ROLES
    }
    # 1.159.0: template-scoped grants (Run / Approve on those templates only) - said, never counted as a portal role
    tpl_grants = (store.matching_template_grants(cfg, check_cn, now=now, extra_ids=extra_ids, use_ad=not rate_limited,
                                                 acct_guid_hint=eff_guid) if store is not None else [])

    def _tpl_note(role):
        names = []
        for g in tpl_grants:
            for t in g.get("templates") or ():
                if not TEMPLATE_KEY_RE.match(t["key"]):
                    continue
                if (t.get(role) or role == "view") and t.get("name") not in names:
                    names.append(t.get("name"))
        if not names:
            return ""
        shown = ", ".join(names[:5]) + (" +%d more" % (len(names) - 5) if len(names) > 5 else "")
        return " Template grant: %s on %s only (while AAP still has that template under that name)." % (ROLE_LABELS[role], shown)

    suppressed_by_role = {}
    if store is not None and not bool(getattr(cfg, "access_allow_self_grant", False)):
        all_matched = {
            r: store.matching_grants(
                cfg, check_cn, role=r, now=now, extra_ids=extra_ids,
                use_ad=not rate_limited, include_self_suppressed=True, acct_guid_hint=eff_guid,
            )
            for r in SELF_GRANT_RESTRICTED_ROLES
        }
        for r in SELF_GRANT_RESTRICTED_ROLES:
            active_ids = {g["id"] for g in grants_by_role[r]}
            suppressed_by_role[r] = [g for g in all_matched[r] if g["id"] not in active_ids]
    if now is None:
        cur = float(store.now_fn()) if (store is not None and callable(getattr(store, "now_fn", None))) else time.time()
    else:
        cur = float(now)
    if rate_limited:
        ad_note = " (AD search rate limit reached — wait %ds; AD group membership skipped.)" % rate_retry
    elif ad_ambiguous:
        ad_note = " (%s — AD returned ambiguous accounts for this card; AD roles and objectGUID grants refused.)" % AMBIGUOUS_ACCOUNT_CODE
    else:
        ad_note = " (AD not read — AD group membership unconfirmed.)" if (ad is not None and not ad_ok) else ""

    # Viewer check
    readers_restricted = bool(getattr(cfg, "readers_restricted", False))
    view_sources = []
    if not readers_restricted:
        view_sources.append("all.yml default — portal_viewers and portal_view_groups are empty (any verified card may view).")
    if named_view:
        view_sources.append("from all.yml — Card CN %s listed in portal_viewers." % named_view)
    for grp in ad_view:
        view_sources.append("from all.yml — AD group %s (portal_view_groups)." % grp)
    for g in grants_by_role["view"]:
        rem, _soon = format_remaining(g.get("expires_at_ts"), cur)
        view_sources.append("Portal grant on %s by %s (%s; %s)." % (g["subject"], g["granted_by"], rem, g["reason"]))
    if not view_sources and (named_run or ad_run or named_app or ad_app or grants_by_role["run"] or grants_by_role["approve"]):
        view_sources.append("Inherited from Run / Approve access (Run and Approve grants include portal View).")
    view_ok = bool(view_sources)
    if not view_ok:
        sup_view = " Self-grant off (all.yml): a View grant created by this user does not grant View to its maker." if suppressed_by_role.get("view") else ""
        view_why = "Not in portal_viewers, portal_view_groups (%s), and no active portal View grant.%s%s" % (
            ", ".join(getattr(cfg, "reader_groups", []) or ()) or "none set",
            sup_view,
            ad_note if getattr(cfg, "reader_groups", None) else "",
        )
    else:
        view_why = " ".join(view_sources)
    view_why += _tpl_note("view")

    # Admin check (evaluated before Run so Run explanation can clarify Admin != Run)
    adm_sources = []
    if named_adm:
        adm_sources.append("from all.yml — Card CN %s listed in portal_admins (Admin page only)." % named_adm)
    for grp in ad_adm:
        adm_sources.append("from all.yml — AD group %s (portal_admin_groups; Admin page only)." % grp)
    for g in grants_by_role["admin"]:
        rem, _soon = format_remaining(g.get("expires_at_ts"), cur)
        adm_sources.append("Portal grant on %s by %s (%s; %s). Admin = Admin page only, does not grant Run." % (
            g["subject"], g["granted_by"], rem, g["reason"]))
    adm_ok = bool(adm_sources)
    sup_adm = " Self-grant off (all.yml): an Admin grant created by this user does not grant Admin to its maker." if (not adm_ok and suppressed_by_role.get("admin")) else ""
    adm_why = " ".join(adm_sources) if adm_sources else (
        "Not in portal_admin_groups (%s), not in portal_admins, and no active portal Admin grant. (Admin = Admin page only.)%s%s"
        % (", ".join(getattr(cfg, "admin_groups", []) or ()) or "none set",
           sup_adm,
           ad_note if getattr(cfg, "admin_groups", None) else "")
    )

    # Run check (Admin NEVER grants Run)
    run_restricted = bool(getattr(cfg, "requesters", None) or getattr(cfg, "requester_groups", None))
    run_sources = []
    if named_run:
        run_sources.append("from all.yml — Card CN %s listed in portal_runners." % named_run)
    for grp in ad_run:
        run_sources.append("from all.yml — AD group %s (portal_run_groups)." % grp)
    for g in grants_by_role["run"]:
        rem, _soon = format_remaining(g.get("expires_at_ts"), cur)
        run_sources.append("Portal grant on %s by %s (%s; %s)." % (g["subject"], g["granted_by"], rem, g["reason"]))
    if not run_restricted and (not readers_restricted or named_view or ad_view or named_app or ad_app or grants_by_role["view"] or grants_by_role["approve"]):
        run_sources.append("all.yml open default — portal_runners and portal_run_groups are empty (anyone with View access may run).")
    run_ok = bool(run_sources)
    if not run_ok:
        extra_note = " Note: Admin role is Admin page only and does NOT grant Run." if adm_ok else ""
        if suppressed_by_role.get("run"):
            extra_note += " Self-grant off (all.yml): a Run grant created by this user does not grant Run to its maker."
        if tpl_run:
            run_why = "Scoped only to template run group(s) (%s) — not in portal_runners, portal_run_groups, or portal Run grants.%s" % (
                ", ".join(sorted(set(tpl_run))), extra_note)
        else:
            run_why = "Not in portal_run_groups (%s), not in portal_runners, and no active portal Run grant.%s%s" % (
                ", ".join(getattr(cfg, "requester_groups", []) or ()) or "none set",
                extra_note, ad_note if getattr(cfg, "requester_groups", None) else "")
    else:
        run_why = " ".join(run_sources)
    run_why += _tpl_note("run")

    # Approve check
    app_sources = []
    if named_app:
        app_sources.append("from all.yml — Card CN %s listed in portal_approvers." % named_app)
    for grp in ad_app:
        app_sources.append("from all.yml — AD group %s (portal_approve_groups)." % grp)
    for g in grants_by_role["approve"]:
        rem, _soon = format_remaining(g.get("expires_at_ts"), cur)
        app_sources.append("Portal grant on %s by %s (%s; %s)." % (g["subject"], g["granted_by"], rem, g["reason"]))
    app_ok = bool(app_sources)
    if not app_ok:
        sup_app = " Self-grant off (all.yml): an Approve grant created by this user does not grant Approve to its maker." if suppressed_by_role.get("approve") else ""
        if tpl_app:
            app_why = "Scoped only to workflow approval group(s) (%s) — not in portal_approve_groups, portal_approvers, or portal Approve grants.%s" % (
                ", ".join(sorted(set(tpl_app))), sup_app)
        else:
            app_why = "Not in portal_approve_groups (%s), not in portal_approvers, and no active portal Approve grant.%s%s" % (
                ", ".join(getattr(cfg, "approver_groups", []) or ()) or "none set",
                sup_app, ad_note if getattr(cfg, "approver_groups", None) else "")
    else:
        app_why = " ".join(app_sources)
    app_why += _tpl_note("approve")

    allow_self = bool(getattr(cfg, "access_allow_self_grant", False))

    role_rows = []
    for rkey, ok_val, why_val in (
        ("view", view_ok, view_why),
        ("run", run_ok, run_why),
        ("approve", app_ok, app_why),
        ("admin", adm_ok, adm_why),
    ):
        self_blocked_role = bool(is_self and not allow_self and rkey in SELF_GRANT_RESTRICTED_ROLES)
        role_rows.append({
            "role": rkey,
            "label": ROLE_LABELS[rkey],
            "allowed": ok_val,
            "why": why_val,
            "can_fix": bool((not ok_val) and not self_blocked_role),
            "fix_blocked_self": bool((not ok_val) and self_blocked_role),
        })

    allowed_names = [r["label"] for r in role_rows if r["allowed"]]
    denied_names = [r["label"] for r in role_rows if not r["allowed"]]
    summary_parts = []
    if allowed_names:
        summary_parts.append("Can " + ", ".join(allowed_names))
    if denied_names:
        summary_parts.append("cannot " + ", ".join(denied_names))
    summary = "; ".join(summary_parts) + "." if summary_parts else "No portal roles."

    return {
        "query": q,
        "person": {
            "name": resolved.get("name") or check_cn,
            "cn": check_cn,
            "sam": resolved.get("sam") or "",
            "dn": resolved.get("dn") or "",
            "object_guid": eff_guid,
            "email": resolved.get("email") or "",
            "account_kind": resolved.get("account_kind") or "standard",
            "account_label": resolved.get("account_label") or "Standard",
            "groups": list(resolved.get("groups") or []),
            "is_self": is_self,
        },
        "summary": summary,
        "roles": role_rows,
        "template_grants": [dict(g) for g in tpl_grants],
    }
