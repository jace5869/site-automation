# -*- coding: utf-8 -*-
"""1.198.0: Portal-side Sources module (read-only over data-volume list files, validation, in-memory runs).

Reads only the two no-secret files written by wall_sources.py:
  - ops-sources.json       (schema 1: portal-added source entries, no passwords)
  - ops-source-logins.json (schema 1: cached AAP credentials list, no passwords)

Never reads wall-source-logins.json and never stores, logs, or returns a password.
"""
import copy
import datetime
import ipaddress
import json
import os
import re
import socket
import stat
import threading
import time
import urllib.parse
import uuid

try:
    import site_time
except ImportError:
    site_time = None
try:
    import zoneinfo
except ImportError:
    zoneinfo = None

SCHEMA = 1
MAX_BYTES = 512 * 1024
VALID_KINDS = ("vcenter", "ontap")
VALID_OPS = ("test", "add", "again", "remove", "logins")
RATE_LIMIT = 12
RATE_WINDOW = 3600
MAX_TEST_AGE = 15 * 60
MAX_RUNS = 200
RUN_KEEP_SECONDS = 2 * 3600
RESULT_KEYS = ("op", "ok", "code", "text", "kind", "name", "cred_id", "cred_name", "user", "version", "uuid", "checks")
CHECK_KEYS = ("id", "ok", "code", "text")
LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
SETTINGS_LOCK_MSG = "From settings (group_vars/all.yml or deploy credential). Change there and run Site portal - deploy."

CODES = {
    "SA-SRC-01": ("Name not found from the portal server", "Check the name or DNS"),
    "SA-SRC-02": ("No answer on port 443 in 10 s", "Check the firewall"),
    "SA-SRC-03": ("Login refused", "Check account and password; nothing was saved"),
    "SA-SRC-04": ("Not a vCenter 7.0+ / ONTAP cluster", "Give the vCenter or cluster name"),
    "SA-SRC-05": ("Certificate not trusted", "Add the CA to portal_trust_host_cas, run Site portal - deploy"),
    "SA-SRC-06": ("Already read as {name}", "Nothing to add"),
    "SA-SRC-07": ("Live logins are stopped", "Fix the named login, run Site portal - deploy"),
    "SA-SRC-08": ('AAP did not start "Site portal - sources"', "Run AAP - set up job templates, then AAP - set up portal actions"),
    "SA-SRC-09": ("The portal container gave no answer", "Run Site portal - deploy"),
    "SA-SRC-10": ("Credential type missing or wrong for this kind", "See aap/credential_types/README.md"),
    "SA-SRC-11": ("The setup login may not create a credential or start job 2", "Give it organization admin"),
    "SA-SRC-12": ("Test is old or does not match", "Test again, then Add"),
    "SA-SRC-13": ("Name is outside the allowed domains ({domains})", "Use a name in these domains, or add the domain to portal_sources_domains and run Site portal - deploy"),
    "SA-SRC-14": ("This login cannot be stored from here", "Create the credential in AAP and pick it"),
}


def has_template_marker(*values):
    return any(marker in value for value in values if isinstance(value, str) for marker in ("{{", "{%", "{#"))


def code_error(code, **fmt):
    """Return a structured fixed-text error dict for an SA-SRC code."""
    raw_text, fix = CODES.get(code, ("Sources request failed", "Try again or check docs/SITE_PORTAL.md"))
    try:
        text = raw_text.format(**fmt) if fmt else raw_text
    except (KeyError, ValueError, IndexError):
        text = raw_text
    return {
        "code": code,
        "text": text,
        "fix": fix,
        "error": "%s: %s - %s" % (code, text, fix),
    }


def _unique(pairs):
    out = {}
    for k, v in pairs:
        if not isinstance(k, str) or k in out:
            raise ValueError("duplicate or invalid JSON key")
        out[k] = v
    return out


def _clean_str(value, limit=256, allow_empty=True):
    if not isinstance(value, str):
        return None
    s = value.strip()
    if len(s) > limit:
        return None
    if not allow_empty and not s:
        return None
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in s):
        return None
    return s


