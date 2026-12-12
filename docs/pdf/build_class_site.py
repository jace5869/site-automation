#!/usr/bin/env python3
"""Render the class-side checklist with the operations guide styles."""
from pathlib import Path
import sys

import build_ops_guide as g
from sapdf import COVER_SPACE, NextPageTemplate, P, PageBreak, Spacer, callout, space


class ClassSiteDoc(g.OpsDoc):
    cover_title = "Class site build"
    cover_lines = ("From the AAP air-gap bundle and a full release kit", "to the first verified jobs")
    cover_meta = "Site Automation - operator checklist"
    header_title = pdf_title = "Site Automation - Class site build"
    version_text = "site-automation 1.170.0"


if __name__ == "__main__":
    root = Path(g.REPO)
    out = sys.argv[1] if len(sys.argv) > 1 else root / "guides/Site-Automation-Class-Site-Build.pdf"
    story = [Spacer(1, COVER_SPACE), P("Build a new classified site with ACT off. Follow steps 0 through 11 in order.", "lead"),
             space(4), callout("note", "Before transfer", [
                 "Keep the original AAP recovery bundle separate from the new kit. Use class-issued credentials. "
                 "Copy commands from docs/CLASS_SITE_BUILD.md."]),
             NextPageTemplate("content"), PageBreak()]
    story += g.render((root / "docs/CLASS_SITE_BUILD.md").read_text(encoding="utf-8"), "1. Class site build")
    ClassSiteDoc(str(out)).multiBuild(story)
    print("wrote", out)
