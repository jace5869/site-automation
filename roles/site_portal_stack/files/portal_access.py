"""Versioned template and page grants, route ownership and effective page access."""
import hashlib
import html
import json
import os
import re
import stat
import tempfile
import threading
import time

import portal_grants

MAX_BYTES = 512 * 1024
GROUP_FIELDS = ("run_groups", "approve_groups")
FIELDS = {*GROUP_FIELDS, "template", "on_portal", "confirm_again"}


# The first route is the navigation target. A trailing /* covers an API namespace.
def _page(label, routes, editable=False, nav_label=None, reports=(), levels=None, category=None, note=""):
    return {"label": label, "reports": reports, "nav_label": nav_label or label,
            "category": category or ("Zero Trust & Demands" if editable else "Operations"),
            "note": note,
            "routes": routes.split() + ([] if editable else ["/operations"]),
            "levels": tuple(levels) if levels is not None else (("View", "Edit") if editable else ("View",))}


PAGES = {
    "ops": _page("VI & NetApp", "/ops /ops/resize /ancc /ancc-ops /vi-netapp /esxi /netapp /api/netapp /api/ops /api/operations/esxi /api/ops/groups /api/ops/pins /api/ops/hide /api/ops/rightsize /api/ops/resize /api/ops/sources /api/ops/sources/run /api/ops/action /api/ops/vm-history /api/ops/vm-history/* /ops/feedback /ops/feedback.csv /api/ops/feedback",
                 reports=("netapp-refresh-volume-list", "netapp-volume-list", "netapp-expand-a-volume", "netapp-expand",
                          "netapp-ontap-health-report", "netapp-ontap-hardware-inventory", "netapp-hardware",
                          "netapp-ontap-capacity-trends", "esxi-network-check", "esxi-security-settings"),
                 levels=("View", "Pin", "Hide", "Sources")),
    "snapmirror": _page("SnapMirror", "/ops/snapmirror /api/ops/snapmirror /api/ops/snapmirror/*"),
    "snapshots": _page("NetApp snapshots", "/ops/snapshots /api/ops/snapshots",
                 reports=("netapp-delete-snapshots", "netapp-snapshot-reclaim-estimate")),
    "containers": _page("Containers", "/containers /api/containers",
                 reports=("podman-container-inventory",)),
    "insights": _page("Ticket insights", "/insights /api/insights/*", reports=("servicenow-ticket-insights",)),
    "ad": _page("Active Directory", "/ad /api/ad /static/world-land.js /static/wall-land.js",
                 reports=("active-directory-health-report",)),
    "sitemap": _page("Site map", "/sitemap /wall/map /api/sitemap /static/wall-land.js"),
    "zta": _page("Zero Trust tracker", "/zta /zero-trust /api/zta /api/zta/*", True, nav_label="Zero Trust"),
    "demands": _page("Demands", "/demands /api/demands /api/demands/*", True),
    "wall": _page("Monitoring data", "/api/wall /api/wall/summary /api/wall/health /wall/feedback /wall/feedback.csv /api/wall/feedback",
                  reports=("ops-wall",),
                  category="Data rights",
                  note="No page of its own: unlocks monitoring data, the network details in job forms, the wall feedback list and the ops-wall report."),
}


def report_slug(value):
    return re.sub(r"[^a-z0-9]+", "-", str(value).casefold()).strip("-")


# The publisher uses the AAP template slug as the default run directory.
REPORT_NAMES = {key: {key, report_slug(page["label"]), report_slug(page["nav_label"]), *page["reports"]} for key, page in PAGES.items()}


def template_reports(root, names, index=None):
    """Report links are matched by the publisher's exact template name, never a partial folder slug."""
    if not names:
        return
    if index is None:
        try:
            with open(os.path.join(root, "index.json"), encoding="utf-8") as fh:
                index = json.load(fh)
        except FileNotFoundError:
            return
    for report in index["reports"]:
        if report.get("name") not in names:
            continue
        paths = [report.get("latest"), report.get("page")] + [run.get("page") for run in report.get("runs", [])]
        for path in filter(None, paths):
            if path != "index.html" and path.endswith((".html", ".htm")) and ".." not in path.split("/") and not path.startswith("/"):
                yield report["name"], path


def template_report(root, rel, names, index=None):
    return any(path == rel or rel.startswith(os.path.splitext(path)[0] + "-files/")
               for _, path in template_reports(root, names, index))