def _is_valid_fqdn(host):
    if not host or len(host) > 253 or "." not in host:
        return False
    labels = host.split(".")
    if any(not LABEL_RE.match(lbl) for lbl in labels):
        return False
    # Reject numeric TLDs and IPv4 literals (section 7.1: host names only, no IPv4).
    if labels[-1].isdigit():
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    return True


def _normalize_domain(value):
    if not isinstance(value, str):
        return ""
    d = value.strip().lower()
    if d.endswith("."):
        d = d[:-1]
    if not d or len(d) > 253 or "." not in d:
        return ""
    labels = d.split(".")
    if any(not LABEL_RE.match(lbl) for lbl in labels) or labels[-1].isdigit():
        return ""
    try:
        ipaddress.ip_address(d)
        return ""
    except ValueError:
        pass
    return d


def parse_domains(raw):
    """Parse PORTAL_SOURCES_DOMAINS (comma/whitespace string or list) into normalized allowed domains."""
    items = []
    if isinstance(raw, (list, tuple, set)):
        items = list(raw)
    elif isinstance(raw, str):
        s = raw.strip()
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    items = parsed
                else:
                    items = re.split(r"[\s,]+", s)
            except ValueError:
                items = re.split(r"[\s,]+", s)
        else:
            items = re.split(r"[\s,]+", s) if s else []
    out = []
    seen = set()
    for item in items:
        d = _normalize_domain(str(item or ""))
        if d and d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _host_from_entry(entry):
    if not isinstance(entry, str):
        return ""
    t = entry.strip()
    if not t:
        return ""
    try:
        u = urllib.parse.urlsplit(t if "://" in t else "//" + t)
        host = (u.hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return ""
    return host if _is_valid_fqdn(host) else ""


def _parent_domain(host):
    h = str(host or "").strip().lower().rstrip(".")
    if not _is_valid_fqdn(h):
        return ""
    parent = h.split(".", 1)[1] if "." in h else ""
    return _normalize_domain(parent)


def _iter_hosts_val(val):
    if isinstance(val, str):
        return [x for x in re.split(r"[\s,]+", val) if x]
    if isinstance(val, (list, tuple)):
        return [str(x) for x in val if x]
    return []


def default_domains(wall_logins=None, fqdn=None):
    """Derive allowed domains when portal_sources_domains is empty: portal FQDN domain + settings sources' domains."""
    out = []
    seen = set()

    def add_host(raw):
        h = _host_from_entry(raw)
        if not h:
            return
        d = _parent_domain(h)
        if d and d not in seen:
            seen.add(d)
            out.append(d)

    if fqdn is None:
        try:
            fqdn = socket.getfqdn()
        except OSError:
            fqdn = ""
    if isinstance(fqdn, str) and fqdn.strip().lower() not in ("localhost", "localhost.localdomain"):
        add_host(fqdn)
    if isinstance(wall_logins, dict):
        vc = wall_logins.get("vcenter")
        if isinstance(vc, dict):
            for h in _iter_hosts_val(vc.get("hosts")):
                add_host(h)
        ontap = wall_logins.get("ontap")
        if isinstance(ontap, dict):
            for c in _iter_hosts_val(ontap.get("clusters")):
                add_host(c)
    return out


def validate_source_name(name, domains):
    """Validate a portal source host name (section 7.1).

    Returns (normalized_host, None) or ("", code_error("SA-SRC-13", ...)).
    Host names only (no IPv4, no port/scheme/path/userinfo), RFC 1123 labels, at least one dot,
    and equal to or a subdomain of one entry in `domains` (fail-closed when `domains` is empty).
    """
    dom_list = [d for d in (domains or ()) if d]
    dom_label = ", ".join(dom_list) if dom_list else "none configured"
    if not isinstance(name, str):
        return "", code_error("SA-SRC-13", domains=dom_label)
    raw = name.strip()
    if not raw or len(raw) > 253 or any(ch.isspace() or ch in ":/@?#" for ch in raw):
        return "", code_error("SA-SRC-13", domains=dom_label)
    host = raw.lower()
    if host.endswith("."):
        host = host[:-1]
    if not _is_valid_fqdn(host):
        return "", code_error("SA-SRC-13", domains=dom_label)
    if not dom_list:
        return "", code_error("SA-SRC-13", domains=dom_label)
    if not any(host == d or host.endswith("." + d) for d in dom_list):
        return "", code_error("SA-SRC-13", domains=dom_label)
    return host, None


def source_id(kind, name):
    """Collector key: vcenter:<host> or ontap:<name>."""
    return "%s:%s" % (kind, str(name or "").strip().lower().rstrip("."))


def _settings_source_ids(wall_logins):
    ids = set()
    if not isinstance(wall_logins, dict):
        return ids
    vc = wall_logins.get("vcenter")
    if isinstance(vc, dict) and str(vc.get("user") or "").strip() and vc.get("password"):
        for h in _iter_hosts_val(vc.get("hosts")):
            try:
                u = urllib.parse.urlsplit(h if "://" in h else "//" + h)
                host = (u.hostname or "").strip().rstrip(".")
            except ValueError:
                continue
            if host:
                ids.add("vcenter:" + host)
                ids.add("vcenter:" + host.lower())
    ontap = wall_logins.get("ontap")
    if isinstance(ontap, dict) and str(ontap.get("user") or "").strip() and ontap.get("password"):
        for c in _iter_hosts_val(ontap.get("clusters")):
            try:
                u = urllib.parse.urlsplit(c if "://" in c else "//" + c)
                host = (u.hostname or "").strip().rstrip(".")
            except ValueError:
                continue
            if host:
                ids.add("ontap:" + host)
                ids.add("ontap:" + host.lower())
    return ids


def _read_json_regular(path):
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("not a regular file")
    if st.st_size > MAX_BYTES:
        raise ValueError("file too large")
    with open(path, "rb") as fh:
        raw = fh.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("file too large")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)


