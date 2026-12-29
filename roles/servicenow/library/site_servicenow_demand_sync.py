#!/usr/bin/python
# -*- coding: utf-8 -*-
"""1.167.0: Read-only ServiceNow dmn_demand sync into the site portal report database.

STRICTLY READ-ONLY against ServiceNow: only HTTP GET requests are ever issued against
/api/now/table/dmn_demand and /api/now/attachment (for tracked demand numbers, optional
import filters, and optional demand attachments). Nothing is ever written to ServiceNow.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import base64
import datetime
import hashlib
import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible.module_utils import site_report_db as report_db
except ImportError:  # unit-test import outside Ansible
    AnsibleModule = None
    report_db = None

DOCUMENTATION = r"""
---
module: site_servicenow_demand_sync
short_description: Read-only sync of ServiceNow dmn_demand records into the portal report database
description:
  - Reads known demand numbers from the portal report database (demands table).
  - Queries ServiceNow Table API (GET only) for dmn_demand fields.
  - Writes demand_sn_snapshots, activity diffs in demand_activity, and demand_sync_meta.
  - Never writes to ServiceNow.
options:
  sn_url:
    type: str
    required: true
  sn_username:
    type: str
    required: true
  sn_password:
    type: str
    required: true
    no_log: true
  sn_table:
    type: str
    default: dmn_demand
  validate_certs:
    type: bool
    default: true
  ca_path:
    type: str
    default: ""
  timeout:
    type: int
    default: 30
  batch_size:
    type: int
    default: 50
  interval_minutes:
    type: int
    default: 15
  import_groups:
    type: list
    elements: str
    default: []
  import_query:
    type: str
    default: ""
  import_states:
    type: list
    elements: str
    default: []
  import_max:
    type: int
    default: 500
  requested_by_fields:
    type: list
    elements: str
    default: [submitter, requested_by, opened_by]
  ea_lead_field:
    type: str
    default: ""
  extra_fields:
    type: list
    elements: dict
    default: []
  sync_attachments:
    type: bool
    default: true
  host:
    type: str
    default: ""
  port:
    type: int
    default: 3309
  database:
    type: str
    default: site_reports
  user:
    type: str
    default: ""
  password:
    type: str
    default: ""
    no_log: true
  tls:
    type: bool
    default: false
  ca_file:
    type: str
    default: ""
  connect_timeout:
    type: int
    default: 10
  sqlite_path:
    type: str
    default: ""