def report_pages(root, rel, index=None):
    """Match historical runs, latest copies and their sidecars, including custom publication paths."""
    folders = rel.casefold().split("/")[:-1]
    owners = {key for key, names in REPORT_NAMES.items() if any(folder in names for folder in folders)}
    if rel in ("index.html", "index.json"):
        return owners
    if index is None:
        try:
            with open(os.path.join(root, "index.json"), encoding="utf-8") as fh:
                index = json.load(fh)
        except FileNotFoundError:
            index = {"reports": []}
    # Hosted workbooks can outlive their run's entry in the history list.
    file_keys = {item["key"] for item in index.get("files", []) if item.get("key") and item.get("dir")
                 and rel.startswith(item["dir"] + "/")}
    for report in index["reports"]:
        # Report titles also identify older publications made under renamed templates.
        names = {report_slug(str(report.get(field, "")).split(":")[0])
                 for field in ("name", "title")}
        keys = {key for key, slugs in REPORT_NAMES.items() if names.intersection(slugs)}
        if report.get("live") in PAGES:
            keys.add(report["live"])
        if not keys:
            continue
        if report.get("key") in file_keys:
            owners.update(keys)
        pages = [report.get("latest"), report.get("page")] + [run.get("page") for run in report.get("runs", [])]
        for path in filter(None, pages):
            stem = os.path.splitext(path)[0]
            if rel.startswith(stem + "-files/") or os.path.splitext(rel)[0] == stem:
                owners.update(keys)
                break
    # report_web_delete_old=false retains pages after they fall out of the index.
    # The publisher puts the report subject at the start of each HTML page.
    if not owners:
        run = rel.partition("-files/")[0] if "-files/" in rel else os.path.splitext(rel)[0]
        page = os.path.realpath(os.path.join(root, run + ".html"))
        if page.startswith(root + os.sep) and os.path.isfile(page):
            with open(page, "rb") as fh:
                title = re.search(br"<title>([^<]*)</title>", fh.read(65536), re.I)
            if title:
                name = report_slug(html.unescape(title[1].decode("utf-8", "replace")).split(":")[0])
                owners.update(key for key, slugs in REPORT_NAMES.items() if name in slugs)
    return owners


def page_routes(path, method):
    # Demands accepts case-insensitive item URLs, including on writes.
    path = path.lower()
    matches = []
    for key, page in PAGES.items():
        for route in page["routes"]:
            if path == route or (route.endswith("/*") and path.startswith(route[:-1])):
                edit = method == "POST" and "Edit" in page["levels"]
                if key == "demands" and re.fullmatch(r"/api/demands/DMNDN[0-9]{7}/read", path, re.I | re.ASCII):
                    edit = False  # A reader's own read receipt.
                if key == "ops" and path == "/api/ops/pins" and method == "POST":
                    matches.append((key, "Pin"))
                elif key == "ops" and path == "/api/ops/hide" and method == "POST":
                    matches.append((key, "Hide"))
                elif key == "ops" and path == "/api/ops/sources" and method == "POST":
                    matches.append((key, "Sources"))
                else:
                    matches.append((key, "Edit" if edit else "View"))
                break
    return matches


def page_role(key, level):
    suffix = {"View": "read", "Edit": "write", "Pin": "pin", "Hide": "hide", "Sources": "sources"}.get(level, level.lower())
    return ("demands_" if key == "demands" else "page_" + key + "_") + suffix


def page_grants(cfg):
    store = getattr(cfg, "access", None)
    if store:
        doc, warning = store.read()
        return None if warning else doc.get("portal_page_access", {})
    return {}


def page_mode(cfg, key, rows):
    """Explicit choices override upgrade defaults. Unreadable policy fails closed."""
    if rows is None:
        return "locked"
    row = rows.get(key, {})
    if "mode" in row:
        return row["mode"]
    if getattr(cfg, "page_access_enforce", False) or key in ("insights", "demands"):
        return "locked"
    return "locked" if any(any(row.get(level, {}).values()) for level in PAGES[key]["levels"] if level not in ("Pin", "Hide", "Sources")) else "open"


def block_for(cn, key, rows):
    """Card identity only. A display name, AD availability or a cached account must never decide a block."""
    edipi = portal_grants.extract_edipi(cn)
    if edipi and rows:
        return next((b for b in rows.get(key, {}).get("blocked", []) if b["edipi"] == edipi), None)


def account_card(person):
    cards = {portal_grants.extract_edipi(person.get(k)) for k in ("cn", "sam", "upn")} - {""}
    return cards.pop() if len(cards) == 1 else ""


def block_message(cfg, cn, key):
    if hasattr(cfg, "page_blocked") and cfg.page_blocked(cn, key):
        return "Blocked for you by an admin. Contact %s." % cfg.access_contact
    return ""


