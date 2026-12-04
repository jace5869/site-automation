#!/usr/bin/env python3
"""Build "Site Automation - ESXi certificates over SSH" (PDF) from the section "ESXi certificates over SSH" of
docs/VMWARE.md: the CSR made on the host with its own openssl (ESXi 8.0 U3's API ignores a CSR's SAN list), the CSRs
and the zip on the share, the PKI's certificates matched by public key and installed after an approval, the put-back
on a failure, where the staged key waits and why it survives a reboot, the set-up, the steps, every SA-VMCERT code.

    python3 build_esxi_ssh_cert.py [output.pdf]
"""
import os
import re
import sys

import build_ops_guide as g
from sapdf import *  # noqa: F401,F403

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "guides",
                                                         "Site-Automation-ESXi-Cert-SSH-Guide.pdf")
GUIDE = "docs/VMWARE.md"
SECTION = "## ESXi certificates over SSH"


class EsxiSshDoc(g.OpsDoc):
    cover_title = "ESXi certificates over SSH"
    cover_lines = ("The CSR made on the host, the certificate installed",
                   "after an approval - for ESXi 8.0 U3's SAN gap")
    cover_meta = "Site Automation - set up, run and read"
    header_title = "Site Automation  -  ESXi certificates over SSH"
    pdf_title = "Site Automation - ESXi certificates over SSH"


def section_text():
    """The one section of docs/VMWARE.md, its ## heading made the chapter's # heading."""
    text = open("%s/%s" % (g.REPO, GUIDE), encoding="utf-8").read()
    start = text.index(SECTION)
    rest = text[start + len(SECTION):]
    m = re.search(r"^## ", rest, re.M)
    body = rest[:m.start()] if m else rest
    head = SECTION[3:] + body.splitlines()[0]          # the rest of the heading line
    body = "\n".join(body.splitlines()[1:])
    return "# %s\n%s" % (head, body.replace("\n### ", "\n## "))


def build():
    story = [Spacer(1, COVER_SPACE), P(
        "**What this is.** ESXi 8.0 Update 3's certificate API ignores the subject alternative names of a CSR, so a host "
        "cannot get a certificate with CN = FQDN and SAN = FQDN, short name, IP through vCenter. Three job templates and "
        "one workflow do it over SSH with the host's own openssl: the key is made on the host and never leaves it, the CSRs "
        "and one zip go to your file share, the PKI's certificates come back through the share's inbox, are matched to the "
        "hosts by public key and installed after an approval - the old certificate put back when anything fails. No "
        "ServiceNow, no maintenance mode.", "lead"),
        space(4),
        callout("note", "How to read it", [
            "The idea first, then what each job does, where the key waits (and why it survives a reboot), the set-up, the steps "
            "an operator takes, the settings and every code. Rendered from `docs/VMWARE.md` in the site-automation repository "
            "(version %s); copy YAML from the repository, not from the PDF." % g.SA_VERSION]),
        NextPageTemplate("content"), PageBreak(), Paragraph("Contents", ST["tochead"])]
    toc = TableOfContents()
    toc.levelStyles = [ST["toc1"], ST["toc2"]]
    story += [toc, PageBreak()]
    story += g.render(section_text(), "1. ESXi certificates over SSH")
    EsxiSshDoc(OUT).multiBuild(story)
    print("wrote", OUT)


if __name__ == "__main__":
    build()
