# -*- coding: utf-8 -*-
"""1.152.0: Zero Trust tracker model, MySQL/SQLite report-DB store, and stdlib .xlsx/.csv import/export.

Standard library only (PyMySQL is used through the portal's existing report DB connector when live).
Immutable audit log: zta_audit_log only ever receives INSERT and SELECT statements.
"""
import base64
import csv
import datetime
import hashlib
import io
import json
import re
import threading
import xml.etree.ElementTree as ET
import zipfile

VERSION = "1.152.0"

PILLARS = (
    "Users",
    "Application & Workload",
    "Device",
    "Data",
    "Automation & Orchestration",
    "Network & Environment",
    "Visibility & Analytics",
)

PILLAR_SHORT = {
    "Users": "Users",
    "Application & Workload": "App & Workload",
    "Device": "Device",
    "Data": "Data",
    "Automation & Orchestration": "Auto & Orch.",
    "Network & Environment": "Network & Env.",
    "Visibility & Analytics": "Visibility & Analytics",
}

STATUSES = (
    "Fully Met",
    "Partially Met",
    "Planned",
    "Not Implemented",
    "Not Applicable",
    "",
)

TARGET_LEVELS = ("Target", "Advanced")

COMPONENTS = ("ZTR", "ZT Edge", "AppSS-CAM", "DCO", "ZTDX", "Endpoint", "DoD Policy", "DevSecOps")
COMPONENT_HEADERS = tuple("Thunderdome Component (%s)" % c for c in COMPONENTS)

_LEGACY_COMPONENTS = (
    "Identity",
    "Endpoints",
    "Applications",
    "Data Protection",
    "Network",
    "Infrastructure",
    "Automation",
    "Telemetry",
)

AUDIT_ACTIONS = (
    "Edit",
    "Note",
    "Validated",
    "Validation revoked",
    "Import",
)

ITEM_EXPORT_COLUMNS = (
    "Code",
    "Pillar",
    "Capability",
    "Operational Activity",
    "Expected Outcome",
    "Technology",
    "Documentation",
    "Status",
    "Target Date",
    "Supporting Evidence",
    "Target Level",
    "Service Owner",
    "Org",
    "Owner Comment",
    "Components",
    "Validated",
    "Validated By",
    "Validated At",
    "Validation Note",
) + COMPONENT_HEADERS + ("MJ Notes",)

TECH_EXPORT_COLUMNS = (
    "Technology",
    "Service Owner",
    "Org",
    "Pillars to Validate",
    "Transition Note",
    "Key Capabilities to Validate",
)

EDITABLE_ITEM_FIELDS = (
    "technology",
    "documentation",
    "workbook_notes",
    "status",
    "target_date",
    "supporting_evidence",
    "target_level",
    "service_owner",
    "service_org",
    "owner_comment",
    "components",
)
IMPORT_ITEM_FIELDS = ("code", "pillar", "capability", "operational_activity", "expected_outcome") + EDITABLE_ITEM_FIELDS
VALIDATION_SENSITIVE_FIELDS = {"status", "target_date", "technology", "documentation", "supporting_evidence"}
# Existing databases store 0 or 1. A reset preserves the approver's sign-off metadata.
NEEDS_REVALIDATION = 2

IMPORT_IGNORED_COLS = {
    "validated",
    "validated_by",
    "validated_at",
    "validation_note",
    "validation_state",
    "validation_status",
    "notes",
    "notes_feed",
    "updated_at",
    "updated_by",
}

MAX_IMPORT_BYTES = 10 * 1024 * 1024        # 10 MB uploaded file limit
MAX_XLSX_UNCOMPRESSED = 32 * 1024 * 1024   # 32 MB zip-bomb guard
MAX_XLSX_MEMBER = 16 * 1024 * 1024
MAX_XLSX_ENTRIES = 120
MAX_XLSX_COLUMNS = 64
MAX_XLSX_ROWS = 5000
MAX_NOTE_LEN = 4000
MAX_FIELD_LEN = 8000

_PILLAR_MAP = {}
for _p in PILLARS:
    _norm = re.sub(r"[^a-z0-9]+", "", _p.lower())
    _PILLAR_MAP[_norm] = _p
_PILLAR_MAP.update({
    "user": "Users",
    "appworkload": "Application & Workload",
    "appandworkload": "Application & Workload",
    "applicationworkload": "Application & Workload",
    "applicationandworkload": "Application & Workload",
    "applicationsworkload": "Application & Workload",
    "devices": "Device",
    "autoorch": "Automation & Orchestration",
    "automationorch": "Automation & Orchestration",
    "automationorchestration": "Automation & Orchestration",
    "automationandorchestration": "Automation & Orchestration",
    "networkenv": "Network & Environment",
    "networkenvironment": "Network & Environment",
    "networkandenvironment": "Network & Environment",
    "visanalytics": "Visibility & Analytics",
    "visibilityanalytics": "Visibility & Analytics",
    "visibilityandanalytics": "Visibility & Analytics",
})

_STATUS_MAP = {
    "fully met": "Fully Met",
    "partially met": "Partially Met",
    "planned": "Planned",
    "not implemented": "Not Implemented",
    "not applicable": "Not Applicable",
    "n/a": "Not Applicable",
    "na": "Not Applicable",
    "unpopulated": "",
    "blank": "",
    "": "",
    # 1.157.0: short forms that name one status only (Met, Not started, In progress stay invalid: they could be two)
    "fully": "Fully Met",
    "fullymet": "Fully Met",
    "partially": "Partially Met",
    "partial": "Partially Met",
    "partiallymet": "Partially Met",
    "notimplemented": "Not Implemented",
    "notapplicable": "Not Applicable",
    "n.a.": "Not Applicable",
}

_COMP_MAP = {re.sub(r"[^a-z0-9]+", "", c.lower()): c for c in COMPONENTS + _LEGACY_COMPONENTS}
# 1.156.1: workbooks also write AppSS-CAM as AppSS-ICAM (Identity, Credential and Access Management)
_COMP_ALIASES = {"AppSS-ICAM": "AppSS-CAM"}
_COMP_MAP.update({re.sub(r"[^a-z0-9]+", "", k.lower()): v for k, v in _COMP_ALIASES.items()})

_ITEM_COL_ALIASES = {
    "code": "code",
    "id": "code",
    "outcomeid": "code",
    "itemid": "code",
    "pillar": "pillar",
    "ztapillar": "pillar",
    "capability": "capability",
    "operationalactivity": "operational_activity",
    "activity": "operational_activity",
    "expectedoutcome": "expected_outcome",
    "outcome": "expected_outcome",
    "technology": "technology",
    "technologies": "technology",
    "tools": "technology",
    "tool": "technology",
    "mjnotes": "workbook_notes",
    "documentation": "documentation",
    "documentationhowdoestechnologysatisfyexpectedoutcome": "documentation",
    "howthetechsatisfiesit": "documentation",
    "implementationnotes": "documentation",
    "status": "status",
    "implementationstatus": "status",
    "targetdate": "target_date",
    "targetquarter": "target_date",
    "duedate": "target_date",
    "milestone": "target_date",
    "supportingevidence": "supporting_evidence",
    "evidence": "supporting_evidence",
    "targetlevel": "target_level",
    "zerotrusttargetlevel": "target_level",
    "zttargetlevel": "target_level",
    "level": "target_level",
    "tier": "target_level",
    "serviceownerorg": "owner_and_org",
    "serviceowner": "service_owner",
    "owner": "service_owner",
    "org": "service_org",
    "serviceorg": "service_org",
    "organization": "service_org",
    "ownercomment": "owner_comment",
    "serviceownercomment": "owner_comment",
    "comment": "owner_comment",
    "comments": "owner_comment",
    "components": "components",
    "component": "components",
    "componenttags": "components",
    "validated": "validated",
    "validatedby": "validated_by",
    "validatedat": "validated_at",
    "validationdate": "validated_at",
    "validationnote": "validation_note",
    "validationnotes": "validation_note",
    "validationstate": "validation_state",
    "validationstatus": "validation_status",
    "notes": "notes",
    "notesfeed": "notes_feed",
    "updatedat": "updated_at",
    "updatedby": "updated_by",
}

_TECH_COL_ALIASES = {
    "keycapabilitiestovalidate": "key_capabilities",
    "assignedtool": "technology",
    "serviceownerorg": "owner_and_org",
    "technology": "technology",
    "tool": "technology",
    "toolname": "technology",
    "name": "technology",
    "serviceowner": "service_owner",
    "owner": "service_owner",
    "org": "org",
    "organization": "org",
    "serviceorg": "org",
    "pillarstovalidate": "pillars_to_validate",
    "pillars": "pillars_to_validate",
    "transitionnote": "transition_note",
    "note": "transition_note",
    "notes": "transition_note",
}

_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean_str(val, max_len=MAX_FIELD_LEN):
    s = "" if val is None else str(val)
    s = s.replace("\r\n", "\n").replace("\r", "\n").strip()
    return s[:max_len]


def norm_key_token(s):
    return re.sub(r"[^a-z0-9]+", "", str(s or "").strip().lower())


_WORKBOOK_COLUMNS = {"workbook_notes": "zta_items", "key_capabilities": "zta_technology_owners"}
_MISSING_COLUMN_WARNING = (
    "SA-ZTA-01: the database has no column for it - run the ALTER lines in "
    "docs/PORTAL_ZERO_TRUST.md as a MySQL admin, then Site portal - deploy"
)


_ITEM_HEADERS = {
    **_ITEM_COL_ALIASES, **_COMP_MAP,
    **{norm_key_token(h): c for h, c in zip(COMPONENT_HEADERS, COMPONENTS)},
    **{norm_key_token("Thunderdome Component (%s)" % k): v for k, v in _COMP_ALIASES.items()},
}


def normalize_pillar(raw):
    """A pillar name as a workbook writes it -> the pillar ('' = none). 1.157.0: a trailing 'Pillar'/'Pillars' word is
    dropped ('Users Pillar', a sheet 'Device Pillar'), and a name Excel cut to 31 characters ('Automation & Orchestrat
    Pillar') counts when it is the start (6+ letters) of exactly one pillar's name."""
    t = norm_key_token(raw)
    if t in _PILLAR_MAP:
        return _PILLAR_MAP[t]
    t = re.sub(r"pillars?$", "", t)
    if t in _PILLAR_MAP:
        return _PILLAR_MAP[t]
    if len(t) >= 6:
        hits = set(p for k, p in _PILLAR_MAP.items() if k.startswith(t))
        if len(hits) == 1:
            return hits.pop()
    return ""


def normalize_status(raw_status, raw_target_date=""):
    """Normalize status into (base_status, target_date, error).

    Examples:
      'Planned (Q2 FY27)' -> ('Planned', 'Q2 FY27', '')
      'Planned - 2027-03-31' -> ('Planned', '2027-03-31', '')
      'Fully Met' -> ('Fully Met', '', '')
      '' -> ('', '', '')
      'Maybe Later' -> ('Maybe Later', '', "Invalid status 'Maybe Later'")
    """
    raw = clean_str(raw_status, 256)
    explicit_date = clean_str(raw_target_date, 64)
    if not raw:
        return "", explicit_date, ""

    extracted_date = ""
    base = raw
    m = re.match(r"^\s*([^(]+?)\s*\(([^)]+)\)\s*$", raw)
    if m:
        base = m.group(1).strip()
        extracted_date = m.group(2).strip()
    else:
        m2 = re.match(r"^\s*(Fully\s+Met|Partially\s+Met|Planned|Not\s+Implemented|Not\s+Applicable)\s*[-–—:]\s*(.+?)\s*$", raw, re.I)
        if m2:
            base = m2.group(1).strip()
            extracted_date = m2.group(2).strip()

    key = re.sub(r"\s+", " ", base).strip().lower()
    if key not in _STATUS_MAP:              # 1.157.0: "Fully Met." / "Fully-Met" / "FullyMet"
        key2 = key.rstrip(".,;:!")
        key = key2 if key2 in _STATUS_MAP else (re.sub(r"[^a-z/]+", "", key) if re.sub(r"[^a-z/]+", "", key) in _STATUS_MAP else key)
    if key in _STATUS_MAP:
        norm_base = _STATUS_MAP[key]
        final_date = explicit_date or extracted_date
        return norm_base, clean_str(final_date, 64), ""

    return base, clean_str(explicit_date or extracted_date, 64), (
        "Invalid status '%s' (expected Fully Met, Partially Met, Planned, Not Implemented, Not Applicable, or blank)" % raw
    )