"""

DEFAULT_REQUESTED_BY_FIELDS = ("submitter", "requested_by", "opened_by")
CORE_FIELDS = (
    "number",
    "short_description",
    "description",
    "state",
    "requested_by",
    "portfolio",
    "business_unit",
    "opened_at",
    "due_date",
    "assignment_group",
    "sys_id",
    "sys_updated_on",
)
SN_FIELDS = tuple(dict.fromkeys(CORE_FIELDS + DEFAULT_REQUESTED_BY_FIELDS))

SN_DIFF_LABELS = (
    ("short_description", "short description"),
    ("description", "description"),
    ("state", "state"),
    ("requested_by", "requested by"),
    ("portfolio", "portfolio"),
    ("business_unit", "business unit"),
    ("due_date", "due date"),
    ("assignment_group", "assignment group"),
)

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024          # 10 MB per attachment (matches portal upload cap)
MAX_DEMAND_ATTACHMENTS_BYTES = 50 * 1024 * 1024  # 50 MB total attachments per demand
ALLOWED_ATTACHMENT_EXTS = (
    ".docx", ".pdf", ".xlsx", ".pptx", ".txt", ".csv", ".tsv",
    ".png", ".jpg", ".jpeg", ".svg", ".eml", ".msg",
    ".vsd", ".vsdx", ".drawio", ".json", ".md", ".zip",
)
SN_ATTACHMENT_FIELDS = "sys_id,file_name,size_bytes,content_type,sys_created_by,sys_created_on,sys_updated_on,hash"
SN_ATT_403_NOTE = "the ServiceNow account cannot read sys_attachment"


DEFAULT_EXTRA_FIELDS = (
    {"field": "category", "label": "Category"},
    {"field": "type", "label": "Type"},
    {"field": "priority", "label": "Priority"},
    {"field": "approval", "label": "Approval"},
    {"field": "department", "label": "Department"},
    {"field": "demand_manager", "label": "Demand manager"},
    {"field": "program", "label": "Program"},
    {"field": "investment_class", "label": "Investment class"},
    {"field": "investment_type", "label": "Investment type"},
    {"field": "start_date", "label": "Start date"},
    {"field": "approved_start_date", "label": "Approved start"},
    {"field": "approved_end_date", "label": "Approved end"},
)

EXTRA_FIELD_RE = re.compile(r"^[a-z][a-z0-9_.]{0,79}$", re.ASCII)
DEMAND_NUM_RE = re.compile(r"^DMNDN[0-9]{7}$", re.IGNORECASE | re.ASCII)
SYS_ID_RE = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE | re.ASCII)
IMPORT_ACTOR = "ServiceNow sync"

MYSQL_TABLE_OPTS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"

MYSQL_SYNC_DDL = (
    """CREATE TABLE IF NOT EXISTS demands (
        number VARCHAR(32) NOT NULL PRIMARY KEY,
        title VARCHAR(500) NOT NULL DEFAULT '',
        stage VARCHAR(32) NOT NULL DEFAULT 'Intake',
        priority VARCHAR(16) NOT NULL DEFAULT 'Medium',
        ea_lead VARCHAR(255) NOT NULL DEFAULT '',
        next_step VARCHAR(500) NOT NULL DEFAULT '',
        next_step_date VARCHAR(32) NOT NULL DEFAULT '',
        tags_json TEXT NOT NULL,
        stage_history_json TEXT NOT NULL,
        ea_step VARCHAR(32) NOT NULL DEFAULT '',
        ea_step_done TINYINT(1) NOT NULL DEFAULT 0,
        ea_step_history_json TEXT,
        created_by VARCHAR(255) NOT NULL DEFAULT '',
        created_at VARCHAR(32) NOT NULL DEFAULT '',
        updated_by VARCHAR(255) NOT NULL DEFAULT '',
        updated_at VARCHAR(32) NOT NULL DEFAULT '',
        version INT NOT NULL DEFAULT 1
    ) """ + MYSQL_TABLE_OPTS,
    """CREATE TABLE IF NOT EXISTS demand_activity (
        id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        demand_number VARCHAR(32) NOT NULL,
        created_at VARCHAR(32) NOT NULL,
        actor VARCHAR(255) NOT NULL,
        kind VARCHAR(32) NOT NULL,
        summary VARCHAR(1000) NOT NULL,
        details_json TEXT NOT NULL,
        KEY idx_demand_act_num (demand_number),
        KEY idx_demand_act_created (created_at)
    ) """ + MYSQL_TABLE_OPTS,
    """CREATE TABLE IF NOT EXISTS demand_sn_snapshots (
        demand_number VARCHAR(32) NOT NULL PRIMARY KEY,
        short_description VARCHAR(500) NOT NULL DEFAULT '',
        description MEDIUMTEXT,
        state VARCHAR(128) NOT NULL DEFAULT '',
        requested_by VARCHAR(255) NOT NULL DEFAULT '',
        portfolio VARCHAR(255) NOT NULL DEFAULT '',
        business_unit VARCHAR(255) NOT NULL DEFAULT '',
        opened_at VARCHAR(64) NOT NULL DEFAULT '',
        due_date VARCHAR(64) NOT NULL DEFAULT '',
        assignment_group VARCHAR(255) NOT NULL DEFAULT '',
        sys_id VARCHAR(64) NOT NULL DEFAULT '',
        sys_updated_on VARCHAR(64) NOT NULL DEFAULT '',
        read_at VARCHAR(32) NOT NULL DEFAULT '',
        sn_url VARCHAR(500) NOT NULL DEFAULT '',
        last_diff_summary VARCHAR(1000) NOT NULL DEFAULT '',
        last_diff_at VARCHAR(32) NOT NULL DEFAULT '',
        extra_fields_json LONGTEXT
    ) """ + MYSQL_TABLE_OPTS,
    """CREATE TABLE IF NOT EXISTS demand_attachments (
        id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        demand_number VARCHAR(32) NOT NULL,
        message_id INT NULL,
        file_name VARCHAR(255) NOT NULL,
        content_type VARCHAR(128) NOT NULL DEFAULT 'application/octet-stream',
        size_bytes INT NOT NULL,
        sha256 VARCHAR(64) NOT NULL,
        file_bytes LONGBLOB NOT NULL,
        uploaded_by VARCHAR(255) NOT NULL,
        uploaded_at VARCHAR(32) NOT NULL,
        source VARCHAR(32) NOT NULL DEFAULT 'portal',
        sn_sys_id VARCHAR(64) NOT NULL DEFAULT '',
        sn_hash VARCHAR(128) NOT NULL DEFAULT '',
        sn_updated_on VARCHAR(64) NOT NULL DEFAULT '',
        sn_note VARCHAR(500) NOT NULL DEFAULT '',
        sn_removed_at VARCHAR(32) NOT NULL DEFAULT '',
        label VARCHAR(32) NOT NULL DEFAULT 'Other',
        label_auto TINYINT(1) NOT NULL DEFAULT 0,
        label_rule VARCHAR(128) NOT NULL DEFAULT '',
        KEY idx_demand_att_num (demand_number),
        KEY idx_demand_att_msg (message_id)
    ) """ + MYSQL_TABLE_OPTS,
    """CREATE TABLE IF NOT EXISTS demand_sync_meta (
        id INT NOT NULL PRIMARY KEY,
        last_read_at VARCHAR(32) NOT NULL DEFAULT '',
        next_read_at VARCHAR(32) NOT NULL DEFAULT '',
        sn_url VARCHAR(500) NOT NULL DEFAULT '',
        interval_minutes INT NOT NULL DEFAULT 15,
        last_count INT NOT NULL DEFAULT 0,
        last_error VARCHAR(500) NOT NULL DEFAULT '',
        review_limit INT,
        import_label VARCHAR(500) NOT NULL DEFAULT ''
    ) """ + MYSQL_TABLE_OPTS,
)

SQLITE_SYNC_DDL = (
    """CREATE TABLE IF NOT EXISTS demands (
        number TEXT PRIMARY KEY,
        title TEXT NOT NULL DEFAULT '',
        stage TEXT NOT NULL DEFAULT 'Intake',
        priority TEXT NOT NULL DEFAULT 'Medium',
        ea_lead TEXT NOT NULL DEFAULT '',
        next_step TEXT NOT NULL DEFAULT '',
        next_step_date TEXT NOT NULL DEFAULT '',
        tags_json TEXT NOT NULL DEFAULT '[]',
        stage_history_json TEXT NOT NULL DEFAULT '{}',
        ea_step TEXT NOT NULL DEFAULT '',
        ea_step_done INTEGER NOT NULL DEFAULT 0,
        ea_step_history_json TEXT NOT NULL DEFAULT '{}',
        created_by TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT '',
        updated_by TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT '',
        version INTEGER NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS demand_activity (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        demand_number TEXT NOT NULL,
        created_at TEXT NOT NULL,
        actor TEXT NOT NULL,
        kind TEXT NOT NULL,
        summary TEXT NOT NULL,
        details_json TEXT NOT NULL DEFAULT '{}'
    )""",
    """CREATE TABLE IF NOT EXISTS demand_sn_snapshots (
        demand_number TEXT PRIMARY KEY,
        short_description TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT '',
        requested_by TEXT NOT NULL DEFAULT '',
        portfolio TEXT NOT NULL DEFAULT '',
        business_unit TEXT NOT NULL DEFAULT '',
        opened_at TEXT NOT NULL DEFAULT '',
        due_date TEXT NOT NULL DEFAULT '',
        assignment_group TEXT NOT NULL DEFAULT '',
        sys_id TEXT NOT NULL DEFAULT '',
        sys_updated_on TEXT NOT NULL DEFAULT '',
        read_at TEXT NOT NULL DEFAULT '',
        sn_url TEXT NOT NULL DEFAULT '',
        last_diff_summary TEXT NOT NULL DEFAULT '',
        last_diff_at TEXT NOT NULL DEFAULT '',
        extra_fields_json TEXT NOT NULL DEFAULT '[]'
    )""",
    """CREATE TABLE IF NOT EXISTS demand_attachments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        demand_number TEXT NOT NULL,
        message_id INTEGER NULL,
        file_name TEXT NOT NULL,
        content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
        size_bytes INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        file_bytes BLOB NOT NULL,
        uploaded_by TEXT NOT NULL,
        uploaded_at TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'portal',
        sn_sys_id TEXT NOT NULL DEFAULT '',
        sn_hash TEXT NOT NULL DEFAULT '',
        sn_updated_on TEXT NOT NULL DEFAULT '',
        sn_note TEXT NOT NULL DEFAULT '',
        sn_removed_at TEXT NOT NULL DEFAULT '',
        label TEXT NOT NULL DEFAULT 'Other',
        label_auto INTEGER NOT NULL DEFAULT 0,
        label_rule TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE IF NOT EXISTS demand_sync_meta (
        id INTEGER PRIMARY KEY,
        last_read_at TEXT NOT NULL DEFAULT '',
        next_read_at TEXT NOT NULL DEFAULT '',
        sn_url TEXT NOT NULL DEFAULT '',
        interval_minutes INTEGER NOT NULL DEFAULT 15,
        last_count INTEGER NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT '',
        review_limit INT,
        import_label TEXT NOT NULL DEFAULT ''
    )""",
)


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _field_display(val, prefer_raw=False):
    if isinstance(val, dict):
        if prefer_raw:
            return str(val.get("value") or val.get("display_value") or "").strip()
        return str(val.get("display_value") or val.get("value") or "").strip()
    return str(val or "").strip()


_MONTH = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
          r"Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")
_DATE_RE = re.compile(
    r"(?:\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}[-./]\d{1,2}[-./]\d{4}|"
    r"\d{1,2}[ -]%s[ -]\d{4}|%s \d{1,2},? \d{4})(?:[ T]\d{1,2}:\d{2}.*)?" % (_MONTH, _MONTH), re.I)


def _looks_like_date(val):
    """Check both the internal date and the user's display format."""
    for raw in (True, False):
        if _DATE_RE.fullmatch(_field_display(val, prefer_raw=raw)):
            return True
    return False


def _person(val):
    # A missing reference display name must not turn a sys_id into a person.
    name = _field_display(val)
    return _clean(name, 255) if name and not SYS_ID_RE.fullmatch(name) and not _looks_like_date(val) else ""


def _clean(val, limit=500):
    return re.sub(r"\s+", " ", str(val or "")).strip()[:limit]


def _clean_multiline(val):
    txt = str(val or "").replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return txt


def _safe_filename(filename, fallback="attachment.bin"):
    base = os.path.basename(str(filename or "").strip().replace("\\", "/"))
    base = re.sub(r"[\x00-\x1f\x7f\"'<>|:*?]+", "_", base).strip(" .")
    if not base:
        base = fallback
    if len(base) > 200:
        stem, ext = os.path.splitext(base)
        base = stem[: 200 - len(ext)] + ext
    return base


def infer_artifact_label(filename):
    """First matching rule wins. Keep portal and standalone sync module in step."""
    stem, ext = os.path.splitext(_safe_filename(filename).lower())
    words = re.split("[^a-z0-9]+", stem)
    if "tap" in words:
        return "TAP", "file name has 'TAP'"
    # 1.179.0: a business case analysis (BCA) is the justification, not the price - checked before Quote
    for i, word in enumerate(words):
        if word in ("bca", "cba", "justification", "businesscase") or (word == "business" and words[i + 1:i + 2] == ["case"]):
            return "Business case", "file name has '%s'" % ("business case" if word == "business" else word)
    for word in words:
        if word in ("quote", "quotation", "pricing", "price", "estimate", "bom", "rom"):
            return "Quote", "file name has '%s'" % word
    if ext in (".vsd", ".vsdx", ".drawio"):
        return "Diagram", ext + " file"
    if ext in (".png", ".jpg", ".jpeg", ".svg", ".pdf"):
        for word in words:
            if word in ("diagram", "topology", "architecture", "flow"):
                return "Diagram", ext + " named '" + word + "'"
    return "Other", "no rule matched"


def _clip_diff_val(val, limit=200):
    s = re.sub(r"\s+", " ", str(val or "")).strip()
    if len(s) > limit:
        return s[: limit - 1].rstrip() + "…"
    return s


def _ssl_context(validate_certs, ca_path):
    if not validate_certs:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    ca = ca_path if ca_path and os.path.isfile(ca_path) and os.path.getsize(ca_path) > 0 else None
    return ssl.create_default_context(cafile=ca)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse all HTTP redirects so Basic credentials are never forwarded elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            "Redirects are refused by read-only ServiceNow sync",
            headers,
            fp,
        )


def _normalize_https_url(sn_url):
    clean_url = str(sn_url or "").strip().rstrip("/")
    if not clean_url:
        raise ValueError("ServiceNow URL (SN_HOST) is empty.")
    if "://" in clean_url:
        if not clean_url.lower().startswith("https://"):
            raise ValueError("ServiceNow URL must use https:// (cleartext http:// and other schemes are refused).")
    else:
        clean_url = "https://" + clean_url
    parsed = urllib.parse.urlsplit(clean_url)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise ValueError("ServiceNow URL must be a valid https:// host URL.")
    return clean_url


def _clean_list(items):
    if items is None:
        return []
    if isinstance(items, str):
        s = items.strip()
        return [s] if s else []
    out = []
    for x in items:
        s = str(x or "").strip()
        if s:
            out.append(s)
    return out


