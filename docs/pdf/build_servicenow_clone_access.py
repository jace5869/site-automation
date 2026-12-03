#!/usr/bin/env python3
"""Build "Site Automation - ServiceNow Clone Access Guide" (PDF) from docs/SERVICENOW_CLONE_ACCESS.md:
step-by-step setup of svc_aap on both MariaDB 10.6 database VMs (Linux account, locked-down
/etc/sudoers.d/svc_aap, shared NFS backup ACLs, least-privilege PROD/DEV MariaDB grants with escaped
underscores, AAP credentials, setup/check jobs, optional remote TLS and unix_socket notes, and
troubleshooting).

    python3 build_servicenow_clone_access.py [output.pdf]
"""
import os
import sys

import build_ops_guide as g
from sapdf import *  # noqa: F401,F403

OUT = (
    sys.argv[1]
    if len(sys.argv) > 1
    else os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "..",
        "..",
        "guides",
        "Site-Automation-ServiceNow-Clone-Access-Guide.pdf",
    )
)
GUIDE = "docs/SERVICENOW_CLONE_ACCESS.md"


class ServiceNowCloneAccessDoc(g.OpsDoc):
    cover_title = "ServiceNow Clone Access Guide"
    cover_lines = (
        "Least-privilege svc_aap setup on Linux and MariaDB 10.6:",
        "sudoers drop-in, in-container 0600 option files, PROD/DEV grants and AAP checks",
    )
    cover_meta = "Site Automation - ServiceNow PROD to DEV clone-down"
    header_title = "Site Automation  -  ServiceNow Clone Access Guide"
    pdf_title = "Site Automation - ServiceNow Clone Access Guide"


def build():
    story = [
        Spacer(1, COVER_SPACE),
        P(
            "**What this is.** A copy-ready, step-by-step access setup guide for the **ServiceNow - clone "
            "PROD to DEV** workflow on containerized MariaDB 10.6. It sets up the non-password `svc_aap` "
            "Linux account, a locked-down `/etc/sudoers.d/svc_aap` drop-in, host backup share permissions, "
            "exact least-privilege MariaDB 10.6 grants and in-container `/etc/snclone/svc_aap.cnf` "
            "(dir `0700`, file `0600`, owned by non-root `mysql`) option files on PROD and DEV, AAP setup "
            "credentials, and the **ServiceNow clone - set up access** and **ServiceNow clone - check access** jobs.",
            "lead",
        ),
        space(4),
        callout(
            "note",
            "How to use this guide",
            [
                "Complete Sections 1-4 on the Linux VMs, then run **ServiceNow clone - set up access** "
                "(Check first, then Run) and **ServiceNow clone - check access** in AAP. Rendered from "
                "`docs/SERVICENOW_CLONE_ACCESS.md` in site-automation %s; copy long commands or SQL from "
                "the repository file where possible." % g.SA_VERSION,
            ],
        ),
        NextPageTemplate("content"),
        PageBreak(),
        Paragraph("Contents", ST["tochead"]),
    ]
    toc = TableOfContents()
    toc.levelStyles = [ST["toc1"], ST["toc2"]]
    story += [toc]
    text = open("%s/%s" % (g.REPO, GUIDE), encoding="utf-8").read()
    story += g.render(text, "ServiceNow Clone Access Guide")
    ServiceNowCloneAccessDoc(OUT).multiBuild(story)
    print("wrote", OUT)


if __name__ == "__main__":
    build()
