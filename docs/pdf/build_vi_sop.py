#!/usr/bin/env python3
"""Build the three-page A4 duty guide from docs/VI_MONITORING_SOP.md.

    python3 build_vi_sop.py [output.pdf]
"""
import os
import re
import sys

import build_ops_guide as g
from sapdf import *  # noqa: F401,F403
from reportlab.lib.pagesizes import A4

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "guides", "Site-Automation-VI-Monitoring-SOP.pdf")
GUIDE = "docs/VI_MONITORING_SOP.md"
LEFT = (A4[0] - CONTENT_W) / 2


class SopDoc(g.OpsDoc):
    def __init__(self, path):
        # Use the guide's text and outline styles without a separate cover.
        BaseDocTemplate.__init__(self, path, pagesize=A4, title="Site Automation - VI monitoring SOP",
                                 author="site-automation")
        frame = Frame(LEFT, 46, CONTENT_W, A4[1] - 88, leftPadding=0, rightPadding=0,
                      topPadding=0, bottomPadding=0)
        self.addPageTemplates(PageTemplate("content", frame, onPage=self.footer))

    @staticmethod
    def footer(canvas, doc):
        canvas.setFont("Sans", 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(LEFT, 28, "Site Automation %s   ·   VI monitoring SOP" % g.SA_VERSION)
        canvas.drawRightString(A4[0] - LEFT, 28, "%d / %d" % (doc.page, getattr(doc, "page_total", doc.page)))

    def afterPage(self):
        if self.page > 3:
            raise ValueError("VI monitoring SOP exceeds three A4 pages")


def sop_table(header, rows, widths):
    # Allow for long labels.
    widths = {
        "Part": (0.34, 0.32, 0.34),
        "Gauge": (0.25, 0.37, 0.38),
        "State": (0.25, 0.37, 0.38),
        "What you see": (0.4, 0.6),
        "Version": (0.12, 0.15, 0.48, 0.25),
    }.get(header[0], widths)
    t = table(header, rows, widths)
    if header[0] != "Version":
        padding = 2.5 if header[0] == "Part" else 3
        t.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), padding),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), padding)]))
    return t


def build():
    g.table = sop_table
    text = open("%s/%s" % (g.REPO, GUIDE), encoding="utf-8").read()
    title, body = text.split("\n", 1)
    story = [H1(title[2:])]
    # "How to operate" starts a fresh page. The change record stays in one piece with its heading. Keep every table intact.
    for i, block in enumerate(re.split(r"(?m)(?=^## 2\. How to operate$|^## 3\. Change record$)", body)):
        if i == 2:
            story.append(KeepTogether(list(g.render(block, title))))
            continue
        if i:
            story.append(PageBreak())
        for item in g.render(block, title):
            story.append(KeepTogether([item]) if isinstance(item, ReportTable) else item)
    SopDoc(OUT).multiBuild(story)
    print("wrote", OUT)


if __name__ == "__main__":
    build()