_LEVEL_FILLER = ("zt", "zero", "trust", "level", "lvl", "activity", "activities")


def normalize_target_level(raw):
    """'' / Target / Advanced -> (level, ''); 1.157.0: any case with extra words when it names one level only - 'Target ZT',
    'ZT Target', 'T', 'Target Level', 'Advanced ZT', 'A', 'Adv' - else (raw, why)."""
    s = clean_str(raw, 64).lower()
    if not s or s == "target":
        return "Target", ""
    if s == "advanced":
        return "Advanced", ""
    words = [w for w in re.split(r"[^a-z0-9]+", s) if w and w not in _LEVEL_FILLER]
    if words == []:                             # 'Target Level' minus filler is 'target'; 'ZT' alone names none
        words = ["?"]
    kinds = set()
    for w in words:
        if w in ("target", "t", "tgt"):
            kinds.add("Target")
        elif w in ("advanced", "a", "adv"):
            kinds.add("Advanced")
        else:
            kinds.add("?")
    if len(kinds) == 1 and "?" not in kinds:
        return kinds.pop(), ""
    return raw, "Invalid target level '%s' (expected Target or Advanced)" % raw


def normalize_components(raw):
    """Return canonical list of component tags."""
    if raw is None:
        return []
    items = []
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        s = str(raw).strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    items = parsed
            except ValueError:
                items = [s]
        else:
            items = re.split(r"[,;|]+", s)
    out = []
    seen = set()
    for x in items:
        tok = clean_str(x, 64)
        if not tok:
            continue
        canon = _COMP_MAP.get(norm_key_token(tok), tok)
        ck = canon.casefold()
        if ck not in seen:
            seen.add(ck)
            out.append(canon)
    return out


def normalize_pillar_list(raw):
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        s = str(raw).strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                items = parsed if isinstance(parsed, list) else [s]
            except ValueError:
                items = [s]
        else:
            items = re.split(r"[,;|]+", s)
    out = []
    seen = set()
    for x in items:
        p = normalize_pillar(x) or clean_str(x, 64)
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _new_skips():
    """1.157.0: the rows of one sheet left out by an import, by reason (examples: up to 3 distinct values)."""
    return {"half": 0, "half_examples": [], "technology": 0, "technology_examples": [], "pillar": 0, "pillar_examples": [],
            "status": 0, "status_examples": [], "level": 0, "level_examples": []}


def _skip_example(skips, kind, value):
    skips[kind] += 1
    ex = skips[kind + "_examples"]
    if len(ex) < 3 and value not in ex:
        ex.append(value)


def _skipped_rows(sheet):
    """Rows of a sheet the import leaves out: all of them when the sheet is not imported."""
    if sheet.get("kind") == "skipped":
        return sheet.get("total_rows", 0)
    sk = sheet.get("skips") or {}
    return sum(sk.get(k, 0) for k in ("half", "technology", "pillar", "status", "level"))


def import_skip_lines(sheets):
    """1.157.0: an import's left-out rows, one line per sheet and reason - shown before Apply and after it."""
    def ex(values):
        return ", ".join(v if v.startswith("row ") else ("'%s'" % v if v else "blank") for v in values)
    out = []
    for s in sheets:
        name = s.get("name", "")
        if s.get("kind") == "skipped":
            out.append("%s: not imported - missing required columns: %s (%d row(s))" % (
                name, ", ".join(s.get("missing_columns") or []), s.get("total_rows", 0)))
            continue
        sk = s.get("skips") or {}
        if sk.get("half"):
            out.append("%s: %d row(s) half-filled (%s) - Operational Activity and Expected Outcome both needed"
                       % (name, sk["half"], ex(sk.get("half_examples") or [])))
        if sk.get("technology"):
            out.append("%s: %d row(s) without a technology name (%s)" % (name, sk["technology"], ex(sk.get("technology_examples") or [])))
        if sk.get("pillar"):
            out.append("%s: %d row(s) with an unknown or missing pillar (%s) - add a Pillar column or name the sheet after "
                       "the pillar" % (name, sk["pillar"], ex(sk.get("pillar_examples") or [])))
        if sk.get("status"):
            out.append("%s: %d row(s) with an invalid status (%s) - expected Fully Met, Partially Met, Planned, Not "
                       "Implemented, Not Applicable or blank" % (name, sk["status"], ex(sk.get("status_examples") or [])))
        if sk.get("level"):
            out.append("%s: %d row(s) with an invalid target level (%s) - expected Target or Advanced"
                       % (name, sk["level"], ex(sk.get("level_examples") or [])))
    return out


_SKIP_REASONS = (("half", "half-filled (Operational Activity and Expected Outcome both needed)"),
                 ("technology", "no technology name"),
                 ("pillar", "unknown or missing pillar"),
                 ("status", "invalid status"),
                 ("level", "invalid target level"))


def import_skip_top(sheets):
    """1.157.0: the reasons rows are left out over all sheets, the most first: ['304 row(s): unknown or missing pillar
    ('', 'Users Pillar') - 8 sheet(s): ...']."""
    agg = {}
    for s in sheets:
        if s.get("kind") == "skipped":
            key = "sheet not imported (missing required columns: %s)" % ", ".join(s.get("missing_columns") or [])
            x = agg.setdefault(key, {"n": 0, "sheets": [], "ex": []})
            x["n"] += s.get("total_rows", 0)
            x["sheets"].append(s.get("name", ""))
            continue
        sk = s.get("skips") or {}
        for k, label in _SKIP_REASONS:
            if sk.get(k):
                x = agg.setdefault(label, {"n": 0, "sheets": [], "ex": []})
                x["n"] += sk[k]
                x["sheets"].append(s.get("name", ""))
                for v in sk.get(k + "_examples") or []:
                    if len(x["ex"]) < 3 and v not in x["ex"]:
                        x["ex"].append(v)
    out = []
    for label, x in sorted(agg.items(), key=lambda kv: (-kv[1]["n"], kv[0])):
        ex = (" (%s)" % ", ".join(v if v.startswith("row ") else ("'%s'" % v if v else "blank") for v in x["ex"])) if x["ex"] else ""
        names = x["sheets"][:4] + (["+%d more" % (len(x["sheets"]) - 4)] if len(x["sheets"]) > 4 else [])
        out.append("%d row(s): %s%s - %d sheet(s): %s" % (x["n"], label, ex, len(x["sheets"]), ", ".join(names)))
    return out


def match_key_for(operational_activity, expected_outcome):
    a = re.sub(r"\s+", " ", clean_str(operational_activity, MAX_FIELD_LEN)).casefold()
    b = re.sub(r"\s+", " ", clean_str(expected_outcome, MAX_FIELD_LEN)).casefold()
    return hashlib.sha256((a + "\0" + b).encode("utf-8")).hexdigest()


def split_tools(tech_str):
    s = clean_str(tech_str, 2000)
    if not s:
        return []
    parts = [p.strip() for p in re.split(r"[,;\n]+", s) if p.strip()]
    out, seen = [], set()
    for p in parts:
        k = p.casefold()
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out


# ---------------------------------------------------------------------------
# Pure-stdlib OOXML (.xlsx) & CSV reader/writer
# ---------------------------------------------------------------------------

def _col_letters_to_idx(ref):
    m = re.match(r"^([A-Za-z]+)", str(ref or ""))
    if not m:
        return 0
    idx = 0
    for ch in m.group(1):
        idx = idx * 26 + (ord(ch.upper()) - ord("A") + 1)
        if idx > MAX_XLSX_COLUMNS:
            return MAX_XLSX_COLUMNS
    return idx - 1


def _idx_to_col_letters(idx):
    out = []
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(ord("A") + rem))
    return "".join(reversed(out))


def _excel_serial_to_date(val):
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    if num < 1 or num > 2958465:
        return str(val)
    base = datetime.date(1899, 12, 30)
    try:
        dt = base + datetime.timedelta(days=int(round(num)))
        return dt.strftime("%Y-%m-%d")
    except OverflowError:
        return str(val)


def _xml_safe(s):
    return _XML_ILLEGAL_RE.sub("", "" if s is None else str(s))


def _xml_esc(s):
    s = _xml_safe(s)
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("\r", "&#13;")


def _is_date_numfmt(fmt_id, custom_fmts):
    if fmt_id in (14, 15, 16, 17, 18, 19, 20, 21, 22, 45, 46, 47):
        return True
    code = custom_fmts.get(fmt_id, "")
    if not code:
        return False
    cleaned = re.sub(r'"[^"]*"', "", code).lower()
    return any(ch in cleaned for ch in ("y", "d")) and ("m" in cleaned)


class _WorkbookXmlBuilder(ET.TreeBuilder):
    def __init__(self, is_sheet):
        super().__init__()
        self.is_sheet = is_sheet
        self.row_count = 0

    def start(self, tag, attrs):
        if self.is_sheet and (tag == "row" or tag.endswith("}row")):
            self.row_count += 1
            if self.row_count > MAX_XLSX_ROWS + 1:  # one header row
                raise ValueError("Worksheet exceeds the %d row limit." % MAX_XLSX_ROWS)
        return super().start(tag, attrs)

    def doctype(self, name, pubid, system):
        raise ValueError("Workbook XML cannot contain a document type declaration.")


