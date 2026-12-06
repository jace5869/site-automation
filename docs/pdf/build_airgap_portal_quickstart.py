#!/usr/bin/env python3
"""Build "Site Automation - Air-gap quick start: report database and site portal" (PDF) from
docs/AIRGAP_PORTAL_QUICKSTART.md: the images (MySQL 8.4, MySQL 8.0 or MariaDB 10.5+, and the EE), the report database,
AAP, the portal's check and deploy, nginx Way A or Way C (1.159.1).

    python3 build_airgap_portal_quickstart.py [output.pdf]
"""
import os
import sys

import build_ops_guide as g
from sapdf import *  # noqa: F401,F403

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "guides", "Site-Automation-Airgap-Portal-Quickstart.pdf")
GUIDE = "docs/AIRGAP_PORTAL_QUICKSTART.md"


class QuickDoc(g.OpsDoc):
    cover_title = "Air-gap quick start"
    cover_lines = ("The report database and the site portal",
                   "on the STIG Manager server")
    cover_meta = "Site Automation - images, database, AAP, portal"
    header_title = "Site Automation  -  Air-gap quick start: report database and site portal"
    pdf_title = "Site Automation - Air-gap quick start: report database and site portal"


def build():
    story = [Spacer(1, COVER_SPACE), P(
        "**What this is.** The short path for an air-gapped STIG Manager server. It covers the images, the report "
        "database (MySQL 8.4, MySQL 8.0 or MariaDB 10.5 or newer), the AAP side, and the site portal behind STIG "
        "Manager's nginx.", "lead"),
        space(4),
        callout("note", "How to read it", [
            "Do the steps in order. Rendered from `docs/AIRGAP_PORTAL_QUICKSTART.md` in the site-automation "
            "repository (version %s). Copy commands and JSON from the repository, not from the PDF." % g.SA_VERSION]),
        NextPageTemplate("content"), PageBreak()]
    text = open("%s/%s" % (g.REPO, GUIDE), encoding="utf-8").read()
    story += g.render(text, "1. Air-gap quick start")
    QuickDoc(OUT).multiBuild(story)
    print("wrote", OUT)


if __name__ == "__main__":
    build()