def _reject_ctrl(val, label):
    if any(c in val for c in ("\r", "\n", "\x00")):
        raise ValueError("%s must not contain control characters." % label)


def _validate_field(field, setting):
    if not isinstance(field, str) or not EXTRA_FIELD_RE.fullmatch(field):
        raise ValueError("%s %r is invalid (must match ^[a-z][a-z0-9_.]{0,79}$)." % (setting, field))


def normalize_extra_fields(extra_fields=None):
    """Validate and normalize demands_sn_extra_fields: list of {field: <sn column>, label: <text>}."""
    raw_list = DEFAULT_EXTRA_FIELDS if extra_fields is None else extra_fields
    if not isinstance(raw_list, (list, tuple)):
        raise ValueError("demands_sn_extra_fields must be a list of {field, label} mappings.")
    out = []
    seen = set(CORE_FIELDS)
    for idx, item in enumerate(raw_list):
        if not isinstance(item, dict):
            raise ValueError("demands_sn_extra_fields[%d] must be a mapping with 'field' and 'label'." % idx)
        raw_field = item.get("field")
        _validate_field(raw_field, "demands_sn_extra_fields[%d].field" % idx)
        raw_label = item.get("label")
        if raw_label is not None:
            _reject_ctrl(str(raw_label), "demands_sn_extra_fields[%d].label" % idx)
        label = _clean(raw_label if raw_label is not None else "", 120) or raw_field
        if raw_field in seen:
            continue
        seen.add(raw_field)
        out.append({"field": raw_field, "label": label})
    return out


def normalize_person_fields(requested_by_fields, ea_lead_field):
    if requested_by_fields is None:
        requested_by_fields = ()
    elif isinstance(requested_by_fields, str):
        requested_by_fields = requested_by_fields.split(",")
    if not isinstance(requested_by_fields, (list, tuple)):
        raise ValueError("demands_sn_requested_by_fields must be a list of column names.")
    fields = []
    for idx, field in enumerate(requested_by_fields):
        if isinstance(field, str):
            field = field.strip()
            if not field:
                continue
        _validate_field(field, "demands_sn_requested_by_fields[%d]" % idx)
        fields.append(field)
    if ea_lead_field is None:
        ea_lead_field = ""
    elif isinstance(ea_lead_field, str):
        ea_lead_field = ea_lead_field.strip()
    if ea_lead_field != "":
        _validate_field(ea_lead_field, "demands_sn_ea_lead_field")
    return tuple(dict.fromkeys(fields)) or DEFAULT_REQUESTED_BY_FIELDS, ea_lead_field


def build_sysparm_fields(extra_fields=(), requested_by_fields=DEFAULT_REQUESTED_BY_FIELDS, ea_lead_field=""):
    """Always read requested_by for the date fallback, even with custom person columns."""
    requested_by_fields, ea_lead_field = normalize_person_fields(requested_by_fields, ea_lead_field)
    fields = list(CORE_FIELDS + requested_by_fields)
    if ea_lead_field:
        fields.append(ea_lead_field)
    fields.extend(ef["field"] for ef in (extra_fields or ()))
    return ",".join(dict.fromkeys(fields))


def build_import_query(import_groups=None, import_query="", import_states=None):
    """Build a ServiceNow sysparm_query from groups (names or 32-hex sys_ids), encoded query, and states.

    Returns '' when both import_groups and import_query are empty (import disabled).
    Allows ServiceNow encoded-query syntax (including ^NQ) in import_query; callers always
    pass the result as a URL-encoded query parameter, never string-built into the URL path.
    """
    groups = _clean_list(import_groups)
    raw_q = str(import_query or "").strip()
    _reject_ctrl(raw_q, "demands_sn_import_query")
    q_clause = raw_q.strip("^").strip()
    if not groups and not q_clause:
        return ""

    names = []
    sys_ids = []
    for g in groups:
        _reject_ctrl(g, "demands_sn_import_groups")
        if "^" in g:
            raise ValueError("demands_sn_import_groups entry must not contain '^': %r" % g)
        if SYS_ID_RE.match(g):
            sys_ids.append(g.lower())
        else:
            names.append(g)
    if any("," in n or "^" in n for n in names):      # gate6: a comma would split one name into two groups
        raise ValueError("demands_sn_import_groups: a group name must not contain ',' or '^' - use its sys_id instead.")

    states = _clean_list(import_states)
    for st in states:
        _reject_ctrl(st, "demands_sn_import_states")
        if "^" in st:
            raise ValueError("demands_sn_import_states entry must not contain '^': %r" % st)

    if "^NQ" in q_clause.upper():                       # gate6: the group/state limits must apply to every branch
        raise ValueError("demands_sn_import_query: an OR-branch filter (^NQ) is not supported - use one branch, or several "
                         "assignment groups in demands_sn_import_groups.")
    parts = []
    group_parts = []
    if names:
        group_parts.append("assignment_group.nameIN" + ",".join(names))
    if sys_ids:
        group_parts.append("assignment_groupIN" + ",".join(sys_ids))
    if group_parts:
        parts.append("^OR".join(group_parts))
    if q_clause:
        parts.append(q_clause)
    if states:
        parts.append("stateIN" + ",".join(states))
    return "^".join(parts)


def format_import_label(import_groups=None, import_query="", import_states=None):
    """Human-readable summary of the active import filter for the portal header (empty when off)."""
    groups = _clean_list(import_groups)
    q_clause = str(import_query or "").strip().strip("^").strip()
    if not groups and not q_clause:
        return ""
    states = _clean_list(import_states)
    parts = []
    if groups:
        parts.append(", ".join(groups))
    if q_clause:
        parts.append(q_clause)
    if states:
        parts.append("state in " + ", ".join(states))
    return _clean("; ".join(parts), 500)


def _make_opener(validate_certs, ca_path):
    ctx = _ssl_context(validate_certs, ca_path)
    return urllib.request.build_opener(_NoRedirectHandler(), urllib.request.HTTPSHandler(context=ctx))


def _sn_get_rows(opener, clean_url, tbl, auth_hdr, params, timeout):
    """Issue a single strictly GET-only HTTPS request with URL-encoded query parameters."""
    qs = urllib.parse.urlencode(params)
    url = "%s/api/now/table/%s?%s" % (clean_url, tbl, qs)
    # Strictly GET only: no request body, method explicitly "GET", no redirects
    req = urllib.request.Request(
        url,
        headers={"Authorization": auth_hdr, "Accept": "application/json"},
        method="GET",
    )
    try:
        with opener.open(req, timeout=int(timeout or 30)) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_txt = ""
        try:
            err_txt = exc.read(4096).decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        raise RuntimeError("ServiceNow GET %s failed with HTTP %d: %s" % (tbl, exc.code, err_txt or exc.reason))
    except Exception as exc:
        raise RuntimeError("ServiceNow GET %s failed: %s" % (tbl, str(exc)[:200]))

    try:
        data = json.loads(raw)
    except ValueError:
        raise RuntimeError("ServiceNow returned non-JSON response.")
    rows = data.get("result") if isinstance(data, dict) else None
    return rows if isinstance(rows, list) else []


def _parse_sn_row(r, extra_fields=(), requested_by_fields=DEFAULT_REQUESTED_BY_FIELDS, ea_lead_field=""):
    if not isinstance(r, dict):
        return None
    num = _field_display(r.get("number"), prefer_raw=True).upper()
    if not DEMAND_NUM_RE.match(num):
        return None
    requested = ""
    for field in requested_by_fields:
        requested = _person(r.get(field))
        if requested:
            break
    due = _field_display(r.get("due_date"))
    if not due and _looks_like_date(r.get("requested_by")):
        due = _field_display(r.get("requested_by"))
    extras = []
    for ef in (extra_fields or ()):
        fname = ef["field"]
        if fname not in r:
            continue
        extras.append({
            "field": fname,
            "label": ef["label"],
            "value": _clean_multiline(_field_display(r.get(fname))),
        })
    return {
        "number": num,
        "short_description": _clean(_field_display(r.get("short_description")), 500),
        "description": _clean_multiline(_field_display(r.get("description"))),
        "state": _clean(_field_display(r.get("state")), 128),
        "requested_by": requested,
        "sn_ea_lead": _person(r.get(ea_lead_field)) if ea_lead_field else "",
        "portfolio": _clean(_field_display(r.get("portfolio")), 255),
        "business_unit": _clean(_field_display(r.get("business_unit")), 255),
        "opened_at": _clean(_field_display(r.get("opened_at")), 64),
        "due_date": _clean(due, 64),
        "assignment_group": _clean(_field_display(r.get("assignment_group")), 255),
        "sys_id": _clean(_field_display(r.get("sys_id"), prefer_raw=True), 64),
        "sys_updated_on": _clean(_field_display(r.get("sys_updated_on")), 64),
        "extra_fields": extras,
    }