def read_xlsx(raw_bytes, numbered=False):
    """Read .xlsx bytes using stdlib zipfile + ElementTree -> [(sheet_name, rows_of_strings), ...]."""
    if len(raw_bytes) > MAX_IMPORT_BYTES:
        raise ValueError("File exceeds %d MB size limit." % (MAX_IMPORT_BYTES // (1024 * 1024)))
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise ValueError("Not a valid .xlsx workbook.") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_XLSX_ENTRIES:
            raise ValueError("Workbook has too many archive entries.")
        total_uncomp = sum(i.file_size for i in infos)
        if total_uncomp > MAX_XLSX_UNCOMPRESSED:
            raise ValueError("Workbook uncompressed size exceeds safety limit.")
        names = set(zf.namelist())
        if len(names) != len(infos):
            raise ValueError("Workbook contains duplicate archive members.")
        if any(info.file_size > MAX_XLSX_MEMBER for info in infos):
            raise ValueError("Workbook member exceeds the uncompressed size safety limit.")

        bytes_read = 0

        def read_xml(name, is_sheet=False):
            nonlocal bytes_read
            limit = min(MAX_XLSX_MEMBER, MAX_XLSX_UNCOMPRESSED - bytes_read)
            with zf.open(name) as member:
                data = member.read(limit + 1)
            if len(data) > limit:
                raise ValueError("Workbook uncompressed size exceeds safety limit.")
            bytes_read += len(data)
            return ET.fromstring(data, parser=ET.XMLParser(target=_WorkbookXmlBuilder(is_sheet)))

        if "xl/workbook.xml" not in names:
            raise ValueError("Invalid .xlsx workbook: missing xl/workbook.xml.")

        # Shared strings
        shared = []
        if "xl/sharedStrings.xml" in names:
            root = read_xml("xl/sharedStrings.xml")
            for si in root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    chunks = []
                    for t in si.iter():
                        if t.tag.endswith("}t") or t.tag == "t":
                            chunks.append(t.text or "")
                    shared.append("".join(chunks))

        # Styles -> date formats
        date_xf_indices = set()
        if "xl/styles.xml" in names:
            try:
                sroot = read_xml("xl/styles.xml")
                custom_fmts = {}
                for nf in sroot.iter():
                    if nf.tag.endswith("}numFmt") or nf.tag == "numFmt":
                        fid = nf.attrib.get("numFmtId")
                        if fid and fid.isdigit():
                            custom_fmts[int(fid)] = nf.attrib.get("formatCode", "")
                for el in sroot.iter():
                    if el.tag.endswith("}cellXfs") or el.tag == "cellXfs":
                        idx = 0
                        for xf in el:
                            if xf.tag.endswith("}xf") or xf.tag == "xf":
                                fid = xf.attrib.get("numFmtId")
                                if fid and fid.isdigit() and _is_date_numfmt(int(fid), custom_fmts):
                                    date_xf_indices.add(idx)
                                idx += 1
            except ET.ParseError:
                pass

        # Workbook relationships
        rels = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rroot = read_xml("xl/_rels/workbook.xml.rels")
            for rel in rroot:
                rid = rel.attrib.get("Id")
                target = rel.attrib.get("Target", "")
                if rid and target:
                    if target.startswith("/"):
                        rels[rid] = target.lstrip("/")
                    elif target.startswith("xl/"):
                        rels[rid] = target
                    else:
                        rels[rid] = "xl/" + target.lstrip("./")

        # Sheet list
        wb_root = read_xml("xl/workbook.xml")
        sheet_defs = []
        sheet_members = set()
        for el in wb_root.iter():
            if el.tag.endswith("}sheet") or el.tag == "sheet":
                sname = el.attrib.get("name", "")
                rid = ""
                for ak, av in el.attrib.items():
                    if ak.endswith("}id") or ak == "r:id":
                        rid = av
                        break
                target = rels.get(rid, "")
                if sname and target and target in names:
                    if target in sheet_members:
                        raise ValueError("Workbook contains a duplicate sheet member.")
                    sheet_members.add(target)
                    sheet_defs.append((sname, target))

        out = []
        for sname, spath in sheet_defs:
            sroot = read_xml(spath, is_sheet=True)
            rows = []
            row_number = 0
            for row_el in sroot.iter():
                if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                    continue
                row_ref = row_el.get("r", "")
                row_number = int(row_ref) if row_ref.isascii() and row_ref.isdigit() and len(row_ref) <= 7 else row_number + 1
                cells = {}
                max_col = -1
                seq_col = 0
                for c_el in row_el:
                    if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                        continue
                    ref = c_el.attrib.get("r", "")
                    col = _col_letters_to_idx(ref) if ref else seq_col
                    seq_col = col + 1
                    if col >= MAX_XLSX_COLUMNS:
                        continue
                    if col > max_col:
                        max_col = col
                    ctype = c_el.attrib.get("t", "")
                    sidx = c_el.attrib.get("s", "")
                    val = ""
                    if ctype == "inlineStr":
                        chunks = []
                        for t in c_el.iter():
                            if t.tag.endswith("}t") or t.tag == "t":
                                chunks.append(t.text or "")
                        val = "".join(chunks)
                    else:
                        v_el = None
                        for child in c_el:
                            if child.tag.endswith("}v") or child.tag == "v":
                                v_el = child
                                break
                        raw_v = (v_el.text or "") if v_el is not None else ""
                        if ctype == "s":
                            try:
                                val = shared[int(raw_v)]
                            except (ValueError, IndexError):
                                val = raw_v
                        elif ctype == "b":
                            val = "TRUE" if raw_v == "1" else "FALSE"
                        elif ctype in ("str", "e"):
                            val = raw_v
                        else:
                            if raw_v and sidx.isdigit() and int(sidx) in date_xf_indices:
                                val = _excel_serial_to_date(raw_v)
                            else:
                                val = raw_v
                    cells[col] = val
                if max_col >= 0:
                    row_vals = [cells.get(i, "") for i in range(max_col + 1)]
                    if any(str(x).strip() for x in row_vals):
                        rows.append((row_number, row_vals) if numbered else row_vals)
            out.append((sname, rows))
        return out


def read_csv_bytes(raw_bytes, numbered=False):
    if len(raw_bytes) > MAX_IMPORT_BYTES:
        raise ValueError("File exceeds %d MB size limit." % (MAX_IMPORT_BYTES // (1024 * 1024)))
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1")
    reader = csv.reader(io.StringIO(text))
    rows = [(n, row) if numbered else row for n, row in enumerate(reader, 1) if any(str(c).strip() for c in row)]
    return [("CSV", rows)]


def _sanitize_sheet_name(name, used):
    cleaned = re.sub(r"[:\\/?*\[\]]+", " ", str(name or "Sheet")).strip() or "Sheet"
    cleaned = cleaned[:31]
    base = cleaned
    n = 2
    while cleaned.casefold() in used:
        suffix = " %d" % n
        cleaned = base[:31 - len(suffix)] + suffix
        n += 1
    used.add(cleaned.casefold())
    return cleaned


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_ESCAPED_FORMULA_PREFIXES = tuple("'" + prefix for prefix in _FORMULA_PREFIXES)


def escape_spreadsheet_cell(value):
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_PREFIXES) else text


def unescape_spreadsheet_cell(text):
    return text[1:] if text.startswith(_ESCAPED_FORMULA_PREFIXES) else text


def write_xlsx(sheets):
    """Write [(sheet_name, headers, rows_of_values), ...] to a valid OOXML .xlsx byte string."""
    shared_index = {}
    shared_list = []

    def intern(val):
        s = _xml_safe(val)
        idx = shared_index.get(s)
        if idx is None:
            idx = len(shared_list)
            shared_index[s] = idx
            shared_list.append(s)
        return idx

    used_names = set()
    norm_sheets = []
    for raw_name, headers, rows in sheets:
        sname = _sanitize_sheet_name(raw_name, used_names)
        norm_sheets.append((sname, list(headers), list(rows)))

    sheet_xmls = []
    for _sname, headers, rows in norm_sheets:
        all_rows = [headers] + rows
        widths = [max(10, min(48, len(str(h)) + 4)) for h in headers]
        row_chunks = []
        for r_idx, row in enumerate(all_rows, start=1):
            cell_chunks = []
            for c_idx, val in enumerate(row):
                col_ref = _idx_to_col_letters(c_idx) + str(r_idx)
                sval = escape_spreadsheet_cell(val)
                if c_idx < len(widths):
                    first_line = sval.partition("\n")[0]
                    widths[c_idx] = max(widths[c_idx], min(54, len(first_line) + 3))
                style_attr = ' s="1"' if r_idx == 1 else ""
                if sval == "":
                    if r_idx == 1:
                        cell_chunks.append('<c r="%s"%s/>' % (col_ref, style_attr))
                    continue
                si = intern(sval)
                cell_chunks.append('<c r="%s" t="s"%s><v>%d</v></c>' % (col_ref, style_attr, si))
            row_chunks.append('<row r="%d">%s</row>' % (r_idx, "".join(cell_chunks)))
        cols_xml = "".join(
            '<col min="%d" max="%d" width="%.1f" customWidth="1"/>' % (i + 1, i + 1, float(w))
            for i, w in enumerate(widths)
        )
        ws = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
            '<cols>%s</cols>'
            '<sheetData>%s</sheetData>'
            '</worksheet>'
        ) % (cols_xml, "".join(row_chunks))
        sheet_xmls.append(ws)

    ss_items = []
    for s in shared_list:
        preserve = ' xml:space="preserve"' if (s.startswith(" ") or s.endswith(" ") or "\n" in s) else ""
        ss_items.append('<si><t%s>%s</t></si>' % (preserve, _xml_esc(s)))
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="%d" uniqueCount="%d">%s</sst>'
    ) % (len(shared_list), len(shared_list), "".join(ss_items))

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>'
        '</fonts>'
        '<fills count="3">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF0B7352"/><bgColor indexed="64"/></patternFill></fill>'
        '</fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
        '</cellXfs>'
        '</styleSheet>'
    )

    wb_sheets = []
    wb_rels = [
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>',
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>',
    ]
    ct_overrides = [
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
        '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>',
    ]
    for idx, (sname, _h, _r) in enumerate(norm_sheets, start=1):
        rid = "rId%d" % (idx + 2)
        wb_sheets.append('<sheet name="%s" sheetId="%d" r:id="%s"/>' % (_xml_esc(sname), idx, rid))
        wb_rels.append(
            '<Relationship Id="%s" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>'
            % (rid, idx)
        )
        ct_overrides.append(
            '<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            % idx
        )

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets>%s</sheets></workbook>'
    ) % "".join(wb_sheets)

    wb_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">%s</Relationships>'
    ) % "".join(wb_rels)

    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '%s</Types>'
    ) % "".join(ct_overrides)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels_xml.encode("utf-8"))
        zf.writestr("xl/workbook.xml", workbook_xml.encode("utf-8"))
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels_xml.encode("utf-8"))
        zf.writestr("xl/styles.xml", styles_xml.encode("utf-8"))
        zf.writestr("xl/sharedStrings.xml", shared_xml.encode("utf-8"))
        for idx, ws in enumerate(sheet_xmls, start=1):
            zf.writestr("xl/worksheets/sheet%d.xml" % idx, ws.encode("utf-8"))
    return buf.getvalue()