def _validate_source_entry(raw):
    if not isinstance(raw, dict):
        raise ValueError("source entry must be an object")
    kind = str(raw.get("kind") or "").strip().lower()
    name = _clean_str(raw.get("name"), limit=253, allow_empty=False)
    sid = _clean_str(raw.get("id"), limit=300, allow_empty=False)
    if kind not in VALID_KINDS or name is None or sid is None:
        raise ValueError("invalid source entry identity")
    cred_id = raw.get("cred_id")
    if cred_id is not None and (type(cred_id) is not int or cred_id < 0):
        raise ValueError("invalid cred_id")
    cred_name = _clean_str(raw.get("cred_name") or "", limit=256)
    user = _clean_str(raw.get("user") or "", limit=256)
    version = _clean_str(raw.get("version") or "", limit=128)
    suuid = _clean_str(raw.get("uuid") or "", limit=128)
    by = _clean_str(raw.get("by") or "", limit=256)
    state_note = _clean_str(raw.get("state") or "", limit=256)
    if any(v is None for v in (cred_name, user, version, suuid, by, state_note)):
        raise ValueError("invalid source entry string")
    at = raw.get("at")
    if at is not None and (isinstance(at, bool) or not isinstance(at, (int, float))):
        raise ValueError("invalid source at")
    job = raw.get("job")
    if job is not None and (type(job) is not int or job < 0):
        raise ValueError("invalid source job")
    out = {
        "id": sid,
        "kind": kind,
        "name": name,
        "cred_id": cred_id if cred_id is not None else 0,
        "cred_name": cred_name,
        "user": user,
        "version": version,
        "uuid": suuid,
        "by": by,
        "at": at,
        "job": job or 0,
    }
    if state_note:
        out["state"] = state_note
    return out


def _validate_login_item(raw):
    if not isinstance(raw, dict):
        raise ValueError("login item must be an object")
    lid = raw.get("id")
    if type(lid) is not int or lid <= 0:
        raise ValueError("invalid login id")
    name = _clean_str(raw.get("name"), limit=256, allow_empty=False)
    kind = str(raw.get("kind") or "").strip().lower()
    user = _clean_str(raw.get("user") or "", limit=256)
    if name is None or kind not in VALID_KINDS or user is None:
        raise ValueError("invalid login item")
    return {"id": lid, "name": name, "kind": kind, "user": user}


