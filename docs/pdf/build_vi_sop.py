#!/usr/bin/env python3
"""Build "Site Automation - VI monitoring SOP" (PDF) from docs/VI_MONITORING_SOP.md: the daily check, what each state and gauge
means, who must agree to what, the ticket, escalation, handover and a record sheet to print.

    python3 build_vi_sop.py [output.pdf]
"""
import os
import sys

import build_ops_guide as g
from sapdf import *  # noqa: F401,F403
from reportlab.platypus import Table as AnyTable

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "guides", "Site-Automation-VI-Monitoring-SOP.pdf")
GUIDE = "docs/VI_MONITORING_SOP.md"
HEADS = ("h1", "h2", "h3")


class SopDoc(g.OpsDoc):
    cover_title = "VI monitoring SOP"
    cover_lines = ("Standard operating procedure for",
                   "watching VMware and NetApp every day")
    cover_meta = "Site Automation - for whoever is on duty"
    header_title = "Site Automation  -  VI monitoring SOP"
    pdf_title = "Site Automation - VI monitoring SOP"


def form_table(header, rows, widths):
    """The guides' table, kept on one page. A column to fill in gets room to write and lines around it."""
    blank = [c for c in range(len(header)) if sum(not r[c] for r in rows) * 2 > len(rows)]
    form = bool(blank) and len(rows) > 1
    if len(header) > 2 and form:
        share = {3: 0.36, 5: 0.19}.get(len(header), 0.115)
        rest = 1 - share * len(blank)
        kept = sum(w for c, w in enumerate(widths) if c not in blank)
        widths = [share if c in blank else w * rest / kept for c, w in enumerate(widths)]
    if not any(header):
        widths = [0.2, 0.8]
    t = table(header, rows, widths)
    if form:
        t.setStyle(TableStyle([("LINEAFTER", (0, 0), (-2, -1), 0.4, LINE), ("TOPPADDING", (0, 1), (-1, -1), 8),
                               ("BOTTOMPADDING", (0, 1), (-1, -1), 9)]))
    if not any(header):
        t.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, 0), 0), ("BOTTOMPADDING", (0, 0), (-1, 0), 0),
                               ("FONTSIZE", (0, 0), (-1, 0), 1), ("LEADING", (0, 0), (-1, 0), 1)]))
        t._argH[0] = 0.1
    return t


def together(story):
    """A table stays with its heading and the lines between them, on one page."""
    out, start = [], None
    for f in story:
        if isinstance(f, Paragraph) and f.style.name in HEADS:
            start = len(out)
        elif isinstance(f, AnyTable):
            first = start if start is not None and all(isinstance(x, (Paragraph, Spacer)) for x in out[start:]) else len(out)
            if start is not None and len(out) - first <= 3:
                out[first:] = [KeepTogether(out[first:] + [f])]
                start = None
                continue
            first = len(out)
            while first and isinstance(out[first - 1], Spacer):
                first -= 1
            first = first - 1 if first and isinstance(out[first - 1], Paragraph) else len(out)      # the line that introduces it
            out[first:] = [KeepTogether(out[first:] + [f])]
            start = None
            continue
        out.append(f)
    return out


def build():
    g.table = form_table
    story = [Spacer(1, COVER_SPACE), P(
        "**Who this is for.** Whoever is on duty for VMware and storage. It says what to check every day on the portal's "
        "**VI & NetApp** page, what to do when something is not green, who must agree, and how to hand over.", "lead"),
        space(4),
        callout("note", "Before the first use", [
            "Fill in chapter 1: names, phone numbers, ticket groups and your site's reaction times. Print chapter 9, the "
            "record sheet, once a week. Made for site-automation %s." % g.SA_VERSION]),
        NextPageTemplate("content")]
    text = open("%s/%s" % (g.REPO, GUIDE), encoding="utf-8").read()
    story += together(g.render(text, "VI monitoring SOP"))
    SopDoc(OUT).multiBuild(story)
    print("wrote", OUT)


if __name__ == "__main__":
    build()