def page_reason(cfg, cn, key, level="View", rows=None):
    if not cn:
        return ""
    if cfg.admin_allowed(cn):
        return "portal admin"
    if hasattr(cfg, "_page_policy"):
        restrictions, rows = cfg._page_policy()
    else:
        restrictions = rows = page_grants(cfg) if rows is None else rows
    if restrictions is None or block_for(cn, key, restrictions):
        return ""
    return page_source(cfg, cn, key, level, restrictions, rows)


def page_source(cfg, cn, key, level, restrictions, rows, omit_guid=""):
    """Positive sources only. The Access editor can preview removal of one person's direct ticks."""
    if level in ("Pin", "Hide", "Sources") and not page_source(cfg, cn, key, "View", restrictions, rows, omit_guid=omit_guid):
        return ""
    opened = page_mode(cfg, key, restrictions) == "open"
    if opened:
        # A scoped template tick alone never confers whole-portal View.
        if level == "View" and cfg.viewer_133(cn):
            return "Open"
        if key == "zta" and level == "Edit":
            if cfg.has_runner(cn) or (not cfg.requesters and not cfg.requester_groups and cfg.viewer_133(cn)):
                return "portal runner"
    if key == "demands" and cfg.ad_groups:
        for role, groups in (("demands_write", cfg.demands_write_groups), ("demands_read", cfg.demands_read_groups)):
            if groups and (level == "View" or role == "demands_write") and cfg.ad_groups.has(role, cn, groups):
                return "via " + role
    store = getattr(cfg, "grant_store", None)
    if store:
        for grant in store.matching_template_grants(cfg, cn):
            if omit_guid and grant["target_type"] == "person" and grant.get("object_guid") == omit_guid:
                continue
            for tick in grant["templates"]:
                if tick["key"] != "page_" + key:
                    continue
                if level in ("Pin", "Hide"):
                    ok = bool(tick.get(level.lower()))
                elif level == "Sources":
                    ok = bool(tick.get("sources"))
                elif level == "Edit":
                    ok = bool(tick.get("edit"))
                else:
                    ok = bool(tick.get("view") or tick.get("edit"))
                if ok:
                    return "via " + grant["subject"]
    checks = [c for c in (("View", "Edit") if level == "View" else (level,)) if c in PAGES[key]["levels"]]
    for check in checks:
        row = rows.get(key, {}).get(check, {})
        suffix = " via Edit" if check != level else ""
        if any(cn.casefold() == name.casefold() for name in row.get("person", [])):
            return "card name" + suffix
        groups = list(row.get("group", []))
        seeds = cfg.page_seeds.get(key, {}).get(check, [])
        # Legacy page settings only applied to people admitted to the full portal.
        # On an Open Zero Trust page they give no Edit: that takes a runner or a tick in Admin > Access.
        if seeds and cfg.viewer_133(cn) and not (opened and key == "zta" and level == "Edit"):
            groups.extend(seeds)
        if groups and cfg.ad_groups:
            role = page_role(key, check)
            if hasattr(cfg.ad_groups, "group_matches"):
                match = next(cfg.ad_groups.group_matches(role, cn, groups), None)
                if match:
                    return "group " + match[0] + suffix
            elif cfg.ad_groups.has(role, cn, groups):
                return "AD group" + suffix
    return ""


def validate_blocks(blocks):
    if not isinstance(blocks, list) or len(blocks) > 64:
        raise ValueError("Expected up to 64 blocked people per page.")
    guids, cards = set(), set()
    for b in blocks:
        if (not isinstance(b, dict) or set(b) != {"object_guid", "edipi", "cn", "sam", "upn", "display_name"}
                or not all(label(v) or (k in ("sam", "upn") and v == "") for k, v in b.items())
                or portal_grants._guid_str(b["object_guid"]) != b["object_guid"]
                or not re.fullmatch(r"[0-9]{10}", b["edipi"])
                or account_card(b) != b["edipi"]
                or b["edipi"] in cards or b["object_guid"] in guids):
            raise ValueError("Invalid or duplicate blocked person.")
        guids.add(b["object_guid"])
        cards.add(b["edipi"])


def validate_pages(rows):
    if not isinstance(rows, dict) or rows.keys() - PAGES.keys():
        raise ValueError("Invalid page in page access.")
    for key, levels in rows.items():
        if not isinstance(levels, dict) or set(levels) - {"mode", "blocked", *PAGES[key]["levels"]}:
            raise ValueError("Invalid access level for " + key)
        for level, row in levels.items():
            if level == "blocked":
                validate_blocks(row)
                continue
            if level == "mode":
                if row not in ("open", "locked"):
                    raise ValueError("Invalid page mode for " + key)
                continue
            if not isinstance(row, dict) or set(row) != {"group", "person"}:
                raise ValueError("Expected group and person lists for " + key)
            for values in row.values():
                if (not isinstance(values, list) or len(values) > 64 or not all(label(v) for v in values)
                        or len({v.casefold() for v in values}) != len(values)):
                    raise ValueError("Invalid or duplicate page grant for " + key)


