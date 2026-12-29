#!/usr/bin/env python3
"""Build the A4 how-to guide from docs/VI_MONITORING_SOP.md.

    python3 build_vi_sop.py [output.pdf]
"""
import os
import re
import sys

from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.platypus import Image as ReportImage

import build_ops_guide as g
from sapdf import *  # noqa: F401,F403

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "guides", "Site-Automation-VI-Monitoring-SOP.pdf"
)
GUIDE = "docs/VI_MONITORING_SOP.md"
IMG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "img")
LEFT = (A4[0] - CONTENT_W) / 2


class SopDoc(g.OpsDoc):
    def __init__(self, path):
        # Use the guide's text and outline styles without a separate cover.
        BaseDocTemplate.__init__(self, path, pagesize=A4, title="Site Automation - VI monitoring SOP",
                                 author="site-automation")
        frame = Frame(LEFT, 40, CONTENT_W, A4[1] - 72, leftPadding=0, rightPadding=0,
                      topPadding=0, bottomPadding=0)
        self.addPageTemplates(PageTemplate("content", frame, onPage=self.footer))

    @staticmethod
    def footer(canvas, doc):
        canvas.setFont("Sans", 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(LEFT, 28, "Site Automation %s   ·   VI monitoring SOP" % g.SA_VERSION)
        canvas.drawRightString(A4[0] - LEFT, 28, "%d / %d" % (doc.page, getattr(doc, "page_total", doc.page)))


def _img(name, caption, max_h=270):
    path = os.path.join(IMG_DIR, name)
    iw, ih = ImageReader(path).getSize()
    max_w = CONTENT_W - 2
    scale = min(max_w / float(iw), max_h / float(ih))
    w, h = iw * scale, ih * scale
    pic = ReportImage(path, width=w, height=h)
    box = Table([[pic]], colWidths=[CONTENT_W])
    box.setStyle(TableStyle([
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("BOX", (0, 0), (-1, -1), 0.6, LINE),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return figure(box, caption)


def fig_vi_sop_overview():
    return _img(
        "vi_sop_overview.png",
        "Overview screen: 1 Find box, 2 top-bar tools, 3 Reports links, 4 tabs, 5 Hidden/ignored chip and feed line, 6 Right now and Gauges, 7 Needs attention and Volume warnings, 8 Pinned.",
        max_h=205,
    )


def fig_vi_sop_filter():
    return _img(
        "vi_sop_filter.png",
        "NetApp filter view: 1 active center Filter pill, 2 state chips, 3 search and menus, 4 At or over a limit table.",
        max_h=205,
    )


def fig_vi_sop_problem():
    return _img(
        "vi_sop_problem.png",
        "Problem Details sheet: 1 Back and breadcrumbs, 2 Next step, 3 What it hits, 4 action bar, 5 Guide box.",
        max_h=235,
    )


def fig_vi_sop_hide():
    return _img(
        "vi_sop_hide.png",
        "Hide or ignore pop-up: 1 Hide or Ignore mode, 2 Why and Until pick lists, 3 Bring it back if it turns critical switch, 4 Save for the team.",
        max_h=205,
    )


def fig_vi_sop_attention():
    return _img(
        "vi_sop_attention.png",
        "Needs attention: 1 Acknowledge and Hide on a row, 2 opened group with ticks and action bar, 3 Always shown, 4 Being worked with Undo.",
        max_h=205,
    )


def fig_vi_sop_sources():
    return _img(
        "vi_sop_sources.png",
        "Sources panel: 1 Add a vCenter or NetApp, 2 filter chips, 3 locked Settings source, 4 Test again and Remove.",
        max_h=235,
    )


g.FIGURES.update({
    "vi_sop_overview": fig_vi_sop_overview,
    "vi_sop_filter": fig_vi_sop_filter,
    "vi_sop_problem": fig_vi_sop_problem,
    "vi_sop_hide": fig_vi_sop_hide,
    "vi_sop_attention": fig_vi_sop_attention,
    "vi_sop_sources": fig_vi_sop_sources,
})


def sop_table(header, rows, widths):
    widths = {
        "Part": (0.28, 0.35, 0.37),
        "Gauge": (0.24, 0.38, 0.38),
        "State": (0.22, 0.38, 0.40),
        "What you see": (0.38, 0.62),
        "Version": (0.12, 0.16, 0.49, 0.23),
    }.get(header[0], widths)
    t = table(header, rows, widths)
    padding = 1.6 if header[0] in ("Part", "Gauge", "State", "What you see", "Version") else 2.6
    t.setStyle(TableStyle([
        ("TOPPADDING", (0, 0), (-1, -1), padding),
        ("BOTTOMPADDING", (0, 0), (-1, -1), padding),
    ]))
    return t


def build():
    g.table = sop_table
    text = open("%s/%s" % (g.REPO, GUIDE), encoding="utf-8").read()
    title, body = text.split("\n", 1)
    story = [H1(title[2:])]
    blocks = re.split(r"(?m)(?=^## 2\. How to check the page each day$|^## 5\. How to read a problem and decide$|^## 8\. How to add, test or remove a source$|^## 11\. Reference tables$|^## 12\. Change record$)", body)
    for i, block in enumerate(blocks):
        if i in (1, 2, 4):  # chapters 8-10 follow chapter 7 on its page
            while story and isinstance(story[-1], Spacer):
                story.pop()
            story.append(PageBreak())
        elif i == 5:
            story.append(KeepTogether(list(g.render(block, title))))
            continue
        rendered = list(g.render(block, title))
        for item in rendered:
            # Keep compact tables intact; allow the tall Part table to split with repeating headers.
            if isinstance(item, ReportTable) and getattr(item, "_nrows", 0) <= 12:
                story.append(KeepTogether([item]))
            elif isinstance(item, Paragraph) and item.style.name == "h2":
                if i == 0:
                    item.style = item.style.clone("sop_h2_p1", spaceBefore=4, spaceAfter=3)
                elif i == 4:
                    item.style = item.style.clone("sop_h2_ref", spaceBefore=2, spaceAfter=3)
                story.append(CondPageBreak(1.8 * inch))
                story.append(item)
            elif isinstance(item, Paragraph) and item.style.name == "h3":
                if i == 4:
                    item.style = item.style.clone("sop_h3_ref", spaceBefore=4, spaceAfter=2)
                story.append(CondPageBreak(1.2 * inch))
                story.append(item)
            else:
                story.append(item)
    SopDoc(OUT).multiBuild(story)
    print("wrote", OUT)


if __name__ == "__main__":
    build()