def _sn_list_attachments(opener, clean_url, tbl, demand_sys_id, auth_hdr, timeout):
    """Issue a strictly GET-only HTTPS request to /api/now/attachment for one demand.

    Returns (rows, forbidden_403). Never follows redirects or sends non-GET methods.
    """
    sid = str(demand_sys_id or "").strip().lower()
    if not SYS_ID_RE.match(sid):
        return [], False
    params = {
        "sysparm_query": "table_name=%s^table_sys_id=%s" % (tbl, sid),
        "sysparm_fields": SN_ATTACHMENT_FIELDS,
    }
    qs = urllib.parse.urlencode(params)
    url = "%s/api/now/attachment?%s" % (clean_url, qs)
    req = urllib.request.Request(
        url,
        headers={"Authorization": auth_hdr, "Accept": "application/json"},
        method="GET",
    )
    try:
        with opener.open(req, timeout=int(timeout or 30)) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            return [], True
        err_txt = ""
        try:
            err_txt = exc.read(4096).decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        raise RuntimeError("ServiceNow GET attachment list failed with HTTP %d: %s" % (exc.code, err_txt or exc.reason))
    except Exception as exc:
        raise RuntimeError("ServiceNow GET attachment list failed: %s" % str(exc)[:200])

    try:
        data = json.loads(raw)
    except ValueError:
        raise RuntimeError("ServiceNow attachment list returned non-JSON response.")
    rows = data.get("result") if isinstance(data, dict) else None
    return (rows if isinstance(rows, list) else []), False


def _sn_download_attachment_file(opener, clean_url, att_sys_id, auth_hdr, timeout, max_bytes):
    """Stream GET /api/now/attachment/<sys_id>/file with a hard byte cap.

    Returns (raw_bytes, over_cap, forbidden_403).
    """
    sid = str(att_sys_id or "").strip().lower()
    if not SYS_ID_RE.match(sid):
        return b"", False, False
    url = "%s/api/now/attachment/%s/file" % (clean_url, sid)
    req = urllib.request.Request(
        url,
        headers={"Authorization": auth_hdr, "Accept": "*/*"},
        method="GET",
    )
    chunks = []
    total = 0
    cap = max(0, int(max_bytes or 0))
    try:
        with opener.open(req, timeout=int(timeout or 30)) as resp:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > cap:
                    return b"", True, False
                chunks.append(chunk)
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            return b"", False, True
        err_txt = ""
        try:
            err_txt = exc.read(4096).decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        raise RuntimeError("ServiceNow GET attachment file %s failed with HTTP %d: %s" % (sid, exc.code, err_txt or exc.reason))
    except Exception as exc:
        raise RuntimeError("ServiceNow GET attachment file %s failed: %s" % (sid, str(exc)[:200]))
    return b"".join(chunks), False, False


def _parse_int(val, default=0):
    try:
        return max(0, int(str(val or "").strip()))
    except (TypeError, ValueError):
        return default