def denied_message(cfg, key, level="View"):
    if level == "Hide":
        return "You do not have Hide access on %s. Ask %s to add Hide in Admin > Access." % (PAGES[key]["label"], cfg.access_contact)
    if level == "Pin":
        return "You do not have Pin access on %s. Ask %s to add Pin in Admin > Access." % (PAGES[key]["label"], cfg.access_contact)
    if level == "Sources":
        return "You do not have Sources access on %s. Ask %s to add Sources in Admin > Access." % (PAGES[key]["label"], cfg.access_contact)
    return "You do not have access to %s. Ask %s to add you in Admin > Access." % (PAGES[key]["label"], cfg.access_contact)


def empty():
    return {"schema_version": 1, "portal_template_access": {}}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def unique(pairs):
    result = {}
    for k, v in pairs:
        if not isinstance(k, str) or k in result:
            raise ValueError("Duplicate or invalid key.")
        result[k] = v
    return result


def label(value):
    return isinstance(value, str) and 0 < len(value) <= 512 and value == value.strip() and value.isprintable()


# The file also keeps the AAP controller its grants were saved for and a save counter (a revision never returns to an
# earlier value); a backup (export / import) carries neither - the portal's own save sets them. 1.134.0: ONE controller -
# grants saved for another one are dropped when the portal reads the file (audited), never carried over
OPTIONAL = {"controller", "saves", "portal_page_access", "page_audit"}


def controller_id(url):
    """the AAP controller as compared: the address as the AAP client uses it (https:// added when the setting has no scheme),
    scheme and host lower case, the default port dropped, the path kept (two controllers behind one host differ by it),
    no trailing slash. 1.133.0 (Codex r2 #5): never "" for a usable address."""
    import urllib.parse
    t = str(url or "").strip()
    if not t:
        return ""
    if "://" not in t:                                   # Neon r2 #9: http-aap.example is a host name, not a scheme
        t = "https://" + t
    try:
        u = urllib.parse.urlsplit(t)
        host = (u.hostname or "").lower()
        if not host:
            return ""
        port = u.port
    except ValueError:
        return ""
    scheme = u.scheme.lower()
    if ":" in host:
        host = "[%s]" % host                                 # director B: an IPv6 address keeps its brackets ([::1]:8443 is not ::1:8443)
    netloc = host if port in (None, {"https": 443, "http": 80}.get(scheme)) else "%s:%d" % (host, port)
    return "%s://%s%s" % (scheme, netloc, u.path.rstrip("/"))


def validate(doc, catalog=None):
    if (not isinstance(doc, dict) or not set(empty()) <= set(doc) <= set(empty()) | OPTIONAL or type(doc["schema_version"]) is not int
            or doc["schema_version"] != 1 or not isinstance(doc["portal_template_access"], dict)):
        raise ValueError("Expected schema_version 1 and a portal_template_access mapping.")
    # Codex 1340 #8: a controller stamp is "" or an address in its normalized form - anything else is a damaged file
    if "controller" in doc and not (isinstance(doc["controller"], str) and len(doc["controller"]) <= 512
                                    and (doc["controller"] == "" or (controller_id(doc["controller"]) == doc["controller"]
                                         and re.fullmatch(r"https?://(\[[0-9a-f:.]+\]|[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*)(:[0-9]{1,5})?(/[!-~]*)?", doc["controller"])))):
        raise ValueError("Invalid controller.")
    if "saves" in doc and not (type(doc["saves"]) is int and 0 <= doc["saves"] < 2 ** 53):
        raise ValueError("Invalid save counter.")
    validate_pages(doc.get("portal_page_access", {}))
    if "page_audit" in doc and not (isinstance(doc["page_audit"], dict) and set(doc["page_audit"]) == {"user", "at"}
                                      and all(label(v) for v in doc["page_audit"].values())):
        raise ValueError("Invalid page audit.")
    for key, row in doc["portal_template_access"].items():
        if not isinstance(key, str) or not re.fullmatch(r"(jt|wf)_[1-9][0-9]{0,15}", key):
            raise ValueError("Invalid template ID.")
        if not isinstance(row, dict) or set(row) not in (FIELDS, FIELDS | {"controller"}) or not label(row["template"]):
            raise ValueError("Invalid template entry for " + key)
        if "controller" in row and not (isinstance(row["controller"], str) and len(row["controller"]) <= 512):
            raise ValueError("Invalid controller for " + key)
        for field in GROUP_FIELDS:
            groups = row[field]
            if not isinstance(groups, list) or len(groups) > 64 or not all(label(g) for g in groups):
                raise ValueError("Expected a list of AD group names for " + field)
            if len({g.casefold() for g in groups}) != len(groups):
                raise ValueError("Duplicate group in " + field)
        if any(type(row[field]) is not bool for field in ("on_portal", "confirm_again")):
            raise ValueError("on_portal and confirm_again must be booleans.")
        if catalog is not None and (key not in catalog or row["template"] != catalog[key]["name"]):
            raise ValueError("Unknown or renamed AAP template " + key)
        if row["approve_groups"] and (key.startswith("jt_") or catalog is not None and not catalog[key]["approval"]):
            raise ValueError("Approval groups require a workflow with an approval node.")
    if len(canonical(doc)) > MAX_BYTES:
        raise ValueError("Access settings exceed the size limit.")
    return doc


