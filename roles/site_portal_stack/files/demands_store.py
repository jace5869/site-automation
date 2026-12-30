# -*- coding: utf-8 -*-
"""1.167.0: Demands tracker model, MySQL/SQLite report-DB store, and stdlib .docx TAP extractor.

Self-contained module (standard library only; PyMySQL is used through the portal's report DB connector).
Immutable audit log: demand_activity only ever receives INSERT and SELECT statements.
"""
import base64
import datetime
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
import xml.parsers.expat as expat
import zipfile

try:
    import sqlite3
except ImportError:
    sqlite3 = None

_log = logging.getLogger(__name__)

VERSION = "1.168.0"

REVIEW_FAILURE_KEYS = ("code", "exception", "answer_length", "limit_passed")

STAGES = (
    "Intake",
    "First look",
    "TAP drafting",
    "TAP review",
    "Presented",
    "Funded",
    "Closed",
)

EA_STEPS = (
    "First look",
    "TAP drafting",
    "TAP review",
    "Presented",
)

DEFAULT_SN_STATES = (
    "Draft",
    "Submitted",
    "Screening",
    "Qualified",
    "Approved",
    "Completed",
)

DEFAULT_SN_EA_STATES = (
    "Screening",
    "Qualified",
)

STAGE_VIEWS = (
    "servicenow_with_ea_steps",
    "servicenow_only",
    "both",
)

PRIORITIES = ("Low", "Medium", "High")

ARTIFACT_LABELS = ("TAP", "Business case", "Quote", "Diagram", "Other")  # 1.179.0: Business case replaces Email

CARD_CN_RE = re.compile(
    r"^([A-Za-z][A-Za-z'-]*)\.([A-Za-z][A-Za-z'-]*)(?:\.[A-Za-z][A-Za-z'-]*)?\.([0-9]{6,20})$",
    re.ASCII,
)

DEMAND_NUMBER_RE = re.compile(r"^DMNDN[0-9]{7}$", re.IGNORECASE | re.ASCII)
TAP_FILENAME_NUM_RE = re.compile(r"^(DMNDN[0-9]{7})(?:$|[^0-9A-Za-z])", re.IGNORECASE | re.ASCII)

MAX_TAP_BYTES = 20 * 1024 * 1024                # 20 MB uploaded .docx limit
MAX_DOCX_UNCOMPRESSED = 64 * 1024 * 1024        # 64 MB zip-bomb guard
MAX_DOCX_MEMBER = 32 * 1024 * 1024              # 32 MB single XML member limit
MAX_DOCX_ENTRIES = 500
MAX_DOCX_RATIO = 100                            # reject >100x compression ratio when >1 MB uncompressed
MAX_DOCX_PARAGRAPHS = 4000
MAX_DOCX_TABLES = 200

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024         # 10 MB per attachment
MAX_DEMAND_ATTACHMENTS_BYTES = 50 * 1024 * 1024 # 50 MB total attachments per demand
ALLOWED_ATTACHMENT_EXTS = (
    ".docx", ".pdf", ".xlsx", ".pptx", ".txt", ".csv", ".tsv",
    ".png", ".jpg", ".jpeg", ".svg", ".eml", ".msg",
    ".vsd", ".vsdx", ".drawio", ".json", ".md", ".zip",
)

MAX_TITLE_LEN = 500
MAX_NEXT_STEP_LEN = 500
MAX_MESSAGE_LEN = 8000
MAX_DECISION_LEN = 4000
MAX_NOTE_LEN = 500
MAX_TAGS = 20
MAX_TAG_LEN = 40