class SourcesStore(object):
    """Read-only access to ops-sources.json and ops-source-logins.json on the data volume."""

    def __init__(self, folder):
        self.folder = folder
        self.sources_path = os.path.join(folder, "ops-sources.json")
        self.logins_path = os.path.join(folder, "ops-source-logins.json")
        self.lock = threading.RLock()

    def read_sources(self):
        """Return (sources_list, damaged_bool, error_str)."""
        with self.lock:
            try:
                doc = _read_json_regular(self.sources_path)
            except FileNotFoundError:
                return [], False, ""
            except (OSError, ValueError, UnicodeDecodeError, RecursionError):
                return [], True, "ops-sources.json could not be read - list is read-only."
            try:
                if not isinstance(doc, dict) or type(doc.get("schema")) is not int or doc.get("schema") != SCHEMA:
                    raise ValueError("unsupported schema")
                raw_list = doc.get("sources")
                if not isinstance(raw_list, list):
                    raise ValueError("sources must be a list")
                seen = set()
                items = []
                for raw in raw_list:
                    entry = _validate_source_entry(raw)
                    if entry["id"].lower() in seen:
                        raise ValueError("duplicate source id")
                    seen.add(entry["id"].lower())
                    items.append(entry)
                return items, False, ""
            except (ValueError, TypeError):
                return [], True, "ops-sources.json could not be read - list is read-only."

    def read_logins(self):
        """Return ({"at": num|None, "items": [...]}, error_str)."""
        with self.lock:
            try:
                doc = _read_json_regular(self.logins_path)
            except FileNotFoundError:
                return {"at": None, "items": []}, ""
            except (OSError, ValueError, UnicodeDecodeError, RecursionError):
                return {"at": None, "items": []}, "ops-source-logins.json could not be read."
            try:
                if not isinstance(doc, dict) or type(doc.get("schema")) is not int or doc.get("schema") != SCHEMA:
                    raise ValueError("unsupported schema")
                at = doc.get("at")
                if at is not None and (isinstance(at, bool) or not isinstance(at, (int, float))):
                    raise ValueError("invalid at")
                raw_items = doc.get("items")
                if not isinstance(raw_items, list):
                    raise ValueError("items must be a list")
                items = [_validate_login_item(x) for x in raw_items]
                return {"at": at, "items": items}, ""
            except (ValueError, TypeError):
                return {"at": None, "items": []}, "ops-source-logins.json could not be read."


def sanitize_result(raw, op="", kind="", name=""):
    """Allowlist result keys (section 7.3) so no secret or unexpected AAP payload ever leaks."""
    if not isinstance(raw, dict):
        return None
    out = {}
    for k in RESULT_KEYS:
        if k not in raw:
            continue
        v = raw[k]
        if k == "ok":
            out[k] = bool(v)
        elif k == "cred_id":
            out[k] = v if (type(v) is int and v >= 0) else 0
        elif k == "checks":
            checks = []
            if isinstance(v, list):
                for c in v[:20]:
                    if not isinstance(c, dict):
                        continue
                    ck = {}
                    for f in CHECK_KEYS:
                        if f not in c:
                            continue
                        fv = c[f]
                        if f == "ok":
                            ck[f] = fv if (fv is None or type(fv) is bool) else bool(fv)
                        elif isinstance(fv, str):
                            ck[f] = fv[:300]
                        elif fv is None:
                            ck[f] = ""
                    if ck.get("id"):
                        checks.append(ck)
            out[k] = checks
        elif isinstance(v, str):
            out[k] = v[:500]
        elif v is None:
            out[k] = ""
    if op and not out.get("op"):
        out["op"] = str(op)[:32]
    if kind and not out.get("kind"):
        out["kind"] = str(kind)[:16]
    if name and not out.get("name"):
        out["name"] = str(name)[:253]
    return out