def yaml_text(doc):
    """Block mappings with JSON-quoted values also round-trip on a stdlib-only image."""
    entries = doc["portal_template_access"]
    lines = ["schema_version: 1", "portal_template_access:" + ("" if entries else " {}")]
    for key, row in sorted(entries.items()):
        lines.append("  %s:" % key)
        for field in ("template", *GROUP_FIELDS, "on_portal", "confirm_again"):
            lines.append("    %s: %s" % (field, json.dumps(row[field], ensure_ascii=False)))
    if "portal_page_access" in doc:
        lines.append("portal_page_access: " + canonical(doc["portal_page_access"]))
    return "\n".join(lines) + "\n"


def backup(doc):
    """the part of the document a backup carries (no controller, no save counter)"""
    return {"schema_version": 1, "portal_template_access": dict(
        (k, dict((f, v) for f, v in r.items() if f != "controller")) for k, r in doc["portal_template_access"].items()),
            **({"portal_page_access": doc["portal_page_access"]} if "portal_page_access" in doc else {})}


def portable_import(raw):
    """Read the portal's exported YAML or JSON when PyYAML is absent."""
    if raw.lstrip().startswith("{"):
        return json.loads(raw, object_pairs_hook=unique)
    doc, entries, row = {}, None, None
    for line in raw.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r"( *)([a-z_0-9]+): *(.*)", line)
        if not match:
            raise ValueError("Use the exported YAML layout on this portal image.")
        indent, key, value = match.groups()
        if not indent:
            parent, entries, row = doc, None, None
            if not value and key == "portal_template_access":
                parsed = entries = {}
            else:
                parsed = json.loads(value, object_pairs_hook=unique)
        elif indent == "  " and entries is not None and not value:
            parent, row = entries, {}
            parsed = row
        elif indent == "    " and row is not None:
            parent = row
            parsed = json.loads(value, object_pairs_hook=unique)
        else:
            raise ValueError("Invalid indentation in access settings.")
        if key in parent:
            raise ValueError("Duplicate key in access settings.")
        parent[key] = parsed
    return doc


def parse_import(raw, catalog):
    if len(raw.encode("utf-8", "surrogatepass")) > MAX_BYTES * 2:
        raise ValueError("Import is too large.")
    if raw.lstrip().startswith("{"):
        # JSON (the reviewed document of an Apply): read as JSON on every image - YAML would read a \\uXXXX pair as two
        # surrogates (Codex #15)
        try:
            return validate(backup(validate(json.loads(raw, object_pairs_hook=unique))), catalog)
        except RecursionError as exc:
            raise ValueError("Import is nested too deeply.") from exc
    try:
        import yaml
    except ImportError:
        try:
            return validate(backup(validate(portable_import(raw))), catalog)        # Neon r3 #5: every branch the same document
        except RecursionError as exc:
            raise ValueError("Import is nested too deeply.") from exc

    class Loader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            return unique(self.construct_pairs(node, deep=deep))

    try:
        if any(isinstance(t, (yaml.AliasToken, yaml.AnchorToken, yaml.TagToken)) for t in yaml.scan(raw)):
            raise ValueError("Use plain YAML without tags, anchors or aliases.")
        return validate(backup(validate(yaml.load(raw, Loader=Loader))), catalog)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ValueError("Invalid YAML document.") from exc


def changes(old, new):
    before, after = old["portal_template_access"], new["portal_template_access"]
    return {k: {"before": before.get(k), "after": after.get(k)} for k in sorted(before.keys() | after.keys())
            if before.get(k) != after.get(k)}


