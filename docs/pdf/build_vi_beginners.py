#!/usr/bin/env python3
"""Build "Site Automation - VI for beginners" (PDF) from docs/VI_FOR_BEGINNERS.md: VMware and NetApp in plain words, how
to read the VI & NetApp page, the five-minute morning check, and what to do for each kind of problem.

    python3 build_vi_beginners.py [output.pdf]
"""
import os
import sys

import build_ops_guide as g
from sapdf import *  # noqa: F401,F403

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "guides", "Site-Automation-VI-for-Beginners.pdf")
GUIDE = "docs/VI_FOR_BEGINNERS.md"


class BeginnersDoc(g.OpsDoc):
    cover_title = "VI for beginners"
    cover_lines = ("VMware and NetApp in plain words,",
                   "and a five-minute morning check")
    cover_meta = "Site Automation - for someone new to the job"
    header_title = "Site Automation  -  VI for beginners"
    pdf_title = "Site Automation - VI for beginners"


def build():
    story = [Spacer(1, COVER_SPACE), P(
        "**Who this is for.** Someone new to the virtual infrastructure who looks after it from the portal's "
        "**VI & NetApp** page. It explains the words, the page and the morning check. No vCenter or ONTAP "
        "knowledge needed.", "lead"),
        space(4),
        callout("note", "How to use it", [
            "Read chapters 1 and 2 once. Keep chapter 3, the morning check, next to you. Look things up in 5 and 7. "
            "Made for site-automation %s." % g.SA_VERSION]),
        NextPageTemplate("content")]
    text = open("%s/%s" % (g.REPO, GUIDE), encoding="utf-8").read()
    story += g.render(text, "VI for beginners")
    BeginnersDoc(OUT).multiBuild(story)
    print("wrote", OUT)


if __name__ == "__main__":
    build()
