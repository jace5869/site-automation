# -*- coding: utf-8 -*-
"""A report kept for the job "Report website - copy" (roles/site_email, report_web_copy): what a report job would have
written on the report website - its file names, address, data and index line - packed small enough to travel as its
job artifact site_report_page (base64 of gzip of JSON), and read back by the copy job (site_report_copy, and the
filter report_page_unpack in plugins/filter/site_filters.py, which must read it the same way). Standard library only."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import base64
import copy
import gzip
import json
import re

VERSION = 1
KEEP_AT_LEAST = 10            # rows (or lines) a cut table keeps


def _text(doc):
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return base64.b64encode(gzip.compress(raw, 9, mtime=0)).decode("ascii")


def _items(section):
    """The section's rows (a table) or lines (a list): (key, list)."""
    if isinstance(section.get("rows"), list) and section["rows"]:
        return "rows", section["rows"]
    if isinstance(section.get("lines"), list) and section["lines"]:
        return "lines", section["lines"]
    return "", []


def _package_groups(section):
    """Read host groups from the embedded TSV and find the corresponding panels."""
    panels = {s["host"]: s["pkg_panel"] for s in section.get("servers") or [] if s.get("pkg_panel")}
    groups = []
    chars = {"x3c": "<", "x3e": ">", "\\": "\\"}
    for block in re.split(r"\n(?=#)", section["pkg_tsv"]):
        header, _, body = block[1:].partition("\n")
        host = re.sub(r"\\(x3c|x3e|\\)", lambda m: chars[m[1]], header)
        rows = body.split("\n") if body else []
        panel = panels.get(host, {})
        groups.append((header, rows, panel, min(len(rows), int(panel.get("changed") or 0))))
    return sorted(groups, key=lambda group: group[3], reverse=True)


def _trim_packages(doc, sections, text, max_bytes):
    groups = [(s, _package_groups(s)) for s in sections if s.get("pkg_tsv")]
    unchanged = max((len(rows) - changed for _, hosts in groups for _, rows, _, changed in hosts), default=0)
    changed_limit = max((changed for _, hosts in groups for _, _, _, changed in hosts), default=0)
    total = sum(len(rows) for _, hosts in groups for _, rows, _, _ in hosts)
    kept = total
    while len(text) > max_bytes and (unchanged or changed_limit):
        if unchanged:
            unchanged //= 2
        else:
            changed_limit //= 2
        kept = 0
        for section, hosts in groups:
            blocks = []
            for header, rows, panel, changed in hosts:
                n = min(len(rows), min(changed, changed_limit) + unchanged)
                kept += n
                if n:
                    blocks.append("\n".join(["#" + header] + rows[:n]))
                if panel and n < len(rows):
                    panel.update(shown=n, shown_fmt="{:,}".format(n), limit=n, capped=True)
            section["pkg_tsv"] = "\n".join(blocks)
        text = _text(doc)
    return text, [("Installed packages", kept, total)] if kept < total else []


def pack(doc, max_bytes):
    """(text, cut): doc packed in at most max_bytes characters - embedded packages, then the longest tables (or lists), cut
    until it fits, each cut one saying so on the page; cut = [(section title, kept, of)]. text '' when it does not fit even
    then. doc itself is not changed."""
    doc = dict(doc, v=VERSION)
    text = _text(doc)
    if len(text) <= max_bytes:
        return text, []
    doc = copy.deepcopy(doc)
    report = (doc.get("data") or {}).get("report") or {}
    sections = [s for s in report.get("sections") or [] if isinstance(s, dict)]
    text, package_cut = _trim_packages(doc, sections, text, max_bytes)
    total = {}
    while len(text) > max_bytes:
        big = max(sections, key=lambda s: len(_items(s)[1]), default=None)
        key, items = _items(big) if big is not None else ("", [])
        if len(items) <= KEEP_AT_LEAST:
            text = ""
            break
        total.setdefault(id(big), (big, len(items), big.get("text")))
        keep = max(KEEP_AT_LEAST, len(items) // 2)
        big[key] = items[:keep]
        for k in ("row_status", "cell_status"):
            if key == "rows" and isinstance(big.get(k), list):
                big[k] = big[k][:keep]
        # the note on the page, written before the size is measured again: the text with it fits max_bytes
        own = total[id(big)][2]
        note = "This page shows the first %d of %d %s (report_web_copy_max_kb)." % (keep, total[id(big)][1], key)
        big["text"] = ((str(own).rstrip() + " ") if own else "") + note
        text = _text(doc)
    return text, sorted(package_cut + [(s.get("title") or "", len(_items(s)[1]), n) for s, n, _ in total.values()])


def unpack(text):
    """The doc from pack's text; ValueError says why it cannot be read."""
    try:
        doc = json.loads(gzip.decompress(base64.b64decode(str(text), validate=True)).decode("utf-8"))
    except Exception as e:                      # noqa: BLE001 - whatever it is, it is not a kept report
        raise ValueError("not a kept report (%s)" % (str(e) or type(e).__name__))
    if not isinstance(doc, dict) or doc.get("v") != VERSION:
        raise ValueError("a kept report of another version (%s): update the copy job's project"
                         % (doc.get("v") if isinstance(doc, dict) else type(doc).__name__))
    files, data = doc.get("files"), doc.get("data")
    if not isinstance(files, dict) or not str(files.get("page") or "").endswith(".html"):
        raise ValueError("a kept report without its page's name")
    if not isinstance(data, dict) or not isinstance(data.get("report"), dict) or not isinstance(doc.get("entry"), dict):
        raise ValueError("a kept report without its report")
    return doc