def write_csv(headers, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([escape_spreadsheet_cell(v) for v in headers])
    for row in rows:
        w.writerow([escape_spreadsheet_cell(v) for v in row])
    return buf.getvalue().encode("utf-8")


# ---------------------------------------------------------------------------
# Report DB schema & store (MySQL 8.4 + SQLite test compatibility)
# ---------------------------------------------------------------------------

MYSQL_TABLE_OPTS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin"

MYSQL_DDL = (
    """CREATE TABLE IF NOT EXISTS zta_items (
        id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        code VARCHAR(32) NOT NULL DEFAULT '',
        match_key VARCHAR(64) NOT NULL,
        pillar VARCHAR(64) NOT NULL,
        capability VARCHAR(255) NOT NULL DEFAULT '',
        operational_activity TEXT NOT NULL,
        expected_outcome TEXT NOT NULL,
        technology TEXT NOT NULL,
        documentation TEXT NOT NULL,
        workbook_notes TEXT NOT NULL DEFAULT (''),
        status VARCHAR(32) NOT NULL DEFAULT '',
        target_date VARCHAR(64) NOT NULL DEFAULT '',
        supporting_evidence TEXT NOT NULL,
        target_level VARCHAR(32) NOT NULL DEFAULT 'Target',
        validated TINYINT(1) NOT NULL DEFAULT 0,
        validated_by VARCHAR(255) NOT NULL DEFAULT '',
        validated_at VARCHAR(32) NOT NULL DEFAULT '',
        validation_note TEXT NOT NULL,
        service_owner VARCHAR(255) NOT NULL DEFAULT '',
        service_org VARCHAR(128) NOT NULL DEFAULT '',
        owner_comment TEXT NOT NULL,
        components TEXT NOT NULL,
        updated_at VARCHAR(32) NOT NULL DEFAULT '',
        updated_by VARCHAR(255) NOT NULL DEFAULT '',
        UNIQUE KEY uq_zta_match_key (match_key),
        KEY idx_zta_pillar (pillar),
        KEY idx_zta_status (status)
    ) """ + MYSQL_TABLE_OPTS,
    """CREATE TABLE IF NOT EXISTS zta_technology_owners (
        id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        technology VARCHAR(255) NOT NULL,
        service_owner VARCHAR(255) NOT NULL DEFAULT '',
        org VARCHAR(128) NOT NULL DEFAULT '',
        pillars_to_validate TEXT NOT NULL,
        transition_note TEXT NOT NULL,
        key_capabilities TEXT NOT NULL DEFAULT (''),
        updated_at VARCHAR(32) NOT NULL DEFAULT '',
        UNIQUE KEY uq_zta_tech_name (technology)
    ) """ + MYSQL_TABLE_OPTS,
    """CREATE TABLE IF NOT EXISTS zta_item_notes (
        id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        item_id INT NOT NULL,
        created_at VARCHAR(32) NOT NULL,
        user_cn VARCHAR(255) NOT NULL,
        note_text TEXT NOT NULL,
        KEY idx_zta_notes_item (item_id)
    ) """ + MYSQL_TABLE_OPTS,
    """CREATE TABLE IF NOT EXISTS zta_audit_log (
        id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        created_at VARCHAR(32) NOT NULL,
        user_cn VARCHAR(255) NOT NULL,
        item_id INT NULL,
        item_code VARCHAR(32) NOT NULL DEFAULT '',
        pillar VARCHAR(64) NOT NULL DEFAULT '',
        field_name VARCHAR(64) NOT NULL DEFAULT '',
        old_value TEXT NOT NULL,
        new_value TEXT NOT NULL,
        action VARCHAR(32) NOT NULL,
        KEY idx_zta_audit_item (item_id),
        KEY idx_zta_audit_user (user_cn),
        KEY idx_zta_audit_pillar (pillar),
        KEY idx_zta_audit_created (created_at)
    ) """ + MYSQL_TABLE_OPTS,
)

SQLITE_DDL = (
    """CREATE TABLE IF NOT EXISTS zta_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT NOT NULL DEFAULT '',
        match_key TEXT NOT NULL UNIQUE,
        pillar TEXT NOT NULL,
        capability TEXT NOT NULL DEFAULT '',
        operational_activity TEXT NOT NULL,
        expected_outcome TEXT NOT NULL,
        technology TEXT NOT NULL DEFAULT '',
        documentation TEXT NOT NULL DEFAULT '',
        workbook_notes TEXT NOT NULL DEFAULT (''),
        status TEXT NOT NULL DEFAULT '',
        target_date TEXT NOT NULL DEFAULT '',
        supporting_evidence TEXT NOT NULL DEFAULT '',
        target_level TEXT NOT NULL DEFAULT 'Target',
        validated INTEGER NOT NULL DEFAULT 0,
        validated_by TEXT NOT NULL DEFAULT '',
        validated_at TEXT NOT NULL DEFAULT '',
        validation_note TEXT NOT NULL DEFAULT '',
        service_owner TEXT NOT NULL DEFAULT '',
        service_org TEXT NOT NULL DEFAULT '',
        owner_comment TEXT NOT NULL DEFAULT '',
        components TEXT NOT NULL DEFAULT '[]',
        updated_at TEXT NOT NULL DEFAULT '',
        updated_by TEXT NOT NULL DEFAULT ''
    )""",
    "CREATE INDEX IF NOT EXISTS idx_zta_pillar ON zta_items (pillar)",
    "CREATE INDEX IF NOT EXISTS idx_zta_status ON zta_items (status)",
    """CREATE TABLE IF NOT EXISTS zta_technology_owners (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        technology TEXT NOT NULL UNIQUE,
        service_owner TEXT NOT NULL DEFAULT '',
        org TEXT NOT NULL DEFAULT '',
        pillars_to_validate TEXT NOT NULL DEFAULT '[]',
        transition_note TEXT NOT NULL DEFAULT '',
        key_capabilities TEXT NOT NULL DEFAULT (''),
        updated_at TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE IF NOT EXISTS zta_item_notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        user_cn TEXT NOT NULL,
        note_text TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_zta_notes_item ON zta_item_notes (item_id)",
    """CREATE TABLE IF NOT EXISTS zta_audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        user_cn TEXT NOT NULL,
        item_id INTEGER NULL,
        item_code TEXT NOT NULL DEFAULT '',
        pillar TEXT NOT NULL DEFAULT '',
        field_name TEXT NOT NULL DEFAULT '',
        old_value TEXT NOT NULL DEFAULT '',
        new_value TEXT NOT NULL DEFAULT '',
        action TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_zta_audit_item ON zta_audit_log (item_id)",
    "CREATE INDEX IF NOT EXISTS idx_zta_audit_user ON zta_audit_log (user_cn)",
    "CREATE INDEX IF NOT EXISTS idx_zta_audit_pillar ON zta_audit_log (pillar)",
)

_ITEM_SELECT_COLS = (
    "id, code, match_key, pillar, capability, operational_activity, expected_outcome, "
    "technology, documentation, status, target_date, supporting_evidence, target_level, "
    "validated, validated_by, validated_at, validation_note, service_owner, service_org, "
    "owner_comment, components, updated_at, updated_by"
)


def _is_sqlite_conn(conn):
    mod = getattr(type(conn), "__module__", "") or ""
    if "sqlite" in mod.lower():
        return True
    inner = getattr(conn, "db", None)
    if inner is not None and "sqlite" in (getattr(type(inner), "__module__", "") or "").lower():
        return True
    return False


def _explain_db_err(exc):
    msg = str(exc or "").strip() or exc.__class__.__name__
    low = msg.lower()
    if "1142" in low or "command denied" in low or "permission" in low:
        return (
            "Report database permission error (%s). Zero Trust needs SELECT, INSERT, UPDATE, CREATE on "
            "site_reports.zta_items, zta_technology_owners, zta_item_notes, and SELECT, INSERT, CREATE on "
            "site_reports.zta_audit_log (docs/PORTAL_ZERO_TRUST.md)." % msg[:220]
        )
    return msg[:300]


def _row_to_item(r):
    comps = normalize_components(r[20])
    status = r[9] or ""
    validated = r[13] == 1 and bool(status)
    val_state = "Unpopulated" if not status else ("Validated" if validated else "Needs validation")
    if r[13] == NEEDS_REVALIDATION:
        val_state = "Needs re-validation"
    return {
        "id": int(r[0]),
        "code": r[1] or ("ZT-%03d" % int(r[0])),
        "match_key": r[2] or "",
        "pillar": r[3] or "",
        "capability": r[4] or "",
        "operational_activity": r[5] or "",
        "expected_outcome": r[6] or "",
        "technology": r[7] or "",
        "documentation": r[8] or "",
        "status": status,
        "target_date": r[10] or "",
        "supporting_evidence": r[11] or "",
        "target_level": r[12] or "Target",
        "validated": validated,
        "validated_by": r[14] or "",
        "validated_at": r[15] or "",
        "validation_note": r[16] or "",
        "validation_state": val_state,
        "service_owner": r[17] or "",
        "service_org": r[18] or "",
        "owner_comment": r[19] or "",
        "components": comps,
        "updated_at": r[21] or "",
        "updated_by": r[22] or "",
        **({"workbook_notes": r[23] or ""} if len(r) > 23 else {}),
    }


def _item_export_row(it):
    row = [
        it["code"],
        it["pillar"],
        it["capability"],
        it["operational_activity"],
        it["expected_outcome"],
        it["technology"],
        it["documentation"],
        it["status"],
        it["target_date"],
        it["supporting_evidence"],
        it["target_level"],
        it["service_owner"],
        it["service_org"],
        it["owner_comment"],
        ", ".join(it.get("components") or []),
        "Yes" if it.get("validated") else "No",
        it.get("validated_by", ""),
        it.get("validated_at", ""),
        it.get("validation_note", ""),
    ] + ["x" if c in it["components"] else "" for c in COMPONENTS]
    if "workbook_notes" in it:
        row.append(it["workbook_notes"])
    return row


def owner_label(owner, org):
    return owner + (" · " + org if org else "")


def filter_items(items, filters):
    """Apply the same filter semantics server-side (for filtered export) as client-side."""
    pillar = (filters.get("pillar") or "").strip()
    status = (filters.get("status") or "").strip()
    level = (filters.get("level") or "").strip()
    validation = (filters.get("validation") or "").strip().lower()
    tech = (filters.get("tech") or "").strip().casefold()
    owner = (filters.get("owner") or "").lower()
    component = (filters.get("component") or "").strip().casefold()
    q = (filters.get("q") or "").strip().casefold()

    out = []
    for it in items:
        if pillar and pillar.lower() != "all" and it["pillar"].casefold() != pillar.casefold():
            continue
        if status:
            if status.lower() in ("unpopulated", "blank"):
                if it["status"]:
                    continue
            elif status.lower() == "populated":
                if not it["status"]:
                    continue
            elif it["status"].casefold() != status.casefold():
                continue
        if level and level.lower() != "all" and it["target_level"].casefold() != level.casefold():
            continue
        if validation and validation != "all":
            if validation == "validated" and not it["validated"]:
                continue
            elif validation in ("needs_validation", "needs validation", "gap") and not (it["status"] and not it["validated"]):
                continue
            elif validation == "unpopulated" and it["status"]:
                continue
        if tech:
            tools = [t.casefold() for t in split_tools(it["technology"])]
            if tech not in tools and tech not in it["technology"].casefold():
                continue
        if owner:
            own_full = owner_label(it["service_owner"], it["service_org"]).lower()
            if owner != it["service_owner"].lower() and owner != it["service_org"].lower() and owner not in own_full:
                continue
        if component:
            comps = [c.casefold() for c in (it.get("components") or [])]
            if component not in comps:
                continue
        if q:
            hay = " ".join((
                it["code"], it["pillar"], it["capability"], it["operational_activity"],
                it["expected_outcome"], it["technology"], it["documentation"],
                it["supporting_evidence"], it["service_owner"], it["service_org"],
                it["owner_comment"], it["status"], it["target_date"],
            )).casefold()
            if q not in hay:
                continue
        out.append(it)
    return out


def compute_dashboard(items, tech_owners):
    """Compute KPI cards + unified 7-pillar matrix metrics."""
    total = len(items)
    populated = sum(1 for it in items if it["status"])
    validated = sum(1 for it in items if it["validated"])
    target_items = [it for it in items if it["target_level"] == "Target"]
    adv_items = [it for it in items if it["target_level"] == "Advanced"]
    target_met = sum(1 for it in target_items if it["status"] == "Fully Met")
    adv_met = sum(1 for it in adv_items if it["status"] == "Fully Met")
    target_val = sum(1 for it in target_items if it["validated"])
    adv_val = sum(1 for it in adv_items if it["validated"])

    by_pillar = {p: [] for p in PILLARS}
    for it in items:
        by_pillar.setdefault(it["pillar"], []).append(it)

    pillar_rows = []
    for p in PILLARS:
        rows = by_pillar.get(p, [])
        n = len(rows)
        counts = {
            "Fully Met": 0,
            "Partially Met": 0,
            "Planned": 0,
            "Not Implemented": 0,
            "Not Applicable": 0,
            "Unpopulated": 0,
        }
        p_val = 0
        for it in rows:
            st = it["status"] or "Unpopulated"
            counts[st] = counts.get(st, 0) + 1
            if it["validated"]:
                p_val += 1
        p_pop = n - counts["Unpopulated"]
        p_gap = max(0, p_pop - p_val)
        pillar_rows.append({
            "pillar": p,
            "short": PILLAR_SHORT.get(p, p),
            "total": n,
            "populated": p_pop,
            "validated": p_val,
            "gap": p_gap,
            "populated_pct": round((p_pop * 100.0 / n), 1) if n else 0.0,
            "validated_pct": round((p_val * 100.0 / n), 1) if n else 0.0,
            "counts": counts,
        })

    return {
        "total": total,
        "populated": populated,
        "unpopulated": total - populated,
        "populated_pct": round((populated * 100.0 / total), 1) if total else 0.0,
        "validated": validated,
        "validation_gap": max(0, populated - validated),
        "validated_pct": round((validated * 100.0 / total), 1) if total else 0.0,
        "target_total": len(target_items),
        "target_met": target_met,
        "target_met_pct": round((target_met * 100.0 / len(target_items)), 1) if target_items else 0.0,
        "target_validated": target_val,
        "advanced_total": len(adv_items),
        "advanced_met": adv_met,
        "advanced_met_pct": round((adv_met * 100.0 / len(adv_items)), 1) if adv_items else 0.0,
        "advanced_validated": adv_val,
        "pillars": pillar_rows,
        "tech_count": len(tech_owners),
    }


class ZtaStore(object):
    """Thread-safe Zero Trust tracker store backed by the portal's report DB (MySQL or SQLite in tests)."""

    def __init__(self, connect_fn, mark=None):
        self._connect = connect_fn
        self._mark_override = mark
        self._lock = threading.RLock()
        self._schema_ready = False
        self._missing_columns = set()

    def _open(self):
        conn = self._connect()
        is_sqlite = _is_sqlite_conn(conn) or (self._mark_override == "?")
        mark = self._mark_override or ("?" if is_sqlite else "%s")
        return conn, is_sqlite, mark

    @staticmethod
    def _close(conn, is_sqlite, rollback=False):
        if conn is None:
            return
        if rollback:
            try:
                conn.rollback()
            except Exception:  # pylint: disable=broad-except
                pass
        # Persistent in-memory SQLite connections in tests have close() as a no-op; calling close() is always safe.
        try:
            conn.close()
        except Exception:  # pylint: disable=broad-except
            pass

    @staticmethod
    def _exec(cur, sql, args, mark):
        if mark != "%s":
            sql = sql.replace("%s", mark)
        cur.execute(sql, tuple(args))

    def ensure_schema(self):
        with self._lock:
            conn = None
            is_sqlite = False
            try:
                conn, is_sqlite, _mark = self._open()
                cur = conn.cursor()
                for ddl in (SQLITE_DDL if is_sqlite else MYSQL_DDL):
                    cur.execute(ddl)
                missing = set()
                for column, table in _WORKBOOK_COLUMNS.items():
                    if is_sqlite:
                        cur.execute("PRAGMA table_info(" + table + ")")
                        exists = any(row[1] == column for row in cur.fetchall())
                    else:
                        cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=DATABASE() "
                                    "AND table_name=%s AND column_name=%s", (table, column))
                        exists = cur.fetchone() is not None
                    if not exists:
                        try:
                            cur.execute("ALTER TABLE " + table + " ADD COLUMN " + column + " TEXT NOT NULL DEFAULT ('')")
                        except Exception as exc:
                            errno = exc.args[0] if exc.args else None
                            if errno == 1060 or (is_sqlite and "duplicate column name" in str(exc).lower()):
                                continue  # Another portal process added the column.
                            if errno not in (1044, 1142, 1143) and not isinstance(exc, PermissionError) and not (
                                    is_sqlite and "not authorized" in str(exc).lower()):
                                raise
                            missing.add(column)
                conn.commit()
                self._missing_columns = missing
                self._schema_ready = True
                return True, ""
            except Exception as exc:  # pylint: disable=broad-except
                return False, _explain_db_err(exc)
            finally:
                self._close(conn, is_sqlite)

    def _ready(self):
        if not self._schema_ready:
            ok, err = self.ensure_schema()
            if not ok:
                raise RuntimeError(err)

    def _insert_audit(self, cur, mark, user_cn, item_id, item_code, pillar, field_name, old_val, new_val, action, when=None):
        """Immutable append-only audit insert (never UPDATE, never DELETE)."""
        ts = when or utc_now()
        self._exec(
            cur,
            "INSERT INTO zta_audit_log (created_at, user_cn, item_id, item_code, pillar, field_name, old_value, new_value, action) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                ts,
                clean_str(user_cn, 255),
                item_id,
                clean_str(item_code, 32),
                clean_str(pillar, 64),
                clean_str(field_name, 64),
                clean_str(old_val, MAX_FIELD_LEN),
                clean_str(new_val, MAX_FIELD_LEN),
                clean_str(action, 32),
            ),
            mark,
        )

    @property
    def _item_select_cols(self):
        return _ITEM_SELECT_COLS + ("" if "workbook_notes" in self._missing_columns else ", workbook_notes")

    def _fetch_item_rows(self, cur, mark, row_lock=""):
        self._exec(cur, "SELECT " + self._item_select_cols + " FROM zta_items ORDER BY id ASC" + row_lock, (), mark)
        return cur.fetchall()

    def _fetch_all_items_unlocked(self, cur, mark):
        return [_row_to_item(row) for row in self._fetch_item_rows(cur, mark)]

    def _fetch_tech_rows(self, cur, mark, row_lock=""):
        self._exec(
            cur,
            "SELECT id, technology, service_owner, org, pillars_to_validate, transition_note, updated_at"
            + ("" if "key_capabilities" in self._missing_columns else ", key_capabilities")
            + " FROM zta_technology_owners ORDER BY technology ASC" + row_lock,
            (),
            mark,
        )
        return cur.fetchall()

    @staticmethod
    def _tech_rows_to_dicts(rows):
        return [
            {
                "id": int(r[0]),
                "technology": r[1] or "",
                "service_owner": r[2] or "",
                "org": r[3] or "",
                "pillars_to_validate": normalize_pillar_list(r[4]),
                "transition_note": r[5] or "",
                "updated_at": r[6] or "",
                **({"key_capabilities": r[7] or ""} if len(r) > 7 else {}),
            }
            for r in rows
        ]

    def _fetch_all_tech_unlocked(self, cur, mark):
        return self._tech_rows_to_dicts(self._fetch_tech_rows(cur, mark))

    def _enrich_tech(self, tech_rows, items):
        by_tool = {}
        for it in items:
            for t in split_tools(it["technology"]):
                by_tool.setdefault(t.casefold(), []).append(it)
        out = []
        for row in tech_rows:
            deps = by_tool.get(row["technology"].casefold(), [])
            dep_n = len(deps)
            val_n = sum(1 for it in deps if it["validated"])
            pop_n = sum(1 for it in deps if it["status"])
            pending_pillars = []
            seen_p = set()
            for it in deps:
                if not it["validated"] and it["pillar"] not in seen_p:
                    seen_p.add(it["pillar"])
                    pending_pillars.append(it["pillar"])
            # Preserve canonical pillar order
            pending_ordered = [p for p in PILLARS if p in seen_p]
            declared = row.get("pillars_to_validate") or []
            out.append(dict(
                row,
                dependent_count=dep_n,
                populated_count=pop_n,
                validated_count=val_n,
                validation_pct=round((val_n * 100.0 / dep_n), 1) if dep_n else (100.0 if not declared else 0.0),
                pending_pillars=pending_ordered,
                pillars_display=pending_ordered if deps else declared,
            ))
        return out

    def snapshot(self, user_cn="", can_edit=False, can_validate=False):
        """Full payload for the Zero Trust SPA (items, dashboard KPIs, tech owners, audit count, facets)."""
        with self._lock:
            self._ready()
            conn, is_sqlite, mark = self._open()
            try:
                cur = conn.cursor()
                items = self._fetch_all_items_unlocked(cur, mark)
                tech_raw = self._fetch_all_tech_unlocked(cur, mark)
                tech = self._enrich_tech(tech_raw, items)
                self._exec(cur, "SELECT COUNT(*) FROM zta_audit_log", (), mark)
                audit_count = cur.fetchone()[0]
                self._exec(cur, "SELECT DISTINCT user_cn FROM zta_audit_log WHERE user_cn != '' ORDER BY user_cn", (), mark)
                audit_users = [row[0] for row in cur.fetchall()]
                self._exec(cur, "SELECT item_id, COUNT(*) FROM zta_item_notes GROUP BY item_id", (), mark)
                note_counts = {int(r[0]): int(r[1]) for r in cur.fetchall()}
                for it in items:
                    it["notes_count"] = note_counts.get(it["id"], 0)
            finally:
                self._close(conn, is_sqlite)

        owners = sorted({
            owner_label(it["service_owner"], it["service_org"])
            for it in items if it["service_owner"]
        })
        orgs = sorted({it["service_org"] for it in items if it["service_org"]} | {t["org"] for t in tech if t["org"]})
        tool_names = sorted({t["technology"] for t in tech if t["technology"]} | {
            tok for it in items for tok in split_tools(it["technology"])
        })

        return {
            "version": VERSION,
            "user": user_cn,
            "roles": {
                "can_edit": bool(can_edit),
                "can_validate": bool(can_validate),
            },
            "pillars": list(PILLARS),
            "pillar_short": dict(PILLAR_SHORT),
            "statuses": [s for s in STATUSES if s],
            "components": list(COMPONENTS),
            "dashboard": compute_dashboard(items, tech),
            "items": items,
            "technologies": tech,
            "missing_columns": sorted(self._missing_columns),
            "audit_count": audit_count,
            "facets": {
                "owners": owners,
                "orgs": orgs,
                "technologies": tool_names,
                "audit_users": audit_users,
            },
        }

    def get_item_detail(self, item_id):
        with self._lock:
            self._ready()
            conn, is_sqlite, mark = self._open()
            try:
                cur = conn.cursor()
                self._exec(cur, "SELECT " + self._item_select_cols + " FROM zta_items WHERE id = %s", (int(item_id),), mark)
                row = cur.fetchone()
                if not row:
                    return None
                item = _row_to_item(row)
                self._exec(
                    cur,
                    "SELECT id, created_at, user_cn, note_text FROM zta_item_notes WHERE item_id = %s ORDER BY id DESC",
                    (int(item_id),),
                    mark,
                )
                notes = [
                    {"id": int(r[0]), "created_at": r[1] or "", "user_cn": r[2] or "", "note_text": r[3] or ""}
                    for r in cur.fetchall()
                ]
                self._exec(
                    cur,
                    "SELECT id, created_at, user_cn, item_id, item_code, pillar, field_name, old_value, new_value, action "
                    "FROM zta_audit_log WHERE item_id = %s ORDER BY id DESC LIMIT 200",
                    (int(item_id),),
                    mark,
                )
                history = [
                    {
                        "id": int(r[0]),
                        "created_at": r[1] or "",
                        "user_cn": r[2] or "",
                        "item_id": int(r[3]) if r[3] is not None else None,
                        "item_code": r[4] or "",
                        "pillar": r[5] or "",
                        "field_name": r[6] or "",
                        "old_value": r[7] or "",
                        "new_value": r[8] or "",
                        "action": r[9] or "",
                    }
                    for r in cur.fetchall()
                ]
                item["notes_count"] = len(notes)
                return {"item": item, "notes": notes, "history": history}
            finally:
                self._close(conn, is_sqlite)

    @staticmethod
    def _begin_write(cur, is_sqlite, range_lock=False):
        if is_sqlite:
            cur.execute("BEGIN IMMEDIATE")
            return ""
        if range_lock:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        cur.execute("START TRANSACTION")
        return " FOR UPDATE"

    def _insert_fields(self, cur, mark, table, fields):
        columns = ", ".join(fields)
        placeholders = ", ".join(["%s"] * len(fields))
        self._exec(cur, "INSERT INTO " + table + " (" + columns + ") VALUES (" + placeholders + ")",
                   fields.values(), mark)

    def _update_fields(self, cur, mark, table, row_id, fields, **metadata):
        values = {**fields, **metadata}
        assignments = ", ".join(field + "=%s" for field in values)
        args = [json.dumps(v) if isinstance(v, list) else v for v in values.values()]
        self._exec(cur, "UPDATE " + table + " SET " + assignments + " WHERE id=%s", (*args, row_id), mark)

    def update_item(self, item_id, patch, user_cn):
        if not isinstance(patch, dict):
            return 400, {"error": "Expected a JSON object."}
        changes = patch.get("changes")
        original = patch.get("original")
        if (patch.keys() != {"changes", "original"} or not isinstance(changes, dict) or not isinstance(original, dict)
                or changes.keys() != original.keys() or not changes.keys() <= set(EDITABLE_ITEM_FIELDS)):
            return 400, {"error": "Provide changed editable fields and their original values."}

        item_id = int(item_id)
        with self._lock:
            self._ready()
            conn, is_sqlite, mark = self._open()
            try:
                cur = conn.cursor()
                row_lock = self._begin_write(cur, is_sqlite)
                if changes.keys() & self._missing_columns:
                    return 400, {"error": _MISSING_COLUMN_WARNING}
                cols = ("code", "pillar", "updated_by", "updated_at") + tuple(
                    field for field in EDITABLE_ITEM_FIELDS if field not in self._missing_columns
                )
                self._exec(cur, "SELECT " + ", ".join(cols) + " FROM zta_items WHERE id=%s" + row_lock, (item_id,), mark)
                row = cur.fetchone()
                if not row:
                    return 404, {"error": "Outcome not found."}
                item = dict(zip(cols, row))
                item["components"] = normalize_components(item["components"])

                updates = {}
                for field, value in changes.items():
                    if field == "workbook_notes" and item[field] is None:
                        item[field] = ""
                    if original[field] != item[field]:
                        self._exec(cur, "SELECT user_cn, created_at FROM zta_audit_log "
                                   "WHERE item_id=%s AND field_name=%s ORDER BY id DESC LIMIT 1", (item_id, field), mark)
                        who, when = cur.fetchone() or (item["updated_by"], item["updated_at"])
                        return 409, {"error": "%s changed by %s at %s - reload" % (field, who, when)}
                    if field == "status":
                        value, _parsed_date, err = normalize_status(value)
                        if err:
                            return 400, {"error": err}
                    elif field == "target_level":
                        value, err = normalize_target_level(value)
                        if err:
                            return 400, {"error": err}
                    elif field == "components":
                        value = normalize_components(value)
                    else:
                        limit = {"target_date": 64, "service_owner": 255, "service_org": 128}.get(field, MAX_FIELD_LEN)
                        value = clean_str(value, limit)
                    if value != item[field]:
                        updates[field] = value

                if not updates:
                    return 200, {"changed": 0}
                now = utc_now()
                actor = clean_str(user_cn, 255)
                self._update_fields(cur, mark, "zta_items", item_id, updates, updated_at=now, updated_by=actor)
                for field, value in updates.items():
                    old_value = item[field]
                    if field == "components":
                        old_value, value = ", ".join(old_value), ", ".join(value)
                    self._insert_audit(cur, mark, actor, item_id, item["code"], item["pillar"],
                                       field, old_value, value, "Edit", when=now)
                if VALIDATION_SENSITIVE_FIELDS.intersection(updates):
                    # Copy the original validator directly into the audit log under the item lock.
                    self._exec(cur, "INSERT INTO zta_audit_log "
                               "(created_at, user_cn, item_id, item_code, pillar, field_name, old_value, new_value, action) "
                               "SELECT %s, %s, id, code, pillar, 'validation', validated_by, "
                               "'Needs re-validation', 'Validation reset by edit' FROM zta_items WHERE id=%s AND validated=1",
                               (now, actor, item_id), mark)
                    self._exec(cur, "UPDATE zta_items SET validated=%s WHERE id=%s AND validated=1",
                               (NEEDS_REVALIDATION, item_id), mark)
                conn.commit()
                return 200, {"changed": len(updates)}
            except Exception as exc:  # pylint: disable=broad-except
                return 500, {"error": _explain_db_err(exc)}
            finally:
                self._close(conn, is_sqlite, rollback=True)

    def add_note(self, item_id, text, user_cn):
        note_text = clean_str(text, MAX_NOTE_LEN)
        if not note_text:
            return 400, {"error": "Note text is required."}
        with self._lock:
            self._ready()
            conn, is_sqlite, mark = self._open()
            try:
                cur = conn.cursor()
                self._exec(cur, "SELECT " + self._item_select_cols + " FROM zta_items WHERE id = %s", (int(item_id),), mark)
                row = cur.fetchone()
                if not row:
                    return 404, {"error": "Outcome not found."}
                item = _row_to_item(row)
                now = utc_now()
                self._exec(
                    cur,
                    "INSERT INTO zta_item_notes (item_id, created_at, user_cn, note_text) VALUES (%s, %s, %s, %s)",
                    (int(item_id), now, clean_str(user_cn, 255), note_text),
                    mark,
                )
                note_id = int(cur.lastrowid or 0)
                self._insert_audit(cur, mark, user_cn, int(item_id), item["code"], item["pillar"],
                                   "note", "", note_text, "Note", when=now)
                conn.commit()
                return 201, {
                    "note": {"id": note_id, "item_id": int(item_id), "created_at": now, "user_cn": user_cn, "note_text": note_text}
                }
            except Exception as exc:  # pylint: disable=broad-except
                try:
                    conn.rollback()
                except Exception:  # pylint: disable=broad-except
                    pass
                return 500, {"error": _explain_db_err(exc)}
            finally:
                self._close(conn, is_sqlite)

    def validate_item(self, item_id, note, user_cn):
        val_note = clean_str(note, 1000)
        with self._lock:
            self._ready()
            conn, is_sqlite, mark = self._open()
            try:
                cur = conn.cursor()
                row_lock = self._begin_write(cur, is_sqlite)
                self._exec(cur, "SELECT " + self._item_select_cols + " FROM zta_items WHERE id = %s" + row_lock, (int(item_id),), mark)
                row = cur.fetchone()
                if not row:
                    return 404, {"error": "Outcome not found."}
                item = _row_to_item(row)
                if not item["status"]:
                    return 400, {"error": "Set an implementation status before marking this outcome as validated."}
                now = utc_now()
                old_desc = "Validated by %s" % item["validated_by"] if item["validated"] else item["validation_state"]
                new_desc = "Validated" + ((" — " + val_note) if val_note else "")
                self._exec(
                    cur,
                    "UPDATE zta_items SET validated=1, validated_by=%s, validated_at=%s, validation_note=%s WHERE id=%s",
                    (clean_str(user_cn, 255), now, val_note, int(item_id)),
                    mark,
                )
                self._insert_audit(cur, mark, user_cn, int(item_id), item["code"], item["pillar"],
                                   "validation", old_desc, new_desc, "Validated", when=now)
                self._exec(cur, "SELECT " + self._item_select_cols + " FROM zta_items WHERE id = %s", (int(item_id),), mark)
                saved = _row_to_item(cur.fetchone())
                conn.commit()
                return 200, {"item": saved}
            except Exception as exc:  # pylint: disable=broad-except
                return 500, {"error": _explain_db_err(exc)}
            finally:
                self._close(conn, is_sqlite, rollback=True)

    def revoke_validation(self, item_id, reason, user_cn):
        why = clean_str(reason, 1000)
        with self._lock:
            self._ready()
            conn, is_sqlite, mark = self._open()
            try:
                cur = conn.cursor()
                row_lock = self._begin_write(cur, is_sqlite)
                self._exec(cur, "SELECT " + self._item_select_cols + " FROM zta_items WHERE id = %s" + row_lock, (int(item_id),), mark)
                row = cur.fetchone()
                if not row:
                    return 404, {"error": "Outcome not found."}
                item = _row_to_item(row)
                if row[13] != 1:
                    return 400, {"error": "This outcome is not currently validated."}
                now = utc_now()
                old_desc = "Validated by %s" % (item["validated_by"] or "unknown")
                new_desc = "Needs validation" + ((" — " + why) if why else "")
                self._exec(
                    cur,
                    "UPDATE zta_items SET validated=0, validated_by='', validated_at='', validation_note='' WHERE id=%s",
                    (int(item_id),),
                    mark,
                )
                self._insert_audit(cur, mark, user_cn, int(item_id), item["code"], item["pillar"],
                                   "validation", old_desc, new_desc, "Validation revoked", when=now)
                self._exec(cur, "SELECT " + self._item_select_cols + " FROM zta_items WHERE id = %s", (int(item_id),), mark)
                saved = _row_to_item(cur.fetchone())
                conn.commit()
                return 200, {"item": saved}
            except Exception as exc:  # pylint: disable=broad-except
                return 500, {"error": _explain_db_err(exc)}
            finally:
                self._close(conn, is_sqlite, rollback=True)

    def list_audit(self, filters=None):
        f = filters or {}
        user = (f.get("user") or "").strip()
        pillar = (f.get("pillar") or "").strip()
        action = (f.get("action") or "").strip()
        date_from = (f.get("from") or f.get("date_from") or "").strip()
        date_to = (f.get("to") or f.get("date_to") or "").strip()
        item_id = f.get("item_id")
        try:
            limit = max(1, min(1000, int(f.get("limit") or 500)))
        except (TypeError, ValueError):
            limit = 500

        try:
            page = max(1, int(f.get("page") or 1))
        except (TypeError, ValueError):
            page = 1

        with self._lock:
            self._ready()
            conn, is_sqlite, mark = self._open()
            try:
                cur = conn.cursor()
                where, args = [], []
                if user:
                    where.append("user_cn = %s")
                    args.append(user)
                if pillar:
                    where.append("pillar = %s")
                    args.append(pillar)
                if action:
                    where.append("action = %s")
                    args.append(action)
                if item_id is not None and str(item_id).isdigit():
                    where.append("item_id = %s")
                    args.append(int(item_id))
                if date_from:
                    where.append("created_at >= %s")
                    args.append(date_from[:10] + "T00:00:00Z")
                if date_to:
                    where.append("created_at <= %s")
                    args.append(date_to[:10] + "T23:59:59Z")
                sql = (
                    "SELECT id, created_at, user_cn, item_id, item_code, pillar, field_name, old_value, new_value, action "
                    "FROM zta_audit_log"
                )
                predicate = " WHERE " + " AND ".join(where) if where else ""
                self._exec(cur, "SELECT COUNT(*) FROM zta_audit_log" + predicate, args, mark)
                total = cur.fetchone()[0]
                page = min(page, max(1, (total + limit - 1) // limit))
                sql += predicate + " ORDER BY id DESC LIMIT %s OFFSET %s"
                self._exec(cur, sql, [*args, limit, (page - 1) * limit], mark)
                rows = [
                    {
                        "id": int(r[0]),
                        "created_at": r[1] or "",
                        "user_cn": r[2] or "",
                        "item_id": int(r[3]) if r[3] is not None else None,
                        "item_code": r[4] or "",
                        "pillar": r[5] or "",
                        "field_name": r[6] or "",
                        "old_value": r[7] or "",
                        "new_value": r[8] or "",
                        "action": r[9] or "",
                    }
                    for r in cur.fetchall()
                ]
                return {"audit": rows, "total": total, "page": page}
            finally:
                self._close(conn, is_sqlite)

    # -----------------------------------------------------------------------
    # Import parse / preview / apply
    # -----------------------------------------------------------------------

    def _parse_upload(self, raw_bytes, filename):
        fname = clean_str(filename, 200)
        low = fname.lower()
        if low.endswith(".xlsx") or (not low.endswith(".csv") and raw_bytes[:2] == b"PK"):
            try:
                return "xlsx", read_xlsx(raw_bytes, numbered=True)
            except (ET.ParseError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
                raise ValueError("Invalid .xlsx workbook.") from exc
        return "csv", read_csv_bytes(raw_bytes, numbered=True)

    def _analyze_import(self, raw_bytes, filename, existing_items, existing_tech):
        fmt, sheets = self._parse_upload(raw_bytes, filename)
        existing_by_key = {it["match_key"]: it for it in existing_items}
        existing_tech_by_name = {t["technology"].casefold(): t for t in existing_tech}

        sheet_reports = []
        parsed_items = {}      # match_key -> dict (deduplicated across sheets e.g. All_Pillars + per-pillar)
        parsed_tech = {}       # tech.casefold() -> dict
        bad_statuses_all = []
        total_errors = 0
        cut_count = 0
        cut_examples = []

        for sname, rows in sheets:
            headers = rows[0][1] if rows else []
            is_tech_sheet = norm_key_token(sname) in ("technologyowners", "techowners", "tools", "technologies")
            aliases = _TECH_COL_ALIASES if is_tech_sheet else _ITEM_HEADERS
            col_map = {}
            comp_cols = {}
            unmatched = []
            ignored = []
            no_field = []
            for idx, header in enumerate(headers):
                if not header.strip():
                    continue
                field = aliases.get(norm_key_token(header))
                if field in self._missing_columns:
                    no_field.append(header)
                elif not field:
                    unmatched.append(header)
                elif field in IMPORT_IGNORED_COLS:
                    ignored.append(header)
                elif field in _COMP_MAP.values():
                    comp_cols[idx] = field
                else:
                    col_map[idx] = field
            report = {
                "name": sname, "total_rows": max(0, len(rows) - 1),
                "unmatched_columns": unmatched, "ignored_columns": ignored, "no_field_columns": no_field,
            }
            required = {"technology": "Technology"} if is_tech_sheet else {
                "operational_activity": "Operational Activity", "expected_outcome": "Expected Outcome",
            }
            missing = [label for field, label in required.items() if field not in col_map.values()]
            if missing:
                total_errors += 1
                sheet_reports.append({
                    **report, "kind": "skipped", "new_count": 0, "changed_count": 0, "unchanged_count": 0,
                    "error_count": 1, "bad_statuses": [], "missing_columns": missing,
                    "errors": [{"row": 1, "error": "Missing required columns: " + ", ".join(missing)}],
                    "skips": _new_skips(),
                })
                continue

            limits = {"code": 32, "capability": 255, "service_owner": 255, "service_org": 128,
                      "org": 128, "status": 256, "target_date": 64, "target_level": 64,
                      "technology": 255 if is_tech_sheet else MAX_FIELD_LEN}
            org_field = "org" if is_tech_sheet else "service_org"

            def mapped_row(r_no, row):
                nonlocal cut_count
                values = {}
                cut_columns = {}
                combined = None

                def limited(value, limit, idx):
                    text = clean_str(value, None)
                    if len(text) > limit:
                        cut_columns.setdefault(idx, limit)
                    return text[:limit]

                for idx, field in col_map.items():
                    val = unescape_spreadsheet_cell(row[idx]) if idx < len(row) else ""
                    if field == "owner_and_org":
                        combined = (idx, val)
                    elif field in ("components", "pillars_to_validate", "pillar"):
                        values[field] = val
                    else:
                        values[field] = limited(val, limits.get(field, MAX_FIELD_LEN), idx)
                if combined is not None:
                    idx, val = combined
                    owner, sep, org = val.rpartition("/")
                    values["service_owner"] = limited(owner if sep else val, 255, idx)
                    values[org_field] = values.get(org_field) or limited(org if sep else "", 128, idx)
                cut_count += len(cut_columns)
                for idx in sorted(cut_columns):
                    if len(cut_examples) == 10:
                        break
                    cut_examples.append("cut to %d characters: %s row %d column %s" %
                                        (cut_columns[idx], sname, r_no, _idx_to_col_letters(idx)))
                return values

            skips = _new_skips()
            if is_tech_sheet:
                new_c = chg_c = unc_c = err_c = 0
                errs = []
                for r_no, r in rows[1:]:
                    rec = mapped_row(r_no, r)
                    if "pillars_to_validate" in rec:
                        rec["pillars_to_validate"] = normalize_pillar_list(rec["pillars_to_validate"])
                    if not rec.get("technology"):
                        err_c += 1
                        errs.append({"row": r_no, "error": "Missing technology name"})
                        _skip_example(skips, "technology", "row %d" % r_no)
                        continue
                    tk = rec["technology"].casefold()
                    prev = existing_tech_by_name.get(tk)
                    if prev is None:
                        if tk not in parsed_tech:
                            new_c += 1
                        parsed_tech.setdefault(tk, {}).update(rec)
                    else:
                        changes = {f: value for f, value in rec.items() if f != "technology" and value != prev.get(f)}
                        if changes:
                            chg_c += 1
                            parsed_tech.setdefault(tk, {}).update(changes)
                        else:
                            unc_c += 1
                total_errors += err_c
                sheet_reports.append({
                    **report, "kind": "technology_owners",
                    "new_count": new_c, "changed_count": chg_c, "unchanged_count": unc_c, "error_count": err_c,
                    "bad_statuses": [], "errors": errs[:30], "skips": skips,
                })
                continue

            # Item sheet (per-pillar, All_Pillars, or CSV)
            sheet_pillar = normalize_pillar(sname)
            new_c = chg_c = unc_c = err_c = 0
            bad_statuses = []
            errs = []
            seen_in_sheet = set()

            for r_no, r in rows[1:]:
                raw = mapped_row(r_no, r)
                op_act = raw.get("operational_activity", "")
                exp_out = raw.get("expected_outcome", "")
                if not op_act and not exp_out:
                    continue
                if not op_act or not exp_out:
                    err_c += 1
                    errs.append({"row": r_no, "error": "Both Operational Activity and Expected Outcome are required"})
                    _skip_example(skips, "half", "row %d" % r_no)
                    continue

                mk = match_key_for(op_act, exp_out)
                prev = existing_by_key.get(mk)
                pillar = normalize_pillar(raw.get("pillar", "")) or sheet_pillar
                if prev is not None and "pillar" not in raw:
                    pillar = prev["pillar"]
                if not pillar:
                    err_c += 1
                    errs.append({"row": r_no, "error": "Unknown or missing pillar '%s'" % clean_str(raw.get("pillar", ""), 64)})
                    _skip_example(skips, "pillar", clean_str(raw.get("pillar", ""), 64))
                    continue

                status, target_date, st_err = normalize_status(raw.get("status", ""), raw.get("target_date", ""))
                if st_err:
                    err_c += 1
                    bs = {"sheet": sname, "row": r_no, "activity": op_act[:80], "raw_status": clean_str(raw.get("status", ""), 80), "error": st_err}
                    bad_statuses.append(bs)
                    bad_statuses_all.append(bs)
                    _skip_example(skips, "status", clean_str(raw.get("status", ""), 80))
                    continue

                level, lv_err = normalize_target_level(raw.get("target_level", ""))
                if lv_err:
                    err_c += 1
                    errs.append({"row": r_no, "error": lv_err})
                    _skip_example(skips, "level", clean_str(raw.get("target_level", ""), 64))
                    continue

                comps = normalize_components(raw.get("components", ""))
                checked = {}
                for c_idx, cname in comp_cols.items():
                    cell_v = clean_str(r[c_idx] if c_idx < len(r) else "", 16).lower()
                    if cname in COMPONENTS:
                        checked[cname] = bool(cell_v)
                    else:
                        checked[cname] = cell_v in ("x", "1", "yes", "true", "y", "✓")
                comps = [c for c in comps if c not in COMPONENTS or checked.get(c, True)]
                comps.extend(c for c, selected in checked.items() if selected and c not in comps)

                if mk in seen_in_sheet:
                    continue
                seen_in_sheet.add(mk)

                rec = {
                    "code": raw.get("code", ""),
                    "match_key": mk,
                    "pillar": pillar,
                    "capability": raw.get("capability", ""),
                    "operational_activity": op_act,
                    "expected_outcome": exp_out,
                    "technology": raw.get("technology", ""),
                    "documentation": raw.get("documentation", ""),
                    "status": status,
                    "target_date": target_date,
                    "supporting_evidence": raw.get("supporting_evidence", ""),
                    "target_level": level,
                    "service_owner": raw.get("service_owner", ""),
                    "service_org": raw.get("service_org", ""),
                    "owner_comment": raw.get("owner_comment", ""),
                    "components": comps,
                }

                if "workbook_notes" in raw:
                    rec["workbook_notes"] = raw["workbook_notes"]

                present = set(raw)
                if target_date:
                    present.add("target_date")
                if not rec["code"]:
                    present.discard("code")
                earlier = parsed_items[mk][1] if mk in parsed_items else prev
                if checked and "components" not in raw:
                    # Each checkbox column controls its own tag, including across partial sheets.
                    original = prev["components"] if prev is not None else []
                    flags = {c: selected for c, selected in checked.items() if prev is None or selected != (c in original)}
                    base = earlier["components"] if earlier is not None else []
                    rec["components"] = [c for c in base if flags.get(c, True)]
                    rec["components"].extend(c for c, selected in flags.items() if selected and c not in base)
                    if flags:
                        present.add("components")
                if prev is None:
                    new_c += 1
                    if earlier is not None:
                        rec = {**earlier, **{f: rec[f] for f in present}}
                    parsed_items[mk] = ("new", rec, [])
                else:
                    changed_fields = {
                        f: rec[f] for f in IMPORT_ITEM_FIELDS if f in present and prev.get(f) != rec[f]
                    }
                    if changed_fields:
                        chg_c += 1
                        merged = {**earlier, **changed_fields}
                        diffs = []
                        for f in IMPORT_ITEM_FIELDS:
                            if f in self._missing_columns or prev.get(f) == merged.get(f):
                                continue
                            old, new = prev[f], merged[f]
                            if f == "components":
                                old, new = ", ".join(old), ", ".join(new)
                            diffs.append((f, old, new))
                        parsed_items[mk] = ("changed", merged, diffs)
                    else:
                        unc_c += 1
                        parsed_items.setdefault(mk, ("unchanged", prev, []))

            total_errors += err_c
            sheet_reports.append({
                **report, "kind": "items",
                "new_count": new_c, "changed_count": chg_c, "unchanged_count": unc_c, "error_count": err_c,
                "bad_statuses": bad_statuses[:50], "errors": errs[:30], "skips": skips,
            })

        # Deduplicated summary across all item sheets
        dedup_new = sum(1 for k, (st, _, _) in parsed_items.items() if st == "new")
        dedup_chg = sum(1 for k, (st, _, _) in parsed_items.items() if st == "changed")
        dedup_unc = sum(1 for k, (st, _, _) in parsed_items.items() if st == "unchanged")
        tech_new = sum(1 for tk in parsed_tech if tk not in existing_tech_by_name)
        tech_chg = sum(1 for tk in parsed_tech if tk in existing_tech_by_name)
        tech_unc = sum(s["unchanged_count"] for s in sheet_reports if s["kind"] == "technology_owners")

        sample_changes = []
        for mk, (st, rec, diffs) in list(parsed_items.items()):
            if st in ("new", "changed") and len(sample_changes) < 25:
                sample_changes.append({
                    "kind": st,
                    "pillar": rec["pillar"],
                    "activity": rec["operational_activity"][:90],
                    "status": rec["status"] or "Unpopulated",
                    "target_date": rec["target_date"],
                    "diffs": [{"field": f, "old": o[:80], "new": n[:80]} for f, o, n in diffs[:6]],
                })

        return {
            "filename": clean_str(filename, 200),
            "format": fmt,
            "sheets": sheet_reports,
            "summary": {
                "new": dedup_new,
                "changed": dedup_chg,
                "unchanged": dedup_unc,
                "errors": total_errors,
                "tech_new": tech_new,
                "tech_changed": tech_chg,
                "tech_unchanged": tech_unc,
            },
            "cut_count": cut_count,
            "cut_examples": cut_examples,
            "column_warning": _MISSING_COLUMN_WARNING if any(s["no_field_columns"] for s in sheet_reports) else "",
            "bad_statuses": bad_statuses_all[:50],
            "bad_status_count": len(bad_statuses_all),       # 1.157.0: the list is cut at 50
            "sample_changes": sample_changes,
            "skip_lines": import_skip_lines(sheet_reports),
            "skip_top": import_skip_top(sheet_reports),
            "skipped_rows": sum(_skipped_rows(s) for s in sheet_reports),
            "can_apply": (dedup_new + dedup_chg + dedup_unc + tech_new + tech_chg + tech_unc) > 0 and len(bad_statuses_all) == 0,
            "_parsed_items": parsed_items,
            "_parsed_tech": parsed_tech,
        }

    def _import_state(self, cur, mark, raw_bytes, filename, row_lock=""):
        item_rows = self._fetch_item_rows(cur, mark, row_lock)
        tech_rows = self._fetch_tech_rows(cur, mark, row_lock)
        file_hash = hashlib.sha256(raw_bytes).hexdigest()
        digest = hashlib.sha256()
        for value in (file_hash, sorted(self._missing_columns), clean_str(filename, 200), *item_rows, *tech_rows):
            digest.update(json.dumps(value, separators=(",", ":")).encode("utf-8") + b"\n")
        return [_row_to_item(row) for row in item_rows], self._tech_rows_to_dicts(tech_rows), digest.hexdigest()

    def preview_import(self, raw_bytes, filename):
        with self._lock:
            self._ready()
            conn, is_sqlite, mark = self._open()
            try:
                cur = conn.cursor()
                if is_sqlite:
                    cur.execute("BEGIN")
                else:
                    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    cur.execute("START TRANSACTION READ ONLY")
                items, tech, revision = self._import_state(cur, mark, raw_bytes, filename)
            finally:
                self._close(conn, is_sqlite, rollback=True)
        try:
            res = self._analyze_import(raw_bytes, filename, items, tech)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        res.pop("_parsed_items", None)
        res.pop("_parsed_tech", None)
        res["revision"] = revision
        return 200, res

    def apply_import(self, raw_bytes, filename, user_cn, revision=None, skip_invalid=False):
        # Concurrent inserts can deadlock on an empty InnoDB range. Retry the revision check
        # under fresh locks so the losing importer sees the winning transaction's changes.
        for attempt in range(3):
            try:
                return self._apply_import(raw_bytes, filename, user_cn, revision, skip_invalid)
            except Exception as exc:  # pylint: disable=broad-except
                if not exc.args or exc.args[0] != 1213 or attempt == 2:
                    return 500, {"error": _explain_db_err(exc)}

    def _apply_import(self, raw_bytes, filename, user_cn, revision, skip_invalid):
        with self._lock:
            self._ready()
            conn, is_sqlite, mark = self._open()
            try:
                cur = conn.cursor()
                row_lock = self._begin_write(cur, is_sqlite, range_lock=True)
                items, tech, current_revision = self._import_state(cur, mark, raw_bytes, filename, row_lock)
                if revision != current_revision:
                    return 409, {"error": "data changed since preview - preview again"}
                try:
                    plan = self._analyze_import(raw_bytes, filename, items, tech)
                except ValueError as exc:
                    return 400, {"error": str(exc)}
                if plan["bad_statuses"] and not skip_invalid:
                    return 400, {
                        "error": "Import contains %d row(s) with invalid status values. Fix them or pass skip_invalid." % len(plan["bad_statuses"]),
                        "bad_statuses": plan["bad_statuses"],
                    }

                existing_by_key = {it["match_key"]: it for it in items}
                existing_tech_by_name = {t["technology"].casefold(): t for t in tech}
                now = utc_now()
                # Track highest ZT-NNN code for auto-numbering new items without a code
                max_num = 0
                for it in items:
                    m = re.match(r"^ZT-(\d+)$", it["code"] or "")
                    if m:
                        max_num = max(max_num, int(m.group(1)))

                inserted = 0
                updated = 0
                unchanged = 0
                for mk, (kind, rec, diffs) in plan["_parsed_items"].items():
                    if kind == "unchanged":
                        unchanged += 1
                        continue
                    if kind == "new":
                        code = rec["code"]
                        if not code:
                            max_num += 1
                            code = "ZT-%03d" % max_num
                        self._insert_fields(cur, mark, "zta_items", {
                            **rec, "code": code, "components": json.dumps(rec["components"]),
                            "validation_note": "", "updated_at": now, "updated_by": clean_str(user_cn, 255),
                        })
                        new_id = int(cur.lastrowid or 0)
                        self._insert_audit(
                            cur, mark, user_cn, new_id, code, rec["pillar"],
                            "import", "", "Created from %s (%s)" % (plan["filename"], rec["status"] or "Unpopulated"),
                            "Import", when=now,
                        )
                        inserted += 1
                    elif kind == "changed":
                        prev = existing_by_key[mk]
                        changes = {field: rec[field] for field, _, _ in diffs}
                        self._update_fields(cur, mark, "zta_items", prev["id"], changes,
                                            updated_at=now, updated_by=clean_str(user_cn, 255))
                        for f, ov, nv in diffs:
                            self._insert_audit(
                                cur, mark, user_cn, prev["id"], prev["code"], rec["pillar"],
                                f, ov, nv, "Import", when=now,
                            )
                        updated += 1

                tech_ins = 0
                tech_upd = 0
                for tk, rec in plan["_parsed_tech"].items():
                    prev_t = existing_tech_by_name.get(tk)
                    if prev_t is None:
                        self._insert_fields(cur, mark, "zta_technology_owners", {
                            "transition_note": "", **rec, "pillars_to_validate": json.dumps(rec.get("pillars_to_validate", [])),
                            "updated_at": now,
                        })
                        tech_ins += 1
                    else:
                        self._update_fields(cur, mark, "zta_technology_owners", prev_t["id"], rec, updated_at=now)
                        tech_upd += 1
                    old = prev_t or {}
                    tool = old.get("technology") or rec["technology"]
                    old_owner = owner_label(old.get("service_owner", ""), old.get("org", ""))
                    new_owner = owner_label(rec.get("service_owner", old.get("service_owner", "")),
                                            rec.get("org", old.get("org", "")))
                    if new_owner != old_owner:
                        # Both sides retain the full tool identity when the audit's short code would truncate it.
                        if len(tool) > 32:
                            old_owner, new_owner = (tool + ": " + (owner or "—") for owner in (old_owner, new_owner))
                        self._insert_audit(cur, mark, user_cn, None, tool, "", "technology_owner",
                                           old_owner, new_owner, "Import", when=now)

                summary_txt = "%s: +%d new, ~%d changed, %d unchanged, %d tech" % (
                    plan["filename"], inserted, updated, unchanged, tech_ins + tech_upd,
                )
                self._insert_audit(cur, mark, user_cn, None, "", "", "workbook", "", summary_txt, "Import", when=now)
                conn.commit()
                return 200, {
                    "applied": True,
                    "filename": plan["filename"],
                    "new": inserted,
                    "changed": updated,
                    "unchanged": unchanged,
                    "tech_new": tech_ins,
                    "tech_changed": tech_upd,
                    "errors": plan["summary"]["errors"],
                    # 1.157.0: what each sheet came to, and every row left out, one line per reason
                    "sheets": [{"name": s["name"], "kind": s["kind"], "total_rows": s["total_rows"], "new": s["new_count"],
                                "changed": s["changed_count"], "unchanged": s["unchanged_count"], "skipped": _skipped_rows(s)}
                               for s in plan["sheets"]],
                    "skip_lines": plan["skip_lines"],
                    "skip_top": plan["skip_top"],
                    "skipped_rows": plan["skipped_rows"],
                }
            finally:
                self._close(conn, is_sqlite, rollback=True)

    # -----------------------------------------------------------------------
    # Export (.xlsx full workbook or filtered .xlsx / .csv)
    # -----------------------------------------------------------------------

    def export_data(self, fmt="xlsx", scope="full", filters=None):
        fmt = (fmt or "xlsx").strip().lower()
        scope = (scope or "full").strip().lower()
        if fmt not in ("xlsx", "csv"):
            return 400, b"", "text/plain", ""

        with self._lock:
            self._ready()
            conn, is_sqlite, mark = self._open()
            try:
                cur = conn.cursor()
                item_headers = ITEM_EXPORT_COLUMNS[:-1] if "workbook_notes" in self._missing_columns else ITEM_EXPORT_COLUMNS
                tech_headers = TECH_EXPORT_COLUMNS[:-1] if "key_capabilities" in self._missing_columns else TECH_EXPORT_COLUMNS
                items = self._fetch_all_items_unlocked(cur, mark)
                tech = self._fetch_all_tech_unlocked(cur, mark)
            finally:
                self._close(conn, is_sqlite)

        if scope == "filtered":
            filtered = filter_items(items, filters or {})
            rows = [_item_export_row(it) for it in filtered]
            if fmt == "csv":
                return 200, write_csv(item_headers, rows), "text/csv; charset=utf-8", "zta-filtered.csv"
            data = write_xlsx([("Filtered_Outcomes", item_headers, rows)])
            return 200, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "zta-filtered.xlsx"

        # Full export
        if fmt == "csv":
            rows = [_item_export_row(it) for it in items]
            return 200, write_csv(item_headers, rows), "text/csv; charset=utf-8", "zta-all-pillars.csv"

        sheets = [("All_Pillars", item_headers, [_item_export_row(it) for it in items])]
        for p in PILLARS:
            p_rows = [_item_export_row(it) for it in items if it["pillar"] == p]
            sheets.append((p, item_headers, p_rows))
        t_rows = [
            [
                t["technology"],
                t["service_owner"],
                t["org"],
                ", ".join(t["pillars_to_validate"]),
                t["transition_note"],
            ] + ([t["key_capabilities"]] if "key_capabilities" in t else [])
            for t in tech
        ]
        sheets.append(("Technology_Owners", tech_headers, t_rows))
        data = write_xlsx(sheets)
        return 200, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "zta-tracker.xlsx"


def decode_upload_payload(body):
    """Extract (raw_bytes, filename) from a JSON upload body {filename, content_b64}."""
    if not isinstance(body, dict):
        raise ValueError("Expected a JSON object with filename and content_b64.")
    fname = clean_str(body.get("filename") or "upload.xlsx", 200)
    b64 = body.get("content_b64")
    if not isinstance(b64, str) or not b64.strip():
        raise ValueError("Missing file content (content_b64).")
    if len(b64) > int(MAX_IMPORT_BYTES * 1.4):
        raise ValueError("File exceeds size limit.")
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception as exc:  # pylint: disable=broad-except
        raise ValueError("Invalid base64 file payload.") from exc
    if not raw:
        raise ValueError("Uploaded file is empty.")
    if len(raw) > MAX_IMPORT_BYTES:
        raise ValueError("File exceeds size limit.")
    return raw, fname