class Store:
    """One portal process owns the volume. Snapshots are replaced, never mutated."""
    def __init__(self, folder, log, groups_changed, controller=""):
        self.controller = controller_id(controller)
        self.path = os.path.join(folder, "access.json")
        self.lock = threading.RLock()
        self.log = log
        self.groups_changed = groups_changed
        self.stamp = object()
        self.doc = empty()
        self.error = ""
        self.good = None                    # the last document read whole (this controller's): what a damaged or missing file still restricts
        self.missing = False                # the file is not there (just now)
        self.dropped = None                 # 1.134.0: {"controller": was, "count": n, "at": ...} when grants of another controller were dropped

    def read(self, for_write=False):
        with self.lock:
            stamp, audit, missing = object(), None, False
            try:
                st = os.lstat(self.path)
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError("expected a regular access file")
                stamp = (st.st_ino, st.st_ctime_ns, st.st_size)
                if stamp == self.stamp:
                    return self.doc, self.error
                with open(self.path, "rb") as f:
                    raw = f.read(MAX_BYTES * 5 + 1)
                if len(raw) > MAX_BYTES * 5:
                    raise ValueError("access file too large")
                doc = json.loads(raw, object_pairs_hook=unique)
                audit = doc.pop("last_change", None) if isinstance(doc, dict) else None
                # Retired page grants in older access files must not invalidate other pages.
                if isinstance(doc, dict) and isinstance(doc.get("portal_page_access"), dict):
                    doc["portal_page_access"].pop("netmap", None)
                validate(doc)
                if audit is not None:
                    if (not isinstance(audit, dict) or audit.get("event") != "access_changed"
                            or not all(label(audit.get(k)) for k in ("id", "user", "at")) or not isinstance(audit.get("changes"), dict)):
                        raise ValueError("invalid access audit")
                    for state in ("before", "after"):
                        entries = {}
                        for key, change in audit["changes"].items():
                            if not isinstance(change, dict) or set(change) != {"before", "after"}:
                                raise ValueError("invalid access change")
                            if change[state] is not None:
                                entries[key] = change[state]
                        validate(dict(empty(), portal_template_access=entries))
                    # Codex #13: the last change must be what the file holds - a row that differs from the change's "after"
                    # is a damaged file: the defaults only, said on the page
                    live = doc["portal_template_access"]
                    for key, change in audit["changes"].items():
                        if live.get(key) != change["after"]:
                            raise ValueError("access.json does not match its last recorded change (%s)" % key)
                    page_changes = audit.get("pages", {})
                    if not isinstance(page_changes, dict):
                        raise ValueError("Invalid page change.")
                    page_changes.pop("netmap", None)
                    for key, change in page_changes.items():
                        if not isinstance(change, dict) or set(change) != {"before", "after"}:
                            raise ValueError("Invalid page change.")
                        for state in change.values():
                            validate_pages({key: state})
                        if doc.get("portal_page_access", {}).get(key, {}) != change["after"]:
                            raise ValueError("Page grants differ from the last recorded change.")
                error = ""
            except FileNotFoundError:
                stamp, doc, error = None, empty(), ""
                missing = True
            except (OSError, ValueError, RecursionError):
                doc = empty()
                # Codex r2 #13: the banner says exactly what holds meanwhile
                error = ("Cannot read access.json. No saved template group counts: only the lists in all.yml (run, approve) and an "
                         "action's own who list decide, and the open run default does not apply.")
            if not error and audit is not None:
                # Finish the audit after a crash between the rename and the log append.
                try:
                    recent = self.log.read("access_changed", limit=1)
                    if not recent or recent[-1].get("id") != audit["id"]:
                        self.log.add(audit)
                except OSError:
                    if for_write:
                        raise  # Preserve the pending event until the journal can be written.
                    stamp = object()  # Retry on the next read.
            self.missing = missing
            if (not error and self.controller and doc["portal_template_access"] and doc.get("controller") != self.controller
                    and not for_write and not getattr(self, "_dropping", False)):
                return self._drop(doc)
            if stamp != self.stamp:
                self.doc, self.error, self.stamp = doc, error, stamp
                # Codex 1340 #6: a file gone for a moment (a restore) never clears what the last good one restricted
                if not error and not missing and (doc.get("controller", self.controller) == self.controller
                                                  or not doc["portal_template_access"]):   # page rights hold on any controller
                    self.good = doc
                self.groups_changed(doc["portal_template_access"])
            return self.doc, self.error

    def snapshot(self):
        """(doc, error, missing, good) from ONE read, under the lock (Codex 1340 r3 #13: never a flag of another read)"""
        with self.lock:
            doc, error = self.read()
            return doc, error, self.missing, self.good

    def _drop(self, old):
        """1.134.0: the portal reads another AAP controller than the grants were saved for - template ids and names there
        mean other templates, so every saved grant is dropped: an empty file for this controller, the old rows in the audit
        (Activity shows them), said on the Admin page"""
        self._dropping = True
        try:
            at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            rows = old["portal_template_access"]
            audit = {"event": "access_changed", "id": os.urandom(16).hex(), "user": "the portal", "at": at,
                     "changes": dict((k, {"before": r, "after": None}) for k, r in sorted(rows.items())),
                     "controller": {"before": old.get("controller") or "", "after": self.controller}, "dropped": True}
            new = {"schema_version": 1, "portal_template_access": {}, "controller": self.controller,
                   "saves": int(old.get("saves") or 0) + 1}
            new.update({k: old[k] for k in ("portal_page_access", "page_audit") if k in old})
            self.dropped = {"controller": old.get("controller") or "", "count": len(rows), "at": at}
            try:
                self._write(new, audit)
            except OSError:
                # not written (a full or read-only volume): none of them applies meanwhile; tried again at the next read
                self.doc, self.error, self.stamp = new, "", object()
                self.good = self.doc
                self.groups_changed({})
        finally:
            self._dropping = False
        return self.doc, self.error

    def save(self, new, revision, cn, at, replace=False, reason=""):
        with self.lock:
            old, error = self.read(for_write=True)
            if revision != self.revision(old, error):
                raise ValueError("Access changed since this page was opened. Reload and review the changes.")
            validate(new)
            if old["portal_template_access"] and old.get("controller") != self.controller and not error:
                raise ValueError("access.json was saved for another AAP controller. Reload the page.")
            rows = dict((k, dict((f, v) for f, v in r.items() if f != "controller")) for k, r in new["portal_template_access"].items())
            pages = new.get("portal_page_access", old.get("portal_page_access", {}))
            if (error or self.missing) and self.good:
                for key, row in self.good.get("portal_page_access", {}).items():
                    if any(b not in pages.get(key, {}).get("blocked", []) for b in row.get("blocked", [])):
                        raise ValueError("Restore access.json with the saved page blocks before changing access.")
            new = {"schema_version": 1, "portal_template_access": rows, "controller": self.controller, "saves": int(old.get("saves") or 0) + 1}
            before = old.get("portal_page_access", {})
            page_changes = {k: {"before": before.get(k, {}), "after": pages.get(k, {})} for k in PAGES
                            if before.get(k, {}) != pages.get(k, {})}
            if pages or before:
                new["portal_page_access"] = pages
            if page_changes:
                new["page_audit"] = {"user": cn, "at": at}
            elif "page_audit" in old:
                new["page_audit"] = old["page_audit"]
            validate(new)
            diff = changes(old, new)
            if not diff and not page_changes and not error:
                return
            audit = {"event": "access_changed", "id": os.urandom(16).hex(), "user": cn, "at": at, "changes": diff}
            if reason:
                audit["reason"] = reason
            if page_changes:
                audit["pages"] = page_changes
            if error:
                audit["recovered"] = True
            self._write(new, audit)

    def _write(self, new, audit):
        """the file replaced durably (temp, fsync, rename, fsync of the folder), then the audit line"""
        folder = os.path.dirname(self.path)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".access-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(dict(new, last_change=audit), f, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            directory = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            self.log.add(audit)
            self.read()
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    @staticmethod
    def revision(doc, error):
        return digest([doc, error])