def annotate_duplicate_uuid(result, collector):
    """Section 7.8: report equal instanceUuid as an informational check (ok: null); keep ok: True."""
    if not isinstance(result, dict) or not result.get("ok"):
        return result
    if result.get("kind") != "vcenter":
        return result
    suuid = str(result.get("uuid") or "").strip()
    if not suuid or collector is None:
        return result
    instances = getattr(collector, "instances", None)
    if not isinstance(instances, dict):
        return result
    existing = instances.get(suuid)
    if existing is None:
        return result
    other_name = str(getattr(existing, "name", "") or "").strip()
    other_key = str(getattr(existing, "key", "") or "").strip().lower()
    my_name = str(result.get("name") or "").strip().lower()
    my_key = source_id("vcenter", my_name) if my_name else ""
    if not other_name or other_key == my_key or other_name.lower() == my_name:
        return result
    checks = list(result.get("checks") or [])
    if not any(isinstance(c, dict) and c.get("id") == "uuid" for c in checks):
        checks.append({
            "id": "uuid",
            "ok": None,
            "code": "",
            "text": "Same instance id as %s" % other_name,
        })
        result = dict(result, checks=checks)
    return result


class SourcesManager(object):
    """Tracks in-memory source-job runs (never passwords) and per-user hourly launch limits."""

    def __init__(self, folder, now_fn=None, rate_limit=RATE_LIMIT, rate_window=RATE_WINDOW, max_test_age=MAX_TEST_AGE):
        self.store = SourcesStore(folder)
        self.now_fn = now_fn or time.time
        self.rate_limit = int(rate_limit)
        self.rate_window = int(rate_window)
        self.max_test_age = int(max_test_age)
        self.lock = threading.Lock()
        self._runs = {}
        self._recent = {}

    def allow_launch(self, cn, now=None):
        cur = float(self.now_fn() if now is None else now)
        key = str(cn or "").casefold()
        with self.lock:
            mine = [t for t in self._recent.get(key, []) if cur - t < self.rate_window]
            if len(mine) >= self.rate_limit:
                self._recent[key] = mine
                return False, cur
            self._recent[key] = mine + [cur]
            return True, cur

    def give_back(self, cn, ts):
        key = str(cn or "").casefold()
        with self.lock:
            mine = self._recent.get(key, [])
            if ts in mine:
                mine.remove(ts)
            self._recent[key] = mine

    def _prune_runs_locked(self, cur):
        expired = [
            rid for rid, r in self._runs.items()
            if r["state"] != "running" and r.get("finished_at") is not None and (cur - r["finished_at"]) > RUN_KEEP_SECONDS
        ]
        for rid in expired:
            del self._runs[rid]
        while len(self._runs) >= MAX_RUNS:
            oldest_key = min(self._runs.items(), key=lambda kv: kv[1].get("created_at") or 0)[0]
            del self._runs[oldest_key]

    def record_run(self, cn, op, kind, name, cred_id, job_id, now=None):
        cur = float(self.now_fn() if now is None else now)
        rid = uuid.uuid4().hex
        rec = {
            "run": rid,
            "owner_cn": str(cn or ""),
            "op": str(op or ""),
            "kind": str(kind or ""),
            "name": str(name or ""),
            "cred_id": int(cred_id) if (type(cred_id) is int and cred_id >= 0) else 0,
            "job": int(job_id),
            "state": "running",
            "result": None,
            "created_at": cur,
            "finished_at": None,
        }
        with self.lock:
            self._prune_runs_locked(cur)
            self._runs[rid] = rec
        return rid

    def get_run(self, cn, run_id):
        rid = str(run_id or "").strip()
        if not rid:
            return None
        with self.lock:
            rec = self._runs.get(rid)
            if not rec or rec["owner_cn"].casefold() != str(cn or "").casefold():
                return None
            return copy.deepcopy(rec)

    def finish_run(self, run_id, state, result, now=None, finished=None):
        cur = float(self.now_fn() if now is None else now)
        if isinstance(finished, str) and finished:
            try:
                stamp = datetime.datetime.fromisoformat(finished.replace("Z", "+00:00"))
                if stamp.tzinfo is not None:
                    cur = stamp.timestamp()
            except (ValueError, OverflowError, OSError):
                pass
        with self.lock:
            rec = self._runs.get(run_id)
            if not rec:
                return None
            if rec["state"] == "running":
                rec["state"] = "ok" if state == "ok" else "failed"
                rec["result"] = copy.deepcopy(result)
                rec["finished_at"] = cur
            return copy.deepcopy(rec)

    def validate_add_run(self, cn, run_id, body=None, now=None):
        """Validate that `run_id` is a recent passed test by the same person for matching kind+name+cred_id."""
        cur = float(self.now_fn() if now is None else now)
        rec = self.get_run(cn, run_id)
        if not rec:
            return None, code_error("SA-SRC-12")
        if rec["op"] != "test" or rec["state"] != "ok":
            return None, code_error("SA-SRC-12")
        res = rec.get("result") or {}
        if res.get("ok") is not True:
            return None, code_error("SA-SRC-12")
        finished = rec.get("finished_at")
        if finished is None or (cur - finished) > self.max_test_age:
            return None, code_error("SA-SRC-12")
        cred_id = res.get("cred_id")
        if type(cred_id) is not int or cred_id <= 0:
            return None, code_error("SA-SRC-12")
        kind = str(res.get("kind") or rec.get("kind") or "").strip().lower()
        name = str(res.get("name") or rec.get("name") or "").strip().lower().rstrip(".")
        if kind not in VALID_KINDS or not name:
            return None, code_error("SA-SRC-12")
        if isinstance(body, dict):
            if "kind" in body and str(body.get("kind") or "").strip().lower() != kind:
                return None, code_error("SA-SRC-12")
            if "name" in body and str(body.get("name") or "").strip().lower().rstrip(".") != name:
                return None, code_error("SA-SRC-12")
            if "cred_id" in body and body.get("cred_id") != cred_id:
                return None, code_error("SA-SRC-12")
        return {
            "kind": kind,
            "name": name,
            "cred_id": cred_id,
            "cred_name": str(res.get("cred_name") or ""),
            "user": str(res.get("user") or ""),
            "version": str(res.get("version") or ""),
            "uuid": str(res.get("uuid") or ""),
        }, None