def _sync_demand_attachments(cur, is_sq, opener, clean_url, tbl, auth_hdr, timeout,
                             demand_number, demand_sys_id, now, check_mode=False):
    """Sync ServiceNow attachments for one demand (GET-only).

    Returns (downloaded, metadata_only, removed, forbidden_403).
    """
    rows, forbidden = _sn_list_attachments(opener, clean_url, tbl, demand_sys_id, auth_hdr, timeout)
    if forbidden:
        return 0, 0, 0, True

    existing_by_sid = {}
    used_bytes = 0
    att_table_missing = False
    try:
        cur.execute(
            _q(
                "SELECT id, file_name, content_type, size_bytes, sha256, sn_sys_id, sn_hash, sn_updated_on, sn_note, sn_removed_at "
                "FROM demand_attachments WHERE demand_number = %s AND source = 'servicenow'",
                is_sq,
            ),
            (demand_number,),
        )
        for r in cur.fetchall() or ():
            sid_k = str(r[5] or "").strip().lower()
            if sid_k:
                existing_by_sid[sid_k] = {
                    "id": int(r[0]),
                    "file_name": r[1] or "",
                    "content_type": r[2] or "",
                    "size_bytes": int(r[3] or 0),
                    "sha256": r[4] or "",
                    "sn_hash": r[6] or "",
                    "sn_updated_on": r[7] or "",
                    "sn_note": r[8] or "",
                    "sn_removed_at": r[9] or "",
                }
        if not is_sq:                                        # gate7: the portal's lock, so sync and uploads share one quota
            cur.execute("SELECT number FROM demands WHERE number = %s FOR UPDATE", (demand_number,))
            cur.fetchall()
        cur.execute(
            _q(
                "SELECT COALESCE(SUM(CASE WHEN sha256 <> '' THEN size_bytes ELSE 0 END), 0) "
                "FROM demand_attachments WHERE demand_number = %s",
                is_sq,
            ),
            (demand_number,),
        )
        used_bytes = int((cur.fetchone() or (0,))[0] or 0)
    except Exception as exc:
        if check_mode and (_is_missing_table_err(exc) or "sn_sys_id" in str(exc).lower() or "source" in str(exc).lower()):
            att_table_missing = True
        else:
            raise

    seen_sids = set()
    downloaded = 0
    metadata_only = 0
    removed = 0

    for item in rows:
        if not isinstance(item, dict):
            continue
        att_sid = _clean(_field_display(item.get("sys_id"), prefer_raw=True), 64).lower()
        if not SYS_ID_RE.match(att_sid):
            continue
        seen_sids.add(att_sid)

        fname = _safe_filename(_field_display(item.get("file_name")), fallback="attachment.bin")
        reported_size = _parse_int(_field_display(item.get("size_bytes"), prefer_raw=True), 0)
        ctype = _clean(_field_display(item.get("content_type")) or "application/octet-stream", 128)
        created_by = _clean(_field_display(item.get("sys_created_by")) or "ServiceNow", 255)
        created_on = _clean(_field_display(item.get("sys_created_on")) or now, 32)
        updated_on = _clean(_field_display(item.get("sys_updated_on")), 64)
        sn_hash = _clean(_field_display(item.get("hash"), prefer_raw=True), 128)

        prev = existing_by_sid.get(att_sid)
        unchanged = False
        if prev is not None:
            same_hash = (prev["sn_hash"] == sn_hash)
            same_upd = (prev["sn_updated_on"] == updated_on)
            if sn_hash and prev["sn_hash"]:
                unchanged = same_hash and same_upd
            else:
                unchanged = same_hash and same_upd
        if unchanged:
            # If it was previously marked removed in ServiceNow and reappeared unchanged, clear removed flag
            if prev["sn_removed_at"] and not check_mode and not att_table_missing:
                cur.execute(
                    _q("UPDATE demand_attachments SET sn_removed_at = '' WHERE id = %s", is_sq),
                    (prev["id"],),
                )
            continue

        # New or changed attachment: enforce portal allowlist & caps before downloading
        ext = os.path.splitext(fname)[1].lower()
        prev_stored = prev["size_bytes"] if (prev and prev["sha256"]) else 0
        avail_for_demand = MAX_DEMAND_ATTACHMENTS_BYTES - max(0, used_bytes - prev_stored)

        note = ""
        raw_bytes = b""
        digest = ""
        final_size = reported_size

        if ext not in ALLOWED_ATTACHMENT_EXTS:
            note = "File type '%s' is not allowed (metadata only)" % (ext or "(none)")
        elif reported_size > MAX_ATTACHMENT_BYTES:
            note = "Exceeds %d MB per-file limit (metadata only)" % (MAX_ATTACHMENT_BYTES // (1024 * 1024))
        elif reported_size > avail_for_demand:
            note = "Exceeds %d MB total limit for demand (metadata only)" % (MAX_DEMAND_ATTACHMENTS_BYTES // (1024 * 1024))
        else:
            stream_cap = min(MAX_ATTACHMENT_BYTES, max(0, avail_for_demand))
            if not check_mode:
                data, over_cap, dl_forbidden = _sn_download_attachment_file(
                    opener, clean_url, att_sid, auth_hdr, timeout, stream_cap,
                )
                if dl_forbidden:
                    return downloaded, metadata_only, removed, True
                if over_cap:
                    if stream_cap < MAX_ATTACHMENT_BYTES:
                        note = "Exceeds %d MB total limit for demand (metadata only)" % (MAX_DEMAND_ATTACHMENTS_BYTES // (1024 * 1024))
                    else:
                        note = "Exceeds %d MB per-file limit (metadata only)" % (MAX_ATTACHMENT_BYTES // (1024 * 1024))
                    final_size = max(reported_size, stream_cap + 1)
                elif not data:
                    note = "Empty attachment in ServiceNow (metadata only)"
                    final_size = 0
                else:
                    raw_bytes = data
                    final_size = len(data)
                    digest = hashlib.sha256(data).hexdigest()

        if note:
            metadata_only += 1
        else:
            downloaded += 1

        if not check_mode and not att_table_missing:
            att_label, rule = infer_artifact_label(fname)
            if prev is not None:
                cur.execute(
                    _q(
                        "UPDATE demand_attachments SET file_name=%s, content_type=%s, size_bytes=%s, sha256=%s, "
                        "file_bytes=%s, uploaded_by=%s, uploaded_at=%s, sn_hash=%s, sn_updated_on=%s, "
                        "sn_note=%s, sn_removed_at='', label=CASE WHEN label_auto=1 THEN %s ELSE label END, "
                        "label_rule=CASE WHEN label_auto=1 THEN %s ELSE label_rule END WHERE id=%s",
                        is_sq,
                    ),
                    (
                        fname, ctype, min(final_size, 2147483647), digest, raw_bytes,
                        created_by, created_on, sn_hash, updated_on, note, att_label, rule, prev["id"],
                    ),
                )
            else:
                cur.execute(
                    _q(
                        "INSERT INTO demand_attachments "
                        "(demand_number, message_id, file_name, content_type, size_bytes, sha256, file_bytes, "
                        "uploaded_by, uploaded_at, source, sn_sys_id, sn_hash, sn_updated_on, sn_note, sn_removed_at, label, label_auto, label_rule) "
                        "VALUES (%s, NULL, %s, %s, %s, %s, %s, %s, %s, 'servicenow', %s, %s, %s, %s, '', %s, 1, %s)",
                        is_sq,
                    ),
                    (
                        demand_number, fname, ctype, min(final_size, 2147483647), digest, raw_bytes,   # gate7: no column overflow
                        created_by, created_on, att_sid, sn_hash, updated_on, note, att_label, rule,
                    ),
                )
            used_bytes = max(0, used_bytes - prev_stored) + (final_size if digest else 0)

    # Mark ServiceNow attachments no longer returned as "removed in ServiceNow" (keep row and bytes)
    for sid_k, prev in existing_by_sid.items():
        if sid_k not in seen_sids and not prev["sn_removed_at"]:
            removed += 1
            if not check_mode and not att_table_missing:
                cur.execute(
                    _q("UPDATE demand_attachments SET sn_removed_at=%s WHERE id=%s", is_sq),
                    (now, prev["id"]),
                )

    return downloaded, metadata_only, removed, False


def fetch_demands_readonly(sn_url, username, password, numbers, sn_table="dmn_demand",
                           validate_certs=True, ca_path="", timeout=30, batch_size=50,
                           extra_fields=None, requested_by_fields=DEFAULT_REQUESTED_BY_FIELDS, ea_lead_field=""):
    """Issue strictly HTTP GET requests over HTTPS (no redirects) to ServiceNow Table API."""
    clean_url = _normalize_https_url(sn_url)
    norm_extra = normalize_extra_fields(extra_fields)
    requested_by_fields, ea_lead_field = normalize_person_fields(requested_by_fields, ea_lead_field)
    fields_param = build_sysparm_fields(norm_extra, requested_by_fields, ea_lead_field)
    tbl = re.sub(r"[^A-Za-z0-9_]", "", str(sn_table or "dmn_demand")) or "dmn_demand"
    valid_nums = [n.strip().upper() for n in (numbers or ()) if DEMAND_NUM_RE.match(str(n or "").strip())]
    if not valid_nums:
        return []

    auth_raw = ("%s:%s" % (username, password)).encode("utf-8")
    auth_hdr = "Basic " + base64.b64encode(auth_raw).decode("ascii")
    opener = _make_opener(validate_certs, ca_path)
    bs = max(1, min(200, int(batch_size or 50)))
    out = []

    for i in range(0, len(valid_nums), bs):
        chunk = valid_nums[i : i + bs]
        rows = _sn_get_rows(
            opener, clean_url, tbl, auth_hdr,
            {
                "sysparm_query": "numberIN" + ",".join(chunk),
                "sysparm_fields": fields_param,
                "sysparm_display_value": "all",
                "sysparm_limit": str(max(bs * 2, 100)),
            },
            timeout,
        )
        for r in rows:
            parsed = _parse_sn_row(r, norm_extra, requested_by_fields, ea_lead_field)
            if parsed is not None:
                out.append(parsed)
    return out


def fetch_demands_by_query(sn_url, username, password, sysparm_query, sn_table="dmn_demand",
                           validate_certs=True, ca_path="", timeout=30, batch_size=50,
                           import_max=500, extra_fields=None,
                           requested_by_fields=DEFAULT_REQUESTED_BY_FIELDS, ea_lead_field=""):
    """Page through dmn_demand with strictly GET-only HTTPS requests up to import_max rows.

    Returns (records, truncated) where truncated is True if the ServiceNow result set hit import_max.
    """
    clean_url = _normalize_https_url(sn_url)
    norm_extra = normalize_extra_fields(extra_fields)
    requested_by_fields, ea_lead_field = normalize_person_fields(requested_by_fields, ea_lead_field)
    fields_param = build_sysparm_fields(norm_extra, requested_by_fields, ea_lead_field)
    tbl = re.sub(r"[^A-Za-z0-9_]", "", str(sn_table or "dmn_demand")) or "dmn_demand"
    if not sysparm_query:
        return [], False

    auth_raw = ("%s:%s" % (username, password)).encode("utf-8")
    auth_hdr = "Basic " + base64.b64encode(auth_raw).decode("ascii")
    opener = _make_opener(validate_certs, ca_path)
    page_size = max(1, min(200, int(batch_size or 50)))
    max_rows = max(1, int(import_max or 500))

    out = []
    seen = set()
    fetched = 0
    truncated = False
    after = ""            # gate6: keyset paging by number - no numeric offset, so rows that leave or are hidden do not skip others

    while fetched < max_rows:
        limit = min(page_size, max_rows - fetched)
        page_query = (sysparm_query + ("^" if sysparm_query else "")) if sysparm_query else ""
        page_query += ("number>" + after + "^" if after else "") + "ORDERBYnumber"
        rows = _sn_get_rows(
            opener, clean_url, tbl, auth_hdr,
            {
                "sysparm_query": page_query,
                "sysparm_fields": fields_param,
                "sysparm_display_value": "all",
                "sysparm_limit": str(limit),
            },
            timeout,
        )
        if not rows:
            break
        last = ""
        for r in rows:
            parsed = _parse_sn_row(r, norm_extra, requested_by_fields, ea_lead_field)
            if parsed is not None:
                if parsed["number"] > last:
                    last = parsed["number"]
                if parsed["number"] not in seen:
                    seen.add(parsed["number"])
                    out.append(parsed)
        fetched += len(rows)
        if not last or last <= after:
            break                                         # no progress: stop instead of looping
        after = last
        if fetched >= max_rows:
            truncated = True
            break

    return out, truncated


def _is_sqlite(conn):
    mod = getattr(type(conn), "__module__", "") or ""
    if "sqlite" in mod.lower():
        return True
    inner = getattr(conn, "db", None)
    return inner is not None and "sqlite" in (getattr(type(inner), "__module__", "") or "").lower()


def alter_grant_error(db_user="", db_name="site_reports", db_host="%", table="demands"):
    """Return the exact SA-DEM-01 message when the report DB user lacks ALTER on a demand table."""
    u = str(db_user or "").strip() or "<user>"
    h = str(db_host or "").strip() or "%"
    d = str(db_name or "").strip() or "site_reports"
    t = str(table or "").strip() or "demands"
    return (
        "SA-DEM-01: the report DB user needs ALTER on %s - "
        "GRANT ALTER ON %s.%s TO '%s'@'%s'; then Site portal - deploy" % (t, d, t, u, h)
    )


def _is_alter_denied(exc):
    code = exc.args[0] if getattr(exc, "args", None) and isinstance(exc.args[0], int) else None
    if code == 1142:
        return True
    msg = str(exc or "").lower()
    return (
        "1142" in msg
        or "command denied" in msg
        or "access denied" in msg
        or ("alter" in msg and "denied" in msg)
        or "permission denied" in msg
    )


def _extract_db_user_host(conn, exc=None):
    u = ""
    h = "%"
    raw = getattr(conn, "user", None)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str) and raw.strip():
        u = raw.strip()
    if exc is not None:
        m = re.search(r"to user '([^']+)'@'([^']+)'", str(exc), re.I)
        if m:
            if not u:
                u = m.group(1).strip()
            h = m.group(2).strip() or "%"
        elif not u:
            m2 = re.search(r"to user '([^']+)'@", str(exc), re.I)
            if m2:
                u = m2.group(1).strip()
    return u, h


def _q(sql, is_sq):
    return sql.replace("%s", "?") if is_sq else sql


def _is_missing_table_err(exc):
    msg = str(exc or "").lower()
    return "no such table" in msg or "doesn't exist" in msg or "1146" in msg


def _is_unique_err(exc):
    msg = str(exc or "").lower()
    name = exc.__class__.__name__.lower()
    code = exc.args[0] if getattr(exc, "args", None) and isinstance(exc.args[0], int) else None
    return code == 1062 or "integrityerror" in name or "unique" in msg or "duplicate entry" in msg or "1062" in msg


def _parse_extra_json(raw):
    if not raw:
        return []
    try:
        v = json.loads(raw)
        return v if isinstance(v, list) else []
    except Exception:
        return []


def sync_demands(conn, sn_url, username, password, sn_table="dmn_demand",
                 validate_certs=True, ca_path="", timeout=30, batch_size=50,
                 interval_minutes=15, check_mode=False, read_at=None,
                 import_groups=None, import_query="", import_states=None,
                 import_max=500, extra_fields=None, sync_attachments=True,
                 db_user="", db_name="site_reports",
                 requested_by_fields=DEFAULT_REQUESTED_BY_FIELDS, ea_lead_field=""):
    """Read known numbers from DB (and optional import filter), GET from ServiceNow, write snapshots + diffs + meta."""
    clean_url = _normalize_https_url(sn_url)
    norm_extra = normalize_extra_fields(extra_fields)
    people = dict(requested_by_fields=requested_by_fields, ea_lead_field=ea_lead_field)
    build_sysparm_fields(norm_extra, **people)  # validate before any schema changes
    sysparm_import = build_import_query(
        import_groups=import_groups,
        import_query=import_query,
        import_states=import_states,
    )
    import_label = format_import_label(
        import_groups=import_groups,
        import_query=import_query,
        import_states=import_states,
    )
    import_on = bool(sysparm_import)
    is_sq = _is_sqlite(conn)
    cur = conn.cursor()
    try:
        if not check_mode:
            for stmt in (SQLITE_SYNC_DDL if is_sq else MYSQL_SYNC_DDL):
                cur.execute(stmt)
            # Safe migrations for pre-existing tables lacking newer columns
            migrations = (
                (
                    "SELECT review_limit FROM demand_sync_meta LIMIT 1",
                    "ALTER TABLE demand_sync_meta ADD COLUMN review_limit INT",
                    "ALTER TABLE demand_sync_meta ADD COLUMN review_limit INT",
                ),
                (
                    "SELECT import_label FROM demand_sync_meta LIMIT 1",
                    "ALTER TABLE demand_sync_meta ADD COLUMN import_label TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE demand_sync_meta ADD COLUMN import_label VARCHAR(500) NOT NULL DEFAULT ''",
                ),
                (
                    "SELECT extra_fields_json FROM demand_sn_snapshots LIMIT 1",
                    "ALTER TABLE demand_sn_snapshots ADD COLUMN extra_fields_json TEXT NOT NULL DEFAULT '[]'",
                    "ALTER TABLE demand_sn_snapshots ADD COLUMN extra_fields_json LONGTEXT",
                ),
                (
                    "SELECT description FROM demand_sn_snapshots LIMIT 1",
                    "ALTER TABLE demand_sn_snapshots ADD COLUMN description TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE demand_sn_snapshots ADD COLUMN description MEDIUMTEXT",
                ),
                (
                    "SELECT source FROM demand_attachments LIMIT 1",
                    "ALTER TABLE demand_attachments ADD COLUMN source TEXT NOT NULL DEFAULT 'portal'",
                    "ALTER TABLE demand_attachments ADD COLUMN source VARCHAR(32) NOT NULL DEFAULT 'portal'",
                ),
                (
                    "SELECT sn_sys_id FROM demand_attachments LIMIT 1",
                    "ALTER TABLE demand_attachments ADD COLUMN sn_sys_id TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE demand_attachments ADD COLUMN sn_sys_id VARCHAR(64) NOT NULL DEFAULT ''",
                ),
                (
                    "SELECT sn_hash FROM demand_attachments LIMIT 1",
                    "ALTER TABLE demand_attachments ADD COLUMN sn_hash TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE demand_attachments ADD COLUMN sn_hash VARCHAR(128) NOT NULL DEFAULT ''",
                ),
                (
                    "SELECT sn_updated_on FROM demand_attachments LIMIT 1",
                    "ALTER TABLE demand_attachments ADD COLUMN sn_updated_on TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE demand_attachments ADD COLUMN sn_updated_on VARCHAR(64) NOT NULL DEFAULT ''",
                ),
                (
                    "SELECT sn_note FROM demand_attachments LIMIT 1",
                    "ALTER TABLE demand_attachments ADD COLUMN sn_note TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE demand_attachments ADD COLUMN sn_note VARCHAR(500) NOT NULL DEFAULT ''",
                ),
                (
                    "SELECT sn_removed_at FROM demand_attachments LIMIT 1",
                    "ALTER TABLE demand_attachments ADD COLUMN sn_removed_at TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE demand_attachments ADD COLUMN sn_removed_at VARCHAR(32) NOT NULL DEFAULT ''",
                ),
                (
                    "SELECT label_auto FROM demand_attachments LIMIT 1",
                    "ALTER TABLE demand_attachments ADD COLUMN label_auto INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE demand_attachments ADD COLUMN label_auto TINYINT(1) NOT NULL DEFAULT 0",
                ),
                (
                    "SELECT label_rule FROM demand_attachments LIMIT 1",
                    "ALTER TABLE demand_attachments ADD COLUMN label_rule TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE demand_attachments ADD COLUMN label_rule VARCHAR(128) NOT NULL DEFAULT ''",
                ),
                (
                    "SELECT label FROM demand_attachments LIMIT 1",
                    "ALTER TABLE demand_attachments ADD COLUMN label TEXT NOT NULL DEFAULT 'Other'",
                    "ALTER TABLE demand_attachments ADD COLUMN label VARCHAR(32) NOT NULL DEFAULT 'Other'",
                ),
                (
                    "SELECT ea_step FROM demands LIMIT 1",
                    "ALTER TABLE demands ADD COLUMN ea_step TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE demands ADD COLUMN ea_step VARCHAR(32) NOT NULL DEFAULT ''",
                ),
                (
                    "SELECT ea_step_done FROM demands LIMIT 1",
                    "ALTER TABLE demands ADD COLUMN ea_step_done INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE demands ADD COLUMN ea_step_done TINYINT(1) NOT NULL DEFAULT 0",
                ),
                (
                    "SELECT ea_step_history_json FROM demands LIMIT 1",
                    "ALTER TABLE demands ADD COLUMN ea_step_history_json TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE demands ADD COLUMN ea_step_history_json TEXT",
                ),
            )
            if not is_sq:
                # The old TEXT column could not hold full synced fields. Keep the existing ALTER diagnosis.
                cur.execute("SELECT DATA_TYPE FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() "
                            "AND TABLE_NAME='demand_sn_snapshots' AND COLUMN_NAME='extra_fields_json'")
                if str((cur.fetchone() or [""])[0]).lower() == "text":
                    try:
                        cur.execute("ALTER TABLE demand_sn_snapshots MODIFY COLUMN extra_fields_json LONGTEXT")
                    except Exception as exc:
                        if _is_alter_denied(exc):
                            user, host = _extract_db_user_host(conn, exc)
                            raise PermissionError(alter_grant_error(db_user or user, db_name, host, table="demand_sn_snapshots"))
                        raise
            for probe_sql, sq_alter, my_alter in migrations:
                try:
                    cur.execute(probe_sql)
                    cur.fetchall()
                except Exception:
                    alter_sql = sq_alter if is_sq else my_alter
                    try:
                        cur.execute(alter_sql)
                    except Exception as alt_exc:
                        if _is_alter_denied(alt_exc):
                            u_name, u_host = _extract_db_user_host(conn, alt_exc)
                            if str(db_user or "").strip():
                                u_name = str(db_user).strip()
                            try:
                                cur.execute("SELECT CURRENT_USER()")
                                acct = str((cur.fetchone() or [""])[0] or "")
                                if "@" in acct:
                                    u_name, u_host = acct.rsplit("@", 1)
                            except Exception:
                                pass
                            m_tbl = re.match(r"^\s*ALTER\s+TABLE\s+([A-Za-z0-9_]+)\b", alter_sql, re.IGNORECASE)
                            tbl_name = m_tbl.group(1) if m_tbl else "demands"
                            raise PermissionError(alter_grant_error(u_name, db_name, u_host, table=tbl_name))
                        raise
            conn.commit()

        now = read_at or _utc_now()
        dt = datetime.datetime.strptime(now[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
        iv = max(1, int(interval_minutes or 15))
        next_at = (dt + datetime.timedelta(minutes=iv)).strftime("%Y-%m-%dT%H:%M:%SZ")

        demands_missing = False
        try:
            cur.execute("SELECT number, created_by FROM demands ORDER BY number ASC")
            known_rows = cur.fetchall() or ()
        except Exception as exc:
            if check_mode and _is_missing_table_err(exc):
                if not import_on:
                    return {
                        "known": 0,
                        "synced": 0,
                        "imported": 0,
                        "left_filter": [],
                        "import_label": "",
                        "import_truncated": False,
                        "changed_demands": 0,
                        "diffs": [],
                        "attachments_downloaded": 0,
                        "attachments_metadata_only": 0,
                        "attachments_removed": 0,
                        "attachment_note": "",
                        "read_at": now,
                        "next_read_at": next_at,
                    }
                demands_missing = True
                known_rows = ()
            else:
                raise

        known_map = {r[0]: (r[1] or "") for r in known_rows}
        known = [r[0] for r in known_rows]

        newly_imported = set()
        left_filter = []
        import_truncated = False
        changed_count = 0

        if import_on:
            imported_records, import_truncated = fetch_demands_by_query(
                clean_url, username, password, sysparm_import,
                sn_table=sn_table, validate_certs=validate_certs,
                ca_path=ca_path, timeout=timeout, batch_size=batch_size,
                import_max=import_max, extra_fields=norm_extra, **people,
            )
            imported_by_num = {r["number"]: r for r in imported_records}

            for rec in imported_records:
                num = rec["number"]
                if num in known_map:
                    continue
                if not check_mode:
                    stage_history = json.dumps(
                        {"Intake": {"by": IMPORT_ACTOR, "at": now}},
                        ensure_ascii=False,
                    )
                    try:
                        cur.execute(
                            _q(
                                "INSERT INTO demands (number, title, stage, priority, ea_lead, next_step, "
                                "next_step_date, tags_json, stage_history_json, ea_step, ea_step_done, "
                                "ea_step_history_json, created_by, created_at, updated_by, updated_at, version) "
                                "VALUES (%s, %s, 'Intake', 'Medium', '', '', '', '[]', %s, '', 0, '{}', %s, %s, %s, %s, 1)",
                                is_sq,
                            ),
                            (num, rec["short_description"], stage_history, IMPORT_ACTOR, now, IMPORT_ACTOR, now),
                        )
                    except Exception as ins_exc:
                        if _is_unique_err(ins_exc):
                            known_map[num] = ""
                            continue
                        raise
                    cur.execute(
                        _q(
                            "INSERT INTO demand_activity (demand_number, created_at, actor, kind, summary, details_json) "
                            "VALUES (%s, %s, %s, %s, %s, %s)",
                            is_sq,
                        ),
                        (
                            num, now, IMPORT_ACTOR, "sn_import",
                            "imported from ServiceNow",
                            json.dumps(
                                {
                                    "assignment_group": rec["assignment_group"],
                                    "state": rec["state"],
                                    "sys_id": rec["sys_id"],
                                    "import_label": import_label,
                                },
                                ensure_ascii=False,
                            ),
                        ),
                    )
                newly_imported.add(num)
                known_map[num] = IMPORT_ACTOR

            remaining_known = [n for n in known if n not in imported_by_num]
            extra_records = (
                fetch_demands_readonly(
                    clean_url, username, password, remaining_known,
                    sn_table=sn_table, validate_certs=validate_certs,
                    ca_path=ca_path, timeout=timeout, batch_size=batch_size,
                    extra_fields=norm_extra, **people,
                )
                if remaining_known
                else []
            )
            records = list(imported_records) + [r for r in extra_records if r["number"] not in imported_by_num]

            if not import_truncated and not demands_missing:
                activity_missing = False
                for num in remaining_known:
                    if known_map.get(num) != IMPORT_ACTOR:
                        continue
                    already_logged = False
                    if not activity_missing:
                        try:
                            cur.execute(
                                _q(
                                    "SELECT 1 FROM demand_activity WHERE demand_number = %s AND kind = 'sn_import_left' LIMIT 1",
                                    is_sq,
                                ),
                                (num,),
                            )
                            already_logged = cur.fetchone() is not None
                        except Exception as exc:
                            if check_mode and _is_missing_table_err(exc):
                                activity_missing = True
                            else:
                                raise
                    if not already_logged:
                        left_filter.append(num)
                        changed_count += 1
                        if not check_mode:
                            cur.execute(
                                _q(
                                    "INSERT INTO demand_activity (demand_number, created_at, actor, kind, summary, details_json) "
                                    "VALUES (%s, %s, %s, %s, %s, %s)",
                                    is_sq,
                                ),
                                (
                                    num, now, IMPORT_ACTOR, "sn_import_left",
                                    "no longer in the import filter",
                                    json.dumps({"import_label": import_label}, ensure_ascii=False),
                                ),
                            )
        else:
            records = fetch_demands_readonly(
                clean_url, username, password, known,
                sn_table=sn_table, validate_certs=validate_certs,
                ca_path=ca_path, timeout=timeout, batch_size=batch_size,
                extra_fields=norm_extra, **people,
            )

        synced = 0
        diffs_out = []
        snapshots_missing = False
        has_extra_col = True
        has_desc_col = True
        att_downloaded_total = 0
        att_meta_total = 0
        att_removed_total = 0
        att_forbidden = False
        att_note = ""
        tbl_clean = re.sub(r"[^A-Za-z0-9_]", "", str(sn_table or "dmn_demand")) or "dmn_demand"
        att_opener = _make_opener(validate_certs, ca_path) if sync_attachments else None
        att_auth_hdr = (
            "Basic " + base64.b64encode(("%s:%s" % (username, password)).encode("utf-8")).decode("ascii")
            if sync_attachments
            else ""
        )

        for rec in records:
            num = rec["number"]
            prev = None
            prev_extra_raw = ""
            prev_desc = ""
            if not snapshots_missing:
                try:
                    if has_extra_col and has_desc_col:
                        cur.execute(
                            _q(
                                "SELECT short_description, state, requested_by, portfolio, business_unit, "
                                "opened_at, due_date, assignment_group, sys_id, sys_updated_on, "
                                "last_diff_summary, last_diff_at, extra_fields_json, description "
                                "FROM demand_sn_snapshots WHERE demand_number = %s",
                                is_sq,
                            ),
                            (num,),
                        )
                        prev = cur.fetchone()
                        if prev is not None:
                            prev_extra_raw = prev[12] or ""
                            prev_desc = prev[13] or ""
                    elif has_extra_col:
                        cur.execute(
                            _q(
                                "SELECT short_description, state, requested_by, portfolio, business_unit, "
                                "opened_at, due_date, assignment_group, sys_id, sys_updated_on, "
                                "last_diff_summary, last_diff_at, extra_fields_json "
                                "FROM demand_sn_snapshots WHERE demand_number = %s",
                                is_sq,
                            ),
                            (num,),
                        )
                        prev = cur.fetchone()
                        if prev is not None:
                            prev_extra_raw = prev[12] or ""
                    else:
                        cur.execute(
                            _q(
                                "SELECT short_description, state, requested_by, portfolio, business_unit, "
                                "opened_at, due_date, assignment_group, sys_id, sys_updated_on, "
                                "last_diff_summary, last_diff_at "
                                "FROM demand_sn_snapshots WHERE demand_number = %s",
                                is_sq,
                            ),
                            (num,),
                        )
                        prev = cur.fetchone()
                except Exception as exc:
                    err_low = str(exc).lower()
                    if check_mode and _is_missing_table_err(exc):
                        snapshots_missing = True
                        prev = None
                    elif check_mode and ("extra_fields_json" in err_low or "description" in err_low):
                        if "extra_fields_json" in err_low:
                            has_extra_col = False
                        if "description" in err_low:
                            has_desc_col = False
                        cur.execute(
                            _q(
                                "SELECT short_description, state, requested_by, portfolio, business_unit, "
                                "opened_at, due_date, assignment_group, sys_id, sys_updated_on, "
                                "last_diff_summary, last_diff_at "
                                "FROM demand_sn_snapshots WHERE demand_number = %s",
                                is_sq,
                            ),
                            (num,),
                        )
                        prev = cur.fetchone()
                    else:
                        raise
            diff_summary = prev[10] if prev else ""
            diff_at = prev[11] if prev else ""
            diffs = {}
            rec_changed = False
            rec_extra = rec.get("extra_fields") or []
            # Keep metadata separate from visible extra fields and their activity diffs.
            metadata = [{"sn_ea_lead": rec["sn_ea_lead"]}] if rec.get("sn_ea_lead") else []
            rec_extra_json = json.dumps(metadata + rec_extra, ensure_ascii=False)

            if prev is not None:
                prev_map = {
                    "short_description": prev[0] or "",
                    "description": prev_desc,
                    "state": prev[1] or "",
                    "requested_by": prev[2] or "",
                    "portfolio": prev[3] or "",
                    "business_unit": prev[4] or "",
                    "opened_at": prev[5] or "",
                    "due_date": prev[6] or "",
                    "assignment_group": prev[7] or "",
                }
                parts = []
                for field_key, label in SN_DIFF_LABELS:
                    old_fv = prev_map.get(field_key, "")
                    new_fv = rec[field_key]
                    if old_fv != new_fv:
                        if field_key == "description":
                            diffs[field_key] = {"old": old_fv[:1000], "new": new_fv[:1000]}
                            parts.append("%s: %s to %s" % (
                                label, _clip_diff_val(old_fv, 200) or "(empty)", _clip_diff_val(new_fv, 200) or "(empty)"
                            ))
                        else:
                            diffs[field_key] = {"old": old_fv, "new": new_fv}
                            parts.append("%s: %s to %s" % (
                                label, old_fv or "(empty)", new_fv or "(empty)"
                            ))
                prev_extra_map = {
                    str(x.get("field") or ""): str(x.get("value") or "")
                    for x in _parse_extra_json(prev_extra_raw)
                    if isinstance(x, dict) and x.get("field")
                }
                for ef in rec_extra:
                    fk = ef["field"]
                    lbl = ef["label"]
                    new_v = ef["value"]
                    old_v = prev_extra_map.get(fk, "")
                    if old_v != new_v:
                        diffs[fk] = {"old": old_v[:500], "new": new_v[:500]}
                        parts.append("%s: %s to %s" % (lbl, old_v[:200] or "(empty)", new_v[:200] or "(empty)"))
                if parts:
                    diff_summary = ("ServiceNow changed " + "; ".join(parts))[:1000]
                    diff_at = now
                    changed_count += 1
                    rec_changed = True
                    diffs_out.append({"number": num, "summary": diff_summary})
                    if not check_mode:
                        cur.execute(
                            _q(
                                "INSERT INTO demand_activity (demand_number, created_at, actor, kind, summary, details_json) "
                                "VALUES (%s, %s, %s, %s, %s, %s)",
                                is_sq,
                            ),
                            (num, now, "servicenow-sync", "sn_sync", diff_summary, json.dumps(diffs, ensure_ascii=False)),
                        )
            else:
                changed_count += 1
                if not check_mode and num not in newly_imported:
                    cur.execute(
                        _q(
                            "INSERT INTO demand_activity (demand_number, created_at, actor, kind, summary, details_json) "
                            "VALUES (%s, %s, %s, %s, %s, %s)",
                            is_sq,
                        ),
                        (
                            num, now, "servicenow-sync", "sn_sync",
                            "ServiceNow initial read (state: %s)" % (rec["state"] or "unknown"),
                            json.dumps({"state": rec["state"], "sys_id": rec["sys_id"]}, ensure_ascii=False),
                        ),
                    )

            if not check_mode:
                if prev is not None:
                    cur.execute(
                        _q(
                            "UPDATE demand_sn_snapshots SET short_description=%s, description=%s, state=%s, requested_by=%s, "
                            "portfolio=%s, business_unit=%s, opened_at=%s, due_date=%s, assignment_group=%s, "
                            "sys_id=%s, sys_updated_on=%s, read_at=%s, sn_url=%s, last_diff_summary=%s, last_diff_at=%s, "
                            "extra_fields_json=%s "
                            "WHERE demand_number=%s",
                            is_sq,
                        ),
                        (
                            rec["short_description"], rec["description"], rec["state"], rec["requested_by"],
                            rec["portfolio"], rec["business_unit"], rec["opened_at"],
                            rec["due_date"], rec["assignment_group"], rec["sys_id"],
                            rec["sys_updated_on"], now, clean_url, diff_summary, diff_at, rec_extra_json, num,
                        ),
                    )
                else:
                    cur.execute(
                        _q(
                            "INSERT INTO demand_sn_snapshots "
                            "(demand_number, short_description, description, state, requested_by, portfolio, business_unit, "
                            "opened_at, due_date, assignment_group, sys_id, sys_updated_on, read_at, sn_url, "
                            "last_diff_summary, last_diff_at, extra_fields_json) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                            is_sq,
                        ),
                        (
                            num, rec["short_description"], rec["description"], rec["state"], rec["requested_by"],
                            rec["portfolio"], rec["business_unit"], rec["opened_at"],
                            rec["due_date"], rec["assignment_group"], rec["sys_id"],
                            rec["sys_updated_on"], now, clean_url, diff_summary, diff_at, rec_extra_json,
                        ),
                    )

            if sync_attachments and not att_forbidden and rec.get("sys_id"):
                dl_n, meta_n, rem_n, forb = _sync_demand_attachments(
                    cur, is_sq, att_opener, clean_url, tbl_clean, att_auth_hdr, timeout,
                    num, rec["sys_id"], now, check_mode=check_mode,
                )
                att_downloaded_total += dl_n
                att_meta_total += meta_n
                att_removed_total += rem_n
                if dl_n or meta_n or rem_n:
                    changed_count += 1
                if forb:
                    att_forbidden = True
                    att_note = SN_ATT_403_NOTE

            synced += 1

        if not check_mode:
            cur.execute("SELECT id FROM demand_sync_meta WHERE id = 1")
            if cur.fetchone():
                cur.execute(
                    _q(
                        "UPDATE demand_sync_meta SET last_read_at=%s, next_read_at=%s, sn_url=%s, "
                        "interval_minutes=%s, last_count=%s, last_error='', import_label=%s WHERE id = 1",
                        is_sq,
                    ),
                    (now, next_at, clean_url, iv, synced, import_label),
                )
            else:
                cur.execute(
                    _q(
                        "INSERT INTO demand_sync_meta "
                        "(id, last_read_at, next_read_at, sn_url, interval_minutes, last_count, last_error, import_label) "
                        "VALUES (1, %s, %s, %s, %s, %s, '', %s)",
                        is_sq,
                    ),
                    (now, next_at, clean_url, iv, synced, import_label),
                )
            conn.commit()

        return {
            "known": len(known),
            "synced": synced,
            "imported": len(newly_imported),
            "left_filter": left_filter,
            "import_label": import_label,
            "import_truncated": import_truncated,
            "changed_demands": changed_count,
            "diffs": diffs_out,
            "attachments_downloaded": att_downloaded_total,
            "attachments_metadata_only": att_meta_total,
            "attachments_removed": att_removed_total,
            "attachment_note": att_note,
            "read_at": now,
            "next_read_at": next_at,
        }
    finally:
        try:
            cur.close()
        except Exception:
            pass


def main():
    args = dict(
        sn_url=dict(type="str", required=True),
        sn_username=dict(type="str", required=True),
        sn_password=dict(type="str", required=True, no_log=True),
        sn_table=dict(type="str", default="dmn_demand"),
        validate_certs=dict(type="bool", default=True),
        ca_path=dict(type="str", default=""),
        timeout=dict(type="int", default=30),
        batch_size=dict(type="int", default=50),
        interval_minutes=dict(type="int", default=15),
        import_groups=dict(type="list", elements="str", default=[]),
        import_query=dict(type="str", default=""),
        import_states=dict(type="list", elements="str", default=[]),
        import_max=dict(type="int", default=500),
        requested_by_fields=dict(type="list", elements="str", default=None),
        ea_lead_field=dict(type="str", default=None),
        extra_fields=dict(type="list", elements="dict", default=None),
        sync_attachments=dict(type="bool", default=True),
        host=dict(type="str", default=""),
        port=dict(type="int", default=3309),
        database=dict(type="str", default="site_reports"),
        user=dict(type="str", default=""),
        password=dict(type="str", default="", no_log=True),
        tls=dict(type="bool", default=False),
        ca_file=dict(type="str", default=""),
        connect_timeout=dict(type="int", default=10),
        sqlite_path=dict(type="str", default=""),
    )
    module = AnsibleModule(argument_spec=args, supports_check_mode=True)
    p = module.params
    conn = None
    try:
        if p["sqlite_path"]:
            import sqlite3
            conn = sqlite3.connect(p["sqlite_path"])
        else:
            if report_db is None or not report_db.HAS_PYMYSQL:
                module.fail_json(msg=getattr(report_db, "NO_PYMYSQL", "PyMySQL is required."))
            if not p["host"] or not p["user"]:
                module.fail_json(msg="Attach the Report database credential (REPORT_DB_HOST, REPORT_DB_USER, REPORT_DB_PASSWORD).")
            conn, _tls = report_db.connect(p)
        res = sync_demands(
            conn,
            sn_url=p["sn_url"],
            username=p["sn_username"],
            password=p["sn_password"],
            sn_table=p["sn_table"],
            validate_certs=p["validate_certs"],
            ca_path=p["ca_path"],
            timeout=p["timeout"],
            batch_size=p["batch_size"],
            interval_minutes=p["interval_minutes"],
            check_mode=module.check_mode,
            import_groups=p["import_groups"],
            import_query=p["import_query"],
            import_states=p["import_states"],
            import_max=p["import_max"],
            requested_by_fields=p["requested_by_fields"],
            ea_lead_field=p["ea_lead_field"],
            extra_fields=p["extra_fields"],
            sync_attachments=p["sync_attachments"],
            db_user=p["user"],
            db_name=p["database"],
        )
    except PermissionError as exc:
        module.fail_json(msg=str(exc))
    except Exception as exc:
        msg = report_db.explain(exc, p) if (report_db is not None and p.get("host")) else str(exc)
        module.fail_json(msg=msg)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    module.exit_json(changed=bool(res["changed_demands"] > 0 and not module.check_mode), **res)


if __name__ == "__main__":
    main()