# 1.140.0: live site-wide default portal look stored in the portal data volume (portal-look.json).
class LookStore:
    """Durable, admin-managed default portal look with one-step undo and audit logging."""
    def __init__(self, folder, log, fallback_skin, valid_skins, default_skin="metro-atlas", start_page=False):
        self.start_page = start_page
        self.path = os.path.join(folder, "portal-look.json")
        self.lock = threading.RLock()
        self.log = log
        self.valid_skins = tuple(valid_skins)
        self.default_skin = default_skin if default_skin in self.valid_skins else self.valid_skins[0]
        self.fallback = fallback_skin if fallback_skin in self.valid_skins else self.default_skin
        self.stamp = object()
        self.state = self._default_state()
        self.warning = ""

    def _default_state(self):
        return {"schema_version": 1, "look": self.fallback, "previous": None, "start_page": self.start_page,
                "changed_by": "", "changed_at": "", "saves": 0}

    def read(self, for_write=False):
        with self.lock:
            stamp, audit = object(), None
            try:
                st = os.lstat(self.path)
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError("expected a regular portal-look file")
                stamp = (st.st_ino, st.st_ctime_ns, st.st_size)
                if stamp == self.stamp:
                    return self.state, self.warning
                with open(self.path, "rb") as f:
                    raw = f.read(64 * 1024 + 1)
                if len(raw) > 64 * 1024:
                    raise ValueError("portal-look.json is too large")
                doc = json.loads(raw, object_pairs_hook=unique)
                if not isinstance(doc, dict):
                    raise ValueError("invalid portal-look.json")
                audit = doc.pop("last_change", None)
                if doc.get("schema_version") != 1:
                    raise ValueError("unsupported portal-look schema")
                look = doc.get("look")
                if not isinstance(look, str) or look not in self.valid_skins:
                    raise ValueError("unknown portal look %r" % (look,))
                prev = doc.get("previous")
                if prev is not None and (not isinstance(prev, str) or prev not in self.valid_skins):
                    prev = None
                changed_by = doc.get("changed_by") if isinstance(doc.get("changed_by"), str) else ""
                changed_at = doc.get("changed_at") if isinstance(doc.get("changed_at"), str) else ""
                saves = doc.get("saves") if type(doc.get("saves")) is int and 0 <= doc.get("saves") < 2 ** 53 else 0
                state = {"schema_version": 1, "look": look, "previous": prev,
                         "changed_by": changed_by[:256], "changed_at": changed_at[:64], "saves": saves}
                state["start_page"] = doc.get("start_page", self.start_page) is True
                warning = ""
            except FileNotFoundError:
                stamp, state, warning = None, self._default_state(), ""
            except (OSError, ValueError, RecursionError) as exc:
                state = self._default_state()
                warning = "Stored default look could not be used (%s). Using %s." % (exc, self.fallback)
            if not warning and isinstance(audit, dict) and audit.get("event") in ("look_changed", "start_changed") and label(audit.get("id")):
                try:
                    recent = self.log.read(audit["event"], limit=1)
                    if not recent or recent[-1].get("id") != audit["id"]:
                        self.log.add(audit)
                except OSError:
                    if for_write:
                        raise
                    stamp = object()
            self.state, self.warning, self.stamp = state, warning, stamp
            return self.state, self.warning

    def current(self):
        return self.read()[0]["look"]

    def set_start(self, enabled, revision, cn, at):
        with self.lock:
            old, warning = self.read(for_write=True)
            if revision != self.revision(old, warning):
                raise ValueError("Appearance changed. Reload and check the current setting.")
            if type(enabled) is not bool:
                raise ValueError("Choose Start or Actions.")
            if old["start_page"] != enabled:
                self._write(dict(old, start_page=enabled), {
                    "event": "start_changed", "id": os.urandom(16).hex(), "user": cn, "at": at,
                    "before": old["start_page"], "after": enabled})

    def set_look(self, look, revision, cn, at):
        with self.lock:
            old, warning = self.read(for_write=True)
            if revision != self.revision(old, warning):
                raise ValueError("Default look changed since this page was opened. Reload and review the current setting.")
            if not isinstance(look, str) or look not in self.valid_skins:
                raise ValueError("Unknown portal look.")
            if old["look"] == look and not warning:
                return old
            new = {"schema_version": 1, "look": look, "previous": old["look"],
                   "changed_by": str(cn or "")[:256], "changed_at": str(at or "")[:64],
                   "saves": int(old.get("saves") or 0) + 1}
            audit = {"event": "look_changed", "id": os.urandom(16).hex(), "user": str(cn or ""),
                     "at": str(at or ""), "before": old["look"], "after": look, "undo": False}
            self._write(new, audit)
            return self.state

    def undo(self, revision, cn, at):
        with self.lock:
            old, warning = self.read(for_write=True)
            if revision != self.revision(old, warning):
                raise ValueError("Default look changed since this page was opened. Reload and review the current setting.")
            prev = old.get("previous")
            if not isinstance(prev, str) or prev not in self.valid_skins:
                raise ValueError("No previous default look to restore.")
            new = {"schema_version": 1, "look": prev, "previous": None,
                   "changed_by": str(cn or "")[:256], "changed_at": str(at or "")[:64],
                   "saves": int(old.get("saves") or 0) + 1}
            audit = {"event": "look_changed", "id": os.urandom(16).hex(), "user": str(cn or ""),
                     "at": str(at or ""), "before": old["look"], "after": prev, "undo": True}
            self._write(new, audit)
            return self.state

    def _write(self, new, audit):
        new.setdefault("start_page", self.state["start_page"])
        folder = os.path.dirname(self.path)
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".portal-look-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(dict(new, last_change=audit), f, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            directory = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            self.log.add(audit)
            self.stamp = object()
            self.read()
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    @staticmethod
    def revision(state, warning):
        return digest([state, warning])