def _resolve_zone(cfg):
    tz = getattr(cfg, "tz", None)
    raw_name = str(getattr(cfg, "tz_name", "") or "").strip()
    if tz is None and raw_name:
        if site_time is not None:
            tz, _ = site_time.zone(raw_name)
        elif zoneinfo is not None and raw_name.upper() not in ("UTC", "Z", "ETC/UTC", "GMT"):
            try:
                tz = zoneinfo.ZoneInfo(raw_name)
            except Exception:  # noqa: BLE001 - unknown name or missing tzdata
                tz = None
    if tz is not None:
        zone_name = getattr(tz, "key", None) or raw_name or "UTC"
    else:
        zone_name = "UTC"
    return tz, zone_name


def _fmt_stamp(ts, tz=None):
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return ""
    try:
        dt = datetime.datetime.fromtimestamp(float(ts), datetime.timezone.utc)
        if site_time is not None:
            return site_time.stamp(tz, dt)
        if tz is None:
            return dt.strftime("%Y-%m-%d %H:%M UTC")
        return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z").strip()
    except (ValueError, OSError, OverflowError):
        return ""


def _fmt_age_time(ts, tz=None):
    stamp = _fmt_stamp(ts, tz)
    return stamp.split(" ", 1)[1] if " " in stamp else stamp


def _map_state(st, origin, entry, stopped_why, now, stale_s, tz=None):
    if stopped_why:
        why = (str((st or {}).get("why") or "").strip()) or stopped_why
        last = _fmt_age_time((st or {}).get("at"), tz)
        return "stopped", why, last
    if origin == "portal" and entry and entry.get("state"):
        note = str(entry.get("state") or "").strip()
        if "login missing" in note.lower():
            return "login", note, _fmt_age_time((st or {}).get("at"), tz)
    if not isinstance(st, dict):
        if origin == "portal":
            return "first", "", ""
        return "stale", "Not read yet", ""
    raw_state = str(st.get("state") or "never")
    at = st.get("at")
    last = _fmt_age_time(at, tz)
    why = str(st.get("why") or "").strip()
    if raw_state == "ok":
        if isinstance(at, (int, float)) and not isinstance(at, bool) and (now - float(at)) > stale_s:
            return "stale", why or "Last read is old", last
        return "read", "", last
    if raw_state == "auth":
        return "login", why or "Login refused", last
    if raw_state == "error":
        return ("stale" if last else "error"), why or "Not read", last
    if raw_state == "never":
        return ("first" if origin == "portal" else "stale"), why, last
    return "stale", why, last