SN_FIELDS = (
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

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

MYSQL_TABLE_OPTS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"


def act_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


PUBLISH_GRANT = "SA-SNPUB-05: grant SELECT, INSERT, UPDATE, CREATE on site_reports.demand_publish"
PUBLISH_SYNC = "Sync this demand from ServiceNow before publishing. The snapshot has no sys_id."
PUBLISH_CHANGED = "ServiceNow record changed - reopen Publish"
PUBLISH_RETRY = "Publish database temporarily unavailable. Check Jobs and ServiceNow before trying again."


class PublishConflict(ValueError):
    pass


def publish_preview(doc, mapping, states):
    demand = doc["demand"]
    stage, step = demand["stage"], demand["ea_step"]
    key = stage + "/" + step if step and stage + "/" + step in mapping else stage
    value = mapping.get(key)
    target = str(value).strip() if type(value) in (str, int) else ""
    current = demand["sn_state"]
    behind = target in states and current in states and states.index(target) < states.index(current)
    originals = {}
    for a in doc["attachments"]:
        if a["source"] == "servicenow" and not a["sn_removed"]:
            originals.setdefault(a["file_name"], []).append(a["sn_sys_id"])
    old_ids = {name: ids[0] for name, ids in originals.items() if len(ids) == 1}
    return dict(stage=key, state_from=current, target=target, behind=behind,
                state_to=target if not behind and target != current else "", sn_attachment_names=list(originals),
                old_ids=old_ids, sn_sys_id=((doc.get("sn_snapshot") or {}).get("sys_id") or "").strip())


def publish_request(doc, preview, body):
    if body.get("sys_id", "") != preview["sn_sys_id"]:
        raise PublishConflict(PUBLISH_CHANGED)
    if not preview["sn_sys_id"]:
        raise ValueError(PUBLISH_SYNC)
    note, send, picks = body.get("note", ""), body.get("send_state", False), body.get("attachments", [])
    if not isinstance(note, str) or len(note) > 4000:
        raise ValueError("Enter a work note of at most 4000 characters.")
    if not isinstance(send, bool) or not isinstance(picks, list):
        raise ValueError("Choose a state checkbox and a list of attachments.")
    target = preview["state_to"] if send else ""
    if send and (body.get("expected_state", target) != target or body.get("state_from") != preview["state_from"]):
        raise PublishConflict("The ServiceNow state or mapping changed. Reopen Publish.")
    files = {a["id"]: a for a in doc["attachments"] if a["source"] == "portal" and a["has_bytes"]}
    items, names = [], set()
    for pick in picks:
        aid = pick.get("id") if isinstance(pick, dict) else None
        a = files.get(aid) if type(aid) is int else None
        if not a or a["file_name"] in names:
            raise ValueError("Choose one portal attachment per file name on this demand.")
        name = a["file_name"]
        mode = "replace" if name in preview["sn_attachment_names"] else "add"
        old_id = preview["old_ids"].get(name)
        if pick.get("mode") != mode or (mode == "replace" and (not old_id or pick.get("old_id") != old_id)):
            raise PublishConflict("ServiceNow files changed - reopen Publish")
        names.add(name)
        item = dict(id=aid, name=name, mode=mode)
        if mode == "replace":
            item["old_id"] = old_id
        items.append(item)
    if not note.strip() and not target and not items:
        raise ValueError("Select something to publish.")
    return dict(number=doc["demand"]["number"], sn_sys_id=preview["sn_sys_id"], note=note if note.strip() else "",
                state_from=preview["state_from"], state_to=target, items=items, resend=body.get("resend") is True)


# Created by the EE only. The portal login has SELECT on this table.
TEXT_DDL = """CREATE TABLE IF NOT EXISTS demand_attachment_text (
    attachment_id INT PRIMARY KEY, sha256 VARCHAR(64) NOT NULL,
    demand_number VARCHAR(32) NOT NULL, file_name VARCHAR(255) NOT NULL,
    status VARCHAR(16) NOT NULL, chars INT NOT NULL, text MEDIUMTEXT NOT NULL,
    note TEXT NOT NULL, read_at VARCHAR(32) NOT NULL,
    UNIQUE (demand_number, attachment_id)
) """
PDF_MISSING = "PDF reader missing in the EE"
TEXT_JOIN = """ FROM demand_attachments a LEFT JOIN demand_attachment_text t
    ON t.attachment_id=a.id AND t.demand_number=a.demand_number AND t.sha256=a.sha256
    AND t.file_name=a.file_name AND (a.sha256<>'' OR a.sn_note='' OR t.note=a.sn_note) """
TEXT_PENDING = "(t.attachment_id IS NULL OR (t.note=%s AND %s=1))"


def demand_tables(sqlite):
    key = "INTEGER PRIMARY KEY AUTOINCREMENT" if sqlite else "BIGINT AUTO_INCREMENT PRIMARY KEY"
    opts = "" if sqlite else MYSQL_TABLE_OPTS
    return (
        """CREATE TABLE IF NOT EXISTS demand_publish (
            id %s, demand_number VARCHAR(32) NOT NULL, requested_by VARCHAR(255) NOT NULL,
            sn_sys_id VARCHAR(64) NOT NULL DEFAULT '', requested_at VARCHAR(32) NOT NULL, note TEXT NOT NULL, state_from TEXT, state_to TEXT,
            items LONGTEXT NOT NULL, status VARCHAR(16) NOT NULL, job_id BIGINT, result LONGTEXT,
            finished_at VARCHAR(32), UNIQUE (demand_number, id)
        ) %s""" % (key, opts),
        """CREATE TABLE IF NOT EXISTS demand_act_reviews (
            id %s, demand_number VARCHAR(32) NOT NULL, created_at VARCHAR(32) NOT NULL,
            job_id BIGINT NOT NULL, model VARCHAR(255), input_hash VARCHAR(64) NOT NULL,
            sources_json LONGTEXT NOT NULL, status VARCHAR(16) NOT NULL, error TEXT,
            summary LONGTEXT, fields_json LONGTEXT, gaps_json LONGTEXT, risks_json LONGTEXT,
            UNIQUE (demand_number, id)
        ) %s""" % (key, opts),
        """CREATE TABLE IF NOT EXISTS demand_act_decisions (
            demand_number VARCHAR(32) NOT NULL, review_id BIGINT NOT NULL, field VARCHAR(255) NOT NULL,
            decision VARCHAR(16) NOT NULL, value LONGTEXT NOT NULL, by_cn VARCHAR(255) NOT NULL,
            at VARCHAR(32) NOT NULL, PRIMARY KEY (review_id, field)
        ) %s""" % opts,
    )


MYSQL_DDL = demand_tables(False) + (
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
        version INT NOT NULL DEFAULT 1,
        KEY idx_demands_stage (stage),
        KEY idx_demands_lead (ea_lead),
        KEY idx_demands_updated (updated_at)
    ) """ + MYSQL_TABLE_OPTS,
    """CREATE TABLE IF NOT EXISTS demand_tap_revisions (
        id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        demand_number VARCHAR(32) NOT NULL,
        rev INT NOT NULL,
        file_name VARCHAR(255) NOT NULL,
        uploaded_by VARCHAR(255) NOT NULL,
        uploaded_at VARCHAR(32) NOT NULL,
        note VARCHAR(500) NOT NULL DEFAULT '',
        size_bytes INT NOT NULL,
        sha256 VARCHAR(64) NOT NULL,
        docx_bytes LONGBLOB NOT NULL,
        extracted_json LONGTEXT NOT NULL,
        UNIQUE KEY uq_demand_tap_rev (demand_number, rev),
        KEY idx_demand_tap_num (demand_number)
    ) """ + MYSQL_TABLE_OPTS,
    """CREATE TABLE IF NOT EXISTS demand_messages (
        id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        demand_number VARCHAR(32) NOT NULL,
        parent_id INT NULL,
        author VARCHAR(255) NOT NULL,
        created_at VARCHAR(32) NOT NULL,
        body TEXT NOT NULL,
        edited_at VARCHAR(32) NOT NULL DEFAULT '',
        mentions_json TEXT NOT NULL,
        KEY idx_demand_msg_num (demand_number),
        KEY idx_demand_msg_parent (parent_id)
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
    """CREATE TABLE IF NOT EXISTS demand_decisions (
        id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        demand_number VARCHAR(32) NOT NULL,
        body TEXT NOT NULL,
        decided_by VARCHAR(255) NOT NULL,
        decided_at VARCHAR(32) NOT NULL,
        source_message_id INT NULL,
        KEY idx_demand_dec_num (demand_number)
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
    """CREATE TABLE IF NOT EXISTS demand_user_reads (
        demand_number VARCHAR(32) NOT NULL,
        user_cn VARCHAR(255) NOT NULL,
        last_read_at VARCHAR(32) NOT NULL DEFAULT '',
        last_read_message_id INT NOT NULL DEFAULT 0,
        PRIMARY KEY (demand_number, user_cn),
        KEY idx_demand_reads_user (user_cn)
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

SQLITE_DDL = demand_tables(True) + (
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
    "CREATE INDEX IF NOT EXISTS idx_demands_stage ON demands (stage)",
    "CREATE INDEX IF NOT EXISTS idx_demands_lead ON demands (ea_lead)",
    """CREATE TABLE IF NOT EXISTS demand_tap_revisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        demand_number TEXT NOT NULL,
        rev INTEGER NOT NULL,
        file_name TEXT NOT NULL,
        uploaded_by TEXT NOT NULL,
        uploaded_at TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        size_bytes INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        docx_bytes BLOB NOT NULL,
        extracted_json TEXT NOT NULL,
        UNIQUE (demand_number, rev)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_demand_tap_num ON demand_tap_revisions (demand_number)",
    """CREATE TABLE IF NOT EXISTS demand_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        demand_number TEXT NOT NULL,
        parent_id INTEGER NULL,
        author TEXT NOT NULL,
        created_at TEXT NOT NULL,
        body TEXT NOT NULL,
        edited_at TEXT NOT NULL DEFAULT '',
        mentions_json TEXT NOT NULL DEFAULT '[]'
    )""",
    "CREATE INDEX IF NOT EXISTS idx_demand_msg_num ON demand_messages (demand_number)",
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
    "CREATE INDEX IF NOT EXISTS idx_demand_att_num ON demand_attachments (demand_number)",
    "CREATE INDEX IF NOT EXISTS idx_demand_att_msg ON demand_attachments (message_id)",
    """CREATE TABLE IF NOT EXISTS demand_decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        demand_number TEXT NOT NULL,
        body TEXT NOT NULL,
        decided_by TEXT NOT NULL,
        decided_at TEXT NOT NULL,
        source_message_id INTEGER NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_demand_dec_num ON demand_decisions (demand_number)",
    """CREATE TABLE IF NOT EXISTS demand_activity (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        demand_number TEXT NOT NULL,
        created_at TEXT NOT NULL,
        actor TEXT NOT NULL,
        kind TEXT NOT NULL,
        summary TEXT NOT NULL,
        details_json TEXT NOT NULL DEFAULT '{}'
    )""",
    "CREATE INDEX IF NOT EXISTS idx_demand_act_num ON demand_activity (demand_number)",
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
    """CREATE TABLE IF NOT EXISTS demand_user_reads (
        demand_number TEXT NOT NULL,
        user_cn TEXT NOT NULL,
        last_read_at TEXT NOT NULL DEFAULT '',
        last_read_message_id INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (demand_number, user_cn)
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


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _clean_text(val, max_len):
    return str(val or "").replace("\r\n", "\n").replace("\r", "\n").strip()[:max_len]


def _clean_single_line(val, max_len):
    return re.sub(r"\s+", " ", str(val or "")).strip()[:max_len]


def normalize_demand_number(raw):
    s = str(raw or "").strip().upper()
    if not DEMAND_NUMBER_RE.match(s):
        return ""
    return s


def parse_demand_number_from_filename(filename):
    base = os.path.basename(str(filename or "").strip())
    m = TAP_FILENAME_NUM_RE.match(base)
    if not m:
        return ""
    return m.group(1).upper()


def safe_filename(filename, fallback="file.bin"):
    base = os.path.basename(str(filename or "").strip().replace("\\", "/"))
    base = re.sub(r"[\x00-\x1f\x7f\"'<>|:*?]+", "_", base).strip(" .")
    if not base:
        base = fallback
    if len(base) > 200:
        stem, ext = os.path.splitext(base)
        base = stem[: 200 - len(ext)] + ext
    return base


def content_disposition_attachment(filename, fallback="download.bin"):
    """Build RFC 6266 Content-Disposition header with ASCII fallback and UTF-8 filename*."""
    clean = safe_filename(filename, fallback=fallback)
    ascii_fb = "".join(c if 0x20 <= ord(c) < 0x7F and c not in '"\\;' else "_" for c in clean).strip(" .")
    if not ascii_fb:
        ascii_fb = fallback
    utf8_enc = urllib.parse.quote(clean, safe="")
    return 'attachment; filename="%s"; filename*=UTF-8\'\'%s' % (ascii_fb, utf8_enc)


def normalize_stage(raw):
    s = str(raw or "").strip()
    for st in STAGES:
        if s.lower() == st.lower():
            return st
    return ""


def normalize_ea_step(raw):
    s = str(raw or "").strip()
    if not s:
        return ""
    for st in EA_STEPS:
        if s.lower() == st.lower():
            return st
    return None


def normalize_stage_view(raw):
    s = str(raw or "").strip().lower()
    if s in STAGE_VIEWS:
        return s
    return STAGE_VIEWS[0]


def normalize_sn_states(raw):
    if not isinstance(raw, (list, tuple)):
        return list(DEFAULT_SN_STATES)
    out = []
    seen = set()
    for item in raw:
        s = _clean_single_line(item, 80)
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out if out else list(DEFAULT_SN_STATES)


def normalize_sn_ea_states(raw):
    if not isinstance(raw, (list, tuple)):
        return list(DEFAULT_SN_EA_STATES)
    out = []
    seen = set()
    for item in raw:
        s = _clean_single_line(item, 80)
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out


def migrate_stage_to_ea_step(stage, stage_history=None, fallback_by="", fallback_at=""):
    """Map legacy 7-stage portal value to (ea_step, ea_step_done, ea_step_history)."""
    st = normalize_stage(stage) or "Intake"
    hist = stage_history if isinstance(stage_history, dict) else {}
    ea_hist = {}
    for step in EA_STEPS:
        entry = hist.get(step)
        if isinstance(entry, dict) and (entry.get("by") or entry.get("at")):
            ea_hist[step] = {"by": str(entry.get("by") or ""), "at": str(entry.get("at") or "")}
    if st in EA_STEPS:
        return st, 0, ea_hist
    if st in ("Funded", "Closed"):
        if "Presented" not in ea_hist:
            src = hist.get(st) if isinstance(hist.get(st), dict) else None
            if src and (src.get("by") or src.get("at")):
                ea_hist["Presented"] = {"by": str(src.get("by") or ""), "at": str(src.get("at") or "")}
            elif fallback_by or fallback_at:
                ea_hist["Presented"] = {"by": str(fallback_by or ""), "at": str(fallback_at or "")}
        return "Presented", 1, ea_hist
    return "", 0, ea_hist


def normalize_priority(raw):
    s = str(raw or "").strip()
    for pr in PRIORITIES:
        if s.lower() == pr.lower():
            return pr
    return ""


def normalize_artifact_label(raw, default="Other"):
    s = str(raw or "").strip()
    for lbl in ARTIFACT_LABELS:
        if s.lower() == lbl.lower():
            return lbl
    return default


def infer_artifact_label(filename):
    """First matching rule wins. Keep portal and standalone sync module in step."""
    stem, ext = os.path.splitext(safe_filename(filename).lower())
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


def _title_word(w):
    def _cap(part):
        if not part:
            return part
        return part[0].upper() + part[1:].lower()
    return "'".join("-".join(_cap(sub) for sub in seg.split("-")) for seg in w.split("'"))


def display_name(cn):
    """Format card CNs like LAST.FIRST.MI.1234567890 as 'First Last'; leave other names unchanged."""
    s = str(cn or "").strip()
    if not s:
        return ""
    m = CARD_CN_RE.match(s)
    if not m:
        return s
    last_name, first_name = _title_word(m.group(1)), _title_word(m.group(2))
    return "%s %s" % (first_name, last_name)


def _html_escape(s):
    return (
        str(s or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def _render_inline_markup(escaped_line):
    """Apply ONLY safe inline formatting to an already HTML-escaped line."""
    # Protect inline code spans first so formatting inside `code` is not expanded
    code_slots = []

    def _stash_code(m):
        code_slots.append("<code>%s</code>" % m.group(1))
        return "\x00CODE%d\x00" % (len(code_slots) - 1)

    s = re.sub(r"`([^`\n]+)`", _stash_code, escaped_line)

    # Links: [text](url) with strict http(s):// or mailto: allowlist only
    def _link(m):
        lbl, href = m.group(1), m.group(2).strip()
        if re.match(r"^(?:https?://|mailto:)", href, re.IGNORECASE):
            return '<a href="%s" target="_blank" rel="noopener noreferrer">%s</a>' % (href, lbl)
        return m.group(0)

    s = re.sub(r"\[([^\[\]\n]{1,200})\]\(([^()\s]{1,500})\)", _link, s)
    # Bold **text**, Underline __text__, Italic *text*
    s = re.sub(r"\*\*([^\n*][^\n]*?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"__([^\n_][^\n]*?)__", r"<u>\1</u>", s)
    s = re.sub(r"(?<!\*)\*([^\n*]+?)\*(?!\*)", r"<em>\1</em>", s)

    for idx, snippet in enumerate(code_slots):
        s = s.replace("\x00CODE%d\x00" % idx, snippet)
    return s


def render_safe_markup(raw_text):
    """Escape everything first, then apply ONLY the allowed Markdown subset. Never allows raw HTML."""
    text = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return ""
    lines = text.split("\n")
    out = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        # Fenced code block ```...```
        if line.strip().startswith("```"):
            code_lines = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(_html_escape(lines[i]))
                i += 1
            if i < n:
                i += 1
            out.append("<pre><code>%s</code></pre>" % "\n".join(code_lines))
            continue
        # Blockquote lines starting with '> ' or '>'
        if re.match(r"^>\s?", line):
            q_lines = []
            while i < n and re.match(r"^>\s?", lines[i]):
                q_lines.append(_render_inline_markup(_html_escape(re.sub(r"^>\s?", "", lines[i]))))
                i += 1
            out.append("<blockquote>%s</blockquote>" % "<br>".join(q_lines))
            continue
        # Unordered list
        if re.match(r"^[-*]\s+", line):
            items = []
            while i < n and re.match(r"^[-*]\s+", lines[i]):
                items.append("<li>%s</li>" % _render_inline_markup(_html_escape(re.sub(r"^[-*]\s+", "", lines[i]))))
                i += 1
            out.append("<ul>%s</ul>" % "".join(items))
            continue
        # Ordered list
        if re.match(r"^[0-9]+\.\s+", line):
            items = []
            while i < n and re.match(r"^[0-9]+\.\s+", lines[i]):
                items.append("<li>%s</li>" % _render_inline_markup(_html_escape(re.sub(r"^[0-9]+\.\s+", "", lines[i]))))
                i += 1
            out.append("<ol>%s</ol>" % "".join(items))
            continue
        if not line.strip():
            i += 1
            continue
        # Paragraph (consecutive non-block lines)
        p_lines = []
        while (
            i < n
            and lines[i].strip()
            and not lines[i].strip().startswith("```")
            and not re.match(r"^>\s?", lines[i])
            and not re.match(r"^[-*]\s+", lines[i])
            and not re.match(r"^[0-9]+\.\s+", lines[i])
        ):
            p_lines.append(_render_inline_markup(_html_escape(lines[i])))
            i += 1
        out.append("<p>%s</p>" % "<br>".join(p_lines))
    return "".join(out)


def normalize_date(raw):
    s = str(raw or "").strip()
    if not s:
        return ""
    if re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", s, re.ASCII):
        return s
    return ""


def normalize_tags(raw):
    if isinstance(raw, str):
        parts = [p.strip() for p in re.split(r"[,;]+", raw) if p.strip()]
    elif isinstance(raw, list):
        parts = [str(p or "").strip() for p in raw if str(p or "").strip()]
    else:
        parts = []
    out = []
    seen = set()
    for p in parts:
        t = re.sub(r"\s+", " ", p)[:MAX_TAG_LEN]
        k = t.lower()
        if t and k not in seen:
            seen.add(k)
            out.append(t)
        if len(out) >= MAX_TAGS:
            break
    return out


def resolve_mentions(body, known_users=(), explicit_mentions=None):
    """Extract @mentions from message body, resolving unambiguous CNs/display names and explicit chip CNs.

    Returns (mentions, hints). When multiple known CNs share a display name and the user typed
    '@First Last' without picking a specific CN chip, neither CN is recorded and a hint is returned:
    '<N> people named <First Last> - pick from the list'.
    """
    text = str(body or "")
    found = []
    seen = set()
    hints = []
    seen_hints = set()
    matched_tokens = set()
    explicit_dn_covered = set()

    def _add(name):
        k = name.casefold()
        if name and k not in seen:
            seen.add(k)
            found.append(name)

    def _has_at(tok):
        if not tok:
            return False
        # re-gate: a hyphen or apostrophe continues a name (@Alex Rivera-Smith is not @Alex Rivera)
        pat = re.compile(r"(?<![A-Za-z0-9_])@" + re.escape(tok) + r"(?![A-Za-z0-9_'-])", re.IGNORECASE)
        return bool(pat.search(text))

    known_set = sorted({str(x).strip() for x in (known_users or ()) if str(x).strip()})
    known_by_cf = {u.casefold(): u for u in known_set}

    dn_groups = {}
    for u in known_set:
        dn = display_name(u) or u
        dn_cf = dn.casefold()
        if dn_cf not in dn_groups:
            dn_groups[dn_cf] = (dn, [])
        dn_groups[dn_cf][1].append(u)

    # 1. Explicit CNs chosen from mention chips (data-cn) — record ONLY the chosen CN(s)
    if isinstance(explicit_mentions, (list, tuple, set)):
        for raw_cn in explicit_mentions:
            cn_key = str(raw_cn or "").strip().casefold()
            if not cn_key or cn_key not in known_by_cf:
                continue
            u = known_by_cf[cn_key]
            dn = display_name(u) or u
            if _has_at(u) or _has_at(dn):
                _add(u)
                matched_tokens.add(u.casefold())
                matched_tokens.add(dn.casefold())
                explicit_dn_covered.add(dn.casefold())

    # 2. Exact full CN mentions (e.g. @RIVERA.ALEX.M.1234567890) — always unambiguous
    cn_candidates = [u for u in known_set if (display_name(u) or u).casefold() != u.casefold()]
    cn_candidates.sort(key=len, reverse=True)
    for u in cn_candidates:
        if _has_at(u):
            _add(u)
            matched_tokens.add(u.casefold())

    # 3. Display-name mentions (@First Last) — resolve only when unambiguous
    dn_items = sorted(dn_groups.items(), key=lambda kv: len(kv[1][0]), reverse=True)
    for dn_cf, (canonical_dn, cns) in dn_items:
        if dn_cf in explicit_dn_covered or dn_cf in matched_tokens:
            continue
        if _has_at(canonical_dn):
            matched_tokens.add(dn_cf)
            if len(cns) == 1:
                _add(cns[0])
            else:
                hint = "%d people named %s - pick from the list" % (len(cns), canonical_dn)
                if hint not in seen_hints:
                    seen_hints.add(hint)
                    hints.append(hint)

    # 4. Also match '@A. Surname' or '@username' tokens not yet captured
    for m in re.finditer(r"(?<![A-Za-z0-9_])@([A-Za-z][A-Za-z0-9._'-]*(?:\s+[A-Za-z][A-Za-z0-9._'-]*)?)", text):
        cand = m.group(1).strip(".,;:!?()[]{}")
        if not cand:
            continue
        cand_cf = cand.casefold()
        if cand_cf in matched_tokens or any(mt.startswith(cand_cf + " ") for mt in matched_tokens):
            continue
        # Only keep two-word form if first word ends with '.' (e.g. 'A. Rivera')
        parts = cand.split()
        if len(parts) == 2 and not parts[0].endswith("."):
            if parts[0].casefold() in matched_tokens or any(mt.startswith(parts[0].casefold() + " ") for mt in matched_tokens):
                continue
            cand = parts[0]
            cand_cf = cand.casefold()
        if cand and not any(
            cand_cf == u.casefold()
            or u.casefold().startswith(cand_cf + " ")
            or cand_cf == display_name(u).casefold()
            or display_name(u).casefold().startswith(cand_cf + " ")
            for u in found
        ):
            _add(cand)
    return found, hints


def parse_mentions(body, known_users=(), explicit_mentions=None):
    """Extract @mentions from message body, matching known portal users (CN and display name) first."""
    found, _hints = resolve_mentions(body, known_users=known_users, explicit_mentions=explicit_mentions)
    return found


def decode_base64_file(body, max_bytes, default_name="upload.bin"):
    """Decode {filename, data_b64} JSON upload payload."""
    if not isinstance(body, dict):
        raise ValueError("Upload payload must be a JSON object.")
    fname = safe_filename(body.get("filename") or body.get("file_name") or "", fallback=default_name)
    b64 = body.get("data_b64")
    if not isinstance(b64, str) or not b64.strip():
        raise ValueError("Upload payload is missing file data.")
    # Guard before decoding: base64 expands 4/3
    if len(b64) > ((max_bytes * 4) // 3) + 1024:
        raise ValueError("File exceeds maximum allowed size (%d MB)." % (max_bytes // (1024 * 1024)))
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        raise ValueError("Invalid base64 file encoding.")
    if not raw:
        raise ValueError("Uploaded file is empty.")
    if len(raw) > max_bytes:
        raise ValueError("File exceeds maximum allowed size (%d MB)." % (max_bytes // (1024 * 1024)))
    return raw, fname


def extract_docx(raw_bytes, full=False):
    """Extract headings, paragraphs, and simple tables from a .docx using stdlib zipfile + ElementTree.

    Never executes or returns raw HTML. Enforces size, zip-bomb, XML entity, and structure limits.
    Returns dict: {"sections": [{"heading": str, "level": int, "blocks": [...]}], "summary": str, "stats": {...}}.
    """
    if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
        raise ValueError("TAP document is empty.")
    if len(raw_bytes) > MAX_TAP_BYTES:
        raise ValueError("TAP document exceeds %d MB limit." % (MAX_TAP_BYTES // (1024 * 1024)))
    if not raw_bytes[:4] == b"PK\x03\x04" and not raw_bytes[:4] == b"PK\x05\x06":
        raise ValueError("TAP document is not a valid .docx (ZIP) archive.")

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except zipfile.BadZipFile:
        raise ValueError("TAP document is corrupted or not a valid .docx archive.")

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_DOCX_ENTRIES:
            raise ValueError("TAP document contains too many archive entries (limit %d)." % MAX_DOCX_ENTRIES)
        total_uncompressed = 0
        for info in infos:
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ValueError(
                    "TAP archive member uses unsupported compression method (%s); only ZIP_STORED and ZIP_DEFLATED are allowed."
                    % info.compress_type
                )
            if info.file_size < 0 or info.file_size > MAX_DOCX_MEMBER:
                raise ValueError("TAP archive member exceeds size limit.")
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_DOCX_UNCOMPRESSED:
                raise ValueError("TAP document uncompressed size exceeds safety limit (possible zip bomb).")
            if info.file_size > 1024 * 1024 and info.compress_size > 0:
                if (info.file_size / float(info.compress_size)) > MAX_DOCX_RATIO:
                    raise ValueError("TAP document compression ratio exceeds safety limit (possible zip bomb).")

        names = set(zf.namelist())
        if "word/document.xml" not in names:
            raise ValueError("TAP archive is missing word/document.xml.")

        # Stream decompression in chunks with a hard byte cap regardless of ZIP metadata
        chunks = []
        total_read = 0
        try:
            with zf.open("word/document.xml", "r") as zfp:
                while True:
                    chunk = zfp.read(65536)
                    if not chunk:
                        break
                    total_read += len(chunk)
                    if total_read > MAX_DOCX_MEMBER:
                        raise ValueError(
                            "TAP word/document.xml exceeds size limit (%d MB)." % (MAX_DOCX_MEMBER // (1024 * 1024))
                        )
                    chunks.append(chunk)
        except ValueError:
            raise
        except Exception:
            raise ValueError("Could not read word/document.xml from TAP archive.")
        doc_xml = b"".join(chunks)

        # Reject DTD / entity declarations anywhere in the decompressed stream (XXE / billion laughs defense)
        if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", doc_xml, re.IGNORECASE):
            raise ValueError("TAP document contains disallowed XML DTD or entity declarations.")

        # Forbid any DTD / entity declarations at the expat parser level (handles UTF-8, UTF-16, and any position)
        def _forbid_dtd(*_args):
            raise ValueError("TAP document contains disallowed XML DTD or entity declarations.")

        xp = expat.ParserCreate()
        xp.StartDoctypeDeclHandler = _forbid_dtd
        xp.EntityDeclHandler = _forbid_dtd
        xp.UnparsedEntityDeclHandler = _forbid_dtd
        xp.ExternalEntityRefHandler = _forbid_dtd
        try:
            xp.Parse(doc_xml, True)
        except ValueError:
            raise
        except expat.ExpatError:
            raise ValueError("TAP word/document.xml is malformed XML.")

        try:
            root = ET.fromstring(doc_xml)
        except ET.ParseError:
            raise ValueError("TAP word/document.xml is malformed XML.")

    body = root.find(_W_NS + "body")
    if body is None:
        raise ValueError("TAP document has no body element.")

    def _para_text(p_el):
        parts = []
        for node in p_el.iter():
            tag = node.tag
            if tag == _W_NS + "p" and parts:
                parts.append(" ")
            elif tag == _W_NS + "t" and not len(node) and node.text:
                parts.append(node.text)
            elif tag == _W_NS + "tab":
                parts.append("\t")
            elif tag in (_W_NS + "br", _W_NS + "cr"):
                parts.append("\n")
        return re.sub(r"[ \t]+", " ", "".join(parts)).strip()

    def _heading_level(p_el):
        ppr = p_el.find(_W_NS + "pPr")
        if ppr is None:
            return 0
        pstyle = ppr.find(_W_NS + "pStyle")
        if pstyle is None:
            return 0
        val = str(pstyle.attrib.get(_W_NS + "val") or pstyle.attrib.get("val") or "").strip()
        m = re.match(r"^(?:Heading|Title)\s*([1-9])?$", val, re.IGNORECASE)
        if m:
            if val.lower().startswith("title"):
                return 1
            return min(9 if full else 3, max(1, int(m.group(1) or 1)))
        return 0

    sections = []
    current = {"heading": "", "level": 0, "blocks": []}
    para_count = 0
    table_count = 0
    first_para = ""

    def content(node):
        for el in node:
            if el.tag in (_W_NS + "p", _W_NS + "tbl"):
                yield el
            elif full:
                yield from content(el)

    for child in content(body):
        if child.tag == _W_NS + "p":
            if not full and para_count >= MAX_DOCX_PARAGRAPHS:
                continue
            txt = _para_text(child)
            if not txt:
                continue
            para_count += 1
            lvl = _heading_level(child)
            if lvl > 0:
                if current["heading"] or current["blocks"]:
                    sections.append(current)
                current = {"heading": txt if full else txt[:300], "level": lvl, "blocks": []}
            else:
                if not first_para:
                    first_para = txt[:600]
                current["blocks"].append({"type": "p", "text": txt if full else txt[:4000]})
        elif child.tag == _W_NS + "tbl":
            if not full and table_count >= MAX_DOCX_TABLES:
                continue
            rows = []
            for tr in child.findall(_W_NS + "tr"):
                cells = []
                for tc in tr.findall(_W_NS + "tc"):
                    cell = _para_text(tc)
                    cells.append(cell if full else cell[:1000])
                if any(cells):
                    rows.append(cells if full else cells[:20])
                if not full and len(rows) >= 200:
                    break
            if rows:
                table_count += 1
                current["blocks"].append({"type": "table", "rows": rows})

    if current["heading"] or current["blocks"]:
        sections.append(current)

    summary = first_para
    if not summary and sections:
        summary = sections[0].get("heading") or ""

    return {
        "sections": sections,
        "summary": summary[:600],
        "stats": {"sections": len(sections), "paragraphs": para_count, "tables": table_count},
    }


def _is_sqlite_conn(conn):
    mod = getattr(type(conn), "__module__", "") or ""
    if "sqlite" in mod.lower():
        return True
    inner = getattr(conn, "db", None)
    if inner is not None and "sqlite" in (getattr(type(inner), "__module__", "") or "").lower():
        return True
    return False


DB_WAIT_CODES = (2013, 2006, 1205, 1213)
DB_WAIT_ERROR = ('SA-DEM-03: the report database did not answer in time - often while '
                 '"ServiceNow - demand sync" is saving. Reload in a minute.')
DB_PERM_ERROR = (
    "SA-DEM-01: the report database refused permission for Demands. "
    "Demands needs SELECT, INSERT, UPDATE, CREATE, ALTER on site_reports.demands and demand_* tables, "
    "and SELECT, INSERT, CREATE on demand_activity and DELETE on demand_act_reviews and demand_act_decisions "
    "for retention (docs/PORTAL_DEMANDS.md)."
)


class _AlterGrantError(PermissionError):
    """Internal sentinel carrying the safe SA-DEM-01 alter_grant_error message."""


def _db_error_code(exc):
    args = getattr(exc, "args", ())
    if args and type(args[0]) is int:
        return args[0]
    return None


def _is_db_driver_error(exc):
    if not isinstance(exc, BaseException):
        return False
    if sqlite3 is not None and isinstance(exc, sqlite3.Error):
        return True
    err_mod = sys.modules.get("pymysql.err")
    mysql_err = getattr(err_mod, "MySQLError", None) if err_mod is not None else None
    return isinstance(mysql_err, type) and isinstance(exc, mysql_err)


def _is_connection_lost_error(exc, conn=None, conn_lost=False):
    if conn_lost or (conn is not None and getattr(conn, "open", True) is False):
        return True
    code = _db_error_code(exc)
    err_mod = sys.modules.get("pymysql.err")
    if code == 0:
        iface = getattr(err_mod, "InterfaceError", None) if err_mod is not None else None
        if isinstance(iface, type) and isinstance(exc, iface):
            return True
        if sqlite3 is not None and isinstance(exc, sqlite3.InterfaceError):
            return True
    base_err = getattr(err_mod, "Error", None) if err_mod is not None else None
    if isinstance(base_err, type) and type(exc) is base_err and exc.args == ("Already closed",):
        return True
    return False


def db_error_message(code=None):
    if type(code) is int:
        return (
            "SA-DEM-04: the Demands database refused or failed the request (MySQL error %d). "
            "Fix: see Troubleshooting, SA-DEM-04." % code
        )
    return (
        "SA-DEM-04: the Demands database refused or failed the request. "
        "Fix: see Troubleshooting, SA-DEM-04."
    )


def classify_db_error(exc, conn=None, conn_lost=False):
    """Classify a Demands DB driver exception as ('wait', msg), ('database', msg), or (None, '')."""
    if not _is_db_driver_error(exc):
        return None, ""
    code = _db_error_code(exc)
    if code in DB_WAIT_CODES or _is_connection_lost_error(exc, conn=conn, conn_lost=conn_lost):
        return "wait", DB_WAIT_ERROR
    return "database", db_error_message(code)


def is_db_wait_error(exc, conn=None, conn_lost=False):
    """Match database driver wait/connection-lost errors only, never unrelated exceptions."""
    return classify_db_error(exc, conn=conn, conn_lost=conn_lost)[0] == "wait"


def request_error(exc, fallback=None):
    kind, msg = classify_db_error(exc)
    if kind is not None:
        return msg
    return str(exc) if fallback is None else fallback


def _explain_db_err(exc, conn=None, conn_lost=False):
    kind, coded = classify_db_error(exc, conn=conn, conn_lost=conn_lost)
    if kind == "wait":
        return DB_WAIT_ERROR
    code = _db_error_code(exc)
    low = str(exc or "").lower()
    if code == 1142 or "command denied" in low or "permission" in low:
        return DB_PERM_ERROR
    if kind == "database":
        return coded
    return db_error_message()


def _parse_json(raw, default):
    if not raw:
        return default
    try:
        v = json.loads(raw)
        return v if isinstance(v, type(default)) else default
    except Exception:
        return default


def _sn_link(sn_url, sys_id):
    base = str(sn_url or "").strip().rstrip("/")
    sid = str(sys_id or "").strip()
    if not base or not sid:
        return ""
    if not re.match(r"^https?://", base, re.IGNORECASE):
        return ""
    if not re.match(r"^[0-9a-fA-F]{8,64}$", sid):
        return ""
    return "%s/dmn_demand.do?sys_id=%s" % (base, sid)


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


def _same_user(a, b):
    """gate4: one rule for 'my own message' - display, unread and the edit check agree (card CNs, case-insensitive)."""
    return bool(str(a or "").strip()) and str(a or "").strip().lower() == str(b or "").strip().lower()


def _extract_db_user(conn, exc=None):
    raw = getattr(conn, "user", None)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if exc is not None:
        m = re.search(r"to user '([^']+)'@", str(exc), re.I)
        if m:
            return m.group(1).strip()
    return ""


SEARCH_FIELDS = ("portfolio", "sn_state", "requested_by", "ea_lead")
SEARCH_SORTS = ("number", "title", "portfolio", "stage", "ea_lead", "due_date")


def _age_days(updated, now):
    try:
        dt = datetime.datetime.fromisoformat(updated[:19])
        return max(0, (now - dt.replace(tzinfo=datetime.timezone.utc)).days)
    except ValueError:
        return 0


def _sort_key(value):
    # Natural ordering for titles such as "Phase 2" and "Phase 10".
    return tuple(int(v) if i % 2 else v.casefold()
                 for i, v in enumerate(re.split(r"([0-9]+)", value)))


def _search_cursor(after, sort, direction):
    if not after:
        return None
    if sort == "number":
        number = normalize_demand_number(after)
        if number:
            return number, number
    else:
        try:
            field, order, value, number = json.loads(base64.b64decode(after, altchars=b"-_", validate=True))
            if (field == sort and order == direction and isinstance(value, str)
                    and isinstance(number, str) and number and normalize_demand_number(number) == number):
                return _sort_key(value), number
        except (ValueError, TypeError, RecursionError):
            pass
    raise ValueError("Invalid pagination cursor.")


CLOSED_STATES = ("completed", "canceled", "cancelled", "rejected")   # hidden while "Hide closed" is on (the default)


def _lead_fields(portal_lead, sn_lead):
    return {"ea_lead": portal_lead or sn_lead or "", "ea_lead_from_sn": bool(sn_lead and not portal_lead)}


def _search_page(rows, now, user, filters, q, open_only, mine, preset, sort, direction,
                 cursor, limit, stage_view, sn_states, sn_ea_states, page_number, board, local_stage):
    """Count in one pass over register metadata. Only hydrate the selected page."""
    name = display_name(user)
    states = [s.strip().casefold() for s in sn_states]
    active = {s.strip().casefold() for s in sn_ea_states}
    first_active = next((s for s in states if s in active), None)
    words = set(q.casefold().split())
    digits = re.fullmatch(r"(?:dmndn)?([0-9]{1,7})", q.strip(), re.I)
    target = "DMNDN" + digits[1].zfill(7) if digits else ""
    exact = ""
    # Keep one label per state, preferring the spelling selected in the URL.
    state_labels = {v.strip().casefold(): v for v in sorted(filters["sn_state"])}
    filters["sn_state"] = set(state_labels.values())
    counts = {k: dict.fromkeys(values, 0) for k, values in filters.items()}
    lanes = dict.fromkeys(filters["sn_state"], 0)
    quick = dict(all=0, mine=0, first_look=0, stale=0)
    glance = dict(matched=0, first_look=0, drafting=0)
    hits = []
    total = mine_count = 0
    for (number, title, portfolio, requested, portal_lead, state, stage, step, due,
         updated, commented, uploaded, sn_lead) in rows:
        total += 1
        lead = portal_lead or sn_lead or ""
        if number == target:
            exact = number
        reasons = []
        if user:
            if _same_user(portal_lead, user) or (not portal_lead and lead and display_name(lead).casefold() == name.casefold()):
                reasons.append("ea_lead")
            if requested.casefold() == name.casefold():
                reasons.append("requested_by")
            if commented:
                reasons.append("commented")
            if uploaded:
                reasons.append("uploaded")
        sn = state.strip().casefold()
        hidden = open_only and sn in CLOSED_STATES
        if reasons and not hidden:
            mine_count += 1
        if words:
            hay = " ".join((number, title, portfolio, requested, "DMNDN" + number[5:].lstrip("0"))).casefold()
            if not all(word in hay for word in words):
                continue

        rank = states.index(sn) if sn in states else 99
        if stage_view == "both":
            rank = STAGES.index(stage) if stage in STAGES else 0
            if local_stage and STAGES[rank] != local_stage:
                continue
            first, drafting = rank <= 1, rank == 2
        else:
            first = sn in active and (step not in EA_STEPS or step == EA_STEPS[0])
            if stage_view == "servicenow_only":
                first = sn == first_active
            drafting = sn in active and step == EA_STEPS[1]
        stale = _age_days(updated, now) > 14
        # Escape real free-text leads beginning with the reserved facet marker.
        lead_key = "__none__" + lead if not lead or lead.startswith("__none__") else lead
        values = dict(portfolio=portfolio, requested_by=requested, ea_lead=lead_key,
                      sn_state=state_labels.setdefault(sn, state))
        missed = [k for k, selected in filters.items() if selected and values[k] not in selected]
        if not missed and not hidden:
            quick["all"] += 1
            quick["mine"] += bool(reasons)
            quick["first_look"] += first
            quick["stale"] += stale
        if (mine and not reasons) or (preset == "first_look" and not first) or (preset == "stale" and not stale):
            continue
        # The board can offer Show even when open=1 excludes closed lanes from facets.
        if not missed or missed == ["sn_state"]:
            lanes[values["sn_state"]] = lanes.get(values["sn_state"], 0) + 1
        if hidden:
            continue
        for key, value in values.items():
            if not missed or missed == [key]:
                counts[key][value] = counts[key].get(value, 0) + 1
        if missed:
            continue
        glance["matched"] += 1
        glance["first_look"] += first
        glance["drafting"] += drafting
        if sort == "number":
            key = value = number  # fixed-width, zero-padded
        else:
            value = display_name(lead) if sort == "ea_lead" else {
                "stage": str(rank), "title": title, "portfolio": portfolio, "due_date": due}[sort]
            key = _sort_key(value)
        if cursor:
            last_key, last_number = cursor
            if key == last_key:
                if number <= last_number:
                    continue
            elif (direction == "asc" and key < last_key) or (direction == "desc" and key > last_key):
                continue
        lane = rank if stage_view == "both" or sn in states else -1
        hits.append((key, number, value, reasons, lane, sn_lead))

    # Input is number ascending, so ties stay number ascending in either direction.
    hits.sort(key=lambda hit: hit[0], reverse=direction == "desc")
    paging = {}
    if board:
        # Apply the cap independently after sorting, including the Other states lane.
        lane_counts = {}
        page = []
        for hit in hits:
            lane = hit[4]
            lane_counts[lane] = lane_counts.get(lane, 0) + 1
            if lane_counts[lane] <= limit:
                page.append(hit)
        paging["lane_counts"] = lane_counts
        more = False
    else:
        offset = 0
        if page_number is not None:
            last = max(1, (len(hits) + limit - 1) // limit)
            page_number = max(1, min(last, page_number))
            paging.update(page=page_number, size=limit)
            offset = (page_number - 1) * limit
        page = hits[offset:offset + limit]
        more = len(hits) > offset + limit
    token = ""
    if more:
        _, number, value, _, _, _ = page[-1]
        token = number if sort == "number" else base64.urlsafe_b64encode(
            json.dumps([sort, direction, value, number], ensure_ascii=False).encode()).decode()

    def options(field, buckets):
        def order(v):
            if field == "sn_state":
                return (states.index(v.casefold()) if v.casefold() in states else 99, v.casefold())
            return (-buckets[v], v.casefold())
        return [dict(value=v, count=buckets[v]) for v in sorted(buckets, key=order)]

    return {n: (reasons, sn_lead) for _, n, _, reasons, _, sn_lead in page}, dict(
        total=total, matched=glance["matched"], glance=glance, quick_counts=quick,
        mine_count=mine_count, me_names=[name] if name else [], exact_number=exact,
        lanes=options("sn_state", lanes), facets={k: options(k, c) for k, c in counts.items()},
        has_more=more, next_after=token, limit=limit, **paging)


def review_blocked(state):
    if (state or "").strip().casefold() in CLOSED_STATES:
        return "Review disabled because this demand is %s." % state.strip()
    return ""


class DemandsStore(object):
    """Report DB store for /portal/demands (works with PyMySQL or sqlite3)."""

    def __init__(self, connect_fn, default_sn_url="", db_user="", db_name="site_reports"):
        self._connect = connect_fn
        self._default_sn_url = str(default_sn_url or "").strip().rstrip("/")
        self._db_user = str(db_user or "").strip()
        self._db_name = str(db_name or "site_reports").strip() or "site_reports"
        self._lock = threading.Lock()
        self.job_states = lambda ids: {}
        self.job_done = ("successful", "failed", "error", "canceled")
        self._schema_ok = False
        self._schema_error = ""
        self._schema_tried = 0.0
        self.publish_error = ""
        self._publish_retry = None

    def _schema_retry_delay(self):
        return 10 if self._schema_error == DB_WAIT_ERROR else 60

    def _schema_retry_due(self):
        return bool(self._schema_error) and (time.time() - self._schema_tried >= self._schema_retry_delay())

    @property
    def schema_error(self):
        # Retry transient waits sooner. Grant errors still retry at most once a minute.
        if self._schema_retry_due():
            self.ensure_schema(_if_due=True)
        return self._schema_error

    @staticmethod
    def _session_lock_wait(cur, conn=None):
        # Let MySQL report 1205 before the portal's 30 s socket timeout.
        try:
            cur.execute("SET SESSION innodb_lock_wait_timeout = 10")
        except Exception as exc:
            kind, _msg = classify_db_error(exc, conn=conn)
            if kind == "database" and getattr(conn, "open", True) is not False:
                _log.warning(
                    "Demands SET SESSION innodb_lock_wait_timeout refused (MySQL error %s); using server default",
                    _db_error_code(exc),
                )
                return
            raise

    def _run(self, fn):
        conn = self._connect()
        is_sq = _is_sqlite_conn(conn)
        try:
            cur = conn.cursor()
            try:
                if not is_sq:
                    self._session_lock_wait(cur, conn)
                res = fn(conn, cur, is_sq)
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                try:
                    cur.close()
                except Exception:
                    pass
            return res
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _q(self, sql, is_sq):
        return sql.replace("%s", "?") if is_sq else sql

    def _lock_demand_row(self, conn, cur, is_sq, num, columns="number"):
        """Acquire a DB write lock on a demand row before read-modify-write / quota / rev allocation."""
        if is_sq:
            if not getattr(conn, "in_transaction", False):
                cur.execute("BEGIN IMMEDIATE")
            cur.execute(
                self._q("SELECT %s FROM demands WHERE number = %%s" % columns, is_sq),
                (num,),
            )
        else:
            cur.execute(
                self._q("SELECT %s FROM demands WHERE number = %%s FOR UPDATE" % columns, is_sq),
                (num,),
            )
        return cur.fetchone()

    def _is_unique_err(self, exc):
        msg = str(exc or "").lower()
        name = exc.__class__.__name__.lower()
        code = exc.args[0] if getattr(exc, "args", None) and isinstance(exc.args[0], int) else None
        return code == 1062 or "integrityerror" in name or "unique" in msg or "duplicate entry" in msg or "1062" in msg

    def _is_tap_concurrency_err(self, exc):
        if self._is_unique_err(exc):
            return True
        code = exc.args[0] if getattr(exc, "args", None) and isinstance(exc.args[0], int) else None
        if code in (1205, 1213):
            return True
        msg = str(exc or "").lower()
        return (
            "1213" in msg
            or "deadlock" in msg
            or "1205" in msg
            or "lock wait timeout" in msg
            or "database is locked" in msg
        )

    def _ensure_publish(self, cur, stmt, conn=None):
        # A missing grant on this optional table must not disable Demands.
        probe = "SELECT sn_sys_id FROM demand_publish LIMIT 1"
        try:
            cur.execute(stmt)
            try:
                cur.execute(probe)
            except Exception as exc:
                if classify_db_error(exc, conn=conn)[0] == "wait":
                    raise
                if not (_db_error_code(exc) == 1054 or "no such column" in str(exc).lower()
                        or "unknown column" in str(exc).lower()):
                    raise
                cur.execute("ALTER TABLE demand_publish ADD COLUMN sn_sys_id VARCHAR(64) NOT NULL DEFAULT ''")
                cur.execute(probe)
            cur.fetchall()
            self.publish_error = ""
            self._publish_retry = None
            return None
        except Exception as exc:
            kind, _msg = classify_db_error(exc, conn=conn)
            if kind == "wait":
                self.publish_error = ""
                self._publish_retry = stmt
                return exc
            self._publish_problem(exc, conn=conn)
            self._publish_retry = None if self.publish_error else stmt
            return exc

    def _publish_problem(self, exc, conn=None):
        kind, msg = classify_db_error(exc, conn=conn)
        if kind == "wait":
            return DB_WAIT_ERROR
        low = str(exc).lower()
        code = _db_error_code(exc)
        if (code in (1142, 1044, 1045) or "denied" in low
                or "no such table: demand_publish" in low):
            self.publish_error = PUBLISH_GRANT
            return self.publish_error
        if kind == "database":
            return msg
        return self.publish_error or PUBLISH_RETRY

    def _retry_publish_schema(self):
        if self._publish_retry:
            with self._lock:
                if self._publish_retry:
                    def _do(conn, cur, sq):
                        err = self._ensure_publish(cur, self._publish_retry, conn=conn)
                        if err is not None and classify_db_error(err, conn=conn)[0] == "wait":
                            raise err
                    self._run(_do)
                    if self._publish_retry:
                        raise RuntimeError(PUBLISH_RETRY)

    def ensure_schema(self, _if_due=False):
        with self._lock:
            if self._schema_ok and not self._schema_error:
                return True, ""                       # gate5: another request already recovered it while this one waited
            if _if_due and not self._schema_retry_due():
                return False, self._schema_error
            self._schema_tried = time.time()
            conn_lost = [False]
            try:
                def _do(conn, cur, is_sq):
                    try:
                        for stmt in (SQLITE_DDL if is_sq else MYSQL_DDL):
                            if "CREATE TABLE IF NOT EXISTS demand_publish (" in stmt:
                                err = self._ensure_publish(cur, stmt, conn=conn)
                                if err is not None and classify_db_error(err, conn=conn)[0] == "wait":
                                    raise err
                            else:
                                cur.execute(stmt)
                    except Exception:
                        conn_lost[0] = getattr(conn, "open", True) is False
                        raise
                    # Safe migrations for pre-existing tables lacking newer columns
                    migrations = (
                        (
                            "SELECT version FROM demands LIMIT 1",
                            "ALTER TABLE demands ADD COLUMN version INTEGER NOT NULL DEFAULT 1",
                            "ALTER TABLE demands ADD COLUMN version INT NOT NULL DEFAULT 1",
                        ),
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
                        ("SELECT act_request_json FROM demands LIMIT 1",
                         "ALTER TABLE demands ADD COLUMN act_request_json TEXT",
                         "ALTER TABLE demands ADD COLUMN act_request_json TEXT"),
                        ("SELECT ea_fields_json FROM demands LIMIT 1",
                         "ALTER TABLE demands ADD COLUMN ea_fields_json TEXT",
                         "ALTER TABLE demands ADD COLUMN ea_fields_json LONGTEXT"),
                    )
                    for probe_sql, sq_alter, my_alter in migrations:
                        try:
                            cur.execute(probe_sql)
                            cur.fetchall()
                        except Exception as exc:
                            if classify_db_error(exc, conn=conn)[0] == "wait":
                                raise
                            alter_sql = sq_alter if is_sq else my_alter
                            try:
                                cur.execute(alter_sql)
                            except Exception as alt_exc:
                                if classify_db_error(alt_exc, conn=conn)[0] == "wait":
                                    raise
                                if _is_alter_denied(alt_exc):
                                    user, host = self._db_user or _extract_db_user(conn, alt_exc), "%"
                                    try:
                                        cur.execute("SELECT CURRENT_USER()")
                                        acct = str((cur.fetchone() or [""])[0] or "")
                                        if "@" in acct:
                                            user, host = acct.rsplit("@", 1)
                                    except Exception:
                                        pass
                                    m_tbl = re.match(r"^\s*ALTER\s+TABLE\s+([A-Za-z0-9_]+)\b", alter_sql, re.IGNORECASE)
                                    tbl_name = m_tbl.group(1) if m_tbl else "demands"
                                    self._schema_error = alter_grant_error(user, self._db_name, host, table=tbl_name)
                                    self._schema_ok = False
                                    raise _AlterGrantError(self._schema_error)
                                raise
                    # Migrate legacy 7-stage rows that have not yet populated ea_step / ea_step_history_json (CAS)
                    cur.execute(
                        "SELECT number, stage, stage_history_json, updated_by, updated_at "
                        "FROM demands "
                        "WHERE (ea_step IS NULL OR ea_step = '') "
                        "AND (ea_step_history_json IS NULL OR ea_step_history_json = '')"
                    )
                    legacy_rows = cur.fetchall() or ()
                    for lrow in legacy_rows:
                        lnum = lrow[0]
                        lstage = lrow[1]
                        ea_step_val, ea_done_val, ea_hist_val = migrate_stage_to_ea_step(
                            lstage, _parse_json(lrow[2], {}), fallback_by=lrow[3] or "", fallback_at=lrow[4] or ""
                        )
                        cur.execute(
                            self._q(
                                "UPDATE demands SET ea_step=%s, ea_step_done=%s, ea_step_history_json=%s "
                                "WHERE number=%s AND (ea_step IS NULL OR ea_step = '') "
                                "AND (ea_step_history_json IS NULL OR ea_step_history_json = '') AND stage=%s",
                                is_sq,
                            ),
                            (ea_step_val, ea_done_val, json.dumps(ea_hist_val, ensure_ascii=False), lnum, lstage),
                        )
                    # 1.179.0: the Email label is retired (Business case took its place); its files become Other
                    # A scanning UPDATE waits on unrelated rows held by demand sync. Probe the snapshot first.
                    cur.execute("SELECT id FROM demand_attachments WHERE label='Email' LIMIT 1")
                    if cur.fetchone():
                        cur.execute("SELECT id FROM demand_attachments WHERE label='Email'")
                        for (aid,) in cur.fetchall():
                            cur.execute(self._q(
                                "UPDATE demand_attachments SET label='Other', label_rule='Email label retired' "
                                "WHERE id=%s AND label='Email'", is_sq), (aid,))
                    conn.commit()
                self._run(_do)
                self._schema_ok = True
                self._schema_error = ""
                return True, ""
            except _AlterGrantError as exc:
                msg = str(exc)
                self._schema_error = msg
                self._schema_ok = False
                return False, msg
            except Exception as exc:
                _log.warning("Demands schema setup failed: %r", exc)
                self._schema_error = _explain_db_err(exc, conn_lost=conn_lost[0])
                self._schema_ok = False
                if self._schema_error == DB_WAIT_ERROR:
                    self._schema_tried = time.time()  # the wait itself may have taken 10 s
                return False, self._schema_error

    def _log_activity(self, cur, is_sq, number, actor, kind, summary, details=None, created_at=None):
        ts = created_at or utc_now()
        cur.execute(
            self._q(
                "INSERT INTO demand_activity (demand_number, created_at, actor, kind, summary, details_json) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                is_sq,
            ),
            (number, ts, actor or "system", kind, str(summary or "")[:1000], json.dumps(details or {}, ensure_ascii=False)),
        )

    def _seen_users_in_cur(self, cur, is_sq, extra_user=""):
        users = set()
        if extra_user:
            users.add(str(extra_user).strip())
        for sql in (
            "SELECT DISTINCT ea_lead FROM demands WHERE ea_lead <> ''",
            "SELECT DISTINCT created_by FROM demands WHERE created_by <> ''",
            "SELECT DISTINCT author FROM demand_messages WHERE author <> ''",
            "SELECT DISTINCT user_cn FROM demand_user_reads WHERE user_cn <> ''",
            "SELECT DISTINCT uploaded_by FROM demand_tap_revisions WHERE uploaded_by <> ''",
            "SELECT DISTINCT uploaded_by FROM demand_attachments WHERE uploaded_by <> ''",
        ):
            cur.execute(sql)
            for row in cur.fetchall() or ():
                u = str(row[0] or "").strip()
                if u and u.lower() not in ("system", "servicenow-sync", "servicenow sync"):
                    users.add(u)
        return sorted(users, key=lambda s: s.lower())

    def _sync_meta_in_cur(self, cur, is_sq):
        cur.execute(
            "SELECT last_read_at, next_read_at, sn_url, interval_minutes, last_count, last_error, import_label "
            "FROM demand_sync_meta WHERE id = 1"
        )
        row = cur.fetchone()
        if not row:
            return {
                "last_read_at": "",
                "next_read_at": "",
                "sn_url": self._default_sn_url,
                "interval_minutes": 15,
                "last_count": 0,
                "last_error": "",
                "import_label": "",
            }
        return {
            "last_read_at": row[0] or "",
            "next_read_at": row[1] or "",
            "sn_url": (row[2] or self._default_sn_url).rstrip("/"),
            "interval_minutes": int(row[3] or 15),
            "last_count": int(row[4] or 0),
            "last_error": row[5] or "",
            "import_label": row[6] or "",
        }

    def list_demands(self, user_cn="", can_write=False, limit=200, after="", act_enabled=True, *,
                     q="", portfolio=(), sn_state=(), requested_by=(), ea_lead=(), open=False,
                     mine=False, preset="", sort="number", dir="asc",
                     stage_view="servicenow_with_ea_steps", sn_states=DEFAULT_SN_STATES,
                     sn_ea_states=DEFAULT_SN_EA_STATES, page=None, size=None, board=False, local_stage=""):
        """Return a numbered page, board lanes or the legacy keyset snapshot."""
        if local_stage and (stage_view != "both" or local_stage not in STAGES):
            raise ValueError("Invalid local stage.")
        lim = max(1, min(500, int(limit or 200)))
        if sort not in SEARCH_SORTS or dir not in ("asc", "desc") or preset not in ("", "first_look", "stale"):
            raise ValueError("Invalid demand sort or preset.")
        cursor = _search_cursor(str(after or "").strip(), sort, dir)
        if cursor:
            board = False
            page = None
        elif board:
            lim = 25
        elif page is not None or size is not None:
            page = int(page or 1)
            lim = max(10, min(100, int(25 if size is None else size)))
        filters = {k: {v} if isinstance(v, str) else set(v)
                   for k, v in zip(SEARCH_FIELDS, (portfolio, sn_state, requested_by, ea_lead))}

        def _do(conn, cur, is_sq):
            sync_meta = self._sync_meta_in_cur(cur, is_sq)
            seen_users = self._seen_users_in_cur(cur, is_sq, extra_user=user_cn)
            now_dt = datetime.datetime.now(datetime.timezone.utc)
            # Compare lowercased bytes so MySQL cannot fold accents. SQLite LOWER is ASCII-only.
            if is_sq:
                conn.create_function("cn_lower", 1, lambda cn: (cn or "").strip().lower())
            lower = "cn_lower" if is_sq else "LOWER"
            # Only the optional first item carries lead metadata. Keep large extra fields out of the register.
            lead_sql = "JSON_EXTRACT(s.extra_fields_json, '$[0].sn_ea_lead')"
            if is_sq:
                is_string = "JSON_TYPE(s.extra_fields_json, '$[0].sn_ea_lead')='text'"
            else:
                is_string = "JSON_TYPE(" + lead_sql + ")='STRING'"
                lead_sql = "JSON_UNQUOTE(" + lead_sql + ")"
            cur.execute(self._q("""
                SELECT d.number, TRIM(COALESCE(NULLIF(s.short_description,''), NULLIF(d.title,''), d.number)),
                       TRIM(COALESCE(NULLIF(s.portfolio,''), s.business_unit,'')),
                       COALESCE(s.requested_by,''), COALESCE(d.ea_lead,''), COALESCE(s.state,''),
                       d.stage, d.ea_step, TRIM(COALESCE(NULLIF(d.next_step_date,''), s.due_date,'')),
                       COALESCE(NULLIF(d.updated_at,''), d.created_at,''),
                       EXISTS (SELECT 1 FROM demand_messages m
                               WHERE m.demand_number=d.number AND HEX({lower}(TRIM(m.author)))=HEX({lower}(TRIM(%s)))),
                       EXISTS (SELECT 1 FROM demand_attachments a
                               WHERE a.demand_number=d.number AND HEX({lower}(TRIM(a.uploaded_by)))=HEX({lower}(TRIM(%s)))),
                       CASE WHEN d.ea_lead='' AND JSON_VALID(s.extra_fields_json) THEN
                           CASE WHEN JSON_TYPE(s.extra_fields_json)='{array_type}' THEN
                               CASE WHEN {is_string} THEN {lead_sql} END
                           END
                       END
                FROM demands d LEFT JOIN demand_sn_snapshots s ON s.demand_number=d.number
                ORDER BY d.number
            """.format(lower=lower, array_type="array" if is_sq else "ARRAY",
                       is_string=is_string, lead_sql=lead_sql), is_sq), (user_cn, user_cn))
            matches, summary = _search_page(
                iter(cur.fetchone, None), now_dt, user_cn, filters, q, open, mine, preset, sort, dir,
                cursor, lim, stage_view, sn_states, sn_ea_states, page, board, local_stage)
            page_nums = list(matches)
            demand_rows = []
            sn_map = {}
            tap_map = {}
            msg_counts = {}
            unread_counts = {}
            unread_mentions = {}

            if page_nums:
                in_clause = ", ".join(["%s"] * len(page_nums))
                num_params = tuple(page_nums)
                cur.execute(self._q(
                    "SELECT number, title, stage, priority, ea_lead, next_step, next_step_date, "
                    "tags_json, stage_history_json, created_by, created_at, updated_by, updated_at, version, "
                    "ea_step, ea_step_done, ea_step_history_json FROM demands WHERE number IN (%s)" % in_clause,
                    is_sq), num_params)
                by_number = {r[0]: r for r in cur.fetchall()}
                demand_rows = [by_number[n] for n in page_nums if n in by_number]

                cur.execute(
                    self._q(
                        "SELECT demand_number, short_description, state, requested_by, portfolio, business_unit, "
                        "opened_at, due_date, assignment_group, sys_id, sys_updated_on, read_at, sn_url, "
                        "last_diff_summary, last_diff_at FROM demand_sn_snapshots "
                        "WHERE demand_number IN (%s)" % in_clause,
                        is_sq,
                    ),
                    num_params,
                )
                for r in cur.fetchall() or ():
                    sn_map[r[0]] = {
                        "short_description": r[1] or "",
                        "state": r[2] or "",
                        "requested_by": r[3] or "",
                        "portfolio": r[4] or "",
                        "business_unit": r[5] or "",
                        "opened_at": r[6] or "",
                        "due_date": r[7] or "",
                        "assignment_group": r[8] or "",
                        "sys_id": r[9] or "",
                        "sys_updated_on": r[10] or "",
                        "read_at": r[11] or "",
                        "sn_url": r[12] or sync_meta["sn_url"],
                        "last_diff_summary": r[13] or "",
                        "last_diff_at": r[14] or "",
                    }

                # Latest TAP revision metadata only (never load extracted_json or docx_bytes on register load)
                cur.execute(
                    self._q(
                        "SELECT t.demand_number, t.rev, t.uploaded_at, t.uploaded_by, t.file_name, t.note "
                        "FROM demand_tap_revisions t "
                        "INNER JOIN ("
                        "  SELECT demand_number, MAX(rev) AS max_rev FROM demand_tap_revisions "
                        "  WHERE demand_number IN (%s) GROUP BY demand_number"
                        ") latest ON t.demand_number = latest.demand_number AND t.rev = latest.max_rev" % in_clause,
                        is_sq,
                    ),
                    num_params,
                )
                for r in cur.fetchall() or ():
                    num = r[0]
                    rev_n = int(r[1])
                    fname = r[4] or ""
                    note = r[5] or ""
                    meta_summary = ("TAP v%d: %s" % (rev_n, note or fname))[:300]
                    tap_map[num] = {
                        "rev": rev_n,
                        "summary": meta_summary,
                        "uploaded_at": r[2] or "",
                        "uploaded_by": r[3] or "",
                        "file_name": fname,
                    }

                # Message counts & unread / unread_mention per demand computed in SQL (no global 5,000 cutoff)
                cur.execute(
                    self._q(
                        "SELECT demand_number, COUNT(*) FROM demand_messages "
                        "WHERE demand_number IN (%s) GROUP BY demand_number" % in_clause,
                        is_sq,
                    ),
                    num_params,
                )
                msg_counts = {r[0]: int(r[1] or 0) for r in (cur.fetchall() or ())}

                # Unread counts & mentions for the current page computed in Python with casefold()
                # so SQLite and MySQL agree on non-ASCII names (no global 5,000-message cutoff).
                u_cf = str(user_cn or "").strip().casefold()
                if u_cf:
                    # gate4: counts are computed by the database (GROUP BY), so a busy demand never loads its messages here
                    base = ("FROM demand_messages m LEFT JOIN demand_user_reads r "
                            "  ON r.demand_number = m.demand_number AND r.user_cn = %s "
                            "WHERE m.demand_number IN (" + in_clause + ") "
                            "  AND m.id > COALESCE(r.last_read_message_id, 0) ")
                    # one row per (demand, author): own messages are skipped in Python with the same rule as the edit check
                    cur.execute(self._q("SELECT m.demand_number, " + ("m.author" if is_sq else "m.author COLLATE utf8mb4_bin") + ", COUNT(*) " + base +   # field: only_full_group_by needs the same expression
                                        "GROUP BY m.demand_number, " + ("m.author" if is_sq else "m.author COLLATE utf8mb4_bin"), is_sq),
                                (user_cn,) + num_params)   # gate5: Jose and José stay apart (exact grouping on MySQL)
                    for r in cur.fetchall() or ():
                        if not _same_user(r[1], user_cn):
                            unread_counts[r[0]] = unread_counts.get(r[0], 0) + int(r[2] or 0)
                    # gate5 cut: the register no longer shows an @mention badge (the discussion still marks unread mentions)

            items = []
            for r in demand_rows:
                num = r[0]
                reasons, sn_lead = matches[num]
                sn = sn_map.get(num) or {}
                tap = tap_map.get(num) or {}
                title = (sn.get("short_description") or r[1] or num).strip()
                portfolio = (sn.get("portfolio") or sn.get("business_unit") or "").strip()
                due = (r[6] or sn.get("due_date") or "").strip()
                updated_at = r[12] or r[10] or ""
                stale_days = _age_days(updated_at, now_dt)
                sn_base = sn.get("sn_url") or sync_meta["sn_url"]
                ea_step_val = r[14] if r[14] in EA_STEPS else ""
                items.append({
                    "number": num,
                    "title": title,
                    "portal_title": r[1] or "",
                    "stage": r[2] if r[2] in STAGES else STAGES[0],
                    "stage_index": STAGES.index(r[2]) if r[2] in STAGES else 0,
                    "ea_step": ea_step_val,
                    "ea_step_index": EA_STEPS.index(ea_step_val) if ea_step_val in EA_STEPS else -1,
                    "ea_step_done": bool(r[15]),
                    "ea_step_history": _parse_json(r[16], {}),
                    "priority": r[3] if r[3] in PRIORITIES else "Medium",
                    **_lead_fields(r[4], sn_lead),
                    "next_step": r[5] or "",
                    "next_step_date": r[6] or "",
                    "due_date": due,
                    "tags": _parse_json(r[7], []),
                    "stage_history": _parse_json(r[8], {}),
                    "created_by": r[9] or "",
                    "created_at": r[10] or "",
                    "updated_by": r[11] or "",
                    "updated_at": updated_at,
                    "version": int(r[13] or 1),
                    "stale_days": stale_days,
                    "mine_reasons": reasons,
                    "portfolio": portfolio,
                    "requested_by": sn.get("requested_by") or "",
                    "sn_state": sn.get("state") or "",
                    "sn_opened_at": sn.get("opened_at") or "",
                    "sn_assignment_group": sn.get("assignment_group") or "",
                    "sn_read_at": sn.get("read_at") or "",
                    "sn_link": _sn_link(sn_base, sn.get("sys_id") or ""),
                    "sn_changed": bool(sn.get("last_diff_summary")),
                    "sn_last_diff": sn.get("last_diff_summary") or "",
                    "sn_last_diff_at": sn.get("last_diff_at") or "",
                    "tap_rev": tap.get("rev", 0),
                    "tap_summary": tap.get("summary") or "",
                    "message_count": msg_counts.get(num, 0),
                    "unread_count": unread_counts.get(num, 0),
                    "unread_mention": bool(unread_mentions.get(num, False)),
                })

            if act_enabled:
                states = self._act_states(conn, cur, is_sq, page_nums, user_cn)
                for item in items:
                    item.update(states[item["number"]])
            return {
                "act_enabled": act_enabled,
                "stages": list(STAGES),
                "ea_steps": list(EA_STEPS),
                "priorities": list(PRIORITIES),
                "artifact_labels": list(ARTIFACT_LABELS),
                "allowed_attachments": list(ALLOWED_ATTACHMENT_EXTS),
                "max_tap_bytes": MAX_TAP_BYTES,
                "max_attachment_bytes": MAX_ATTACHMENT_BYTES,
                "user": user_cn or "",
                "can_write": bool(can_write),
                "seen_users": seen_users,
                "sync": sync_meta,
                **summary,
                "demands": items,
            }

        doc = self._run(_do)
        if act_enabled and self._refresh_act({r["number"]: r for r in doc["demands"]}):
            return self._run(_do)
        return doc

    def get_demand(self, number, user_cn="", can_write=False, all_revisions=False, rev_limit=100, act_enabled=True):
        num = normalize_demand_number(number)
        if not num:
            return None
        rlim = max(1, min(1000, int(rev_limit or 100)))

        def _do(conn, cur, is_sq):
            cur.execute(
                self._q(
                    "SELECT number, title, stage, priority, ea_lead, next_step, next_step_date, "
                    "tags_json, stage_history_json, created_by, created_at, updated_by, updated_at, version, "
                    "ea_step, ea_step_done, ea_step_history_json "
                    "FROM demands WHERE number = %s",
                    is_sq,
                ),
                (num,),
            )
            r = cur.fetchone()
            if not r:
                return None

            sync_meta = self._sync_meta_in_cur(cur, is_sq)
            seen_users = self._seen_users_in_cur(cur, is_sq, extra_user=user_cn)

            cur.execute(
                self._q(
                    "SELECT short_description, state, requested_by, portfolio, business_unit, "
                    "opened_at, due_date, assignment_group, sys_id, sys_updated_on, read_at, sn_url, "
                    "last_diff_summary, last_diff_at, extra_fields_json, description FROM demand_sn_snapshots WHERE demand_number = %s",
                    is_sq,
                ),
                (num,),
            )
            sr = cur.fetchone()
            sn = None
            sn_lead = ""
            if sr:
                sn_base = sr[11] or sync_meta["sn_url"]
                raw_extra = _parse_json(sr[14], [])
                if raw_extra and isinstance(raw_extra[0], dict) and isinstance(raw_extra[0].get("sn_ea_lead"), str):
                    sn_lead = raw_extra[0]["sn_ea_lead"]
                extra_fields = [
                    {
                        "field": str(ef.get("field") or ""),
                        "label": str(ef.get("label") or ef.get("field") or ""),
                        "value": str(ef.get("value") or ""),
                    }
                    for ef in raw_extra
                    if isinstance(ef, dict) and ef.get("field")
                ]
                sn = {
                    "short_description": sr[0] or "",
                    "description": sr[15] or "",
                    "state": sr[1] or "",
                    "requested_by": sr[2] or "",
                    "portfolio": sr[3] or "",
                    "business_unit": sr[4] or "",
                    "opened_at": sr[5] or "",
                    "due_date": sr[6] or "",
                    "assignment_group": sr[7] or "",
                    "sys_id": sr[8] or "",
                    "sys_updated_on": sr[9] or "",
                    "read_at": sr[10] or "",
                    "sn_url": sn_base,
                    "sn_link": _sn_link(sn_base, sr[8] or ""),
                    "last_diff_summary": sr[12] or "",
                    "last_diff_at": sr[13] or "",
                    "extra_fields": extra_fields,
                }

            cur.execute(
                self._q("SELECT COUNT(*) FROM demand_tap_revisions WHERE demand_number = %s", is_sq),
                (num,),
            )
            revisions_total = int((cur.fetchone() or (0,))[0] or 0)
            if all_revisions:
                cur.execute(
                    self._q(
                        "SELECT id, rev, file_name, uploaded_by, uploaded_at, note, size_bytes, sha256 "
                        "FROM demand_tap_revisions WHERE demand_number = %s ORDER BY rev DESC",
                        is_sq,
                    ),
                    (num,),
                )
            else:
                cur.execute(
                    self._q(
                        "SELECT id, rev, file_name, uploaded_by, uploaded_at, note, size_bytes, sha256 "
                        "FROM demand_tap_revisions WHERE demand_number = %s ORDER BY rev DESC LIMIT %s",
                        is_sq,
                    ),
                    (num, rlim),
                )
            revisions = [
                {
                    "id": int(tr[0]),
                    "rev": int(tr[1]),
                    "file_name": tr[2] or "",
                    "uploaded_by": tr[3] or "",
                    "uploaded_at": tr[4] or "",
                    "note": tr[5] or "",
                    "size_bytes": int(tr[6] or 0),
                    "sha256": tr[7] or "",
                }
                for tr in (cur.fetchall() or ())
            ]
            latest_extracted = None
            if revisions:
                cur.execute(
                    self._q(
                        "SELECT extracted_json FROM demand_tap_revisions "
                        "WHERE demand_number = %s ORDER BY rev DESC LIMIT 1",
                        is_sq,
                    ),
                    (num,),
                )
                lrow = cur.fetchone()
                if lrow:
                    latest_extracted = _parse_json(lrow[0], {"sections": [], "summary": ""})

            cur.execute(
                self._q(
                    "SELECT id, message_id, file_name, content_type, size_bytes, sha256, uploaded_by, uploaded_at, "
                    "source, sn_sys_id, sn_hash, sn_updated_on, sn_note, sn_removed_at, label, label_auto, label_rule "
                    "FROM demand_attachments WHERE demand_number = %s ORDER BY id ASC",
                    is_sq,
                ),
                (num,),
            )
            attachments = []
            att_by_msg = {}
            for ar in cur.fetchall() or ():
                att = {
                    "id": int(ar[0]),
                    "message_id": int(ar[1]) if ar[1] is not None else None,
                    "file_name": ar[2] or "",
                    "content_type": ar[3] or "application/octet-stream",
                    "size_bytes": int(ar[4] or 0),
                    "sha256": ar[5] or "",
                    "has_bytes": bool(ar[5]),
                    "uploaded_by": ar[6] or "",
                    "uploaded_at": ar[7] or "",
                    "source": ar[8] or "portal",
                    "sn_sys_id": ar[9] or "",
                    "sn_hash": ar[10] or "",
                    "sn_updated_on": ar[11] or "",
                    "sn_note": ar[12] or "",
                    "sn_removed": bool(ar[13]),
                    "sn_removed_at": ar[13] or "",
                    "label": normalize_artifact_label(ar[14], default="Other"),
                    "label_auto": bool(ar[15]),
                    "label_rule": ar[16] or "",
                }
                attachments.append(att)
                if att["message_id"] is not None:
                    att_by_msg.setdefault(att["message_id"], []).append(att)

            last_read_id = 0
            if user_cn:
                cur.execute(
                    self._q(
                        "SELECT last_read_message_id FROM demand_user_reads WHERE demand_number = %s AND user_cn = %s",
                        is_sq,
                    ),
                    (num, user_cn),
                )
                rr = cur.fetchone()
                if rr:
                    last_read_id = int(rr[0] or 0)

            cur.execute(
                self._q(
                    "SELECT id, parent_id, author, created_at, body, edited_at, mentions_json "
                    "FROM demand_messages WHERE demand_number = %s ORDER BY id ASC",
                    is_sq,
                ),
                (num,),
            )
            messages = []
            u_cf = str(user_cn or "").strip().casefold()
            for mr in cur.fetchall() or ():
                mid = int(mr[0])
                author = mr[2] or ""
                mentions = _parse_json(mr[6], [])
                is_unread = bool(u_cf and mid > last_read_id and not _same_user(author, user_cn))
                messages.append({
                    "id": mid,
                    "parent_id": int(mr[1]) if mr[1] is not None else None,
                    "author": author,
                    "created_at": mr[3] or "",
                    "body": mr[4] or "",
                    "edited_at": mr[5] or "",
                    "mentions": mentions,
                    "unread": is_unread,
                    "can_edit": bool(can_write and u_cf and _same_user(author, user_cn)),
                    "attachments": att_by_msg.get(mid, []),
                })

            cur.execute(
                self._q(
                    "SELECT id, body, decided_by, decided_at, source_message_id "
                    "FROM demand_decisions WHERE demand_number = %s ORDER BY id ASC",
                    is_sq,
                ),
                (num,),
            )
            decisions = [
                {
                    "id": int(dr[0]),
                    "body": dr[1] or "",
                    "decided_by": dr[2] or "",
                    "decided_at": dr[3] or "",
                    "source_message_id": int(dr[4]) if dr[4] is not None else None,
                }
                for dr in (cur.fetchall() or ())
            ]

            cur.execute(
                self._q(
                    "SELECT id, created_at, actor, kind, summary, details_json "
                    "FROM demand_activity WHERE demand_number = %s ORDER BY id DESC LIMIT 250",
                    is_sq,
                ),
                (num,),
            )
            activity = [
                {
                    "id": int(ac[0]),
                    "created_at": ac[1] or "",
                    "actor": ac[2] or "",
                    "kind": ac[3] or "",
                    "summary": ac[4] or "",
                    "details": _parse_json(ac[5], {}),
                }
                for ac in (cur.fetchall() or ())
            ]

            cur.execute(self._q("SELECT ea_fields_json FROM demands WHERE number=%s", is_sq), (num,))
            ea_fields = _parse_json(cur.fetchone()[0], {})
            cur.execute(self._q("SELECT uploaded_by FROM demand_tap_revisions WHERE demand_number=%s "
                                "UNION ALL SELECT uploaded_by FROM demand_attachments WHERE demand_number=%s "
                                "UNION ALL SELECT author FROM demand_messages WHERE demand_number=%s", is_sq),
                        (num, num, num))
            people = {str(person or "").strip() for person, in cur.fetchall()}
            people.add((r[4] or "").strip())
            mentions = [u for u in seen_users if u in people and u.casefold() != (user_cn or "").strip().casefold()]
            title = ((sn or {}).get("short_description") or r[1] or num).strip()
            portfolio = ((sn or {}).get("portfolio") or (sn or {}).get("business_unit") or "").strip()
            stage = r[2] if r[2] in STAGES else STAGES[0]
            ea_step_val = r[14] if r[14] in EA_STEPS else ""
            return {
                "stages": list(STAGES),
                "ea_steps": list(EA_STEPS),
                "priorities": list(PRIORITIES),
                "artifact_labels": list(ARTIFACT_LABELS),
                "allowed_attachments": list(ALLOWED_ATTACHMENT_EXTS),
                "user": user_cn or "",
                "can_write": bool(can_write),
                "seen_users": seen_users,
                "sync": sync_meta,
                "demand": {
                    "number": r[0],
                    "title": title,
                    "portal_title": r[1] or "",
                    "stage": stage,
                    "stage_index": STAGES.index(stage),
                    "ea_step": ea_step_val,
                    "ea_step_index": EA_STEPS.index(ea_step_val) if ea_step_val in EA_STEPS else -1,
                    "ea_step_done": bool(r[15]),
                    "ea_step_history": _parse_json(r[16], {}),
                    "priority": r[3] if r[3] in PRIORITIES else "Medium",
                    **_lead_fields(r[4], sn_lead),
                    "next_step": r[5] or "",
                    "next_step_date": r[6] or "",
                    "due_date": (r[6] or (sn or {}).get("due_date") or "").strip(),
                    "tags": _parse_json(r[7], []),
                    "stage_history": _parse_json(r[8], {}),
                    "created_by": r[9] or "",
                    "created_at": r[10] or "",
                    "updated_by": r[11] or "",
                    "updated_at": r[12] or "",
                    "version": int(r[13] or 1),
                    "portfolio": portfolio,
                    "requested_by": (sn or {}).get("requested_by") or "",
                    "sn_state": (sn or {}).get("state") or "",
                    "sn_opened_at": (sn or {}).get("opened_at") or "",
                    "sn_link": (sn or {}).get("sn_link") or "",
                },
                "act_enabled": act_enabled,
                **(self._act_states(conn, cur, is_sq, [num], user_cn)[num] if act_enabled else {}),
                "mention_users": mentions,
                "act_review": self._act_detail(cur, is_sq, num) if act_enabled else None,
                "ea_fields": ea_fields,
                "sn_snapshot": sn,
                "revisions": revisions,
                "revisions_total": revisions_total,
                "revisions_has_more": len(revisions) < revisions_total,
                "tap": latest_extracted or {"sections": [], "summary": ""},
                "messages": messages,
                "decisions": decisions,
                "attachments": attachments,
                "activity": activity,
            }

        doc = self._run(_do)
        if act_enabled and doc and self._refresh_act({num: doc}):
            return self._run(_do)
        return doc

    def create_demand(self, payload, user_cn):
        num = normalize_demand_number((payload or {}).get("number"))
        if not num:
            return 400, {"error": "Demand number must match DMNDN followed by 7 digits (e.g. DMNDN0001234)."}
        title = _clean_single_line((payload or {}).get("title"), MAX_TITLE_LEN)
        stage = normalize_stage((payload or {}).get("stage") or "Intake")
        if not stage:
            return 400, {"error": "Unknown stage. Use one of: %s." % ", ".join(STAGES)}
        priority = normalize_priority((payload or {}).get("priority") or "Medium")
        if not priority:
            return 400, {"error": "Unknown priority. Use Low, Medium, or High."}
        ea_lead = _clean_single_line((payload or {}).get("ea_lead") or user_cn, 255)
        next_step = _clean_single_line((payload or {}).get("next_step"), MAX_NEXT_STEP_LEN)
        next_step_date = normalize_date((payload or {}).get("next_step_date"))
        if (payload or {}).get("next_step_date") and not next_step_date:
            return 400, {"error": "Next step date must be YYYY-MM-DD."}
        tags = normalize_tags((payload or {}).get("tags"))
        now = utc_now()
        history = {stage: {"by": user_cn, "at": now}}
        ea_step_val, ea_done_val, ea_hist_val = migrate_stage_to_ea_step(stage, history, fallback_by=user_cn, fallback_at=now)
        if (payload or {}).get("ea_step") is not None:
            explicit_ea = normalize_ea_step((payload or {}).get("ea_step"))
            if explicit_ea is None:
                return 400, {"error": "Unknown EA sub-step. Use one of: %s." % ", ".join(EA_STEPS)}
            ea_step_val = explicit_ea
            ea_done_val = 0
            ea_hist_val = {explicit_ea: {"by": user_cn, "at": now}} if explicit_ea else {}

        def _do(conn, cur, is_sq):
            cur.execute(self._q("SELECT number FROM demands WHERE number = %s", is_sq), (num,))
            if cur.fetchone():
                return 409, {"error": "Demand %s already exists." % num}
            cur.execute(
                self._q(
                    "INSERT INTO demands (number, title, stage, priority, ea_lead, next_step, next_step_date, "
                    "tags_json, stage_history_json, ea_step, ea_step_done, ea_step_history_json, "
                    "created_by, created_at, updated_by, updated_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    is_sq,
                ),
                (
                    num, title, stage, priority, ea_lead, next_step, next_step_date,
                    json.dumps(tags, ensure_ascii=False),
                    json.dumps(history, ensure_ascii=False),
                    ea_step_val, ea_done_val, json.dumps(ea_hist_val, ensure_ascii=False),
                    user_cn, now, user_cn, now,
                ),
            )
            self._log_activity(
                cur, is_sq, num, user_cn, "created",
                "%s added demand %s (stage %s)" % (user_cn, num, stage),
                {"stage": stage, "ea_step": ea_step_val, "priority": priority, "ea_lead": ea_lead},
                created_at=now,
            )
            conn.commit()
            return 201, {"number": num, "stage": stage, "ea_step": ea_step_val, "created_at": now, "version": 1}

        return self._run(_do)

    def update_demand(self, number, payload, user_cn):
        num = normalize_demand_number(number)
        if not num:
            return 400, {"error": "Invalid demand number."}
        payload = payload if isinstance(payload, dict) else {}

        def _do(conn, cur, is_sq):
            row = self._lock_demand_row(
                conn, cur, is_sq, num,
                columns="title, stage, priority, ea_lead, next_step, next_step_date, tags_json, stage_history_json, updated_by, updated_at, version",
            )
            if not row:
                return 404, {"error": "Demand %s not found." % num}
            cur_updated_by = row[8] or ""
            cur_updated_at = row[9] or ""
            cur_version = int(row[10] or 1)
            exp_ver = payload.get("expected_version")
            if exp_ver is not None and str(exp_ver).strip() != "":
                try:
                    exp_ver_int = int(exp_ver)
                except (TypeError, ValueError):
                    return 400, {"error": "Invalid expected_version."}
                if exp_ver_int != cur_version:
                    return 409, {
                        "error": "Demand %s was changed by %s; reload and try again." % (num, cur_updated_by or "another user"),
                        "updated_by": cur_updated_by,
                        "updated_at": cur_updated_at,
                        "version": cur_version,
                    }
            exp_ts = payload.get("expected_updated_at")
            if exp_ts is not None and str(exp_ts).strip() and str(exp_ts).strip() != cur_updated_at:
                return 409, {
                    "error": "Demand %s was changed by %s; reload and try again." % (num, cur_updated_by or "another user"),
                    "updated_by": cur_updated_by,
                    "updated_at": cur_updated_at,
                    "version": cur_version,
                }
            old = {
                "title": row[0] or "",
                "stage": row[1] or "Intake",
                "priority": row[2] or "Medium",
                "ea_lead": row[3] or "",
                "next_step": row[4] or "",
                "next_step_date": row[5] or "",
                "tags": _parse_json(row[6], []),
            }
            history = _parse_json(row[7], {})
            new = dict(old)

            if "title" in payload:
                new["title"] = _clean_single_line(payload.get("title"), MAX_TITLE_LEN)
            if "stage" in payload:
                st = normalize_stage(payload.get("stage"))
                if not st:
                    return 400, {"error": "Unknown stage. Use one of: %s." % ", ".join(STAGES)}
                new["stage"] = st
            if "priority" in payload:
                pr = normalize_priority(payload.get("priority"))
                if not pr:
                    return 400, {"error": "Unknown priority. Use Low, Medium, or High."}
                new["priority"] = pr
            if "ea_lead" in payload:
                new["ea_lead"] = _clean_single_line(payload.get("ea_lead"), 255)
            if "next_step" in payload:
                new["next_step"] = _clean_single_line(payload.get("next_step"), MAX_NEXT_STEP_LEN)
            if "next_step_date" in payload:
                raw_d = payload.get("next_step_date")
                nd = normalize_date(raw_d)
                if raw_d and not nd:
                    return 400, {"error": "Next step date must be YYYY-MM-DD."}
                new["next_step_date"] = nd
            if "tags" in payload:
                new["tags"] = normalize_tags(payload.get("tags"))

            diffs = {}
            for k in ("title", "stage", "priority", "ea_lead", "next_step", "next_step_date", "tags"):
                if new[k] != old[k]:
                    diffs[k] = {"old": old[k], "new": new[k]}
            if not diffs:
                return 200, {"number": num, "changed": 0}

            now = utc_now()
            col_map = {
                "title": ("title", new["title"]),
                "stage": ("stage", new["stage"]),
                "priority": ("priority", new["priority"]),
                "ea_lead": ("ea_lead", new["ea_lead"]),
                "next_step": ("next_step", new["next_step"]),
                "next_step_date": ("next_step_date", new["next_step_date"]),
                "tags": ("tags_json", json.dumps(new["tags"], ensure_ascii=False)),
            }
            set_parts = []
            set_params = []
            for k in diffs:
                col_name, col_val = col_map[k]
                set_parts.append("%s=%%s" % col_name)
                set_params.append(col_val)
            if "stage" in diffs:
                history[new["stage"]] = {"by": user_cn, "at": now}
                set_parts.append("stage_history_json=%s")
                set_params.append(json.dumps(history, ensure_ascii=False))
            set_parts.extend(("updated_by=%s", "updated_at=%s", "version=version+1"))
            set_params.extend((user_cn, now, num))
            cur.execute(
                self._q("UPDATE demands SET %s WHERE number=%%s" % ", ".join(set_parts), is_sq),
                tuple(set_params),
            )
            if "stage" in diffs:
                self._log_activity(
                    cur, is_sq, num, user_cn, "stage",
                    "%s moved stage: %s to %s" % (user_cn, old["stage"], new["stage"]),
                    {"from": old["stage"], "to": new["stage"]},
                    created_at=now,
                )
            other_fields = [k for k in diffs if k != "stage"]
            if other_fields:
                self._log_activity(
                    cur, is_sq, num, user_cn, "edited",
                    "%s updated %s" % (user_cn, ", ".join(other_fields)),
                    {k: diffs[k] for k in other_fields},
                    created_at=now,
                )
            conn.commit()
            return 200, {"number": num, "changed": len(diffs), "stage": new["stage"], "updated_at": now, "version": cur_version + 1}

        return self._run(_do)

    def move_stage(self, number, stage, user_cn):
        return self.update_demand(number, {"stage": stage}, user_cn)

    def move_ea_step(self, number, ea_step, user_cn, allowed_sn_states=None):
        num = normalize_demand_number(number)
        if not num:
            return 400, {"error": "Invalid demand number."}
        step = normalize_ea_step(ea_step)
        if not step:
            return 400, {"error": "Unknown EA sub-step. Use one of: %s." % ", ".join(EA_STEPS)}
        allowed_list = (
            normalize_sn_ea_states(allowed_sn_states)
            if allowed_sn_states is not None
            else list(DEFAULT_SN_EA_STATES)
        )
        allowed_low = {s.lower() for s in allowed_list}

        def _do(conn, cur, is_sq):
            row = self._lock_demand_row(
                conn, cur, is_sq, num,
                columns="ea_step, ea_step_done, ea_step_history_json, version",
            )
            if not row:
                return 404, {"error": "Demand %s not found." % num}
            cur.execute(
                self._q(
                    "SELECT state FROM demand_sn_snapshots WHERE demand_number = %s"
                    + ("" if is_sq else " FOR UPDATE"),
                    is_sq,
                ),
                (num,),
            )
            sn_row = cur.fetchone()
            cur_sn_state = str((sn_row[0] if sn_row else "") or "").strip()
            if not cur_sn_state or cur_sn_state.lower() not in allowed_low:
                return 409, {
                    "error": "ServiceNow moved this demand to %s - reload" % (cur_sn_state or "Pending sync"),
                    "sn_state": cur_sn_state,
                }
            old_step = row[0] if row[0] in EA_STEPS else ""
            old_done = bool(row[1])
            ea_hist = _parse_json(row[2], {})
            cur_version = int(row[3] or 1)
            if old_step == step and not old_done:
                return 200, {"number": num, "changed": 0, "ea_step": step, "version": cur_version}
            now = utc_now()
            ea_hist[step] = {"by": user_cn, "at": now}
            cur.execute(
                self._q(
                    "UPDATE demands SET ea_step=%s, ea_step_done=0, ea_step_history_json=%s, "
                    "updated_by=%s, updated_at=%s, version=version+1 WHERE number=%s",
                    is_sq,
                ),
                (step, json.dumps(ea_hist, ensure_ascii=False), user_cn, now, num),
            )
            self._log_activity(
                cur, is_sq, num, user_cn, "ea_step",
                "%s moved EA sub-step: %s to %s" % (user_cn, old_step or "none", step),
                {"from": old_step, "to": step},
                created_at=now,
            )
            conn.commit()
            return 200, {
                "number": num,
                "changed": 1,
                "ea_step": step,
                "ea_step_index": EA_STEPS.index(step),
                "updated_at": now,
                "version": cur_version + 1,
            }

        return self._run(_do)

    def upload_tap(self, raw_bytes, filename, user_cn, demand_number="", note=""):
        fname = safe_filename(filename, fallback="tap.docx")
        if not fname.lower().endswith(".docx"):
            return 400, {"error": "TAP upload must be a .docx file."}

        parsed_num = parse_demand_number_from_filename(fname)
        explicit_num = normalize_demand_number(demand_number) if demand_number else ""
        if demand_number and not explicit_num:
            return 400, {"error": "Demand number must match DMNDN followed by 7 digits (e.g. DMNDN0001234)."}
        if explicit_num and parsed_num and explicit_num != parsed_num:
            return 400, {
                "error": "Filename starts with %s, which does not match demand %s." % (parsed_num, explicit_num)
            }
        num = explicit_num or parsed_num
        if not num:
            return 400, {
                "error": "Could not find a DMNDN0000000 demand number at the start of '%s'. Enter the demand number to continue." % fname,
                "needs_number": True,
            }

        try:
            extracted = extract_docx(raw_bytes)
        except ValueError as exc:
            return 400, {"error": str(exc)}

        digest = hashlib.sha256(raw_bytes).hexdigest()
        clean_note = _clean_single_line(note, MAX_NOTE_LEN)
        now = utc_now()

        # Derive fallback title from filename stem (without number) or extracted heading
        stem = os.path.splitext(fname)[0]
        stem = re.sub(r"^DMNDN[0-9]{7}[_\s.-]*", "", stem, flags=re.IGNORECASE | re.ASCII)
        stem = re.sub(r"[_-]+", " ", stem).strip()
        fallback_title = stem[:MAX_TITLE_LEN] or (extracted["sections"][0]["heading"] if extracted["sections"] else "") or num

        def _do(conn, cur, is_sq):
            existing = self._lock_demand_row(conn, cur, is_sq, num, columns="number, title")
            created = False
            if not existing:
                created = True
                history = {"Intake": {"by": user_cn, "at": now}}
                cur.execute(
                    self._q(
                        "INSERT INTO demands (number, title, stage, priority, ea_lead, next_step, next_step_date, "
                        "tags_json, stage_history_json, ea_step, ea_step_done, ea_step_history_json, "
                        "created_by, created_at, updated_by, updated_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, '', 0, '{}', %s, %s, %s, %s)",
                        is_sq,
                    ),
                    (
                        num, fallback_title, "Intake", "Medium", user_cn, "Review uploaded TAP", "",
                        "[]", json.dumps(history, ensure_ascii=False),
                        user_cn, now, user_cn, now,
                    ),
                )
                self._log_activity(
                    cur, is_sq, num, user_cn, "created",
                    "%s created demand %s from TAP upload %s" % (user_cn, num, fname),
                    {"file_name": fname},
                    created_at=now,
                )
                self._lock_demand_row(conn, cur, is_sq, num, columns="number")

            cur.execute(
                self._q("SELECT COALESCE(MAX(rev), 0) FROM demand_tap_revisions WHERE demand_number = %s", is_sq),
                (num,),
            )
            next_rev = int((cur.fetchone() or (0,))[0] or 0) + 1
            rev_note = clean_note or ("Initial TAP intake" if next_rev == 1 else "TAP revision %d" % next_rev)
            cur.execute(
                self._q(
                    "INSERT INTO demand_tap_revisions "
                    "(demand_number, rev, file_name, uploaded_by, uploaded_at, note, size_bytes, sha256, docx_bytes, extracted_json) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    is_sq,
                ),
                (
                    num, next_rev, fname, user_cn, now, rev_note, len(raw_bytes), digest,
                    raw_bytes, json.dumps(extracted, ensure_ascii=False),
                ),
            )
            cur.execute(
                self._q("UPDATE demands SET updated_by=%s, updated_at=%s, version=version+1 WHERE number=%s", is_sq),
                (user_cn, now, num),
            )
            self._log_activity(
                cur, is_sq, num, user_cn, "tap_upload",
                "%s uploaded TAP v%d (%s)" % (user_cn, next_rev, fname),
                {"rev": next_rev, "file_name": fname, "size_bytes": len(raw_bytes), "sha256": digest, "note": rev_note},
                created_at=now,
            )
            conn.commit()
            return 201, {
                "number": num,
                "created": created,
                "rev": next_rev,
                "file_name": fname,
                "size_bytes": len(raw_bytes),
                "sha256": digest,
                "uploaded_at": now,
                "stats": extracted.get("stats", {}),
            }

        for attempt in range(2):
            try:
                return self._run(_do)
            except Exception as exc:
                if self._is_tap_concurrency_err(exc):
                    if attempt == 0:
                        continue
                    return 409, {"error": "Someone uploaded at the same time - try again"}
                raise

    def get_tap_revision_bytes(self, number, rev):
        num = normalize_demand_number(number)
        if not num:
            return None
        try:
            rev_int = int(rev)
        except (TypeError, ValueError):
            return None

        def _do(conn, cur, is_sq):
            cur.execute(
                self._q(
                    "SELECT file_name, docx_bytes FROM demand_tap_revisions WHERE demand_number = %s AND rev = %s",
                    is_sq,
                ),
                (num, rev_int),
            )
            row = cur.fetchone()
            if not row:
                return None
            return safe_filename(row[0], fallback="%s_v%d.docx" % (num, rev_int)), bytes(row[1])

        return self._run(_do)

    def _validate_attachment(self, cur, is_sq, num, raw_bytes, filename):
        fname = safe_filename(filename, fallback="attachment.bin")
        ext = os.path.splitext(fname)[1].lower()
        if ext not in ALLOWED_ATTACHMENT_EXTS:
            return None, "File type '%s' is not allowed. Allowed types: %s." % (
                ext or "(none)", ", ".join(ALLOWED_ATTACHMENT_EXTS)
            )
        if not raw_bytes:
            return None, "Attachment is empty."
        if len(raw_bytes) > MAX_ATTACHMENT_BYTES:
            return None, "Attachment exceeds %d MB per-file limit." % (MAX_ATTACHMENT_BYTES // (1024 * 1024))
        cur.execute(
            self._q(
                "SELECT COALESCE(SUM(CASE WHEN sha256 <> '' THEN size_bytes ELSE 0 END), 0) "
                "FROM demand_attachments WHERE demand_number = %s",
                is_sq,
            ),
            (num,),
        )
        used = int((cur.fetchone() or (0,))[0] or 0)
        if used + len(raw_bytes) > MAX_DEMAND_ATTACHMENTS_BYTES:
            return None, "Attachment would exceed the %d MB total limit for demand %s." % (
                MAX_DEMAND_ATTACHMENTS_BYTES // (1024 * 1024), num
            )
        return fname, ""

    def add_message(self, number, body_text, user_cn, parent_id=None, attachment=None, explicit_mentions=None):
        num = normalize_demand_number(number)
        if not num:
            return 400, {"error": "Invalid demand number."}
        body = _clean_text(body_text, MAX_MESSAGE_LEN)
        if not body:
            return 400, {"error": "Message body is required."}
        pid = None
        if parent_id not in (None, "", 0):
            try:
                pid = int(parent_id)
            except (TypeError, ValueError):
                return 400, {"error": "Invalid parent_id."}

        att_raw = None
        att_name = ""
        att_ctype = "application/octet-stream"
        att_label = "Other"
        if attachment:
            try:
                att_raw, att_name = decode_base64_file(attachment, MAX_ATTACHMENT_BYTES, default_name="attachment.bin")
            except ValueError as exc:
                return 400, {"error": str(exc)}
            att_ctype = _clean_single_line(attachment.get("content_type") or "application/octet-stream", 128)
            auto = attachment.get("label", "auto") == "auto"
            att_label, rule = infer_artifact_label(att_name) if auto else (
                normalize_artifact_label(attachment.get("label")), "")

        now = utc_now()

        def _do(conn, cur, is_sq):
            if att_raw is not None:
                found = self._lock_demand_row(conn, cur, is_sq, num, columns="number")
            else:
                cur.execute(self._q("SELECT number FROM demands WHERE number = %s", is_sq), (num,))
                found = cur.fetchone()
            if not found:
                return 404, {"error": "Demand %s not found." % num}
            if pid is not None:
                cur.execute(
                    self._q("SELECT id FROM demand_messages WHERE id = %s AND demand_number = %s", is_sq),
                    (pid, num),
                )
                if not cur.fetchone():
                    return 404, {"error": "Parent message not found."}
            if att_raw is not None:
                vname, verr = self._validate_attachment(cur, is_sq, num, att_raw, att_name)
                if verr:
                    return 400, {"error": verr}
                att_name_clean = vname
            else:
                att_name_clean = ""

            seen_users = self._seen_users_in_cur(cur, is_sq, extra_user=user_cn)
            mentions, mention_hints = resolve_mentions(body, known_users=seen_users, explicit_mentions=explicit_mentions)

            cur.execute(
                self._q(
                    "INSERT INTO demand_messages (demand_number, parent_id, author, created_at, body, edited_at, mentions_json) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    is_sq,
                ),
                (num, pid, user_cn, now, body, "", json.dumps(mentions, ensure_ascii=False)),
            )
            msg_id = int(cur.lastrowid)

            att_info = None
            if att_raw is not None:
                digest = hashlib.sha256(att_raw).hexdigest()
                cur.execute(
                    self._q(
                        "INSERT INTO demand_attachments "
                        "(demand_number, message_id, file_name, content_type, size_bytes, sha256, file_bytes, uploaded_by, uploaded_at, label, label_auto, label_rule) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        is_sq,
                    ),
                    (num, msg_id, att_name_clean, att_ctype, len(att_raw), digest, att_raw, user_cn, now, att_label, int(auto), rule),
                )
                att_info = {
                    "id": int(cur.lastrowid),
                    "file_name": att_name_clean,
                    "size_bytes": len(att_raw),
                    "sha256": digest,
                    "label": att_label, "label_auto": auto, "label_rule": rule,
                }

            # Mark author as having read up to this message
            self._upsert_read_in_cur(cur, is_sq, num, user_cn, msg_id, now)
            cur.execute(
                self._q("UPDATE demands SET updated_by=%s, updated_at=%s WHERE number=%s", is_sq),
                (user_cn, now, num),
            )
            act_summary = "%s posted a message" % user_cn
            if att_info:
                act_summary += " with attachment %s" % att_info["file_name"]
            self._log_activity(
                cur, is_sq, num, user_cn, "message", act_summary,
                {"message_id": msg_id, "parent_id": pid, "mentions": mentions, "attachment": att_info["file_name"] if att_info else ""},
                created_at=now,
            )
            conn.commit()
            return 201, {
                "id": msg_id,
                "demand_number": num,
                "parent_id": pid,
                "author": user_cn,
                "created_at": now,
                "body": body,
                "mentions": mentions,
                "mention_hints": mention_hints,
                "attachment": att_info,
            }

        return self._run(_do)

    def edit_message(self, number, message_id, body_text, user_cn, explicit_mentions=None):
        num = normalize_demand_number(number)
        if not num:
            return 400, {"error": "Invalid demand number."}
        try:
            mid = int(message_id)
        except (TypeError, ValueError):
            return 400, {"error": "Invalid message ID."}
        body = _clean_text(body_text, MAX_MESSAGE_LEN)
        if not body:
            return 400, {"error": "Message body is required."}
        now = utc_now()

        def _do(conn, cur, is_sq):
            cur.execute(
                self._q("SELECT author, body, mentions_json FROM demand_messages WHERE id = %s AND demand_number = %s", is_sq),
                (mid, num),
            )
            row = cur.fetchone()
            if not row:
                return 404, {"error": "Message not found."}
            if not _same_user(row[0], user_cn):
                return 403, {"error": "You can only edit your own messages."}
            seen_users = self._seen_users_in_cur(cur, is_sq, extra_user=user_cn)
            # re-gate: an edit keeps the people it already mentioned (by CN) when their mention is still in the text
            kept = [m for m in _parse_json(row[2], []) if isinstance(m, str) and m.strip()]
            explicit = list(explicit_mentions or []) + kept
            mentions, mention_hints = resolve_mentions(body, known_users=seen_users, explicit_mentions=explicit)
            cur.execute(
                self._q(
                    "UPDATE demand_messages SET body = %s, edited_at = %s, mentions_json = %s WHERE id = %s",
                    is_sq,
                ),
                (body, now, json.dumps(mentions, ensure_ascii=False), mid),
            )
            cur.execute(
                self._q("UPDATE demands SET updated_by=%s, updated_at=%s WHERE number=%s", is_sq),
                (user_cn, now, num),
            )
            self._log_activity(
                cur, is_sq, num, user_cn, "message_edit",
                "%s edited message #%d" % (user_cn, mid),
                {"message_id": mid},
                created_at=now,
            )
            conn.commit()
            return 200, {"id": mid, "body": body, "edited_at": now, "mentions": mentions, "mention_hints": mention_hints}

        return self._run(_do)

    def _upsert_read_in_cur(self, cur, is_sq, num, user_cn, msg_id, now):
        if not user_cn:
            return
        cur.execute(
            self._q(
                "SELECT last_read_message_id FROM demand_user_reads WHERE demand_number = %s AND user_cn = %s",
                is_sq,
            ),
            (num, user_cn),
        )
        row = cur.fetchone()
        if row:
            new_id = max(int(row[0] or 0), int(msg_id or 0))
            cur.execute(
                self._q(
                    "UPDATE demand_user_reads SET last_read_at = %s, last_read_message_id = %s "
                    "WHERE demand_number = %s AND user_cn = %s",
                    is_sq,
                ),
                (now, new_id, num, user_cn),
            )
        else:
            cur.execute(
                self._q(
                    "INSERT INTO demand_user_reads (demand_number, user_cn, last_read_at, last_read_message_id) "
                    "VALUES (%s, %s, %s, %s)",
                    is_sq,
                ),
                (num, user_cn, now, int(msg_id or 0)),
            )

    def mark_read(self, number, user_cn, up_to_message_id=None):
        num = normalize_demand_number(number)
        if not num:
            return 400, {"error": "Invalid demand number."}
        now = utc_now()

        def _do(conn, cur, is_sq):
            cur.execute(self._q("SELECT number FROM demands WHERE number = %s", is_sq), (num,))
            if not cur.fetchone():
                return 404, {"error": "Demand %s not found." % num}
            if up_to_message_id is None:
                cur.execute(
                    self._q("SELECT COALESCE(MAX(id), 0) FROM demand_messages WHERE demand_number = %s", is_sq),
                    (num,),
                )
                mid = int((cur.fetchone() or (0,))[0] or 0)
            else:
                try:
                    mid = int(up_to_message_id)
                except (TypeError, ValueError):
                    return 400, {"error": "Invalid message ID."}
            self._upsert_read_in_cur(cur, is_sq, num, user_cn, mid, now)
            conn.commit()
            return 200, {"number": num, "last_read_message_id": mid, "last_read_at": now}

        return self._run(_do)

    def add_attachment(self, number, raw_bytes, filename, user_cn, content_type="application/octet-stream", label="auto"):
        num = normalize_demand_number(number)
        if not num:
            return 400, {"error": "Invalid demand number."}
        now = utc_now()
        ctype = _clean_single_line(content_type or "application/octet-stream", 128)
        auto = label == "auto"
        clean_label, rule = infer_artifact_label(filename) if auto else (normalize_artifact_label(label, default=""), "")
        if not clean_label:
            return 400, {"error": "Unknown artifact label. Use one of: %s." % ", ".join(ARTIFACT_LABELS)}

        def _do(conn, cur, is_sq):
            if not self._lock_demand_row(conn, cur, is_sq, num, columns="number"):
                return 404, {"error": "Demand %s not found." % num}
            vname, verr = self._validate_attachment(cur, is_sq, num, raw_bytes, filename)
            if verr:
                return 400, {"error": verr}
            digest = hashlib.sha256(raw_bytes).hexdigest()
            cur.execute(
                self._q(
                    "INSERT INTO demand_attachments "
                    "(demand_number, message_id, file_name, content_type, size_bytes, sha256, file_bytes, uploaded_by, uploaded_at, label, label_auto, label_rule) "
                    "VALUES (%s, NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    is_sq,
                ),
                (num, vname, ctype, len(raw_bytes), digest, raw_bytes, user_cn, now, clean_label, int(auto), rule),
            )
            att_id = int(cur.lastrowid)
            cur.execute(
                self._q("UPDATE demands SET updated_by=%s, updated_at=%s WHERE number=%s", is_sq),
                (user_cn, now, num),
            )
            self._log_activity(
                cur, is_sq, num, user_cn, "attachment",
                "%s uploaded artifact %s (%s)" % (user_cn, vname, clean_label),
                {"attachment_id": att_id, "file_name": vname, "label": clean_label, "size_bytes": len(raw_bytes), "sha256": digest},
                created_at=now,
            )
            conn.commit()
            return 201, {
                "id": att_id,
                "file_name": vname,
                "label": clean_label, "label_auto": auto, "label_rule": rule,
                "size_bytes": len(raw_bytes),
                "sha256": digest,
                "uploaded_at": now,
            }

        return self._run(_do)

    def update_attachment_label(self, number, att_id, label, user_cn):
        num = normalize_demand_number(number)
        if not num:
            return 400, {"error": "Invalid demand number."}
        try:
            aid = int(att_id)
        except (TypeError, ValueError):
            return 400, {"error": "Invalid attachment ID."}
        new_label = normalize_artifact_label(label, default="")
        if not new_label:
            return 400, {"error": "Unknown artifact label. Use one of: %s." % ", ".join(ARTIFACT_LABELS)}
        now = utc_now()

        def _do(conn, cur, is_sq):
            cur.execute(
                self._q(
                    "SELECT file_name, label FROM demand_attachments WHERE id = %s AND demand_number = %s",
                    is_sq,
                ),
                (aid, num),
            )
            row = cur.fetchone()
            if not row:
                return 404, {"error": "Attachment not found."}
            fname = row[0] or ""
            old_label = normalize_artifact_label(row[1], default="Other")
            if old_label == new_label:
                return 200, {"id": aid, "file_name": fname, "label": new_label, "changed": 0}
            cur.execute(
                self._q("UPDATE demand_attachments SET label = %s, label_auto = 0, label_rule = '' WHERE id = %s AND demand_number = %s", is_sq),
                (new_label, aid, num),
            )
            cur.execute(
                self._q("UPDATE demands SET updated_by=%s, updated_at=%s WHERE number=%s", is_sq),
                (user_cn, now, num),
            )
            self._log_activity(
                cur, is_sq, num, user_cn, "attachment_label",
                "%s changed label on %s (%s -> %s)" % (user_cn, fname, old_label, new_label),
                {"attachment_id": aid, "file_name": fname, "from": old_label, "to": new_label},
                created_at=now,
            )
            conn.commit()
            return 200, {"id": aid, "file_name": fname, "label": new_label, "changed": 1}

        return self._run(_do)

    def get_attachment_bytes(self, number, att_id):
        num = normalize_demand_number(number)
        if not num:
            return None
        try:
            aid = int(att_id)
        except (TypeError, ValueError):
            return None

        def _do(conn, cur, is_sq):
            cur.execute(
                self._q(
                    "SELECT file_name, content_type, file_bytes FROM demand_attachments "
                    "WHERE id = %s AND demand_number = %s",
                    is_sq,
                ),
                (aid, num),
            )
            row = cur.fetchone()
            if not row or not row[2]:
                return None
            return (
                safe_filename(row[0], fallback="artifact.bin"),
                row[1] or "application/octet-stream",
                bytes(row[2]),
            )

        return self._run(_do)

    def promote_attachment_to_tap(self, number, att_id, user_cn):
        """Promote a downloaded ServiceNow .docx attachment into a new TAP revision via upload_tap."""
        num = normalize_demand_number(number)
        if not num:
            return 400, {"error": "Invalid demand number."}
        try:
            aid = int(att_id)
        except (TypeError, ValueError):
            return 400, {"error": "Invalid attachment ID."}

        def _fetch(conn, cur, is_sq):
            cur.execute(
                self._q(
                    "SELECT file_name, file_bytes, source FROM demand_attachments "
                    "WHERE id = %s AND demand_number = %s",
                    is_sq,
                ),
                (aid, num),
            )
            return cur.fetchone()

        row = self._run(_fetch)
        if not row:
            return 404, {"error": "Attachment not found."}
        fname = safe_filename(row[0], fallback="attachment.docx")
        raw_bytes = bytes(row[1]) if row[1] else b""
        source = (row[2] or "portal").strip().lower()
        if source != "servicenow":
            return 400, {"error": "Only ServiceNow attachments can be promoted to TAP here."}
        if not fname.lower().endswith(".docx"):
            return 400, {"error": "Only .docx attachments can be used as a TAP."}
        if not raw_bytes:
            return 400, {"error": "Attachment bytes were not downloaded (metadata only)."}
        return self.upload_tap(
            raw_bytes,
            fname,
            user_cn,
            demand_number=num,
            note="from ServiceNow attachment %s" % fname,
        )

    def add_decision(self, number, body_text, user_cn, source_message_id=None):
        num = normalize_demand_number(number)
        if not num:
            return 400, {"error": "Invalid demand number."}
        src_id = None
        if source_message_id not in (None, "", 0):
            try:
                src_id = int(source_message_id)
            except (TypeError, ValueError):
                return 400, {"error": "Invalid source_message_id."}
        body = _clean_text(body_text, MAX_DECISION_LEN)
        now = utc_now()

        def _do(conn, cur, is_sq):
            cur.execute(self._q("SELECT number FROM demands WHERE number = %s", is_sq), (num,))
            if not cur.fetchone():
                return 404, {"error": "Demand %s not found." % num}
            dec_body = body
            if src_id is not None:
                cur.execute(
                    self._q("SELECT body FROM demand_messages WHERE id = %s AND demand_number = %s", is_sq),
                    (src_id, num),
                )
                mrow = cur.fetchone()
                if not mrow:
                    return 404, {"error": "Source message not found."}
                if not dec_body:
                    dec_body = _clean_text(mrow[0], MAX_DECISION_LEN)
                cur.execute(
                    self._q(
                        "SELECT id FROM demand_decisions WHERE demand_number = %s AND source_message_id = %s",
                        is_sq,
                    ),
                    (num, src_id),
                )
                if cur.fetchone():
                    return 409, {"error": "A decision is already recorded for this message."}
            if not dec_body:
                return 400, {"error": "Decision text is required."}
            cur.execute(
                self._q(
                    "INSERT INTO demand_decisions (demand_number, body, decided_by, decided_at, source_message_id) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    is_sq,
                ),
                (num, dec_body, user_cn, now, src_id),
            )
            dec_id = int(cur.lastrowid)
            cur.execute(
                self._q("UPDATE demands SET updated_by=%s, updated_at=%s WHERE number=%s", is_sq),
                (user_cn, now, num),
            )
            self._log_activity(
                cur, is_sq, num, user_cn, "decision",
                "%s recorded a decision" % user_cn + (" from message #%d" % src_id if src_id else ""),
                {"decision_id": dec_id, "source_message_id": src_id},
                created_at=now,
            )
            conn.commit()
            return 201, {
                "id": dec_id,
                "body": dec_body,
                "decided_by": user_cn,
                "decided_at": now,
                "source_message_id": src_id,
            }

        return self._run(_do)

    def has_demand(self, number):
        def read(conn, cur, sq):
            cur.execute(self._q("SELECT number FROM demands WHERE number=%s", sq), (number,))
            return bool(cur.fetchone())
        return self._run(read)

    @staticmethod
    def _review_expired(created, sources):
        now = datetime.datetime.fromisoformat(utc_now().rstrip("Z"))
        started = datetime.datetime.fromisoformat(created.rstrip("Z"))
        # Keep the older jobs' allowance. Live reviews can also retry the first call without a cap.
        parts = int(sources.get("parts") or 0)
        asks = parts + 2 + bool(sources["max_tokens"]) if "max_tokens" in sources else 2 * (parts + 1)
        timeout = int(sources.get("model_timeout", 600 if "max_tokens" in sources else 180))
        return (now - started).total_seconds() > asks * timeout + 600

    def cache_attachment_text(self, extract, limit=None, number=None):
        """EE only. Fetch one blob at a time and commit each completed version."""
        def populate(conn, cur, sq):
            cur.execute(TEXT_DDL + ("" if sq else MYSQL_TABLE_OPTS))
            sql = "SELECT a.id" + TEXT_JOIN + "WHERE " + TEXT_PENDING
            args = [PDF_MISSING, int(bool(shutil.which("pdftotext")))]
            if number:
                sql += " AND a.demand_number=%s"
                args.append(number)
            sql += " ORDER BY a.id"
            if limit is not None:
                sql += " LIMIT %s"
                args.append(max(0, int(limit)))
            cur.execute(self._q(sql, sq), tuple(args))
            ids = cur.fetchall()
            for aid, in ids:
                cur.execute(self._q("SELECT demand_number, file_name, sha256, sn_note, size_bytes, file_bytes "
                                    "FROM demand_attachments WHERE id=%s", sq), (aid,))
                row = cur.fetchone()
                if not row:
                    continue
                num, name, digest, note, size, raw = row
                status, content, reason = extract(name, raw, note, size)
                cur.execute(self._q("DELETE FROM demand_attachment_text WHERE attachment_id=%s", sq), (aid,))
                cur.execute(self._q("INSERT INTO demand_attachment_text "
                                    "(attachment_id,sha256,demand_number,file_name,status,chars,text,note,read_at) "
                                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", sq),
                            (aid, digest, num, name, status, len(content), content, reason, utc_now()))
                conn.commit()
            return len(ids)
        return self._run(populate)

    def attachment_text(self, number, attachments):
        """Attach cache metadata only to Ask evidence. Fetch text lazily, scoped to this version."""
        def load(aid, digest):
            def read(conn, cur, sq):
                cur.execute(self._q("SELECT text FROM demand_attachment_text WHERE demand_number=%s "
                                    "AND attachment_id=%s AND sha256=%s", sq), (number, aid, digest))
                row = cur.fetchone()
                return row[0] if row else ""
            return self._run(read)

        def metadata(conn, cur, sq):
            cur.execute(self._q("SELECT a.id,a.sha256,t.status,t.chars,t.note" + TEXT_JOIN +
                                "WHERE a.demand_number=%s", sq), (number,))
            return {(aid, digest): (status, chars, note) for aid, digest, status, chars, note in cur.fetchall()}
        try:
            versions = self._run(metadata)
        except Exception as exc:
            # During rollout the first job may not have created the table yet.
            if exc.args[:1] != (1146,) and "no such table: demand_attachment_text" not in str(exc):
                raise
            return
        for item in attachments:
            key = item["id"], item["sha256"]
            status, chars, note = versions.get(key, (None, 0, ""))
            item.update(text_status=status, text_chars=chars, text_note=note)
            if status == "read":
                item["text"] = lambda key=key: load(*key)

    def signal_reviews(self, limit):
        """Publish the batch only after the EE has finished caching attachments."""
        def write(conn, cur, sq):
            cur.execute(self._q("UPDATE demand_sync_meta SET review_limit=%s WHERE id=1", sq), (max(0, limit),))
            conn.commit()
        self._run(write)

    def claim_reviews(self):
        def claim(conn, cur, sq):
            if sq:
                cur.execute("BEGIN IMMEDIATE")
            cur.execute("SELECT review_limit FROM demand_sync_meta WHERE id=1" + ("" if sq else " FOR UPDATE"))
            row = cur.fetchone()
            if not row or not row[0]:
                return 0
            cur.execute("UPDATE demand_sync_meta SET review_limit=NULL WHERE id=1")
            conn.commit()
            return row[0]
        return self._run(claim)

    def act_input(self, num, full=False, session=None, cached=False, live=False):
        """Hash immutable file digests and current text in one snapshot. Poll times are not input."""
        def read(conn, cur, sq):
            if sq and not conn.in_transaction:
                cur.execute("BEGIN")

            def rows(sql):
                cur.execute(self._q(sql, sq), (num,))
                return list(cur.fetchall())

            demand = rows("SELECT created_at FROM demands WHERE number=%s")
            if not demand:
                raise ValueError("Unknown demand")
            tap = rows("SELECT rev, uploaded_by, uploaded_at, sha256" + (", docx_bytes" if full else "") +
                       " FROM demand_tap_revisions WHERE demand_number=%s ORDER BY rev DESC LIMIT 1")
            sn = rows("SELECT short_description, description, extra_fields_json, read_at, last_diff_at "
                      "FROM demand_sn_snapshots WHERE demand_number=%s")
            fields, snapshot = {}, {}
            if live:
                keys = "title,stage,priority,ea_lead,next_step,next_step_date,tags_json,ea_step,ea_step_done,ea_fields_json"
                fields = dict(zip(keys.split(","), rows("SELECT " + keys + " FROM demands WHERE number=%s")[0]))
                fields["number"] = num
                keys = "state,requested_by,portfolio,business_unit,opened_at,due_date,assignment_group,sys_id,sys_updated_on,sn_url"
                if sn:
                    snapshot = dict(zip(keys.split(","), rows("SELECT " + keys +
                                    " FROM demand_sn_snapshots WHERE demand_number=%s")[0]))
                try:
                    files = rows("SELECT a.file_name,a.sha256,a.uploaded_at,a.sn_note,a.sn_removed_at,a.sn_updated_on,"
                                 + ("t.text" if full else "NULL") + ",t.status,t.note" + TEXT_JOIN +
                                 "WHERE a.demand_number=%s ORDER BY a.id")
                except Exception as exc:
                    if exc.args[:1] != (1146,) and "no such table: demand_attachment_text" not in str(exc):
                        raise
                    files = rows("SELECT file_name,sha256,uploaded_at,sn_note,sn_removed_at,sn_updated_on,NULL,NULL,NULL "
                                 "FROM demand_attachments WHERE demand_number=%s ORDER BY id")
            elif cached:
                files = rows("SELECT a.file_name,a.sha256,a.uploaded_at,a.sn_note,a.sn_removed_at,a.sn_updated_on,"
                             "t.text,t.status,t.note" + TEXT_JOIN + "WHERE a.demand_number=%s ORDER BY a.id")
                if any(not f[7] for f in files):
                    raise ValueError("Attachment changed during review. Retry after sync.")
            else:
                files = rows("SELECT file_name, sha256, uploaded_at, sn_note, sn_removed_at, sn_updated_on" +
                             (", file_bytes" if full else "") + " FROM demand_attachments WHERE demand_number=%s ORDER BY id")
            msgs = rows("SELECT id, author, body, created_at, edited_at FROM demand_messages WHERE demand_number=%s ORDER BY id")
            last = rows("SELECT input_hash, status, created_at, sources_json FROM demand_act_reviews "
                        "WHERE demand_number=%s ORDER BY id DESC LIMIT 1")
            sources = json.loads(last[0][3]) if last else {}
            expired = bool(last and last[0][1] == "running" and self._review_expired(last[0][2], sources))
            title, desc, extra, read_at, diff = sn[0] if sn else ("", "", "", "", "")
            extra = [ef for ef in _parse_json(extra, []) if isinstance(ef, dict) and ef.get("field")]
            stamps = [demand[0][0], diff or "", tap[0][2] if tap else ""]
            stamps.extend(max(m[3], m[4] or "") for m in msgs)
            stamps.extend(max(f[2], f[4] or "", f[5] or "") for f in files)
            key = [tap[0][:4] if tap else [], title, desc, extra,
                   [(f[0], f[1], f[3], bool(f[4])) for f in files], [m[:3] for m in msgs]]
            if live:
                # Accepted suggestions are outputs. Accepting one must leave the others actionable.
                key.extend([snapshot, {k: v for k, v in fields.items() if k != "ea_fields_json"},
                            [f[7:] for f in files]])
                fields["tags"] = _parse_json(fields.pop("tags_json"), [])
                fields["EA fields"] = {k: v.get("value") for k, v in _parse_json(fields.pop("ea_fields_json"), {}).items()}
            digest = act_digest(key)                      # re-gate: the material only - the portal has no pdftotext
            # a review that could not read a PDF is asked again once the job's EE has the reader (not part of the hash)
            pdf_retry = bool(last and any(f[0].lower().endswith(".pdf") for f in files) and shutil.which("pdftotext")
                             and any(str(u).endswith((" - " + PDF_MISSING, " - not read: " + PDF_MISSING)) for u in (sources.get("unread") or ())))
            return dict(number=num, fields=fields, snapshot=snapshot, tap=tap[0] if tap else None, title=title, description=desc or "",
                        extra=extra, read_at=read_at, files=files, messages=msgs, input_hash=digest,
                        changed_at=max(t.replace(" ", "T").rstrip("Z") for t in stamps),
                        changed=expired or pdf_retry or not last or last[0][0] != digest)
        return read(*session) if session else self._run(read)

    def act_queue(self, limit, only="", require_text=False, live=False):
        if only:
            if not re.fullmatch(r"DMNDN[0-9]{7}", only):
                raise ValueError("Invalid demand number")
            return [only], 0

        def collect(conn, cur, sq):
            waiting = set()
            if require_text:
                cur.execute(self._q("SELECT DISTINCT a.demand_number" + TEXT_JOIN + "WHERE " + TEXT_PENDING, sq),
                            (PDF_MISSING, int(bool(shutil.which("pdftotext")))))
                waiting = {row[0] for row in cur.fetchall()}
            cur.execute("SELECT number FROM demands")
            pending = []
            for num, in cur.fetchall():
                row = self.act_input(num, session=(conn, cur, sq), live=live)
                if live and (review_blocked(row["snapshot"].get("state")) or any(not f[7] for f in row["files"])):
                    continue
                if row["changed"]:
                    pending.append((row["changed_at"], num))
            return sorted(pending), waiting
        pending, waiting = self._run(collect)
        limit = max(0, int(limit))
        ready = [n for _, n in pending if n not in waiting][:limit]
        return ready, len(pending) - len(ready)

    def review_events(self, after):
        """Forward review lifecycle events to the portal journal without any document text."""
        def read(conn, cur, sq):
            cur.execute(self._q("SELECT id, demand_number, created_at, actor, kind, details_json FROM demand_activity "
                                "WHERE id>%s AND kind IN ('act_running','act_ready','act_failed') ORDER BY id LIMIT 200", sq),
                        (after,))
            events = []
            for k, n, t, u, status, raw in cur.fetchall():
                details = _parse_json(raw, {})
                event = dict(event="demand_act_review", activity_id=k, number=n, at=t, user=u, status=status,
                             review_id=details.get("review_id"))
                event.update({key: details[key] for key in REVIEW_FAILURE_KEYS if key in details})
                events.append(event)
            return events
        return self._run(read)

    def review_outdated(self, num, digest, sources, session=None):
        current = self.act_input(num, session=session, live=bool(sources.get("trigger")))
        tap = current["tap"]
        rev = tap[0] if tap else 0
        reviewed = sources.get("rev", 0)
        if reviewed != rev:
            return dict(tap_rev_now=rev, reviewed_rev=reviewed, changed_at=tap[2] if tap else None,
                        by=tap[1] if tap else None)
        if digest != current["input_hash"]:
            return dict(changed=True)
        return None

    def _act_states(self, conn, cur, sq, numbers, user):
        if not numbers:
            return {}
        marks = ",".join(["%s"] * len(numbers))
        cur.execute(self._q(
            "SELECT d.number,d.act_request_json,a.job_id,a.status,a.created_at,a.sources_json,a.id,"
            "a.input_hash FROM demands d "
            "LEFT JOIN demand_act_reviews a ON a.demand_number=d.number AND a.id="
            "(SELECT MAX(b.id) FROM demand_act_reviews b WHERE b.demand_number=d.number) "
            "WHERE d.number IN (%s)" % marks, sq), tuple(numbers))
        states = {}
        for num, raw, job, status, created, sources, rid, digest in cur.fetchall():
            req = _parse_json(raw, {})
            src = _parse_json(sources, {})
            pending = ended = None
            if status == "running" and self._review_expired(created, src):
                status = "failed"
            if req and req["job_id"] != job:
                if req.get("ended"):
                    ended = dict(job_id=req["job_id"], status=req["ended"])
                elif not self._review_expired(req["at"], {}):
                    pending = dict(job_id=req["job_id"], by=display_name(req["cn"]), at=req["at"])
            label = (status or "").capitalize()
            outdated = self.review_outdated(num, digest, src, (conn, cur, sq)) if status == "ready" else None
            if outdated:
                label = "Outdated"
            if pending:
                label = "Requested"
            active = pending["job_id"] if pending else (job if status == "running" else None)
            mine = bool(active and req.get("job_id") == active and req["cn"] == user)
            states[num] = dict(act_review_id=rid, act_outdated=outdated, act_request=pending, act_ended=ended, act_status=label, act_job_id=active or job,
                               act_mine=mine, act_ready_job=job if status == "ready" else None,
                               act_ran_at=created or "", act_ran_by=display_name(src.get("by")) if src.get("by") else "")
        return states

    def act_states(self, numbers, user):
        def read(conn, cur, sq):
            return self._act_states(conn, cur, sq, numbers, user)
        states = self._run(read)
        return self._run(read) if self._refresh_act(states) else states

    def _refresh_act(self, states):
        """Check open jobs in batches, outside the read transaction. Reread after a terminal result."""
        active = {num: s["act_job_id"] for num, s in states.items() if s["act_job_id"] and s["act_status"] in ("Requested", "Running")}
        if not active:
            return False
        jobs = self.job_states(set(active.values()))
        for num, job in active.items():
            if states[num]["act_request"] and jobs.get(job) == "running":
                states[num]["act_aap_started"] = True
        done = {job: status for job, status in jobs.items() if status in self.job_done}
        if not done:
            return False

        def close(conn, cur, sq):
            for num, job in sorted(active.items()):
                if job in done:
                    self._close_act(conn, cur, sq, num, job, done[job])
            conn.commit()
        self._run(close)
        return True

    def _close_act(self, conn, cur, sq, num, job, status):
        # The worker may have committed a review during the AAP lookup. Recheck under its lock.
        row = self._lock_demand_row(conn, cur, sq, num, "act_request_json")
        if not row:
            return
        req = _parse_json(row[0], {})
        cur.execute(self._q("SELECT id,status FROM demand_act_reviews WHERE demand_number=%s AND job_id=%s "
                            "ORDER BY id DESC LIMIT 1" + ("" if sq else " FOR UPDATE"), sq), (num, job))
        review = cur.fetchone()
        if review and review[1] == "running":
            cur.execute(self._q("UPDATE demand_act_reviews SET status='failed',error=%s WHERE id=%s", sq),
                        ("Job ended (%s) before ACT answered" % status, review[0]))
            self._log_activity(cur, sq, num, "ACT", "act_failed", "ACT review failed", {"review_id": review[0]})
        if req.get("job_id") == job:
            cur.execute(self._q("UPDATE demands SET act_request_json=%s WHERE number=%s", sq),
                        (None if review else json.dumps(dict(req, ended=status)), num))

    def publish_history(self, num):
        try:
            self._retry_publish_schema()
            return [] if self.publish_error else self._publish_history(num)
        except Exception as exc:
            _log.warning("Demands publish_history failed: %r", exc)
            problem = self._publish_problem(exc)
            if self.publish_error:
                return []
            raise RuntimeError(problem) from exc

    def _publish_history(self, num):
        def read(conn, cur, sq):
            cur.execute(self._q("SELECT id, requested_by, requested_at, note, state_from, state_to, items, "
                                "status, job_id, result, finished_at FROM demand_publish "
                                "WHERE demand_number=%s ORDER BY id DESC LIMIT 100", sq), (num,))
            return [dict(id=i, by=actor, at=at, note=note, state_from=old, state_to=new,
                         items=_parse_json(items, []), status=status, job_id=job,
                         result=_parse_json(result, []), finished_at=end)
                    for i, actor, at, note, old, new, items, status, job, result, end in cur.fetchall()]
        rows = self._run(read)
        cutoff = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=10)).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ")
        if any(r["status"] == "queued" and r["job_id"] is None and r["at"] < cutoff for r in rows):
            def expire(conn, cur, sq):
                error = "SA-SNPUB-03: AAP launch not confirmed. Check Jobs and ServiceNow before publishing again."
                cur.execute(self._q("UPDATE demand_publish SET status='failed',finished_at=%s,result=%s "
                                    "WHERE demand_number=%s AND status='queued' AND job_id IS NULL "
                                    "AND requested_at < %s", sq), (utc_now(), json.dumps([{"error": error}]), num, cutoff))
                conn.commit()
            self._run(expire)
            rows = self._run(read)
        active = {r["job_id"] for r in rows if r["job_id"] and r["status"] in ("queued", "running")}
        if not active:
            return rows
        # AAP may cancel a job before the worker starts or interrupt it before its final commit.
        try:
            ended = {job for job, state in self.job_states(active).items() if state in self.job_done}
        except Exception:
            return rows  # AAP unavailable. Keep active requests until their status is known.
        if not ended:
            return rows

        def close(conn, cur, sq):
            detail = [{"error": "SA-SNPUB-03: Job ended without a final result. Check ServiceNow before resending."}]
            for job in ended:
                cur.execute(self._q("UPDATE demand_publish SET status='failed',finished_at=%s,result=%s "
                                    "WHERE demand_number=%s AND job_id=%s AND status IN ('queued','running')", sq),
                            (utc_now(), json.dumps(detail), num, job))
            conn.commit()
        self._run(close)
        return self._run(read)

    def publish_launch(self, request, actor, launch):
        """Commit before calling AAP. A fast worker may finish before launch returns."""
        num = request["number"]

        def queue(conn, cur, sq):
            if not self._lock_demand_row(conn, cur, sq, num):
                return 404, {"error": "Demand not found."}
            cur.execute(self._q("SELECT id, job_id FROM demand_publish WHERE demand_number=%s "
                                "AND status IN ('queued','running') ORDER BY id DESC LIMIT 1", sq), (num,))
            active = cur.fetchone()
            if active:
                return 409, {"error": "A publish for this demand is still running (#%s)" % active[0],
                             "job_id": active[1]}
            cur.execute(self._q("SELECT sys_id FROM demand_sn_snapshots WHERE demand_number=%s", sq), (num,))
            sid = (cur.fetchone() or [""])[0]
            if not sid or request.get("sn_sys_id") != sid:
                return 409, {"error": PUBLISH_CHANGED}
            if request["note"] and request.get("resend") is not True:
                # The default MySQL collation ignores case and accents.
                match = "note=%s" if sq else "BINARY note=BINARY %s"
                cur.execute(self._q("SELECT id, requested_at, requested_by FROM demand_publish "
                                    "WHERE demand_number=%s AND status IN ('ok','partial') AND " + match +
                                    " ORDER BY id DESC LIMIT 1", sq), (num, request["note"]))
                prior = cur.fetchone()
                if prior:
                    return 409, {"error": "This note was already published (#%s, %s, %s). "
                                 "Tick Send again to repeat." % tuple(prior), "duplicate_note": True}
            adds = {i["name"] for i in request["items"] if i.get("mode") == "add"}
            if adds and request.get("resend") is not True:
                # Until the next sync shows an uploaded file, the preview still offers "add" for it.
                cur.execute(self._q("SELECT id, requested_at, requested_by, result FROM demand_publish "
                                    "WHERE demand_number=%s AND status IN ('ok','partial') ORDER BY id DESC", sq), (num,))
                for prior_id, at, by, raw in cur.fetchall():
                    sent = sorted(adds & {r.get("item") for r in _parse_json(raw, []) if isinstance(r, dict) and r.get("ok")})
                    if sent:
                        return 409, {"error": "%s was already uploaded (#%s, %s, %s). Tick Send again to repeat."
                                     % (", ".join(sent), prior_id, at, by), "duplicate_note": True}
            cur.execute(self._q("INSERT INTO demand_publish (demand_number, sn_sys_id, requested_by, requested_at, "
                                "note, state_from, state_to, items, status) VALUES "
                                "(%s,%s,%s,%s,%s,%s,%s,%s,'queued')", sq),
                        (num, sid, actor, utc_now(), request["note"], request["state_from"],
                         request["state_to"], json.dumps(request["items"])))
            pid = cur.lastrowid
            self._log_activity(cur, sq, num, actor, "publish", "Requested ServiceNow publish #%s" % pid)
            conn.commit()
            return pid

        try:
            self._retry_publish_schema()
            if self.publish_error:
                return 503, {"error": self.publish_error}
            pid = self._run(queue)
        except Exception as exc:
            return 503, {"error": self._publish_problem(exc)}
        if isinstance(pid, tuple):
            return pid
        try:
            code, out = launch(str(pid))
        except Exception:
            code, out = 502, {"error": "AAP launch unconfirmed. Check Jobs before publishing again."}
        job = out.get("job") or out.get("id")
        ok = code in (200, 201) and job and not out.get("ignored_fields")

        def record(conn, cur, sq):
            cur.execute(self._q("UPDATE demand_publish SET job_id=%s WHERE id=%s", sq), (job, pid))
            if not ok:
                result = [{"error": "SA-SNPUB-01: Check the publish template, survey and Execute grant."}]
                cur.execute(self._q("UPDATE demand_publish SET status='failed',finished_at=%s,result=%s "
                                    "WHERE id=%s AND status='queued'", sq), (utc_now(), json.dumps(result), pid))
            conn.commit()
        try:
            self._run(record)
        except Exception as exc:
            return 503, {"error": self._publish_problem(exc), "job_id": job}
        if not ok and code in (200, 201):
            return 502, {"error": "SA-SNPUB-01: Check the publish survey and AAP job."}
        return code, out

    def act_launch(self, num, actor, launch):
        """Serialize the last check, AAP POST and activity record across portal processes."""
        def write(conn, cur, sq):
            row = self._lock_demand_row(conn, cur, sq, num, "act_request_json")
            if not row:
                return 404, {"error": "Unknown demand."}
            req = _parse_json(row[0], {})
            cur.execute(self._q("SELECT job_id,created_at,sources_json FROM demand_act_reviews "
                                "WHERE demand_number=%s AND status='running'", sq), (num,))
            active = {}
            started = set()
            for job, at, raw in cur.fetchall():
                started.add(job)
                src = json.loads(raw)
                if not self._review_expired(at, src):
                    active[job] = (src.get("by", "ACT"), at)
            if req and not req.get("ended"):
                job = req["job_id"]
                if job in active or (job not in started and not self._review_expired(req["at"], {})):
                    active[job] = (display_name(req["cn"]), req["at"])
            jobs = self.job_states(set(active)) if active else {}
            for job, (by, at) in active.items():
                if jobs.get(job) not in self.job_done:
                    return 409, {"error": "ACT review already requested by %s - job #%s." % (by, job)}
                self._close_act(conn, cur, sq, num, job, jobs[job])
            code, data = launch() if callable(launch) else (201, {"job": launch})
            if code in (200, 201):
                job = int(data.get("workflow_job") or data.get("job") or data.get("id"))
                now = utc_now()
                cur.execute(self._q("UPDATE demands SET act_request_json=%s WHERE number=%s", sq),
                            (json.dumps(dict(job_id=job, cn=actor, at=now)), num))
                self._log_activity(cur, sq, num, actor, "act_launch", "Requested ACT review", {"job_id": job}, now)
            conn.commit()
            return code, data
        return self._run(write)

    def interrupt_live_reviews(self):
        # Portal workers are process-local. Leave controller jobs alone.
        def write(conn, cur, sq):
            cur.execute("UPDATE demand_act_reviews SET status='failed', error='Interrupted - run again' "
                        "WHERE status='running' AND job_id=0")
            conn.commit()
        self._run(write)

    def start_review(self, num, job, digest, sources, actor="ACT"):
        def write(conn, cur, sq):
            row = self._lock_demand_row(conn, cur, sq, num, "act_request_json")
            if not row:
                raise ValueError("Unknown demand")
            if sources.get("trigger"):
                if sources["trigger"] == "auto":
                    # Serialize automatic starts across portal processes, including overlapping sync batches.
                    cur.execute("SELECT id FROM demand_sync_meta WHERE id=1" + ("" if sq else " FOR UPDATE"))
                    cur.fetchone()
                    cur.execute("SELECT created_at,sources_json FROM demand_act_reviews WHERE status='running' AND job_id=0")
                    for at, raw in cur.fetchall():
                        src = json.loads(raw)
                        if src.get("trigger") == "auto" and not self._review_expired(at, src):
                            raise ValueError("Automatic ACT review already running.")
                cur.execute(self._q("SELECT state FROM demand_sn_snapshots WHERE demand_number=%s", sq), (num,))
                reason = review_blocked((cur.fetchone() or [""])[0])
                if reason:
                    raise ValueError(reason)
                cur.execute(self._q("SELECT created_at,sources_json FROM demand_act_reviews "
                                    "WHERE demand_number=%s AND status='running'", sq), (num,))
                if any(not self._review_expired(t, json.loads(src)) for t, src in cur.fetchall()):
                    raise ValueError("ACT review already running.")
                if sources["trigger"] == "auto":
                    current = self.act_input(num, session=(conn, cur, sq), live=True)
                    if not current["changed"] or current["input_hash"] != digest or any(not f[7] for f in current["files"]):
                        raise ValueError("Already reviewed or waiting for the next sync.")
            if _parse_json(row[0], {}).get("ended"):
                cur.execute(self._q("UPDATE demands SET act_request_json=NULL WHERE number=%s", sq), (num,))
            cur.execute(self._q(
                "INSERT INTO demand_act_reviews (demand_number, created_at, job_id, input_hash, sources_json, status) "
                "VALUES (%s,%s,%s,%s,%s,'running')", sq),
                (num, utc_now(), job, digest, json.dumps(dict(sources, by=display_name(actor)))))
            rid = cur.lastrowid
            cur.execute(self._q("SELECT id,status FROM demand_act_reviews WHERE demand_number=%s ORDER BY id DESC", sq), (num,))
            history = cur.fetchall()
            if sources.get("trigger"):
                # Repeated failures must never evict the last usable draft.
                ready = next((r for r in history if r[1] == "ready"), None)
                if ready and ready not in history[:5]:
                    history.remove(ready)
                    history.insert(1, ready)
            for old, _ in history[5:]:
                cur.execute(self._q("DELETE FROM demand_act_decisions WHERE review_id=%s", sq), (old,))
                cur.execute(self._q("DELETE FROM demand_act_reviews WHERE id=%s", sq), (old,))
            self._log_activity(cur, sq, num, actor, "act_running", "ACT review started", {"job_id": job, "review_id": rid})
            conn.commit()
            return rid
        return self._run(write)

    def finish_review(self, num, rid, model, answer, error="", unread=(), coverage=None):
        def write(conn, cur, sq):
            req = self._lock_demand_row(conn, cur, sq, num, "act_request_json")
            cur.execute(self._q("SELECT sources_json,job_id FROM demand_act_reviews WHERE demand_number=%s AND id=%s "
                                "AND status='running'", sq), (num, rid))
            row = cur.fetchone()
            if not row:
                raise ValueError("Review no longer running")
            if req and _parse_json(req[0], {}).get("job_id") == row[1]:
                cur.execute(self._q("UPDATE demands SET act_request_json=NULL WHERE number=%s", sq), (num,))
            sources = json.loads(row[0])
            sources.update(coverage or {})
            sources.setdefault("unread", []).extend(unread)
            status = "failed" if error else "ready"
            cur.execute(self._q(
                "UPDATE demand_act_reviews SET status=%s, model=%s, error=%s, sources_json=%s, summary=%s, "
                "fields_json=%s, gaps_json=%s, risks_json=%s WHERE id=%s", sq),
                (status, model[:255], error[:1000], json.dumps(sources), answer.get("summary", ""),
                 json.dumps(answer.get("fields", [])), json.dumps(answer.get("gaps", [])),
                 json.dumps(answer.get("risks", [])), rid))
            details = {"review_id": rid}
            summary = "ACT review " + status
            if error and sources.get("code"):
                details.update({key: sources[key] for key in REVIEW_FAILURE_KEYS})
                summary += " - " + error
            self._log_activity(cur, sq, num, "ACT", "act_" + status, summary, details)
            conn.commit()
        self._run(write)

    def ready_review(self, num):
        return self._run(lambda conn, cur, sq: self._act_detail(cur, sq, num, ready=True))

    def review_parts(self, num, rid, count):
        def write(conn, cur, sq):
            self._lock_demand_row(conn, cur, sq, num)
            cur.execute(self._q("SELECT sources_json FROM demand_act_reviews WHERE id=%s AND demand_number=%s", sq),
                        (rid, num))
            src = json.loads(cur.fetchone()[0])
            src["parts"] = count
            cur.execute(self._q("UPDATE demand_act_reviews SET sources_json=%s WHERE id=%s", sq), (json.dumps(src), rid))
            conn.commit()
        self._run(write)

    def _act_detail(self, cur, sq, num, ready=False):
        cur.execute(self._q("SELECT id, created_at, job_id, model, sources_json, status, error, summary, "
                            "fields_json, gaps_json, risks_json, input_hash FROM demand_act_reviews WHERE demand_number=%s "
                            + ("AND status='ready' " if ready else "") + "ORDER BY id DESC LIMIT 1", sq), (num,))
        r = cur.fetchone()
        if not r:
            return None
        cur.execute(self._q("SELECT field, decision, by_cn, at FROM demand_act_decisions WHERE review_id=%s", sq), (r[0],))
        sources = json.loads(r[4])
        status, error = r[5], r[6]
        if status == "running" and self._review_expired(r[1], sources):
            status = "failed"
            error = "Review interrupted. Retry." if sources.get("trigger") else "The job stopped before ACT answered"
        return dict(id=r[0], created_at=r[1], job_id=r[2], model=r[3], input_hash=r[11], sources=sources, status=status,
                    error=error, summary=r[7], fields=_parse_json(r[8], []), gaps=_parse_json(r[9], []),
                    risks=_parse_json(r[10], []), decisions={f: dict(decision=d, by=display_name(c), at=t)
                                                          for f, d, c, t in cur.fetchall()})

    def decide_review(self, num, body, actor):
        fields, choice = body.get("fields"), body.get("decision")
        if (choice not in ("accept", "dismiss") or not isinstance(fields, list) or not fields or
                not all(isinstance(f, str) for f in fields) or len(set(fields)) != len(fields)):
            return 400, {"error": "Select fields and accept or dismiss."}

        def write(conn, cur, sq):
            row = self._lock_demand_row(conn, cur, sq, num, "ea_fields_json")
            if not row:
                return 404, {"error": "Unknown demand"}
            review = self._act_detail(cur, sq, num, ready=True)
            if not review or review["id"] != body.get("review_id") or review["status"] != "ready":
                return 409, {"error": "Reload the latest review."}
            if choice == "accept":
                current = self.act_input(num, session=(conn, cur, sq), live=bool(review["sources"].get("trigger")))
                if current["input_hash"] != review["input_hash"]:
                    return 409, {"error": "The TAP or ServiceNow description changed since this review - run ACT review again."}
            values = {s["field"]: s["suggest"] for s in review["fields"]}
            if any(f not in values or f in review["decisions"] for f in fields):
                return 409, {"error": "Unknown or already decided field. Reload the review."}
            ea = _parse_json(row[0], {})
            now = utc_now()
            for f in fields:
                cur.execute(self._q("INSERT INTO demand_act_decisions "
                                    "(demand_number, review_id, field, decision, value, by_cn, at) "
                                    "VALUES (%s,%s,%s,%s,%s,%s,%s)", sq),
                            (num, review["id"], f, choice, values[f], actor, now))
                if choice == "accept":
                    ea[f] = dict(value=values[f], by=display_name(actor), at=now, review_id=review["id"])
            if choice == "accept":
                cur.execute(self._q("UPDATE demands SET ea_fields_json=%s WHERE number=%s", sq), (json.dumps(ea), num))
            self._log_activity(cur, sq, num, actor, "act_" + choice, "ACT review: " + choice + " " + ", ".join(fields),
                               {"review_id": review["id"], "fields": fields})
            conn.commit()
            return 200, {"ok": True}
        return self._run(write)

    def list_known_numbers(self):
        def _do(conn, cur, is_sq):
            cur.execute("SELECT number FROM demands ORDER BY number ASC")
            return [r[0] for r in (cur.fetchall() or ())]
        return self._run(_do)

    def apply_sn_snapshots(self, records, sn_url="", interval_minutes=15, read_at=None):
        """Write ServiceNow dmn_demand read-only snapshots, log diffs to demand_activity, update sync meta."""
        now = read_at or utc_now()
        try:
            dt = datetime.datetime.strptime(now[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            dt = datetime.datetime.now(datetime.timezone.utc)
            now = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        next_at = (dt + datetime.timedelta(minutes=max(1, int(interval_minutes or 15)))).strftime("%Y-%m-%dT%H:%M:%SZ")
        clean_url = str(sn_url or self._default_sn_url).strip().rstrip("/")

        def _do(conn, cur, is_sq):
            updated = 0
            changed_demands = 0
            for rec in (records or ()):
                num = normalize_demand_number(rec.get("number"))
                if not num:
                    continue
                cur.execute(self._q("SELECT number FROM demands WHERE number = %s", is_sq), (num,))
                if not cur.fetchone():
                    continue
                cur.execute(
                    self._q(
                        "SELECT short_description, state, requested_by, portfolio, business_unit, "
                        "opened_at, due_date, assignment_group, sys_id, sys_updated_on, "
                        "last_diff_summary, last_diff_at, extra_fields_json, description "
                        "FROM demand_sn_snapshots WHERE demand_number = %s",
                        is_sq,
                    ),
                    (num,),
                )
                prev = cur.fetchone()
                new_vals = {
                    "short_description": _clean_single_line(rec.get("short_description"), 500),
                    "description": _clean_text(rec.get("description"), None),
                    "state": _clean_single_line(rec.get("state"), 128),
                    "requested_by": _clean_single_line(rec.get("requested_by"), 255),
                    "portfolio": _clean_single_line(rec.get("portfolio"), 255),
                    "business_unit": _clean_single_line(rec.get("business_unit"), 255),
                    "opened_at": _clean_single_line(rec.get("opened_at"), 64),
                    "due_date": _clean_single_line(rec.get("due_date"), 64),
                    "assignment_group": _clean_single_line(rec.get("assignment_group"), 255),
                    "sys_id": _clean_single_line(rec.get("sys_id"), 64),
                    "sys_updated_on": _clean_single_line(rec.get("sys_updated_on"), 64),
                }
                raw_ef = rec.get("extra_fields") if isinstance(rec.get("extra_fields"), list) else []
                clean_ef = [
                    {
                        "field": _clean_single_line(ef.get("field"), 80),
                        "label": _clean_single_line(ef.get("label") or ef.get("field"), 120),
                        "value": _clean_text(ef.get("value"), None),
                    }
                    for ef in raw_ef
                    if isinstance(ef, dict) and ef.get("field")
                ]
                sn_lead = _clean_single_line(rec.get("sn_ea_lead"), 255)
                metadata = [{"sn_ea_lead": sn_lead}] if sn_lead else []
                extra_json = json.dumps(metadata + clean_ef, ensure_ascii=False)
                diff_summary = prev[10] if prev else ""
                diff_at = prev[11] if prev else ""
                diffs = {}
                if prev is not None:
                    prev_map = {
                        "short_description": prev[0] or "",
                        "description": prev[13] or "",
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
                        new_fv = new_vals[field_key]
                        if old_fv != new_fv:
                            if field_key == "description":
                                diffs[field_key] = {"old": old_fv[:1000], "new": new_fv[:1000]}
                                old_s = _clean_single_line(old_fv, 200)
                                new_s = _clean_single_line(new_fv, 200)
                                parts.append("%s: %s to %s" % (label, old_s or "(empty)", new_s or "(empty)"))
                            else:
                                diffs[field_key] = {"old": old_fv, "new": new_fv}
                                parts.append("%s: %s to %s" % (
                                    label, old_fv or "(empty)", new_fv or "(empty)"
                                ))
                    prev_extra_map = {
                        str(x.get("field") or ""): str(x.get("value") or "")
                        for x in _parse_json(prev[12], [])
                        if isinstance(x, dict) and x.get("field")
                    }
                    for ef in clean_ef:
                        fk = ef["field"]
                        old_v = prev_extra_map.get(fk, "")
                        if old_v != ef["value"]:
                            diffs[fk] = {"old": old_v[:500], "new": ef["value"][:500]}
                            parts.append("%s: %s to %s" % (ef["label"], old_v or "(empty)", ef["value"] or "(empty)"))
                    if parts:
                        diff_summary = ("ServiceNow changed " + "; ".join(parts))[:1000]
                        diff_at = now
                        changed_demands += 1
                        self._log_activity(
                            cur, is_sq, num, "servicenow-sync", "sn_sync",
                            diff_summary, diffs, created_at=now,
                        )
                else:
                    self._log_activity(
                        cur, is_sq, num, "servicenow-sync", "sn_sync",
                        "ServiceNow initial read (state: %s)" % (new_vals["state"] or "unknown"),
                        {"state": new_vals["state"], "sys_id": new_vals["sys_id"]},
                        created_at=now,
                    )

                if prev is not None:
                    cur.execute(
                        self._q(
                            "UPDATE demand_sn_snapshots SET short_description=%s, description=%s, state=%s, requested_by=%s, "
                            "portfolio=%s, business_unit=%s, opened_at=%s, due_date=%s, assignment_group=%s, "
                            "sys_id=%s, sys_updated_on=%s, read_at=%s, sn_url=%s, last_diff_summary=%s, last_diff_at=%s, "
                            "extra_fields_json=%s "
                            "WHERE demand_number=%s",
                            is_sq,
                        ),
                        (
                            new_vals["short_description"], new_vals["description"], new_vals["state"], new_vals["requested_by"],
                            new_vals["portfolio"], new_vals["business_unit"], new_vals["opened_at"],
                            new_vals["due_date"], new_vals["assignment_group"], new_vals["sys_id"],
                            new_vals["sys_updated_on"], now, clean_url, diff_summary, diff_at, extra_json, num,
                        ),
                    )
                else:
                    cur.execute(
                        self._q(
                            "INSERT INTO demand_sn_snapshots "
                            "(demand_number, short_description, description, state, requested_by, portfolio, business_unit, "
                            "opened_at, due_date, assignment_group, sys_id, sys_updated_on, read_at, sn_url, "
                            "last_diff_summary, last_diff_at, extra_fields_json) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                            is_sq,
                        ),
                        (
                            num, new_vals["short_description"], new_vals["description"], new_vals["state"], new_vals["requested_by"],
                            new_vals["portfolio"], new_vals["business_unit"], new_vals["opened_at"],
                            new_vals["due_date"], new_vals["assignment_group"], new_vals["sys_id"],
                            new_vals["sys_updated_on"], now, clean_url, diff_summary, diff_at, extra_json,
                        ),
                    )
                updated += 1

            cur.execute("SELECT id FROM demand_sync_meta WHERE id = 1")
            if cur.fetchone():
                cur.execute(
                    self._q(
                        "UPDATE demand_sync_meta SET last_read_at=%s, next_read_at=%s, sn_url=%s, "
                        "interval_minutes=%s, last_count=%s, last_error='' WHERE id = 1",
                        is_sq,
                    ),
                    (now, next_at, clean_url, max(1, int(interval_minutes or 15)), updated),
                )
            else:
                cur.execute(
                    self._q(
                        "INSERT INTO demand_sync_meta "
                        "(id, last_read_at, next_read_at, sn_url, interval_minutes, last_count, last_error) "
                        "VALUES (1, %s, %s, %s, %s, %s, '')",
                        is_sq,
                    ),
                    (now, next_at, clean_url, max(1, int(interval_minutes or 15)), updated),
                )
            conn.commit()
            return {"synced": updated, "changed": changed_demands, "read_at": now, "next_read_at": next_at}

        return self._run(_do)