def build_sources_doc(cfg, store, collector, aap_ok=True, can_sources=False, now=None):
    """Build GET /api/ops/sources answer.

    Section 7.1: `user`, `cred_name`, `cred_id`, and top-level `logins` are included ONLY when `can_sources` is True.
    """
    cur = float(time.time() if now is None else now)
    tz, zone_name = _resolve_zone(cfg)
    stale_s = int((getattr(cfg, "wall_opts", None) or {}).get("stale", 600))
    enabled = bool(getattr(cfg, "portal_sources", True))
    domains = list(getattr(cfg, "portal_sources_domains", ()) or ())
    portal_entries, damaged, damaged_why = store.read_sources()
    logins_doc, logins_why = store.read_logins() if can_sources else ({"at": None, "items": []}, "")

    view = collector.view() if (collector is not None and hasattr(collector, "view")) else {}
    view_sources = view.get("sources") if isinstance(view, dict) and isinstance(view.get("sources"), dict) else {}
    stopped_why = str(getattr(collector, "stopped", "") or "").strip() if collector is not None else ""

    settings_ids = _settings_source_ids(getattr(cfg, "wall_logins", None))
    portal_by_id = {e["id"].lower(): e for e in portal_entries}

    items = []
    seen_ids = set()

    # Settings sources win on the same id (section 4.6).
    for sid, st in sorted(view_sources.items()):
        sid_low = str(sid).lower()
        is_settings = (sid_low in settings_ids) or (sid_low not in portal_by_id)
        if not is_settings:
            continue
        seen_ids.add(sid_low)
        kind = str((st or {}).get("kind") or sid.split(":", 1)[0]).lower()
        name = str((st or {}).get("name") or (sid.split(":", 1)[1] if ":" in sid else sid))
        state, why, last = _map_state(st, "settings", None, stopped_why, cur, stale_s, tz=tz)
        row = {
            "id": sid,
            "kind": kind if kind in VALID_KINDS else "vcenter",
            "name": name,
            "origin": "settings",
            "lock": SETTINGS_LOCK_MSG,
            "state": state,
            "why": why,
            "last": last,
            "version": "",
            "by": "",
            "at": None,
            "at_text": "",
            "live_only": False,
        }
        if can_sources:
            row["cred_id"] = 0
            row["cred_name"] = ""
            row["user"] = ""
        items.append(row)

    for entry in portal_entries:
        sid = entry["id"]
        sid_low = sid.lower()
        if sid_low in seen_ids:
            continue
        seen_ids.add(sid_low)
        st = view_sources.get(sid)
        if st is None:
            for k, v in view_sources.items():
                if str(k).lower() == sid_low:
                    st = v
                    break
        state, why, last = _map_state(st, "portal", entry, stopped_why, cur, stale_s, tz=tz)
        row = {
            "id": sid,
            "kind": entry["kind"],
            "name": entry["name"],
            "origin": "portal",
            "lock": "",
            "state": state,
            "why": why,
            "last": last,
            "version": entry.get("version") or "",
            "by": entry.get("by") or "",
            "at": entry.get("at"),
            "at_text": _fmt_stamp(entry.get("at"), tz),
            "live_only": True,
        }
        if can_sources:
            row["cred_id"] = entry.get("cred_id") or 0
            row["cred_name"] = entry.get("cred_name") or ""
            row["user"] = entry.get("user") or ""
        items.append(row)

    doc = {
        "can_edit": bool(enabled and can_sources and not damaged),
        "enabled": enabled,
        "damaged": bool(damaged),
        "damaged_why": damaged_why,
        "stopped": {"on": bool(stopped_why), "why": stopped_why},
        "aap": {"ok": bool(aap_ok), "code": "" if aap_ok else "SA-SRC-08"},
        "domains": domains,
        "zone": zone_name,
        "contact": str(getattr(cfg, "access_contact", "") or "your portal admin"),
        "sources": items,
    }
    if can_sources:
        doc["logins"] = {
            "at": logins_doc.get("at"),
            "at_text": _fmt_age_time(logins_doc.get("at"), tz),
            "items": list(logins_doc.get("items") or []),
        }
        if logins_why:
            doc["logins"]["why"] = logins_why
    return doc
