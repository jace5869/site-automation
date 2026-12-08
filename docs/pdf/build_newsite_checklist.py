#!/usr/bin/env python3
"""Build "Site Automation - New Site Checklist" (1-page printable field sheet PDF) in guides/
matching the approved newsite-checklist.html layout (1.143.0).

    python3 build_newsite_checklist.py [output.pdf]
"""
import os
import sys

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph

import actpdf  # noqa: F401 - registers Sans / Sans-Bold / Mono fonts and SA_VERSION

OUT = (
    sys.argv[1]
    if len(sys.argv) > 1
    else os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "..",
        "..",
        "guides",
        "Site-Automation-New-Site-Checklist.pdf",
    )
)

INK = colors.HexColor("#141820")
MUTED = colors.HexColor("#464f60")
ACCENT = colors.HexColor("#1d4f7a")
ACCENT_SOFT = colors.HexColor("#eef3f8")
RULE = colors.HexColor("#c5cdd9")
RULE_DARK = colors.HexColor("#1f2735")
REF_BG = colors.HexColor("#f8f9fb")

ST_ITEM = ParagraphStyle("chk_item", fontName="Sans", fontSize=7.7, leading=10.1, textColor=INK)
ST_SUB = ParagraphStyle("chk_sub", fontName="Sans", fontSize=8.0, leading=10.3, textColor=MUTED)
ST_REF = ParagraphStyle("chk_ref", fontName="Sans", fontSize=7.5, leading=9.8, textColor=INK)


def _draw_checkbox(c, x, y, size=7.5):
    c.saveState()
    c.setStrokeColor(RULE_DARK)
    c.setLineWidth(0.9)
    c.setFillColor(colors.white)
    c.rect(x, y, size, size, stroke=1, fill=1)
    c.restoreState()


def _draw_phase_header(c, x, y, w, title, pill):
    h = 14
    c.saveState()
    c.setFillColor(ACCENT_SOFT)
    c.rect(x, y - h, w, h, stroke=0, fill=1)
    c.setFillColor(ACCENT)
    c.rect(x, y - h, 2.8, h, stroke=0, fill=1)
    c.setFont("Sans-Bold", 8.0)
    c.setFillColor(INK)
    c.drawString(x + 6, y - 10.2, title)
    c.setFont("Mono-Bold", 7.0)
    c.setFillColor(ACCENT)
    c.drawRightString(x + w - 5, y - 10.0, pill)
    c.restoreState()
    return y - h - 5


def _draw_items(c, x, y, w, items):
    for markup in items:
        p = Paragraph(markup, ST_ITEM)
        _, ph = p.wrap(w - 13, 200)
        _draw_checkbox(c, x + 1, y - 8.2)
        p.drawOn(c, x + 12, y - ph)
        y -= ph + 3.5
    return y


def build():
    os.makedirs(os.path.dirname(os.path.abspath(OUT)), exist_ok=True)
    pw, ph = letter
    m = 0.34 * inch
    cw = pw - 2 * m

    c = canvas.Canvas(OUT, pagesize=letter)
    c.setTitle("Site Automation - New Site Checklist (Site Portal)")
    c.setAuthor("site-automation " + actpdf.SA_VERSION)

    # Top accent bar
    c.setFillColor(ACCENT)
    c.rect(m, ph - m + 3, cw, 4, stroke=0, fill=1)

    y = ph - m - 10
    c.setFont("Sans-Bold", 7.3)
    c.setFillColor(ACCENT)
    c.drawString(m, y, "AIR-GAPPED ROLLOUT FIELD SHEET  ·  1 PAGE (LETTER / A4)  ·  v" + actpdf.SA_VERSION)

    # Docs anchor pill on top-right
    tag_w = 152
    c.setFillColor(ACCENT_SOFT)
    c.setStrokeColor(colors.HexColor("#c5d6e6"))
    c.setLineWidth(0.7)
    c.rect(pw - m - tag_w, y - 28, tag_w, 27, stroke=1, fill=1)
    c.setFont("Mono-Bold", 7.0)
    c.setFillColor(ACCENT)
    c.drawRightString(pw - m - 6, y - 10, "DOCS ANCHOR")
    c.setFont("Mono", 7.0)
    c.setFillColor(MUTED)
    c.drawRightString(pw - m - 6, y - 21, "docs/SITE_PORTAL.md#sa-portal-nn")

    y -= 16
    c.setFont("Sans-Bold", 15.0)
    c.setFillColor(INK)
    c.drawString(m, y, "New Site Checklist — Site Portal")

    y -= 6
    sub = Paragraph(
        "New sites have no portal yet to serve HTML reports: read plain-text results directly in "
        "<b>AAP Job Output</b> (failures first, &le;100 cols). Run <b>Site portal - check</b> on a working site first.",
        ST_SUB,
    )
    _, sh = sub.wrap(cw - tag_w - 10, 40)
    sub.drawOn(c, m, y - sh)
    y -= sh + 6

    c.setStrokeColor(RULE_DARK)
    c.setLineWidth(1.4)
    c.line(m, y, pw - m, y)
    y -= 11

    # Metadata fill-in row
    fields = [("SITE / ENCLAVE", 1.25), ("TARGET HOST", 1.35), ("DATE (UTC)", 0.90), ("OPERATOR", 1.15), ("AAP JOB #", 0.75)]
    tot_w = sum(w for _, w in fields)
    gap = 8
    avail_w = cw - gap * (len(fields) - 1)
    fx = m
    for label, weight in fields:
        fw = avail_w * (weight / tot_w)
        c.setFont("Sans-Bold", 6.8)
        c.setFillColor(MUTED)
        c.drawString(fx, y, label)
        c.setStrokeColor(colors.HexColor("#7f8a9c"))
        c.setLineWidth(0.7)
        c.line(fx, y - 12, fx + fw, y - 12)
        fx += fw + gap
    y -= 22

    # 2-column phases (1 & 2, then 3 & 4)
    col_gap = 14
    col_w = (cw - col_gap) / 2.0
    x1 = m
    x2 = m + col_w + col_gap

    p1 = [
        "RHEL 8.8+ / 9.2+ with <font name='Mono'>podman &gt;= 4.4</font> (Quadlet) &amp; &ge;512 MiB free on <font name='Mono'>/var/lib/containers</font> &amp; <font name='Mono'>/var/backups/site-portal</font> <font name='Mono' color='#464f60'>[SA-PORTAL-01, 05]</font>",
        "Run <font name='Mono'>airgap-kit-load.sh</font> / <font name='Mono'>podman load -i</font> for <font name='Mono'>portal_image</font> (Python &ge;3.8) &amp; <font name='Mono'>portal_nginx_image</font> if Way B <font name='Mono' color='#464f60'>[SA-PORTAL-03, 04]</font>",
        "Install enclave Root, AAP &amp; DC CA certs in <font name='Mono'>/etc/pki/ca-trust/source/anchors/</font> &amp; run <font name='Mono'>update-ca-trust extract</font> <font name='Mono' color='#464f60'>[SA-PORTAL-06]</font>",
        "Confirm <font name='Mono'>portal_reports_dir</font> (<font name='Mono'>/srv/reports</font>) exists with shared SELinux <font name='Mono'>:z</font> context (no private <font name='Mono'>:Z</font> conflict) <font name='Mono' color='#464f60'>[SA-PORTAL-07, 08]</font>",
    ]
    p2 = [
        "Create AAP user <font name='Mono'>svc_site_portal</font> + Write OAuth token; attach <i>Red Hat Ansible Automation Platform</i> cred <font name='Mono' color='#464f60'>[SA-PORTAL-25]</font>",
        "Grant Execute/Approve on portal workflows, <b>Read</b> on <font name='Mono'>portal_inventory</font>, &amp; <b>Auditor</b> on report org <font name='Mono' color='#464f60'>[SA-PORTAL-44, 46]</font>",
        "Confirm AAP <font name='Mono'>ALLOW_JINJA_IN_EXTRA_VARS</font> is <font name='Mono'>template</font> or <font name='Mono'>never</font> (never <font name='Mono'>always</font>) <font name='Mono' color='#464f60'>[SA-PORTAL-45]</font>",
        "If using AD groups: attach <i>LDAP Bind Account</i>, set <font name='Mono'>portal_ldap_server</font>/<font name='Mono'>_domain</font>, single-quote <font name='Mono'>'CORP\\Group'</font>, set <font name='Mono'>portal_ad_card_matches</font> <font name='Mono' color='#464f60'>[SA-PORTAL-27, 28]</font>",
    ]
    y1 = _draw_items(c, x1, _draw_phase_header(c, x1, y, col_w, "1. Air-Gap Host, Images & Trust", "BEFORE"), col_w, p1)
    y2 = _draw_items(c, x2, _draw_phase_header(c, x2, y, col_w, "2. AAP Account, Security & AD / LDAP", "BEFORE"), col_w, p2)
    y = min(y1, y2) - 5

    p3 = [
        "Run <b>Site portal - check</b> on an <i>existing working site</i> first; verify <font name='Mono'>FAILURES (0)</font> (zero false alarms)",
        "Run <b>Site portal - check</b> on the <i>new site</i>; fix every <font name='Mono'>SA-PORTAL-nn</font> line at top of AAP Job Output (see <font name='Mono'>Cause:</font>)",
        "Confirm planned proxy way (<b>A</b> include / <b>B</b> own nginx / <b>C</b> paste). For Way B: stage cert, <font name='Mono'>0640</font> key, client CA (+ CRL) &amp; check <font name='Mono'>portal_port</font> free <font name='Mono' color='#464f60'>[SA-PORTAL-20..24]</font>",
    ]
    p4 = [
        "Run <b>Site portal - deploy</b> with <font name='Mono'>portal_proxy_mode: auto</font> (or pin <font name='Mono'>include</font>/<font name='Mono'>own_nginx</font>/<font name='Mono'>manual</font>); inspect output",
        "<b>Way A (Include):</b> confirm <font name='Mono'>nginx -t</font> + reload OK, STIG Manager <font name='Mono'>/</font> 200, &amp; note <font name='Mono'>nginx.conf.bak</font> path under <font name='Mono'>CHANGED</font> <font name='Mono' color='#464f60'>[SA-PORTAL-33..35]</font>",
        "<b>Way B (Own / Fallback):</b> if Way A rolled back (<font name='Mono'>A -&gt; rolled back -&gt; B</font>), verify <font name='Mono'>site-portal-nginx</font> active &amp; <font name='Mono'>portal_port/tcp</font> open <font name='Mono' color='#464f60'>[SA-PORTAL-36, 37]</font>",
        "<b>Way C (Paste):</b> back up <font name='Mono'>nginx.conf</font>, paste <font name='Mono'>/etc/site-portal/nginx-portal.conf</font> in-place above <font name='Mono'>location /</font>, <font name='Mono'>nginx -t &amp;&amp; nginx -s reload</font>, re-run <b>Site portal - check</b> <font name='Mono' color='#464f60'>[SA-PORTAL-38, 41]</font>",
    ]
    y3 = _draw_items(c, x1, _draw_phase_header(c, x1, y, col_w, "3. Read-Only Check First (0 Host Changes)", "CHECK"), col_w, p3)
    y4 = _draw_items(c, x2, _draw_phase_header(c, x2, y, col_w, "4. Deploy & Proxy Wiring (A -> B -> C)", "DEPLOY"), col_w, p4)
    y = min(y3, y4) - 5

    # Phase 5 full width, 2 columns
    y5_top = _draw_phase_header(c, m, y, cw, "5. Live Verification (AFTER in AAP Job Output) & Smart-Card Sign-Off", "AFTER")
    p5_left = [
        "Confirm <font name='Mono'>AFTER</font> shows <font name='Mono'>PASS</font> for <b>URL answers</b>, <b>Card login</b> (no-cert &rarr; 400/403), and <b>AD group</b> sync <font name='Mono' color='#464f60'>[SA-PORTAL-41, 42, 47]</font>",
        "Open <font name='Mono'>/portal/access</font> to confirm roles &amp; AD cache freshness; open 1 action confirm page (do not launch unless approved) <font name='Mono' color='#464f60'>[SA-PORTAL-44, 47]</font>",
    ]
    p5_right = [
        "Open Portal URL with smart card; confirm card CN appears in header and <font name='Mono'>/portal/reports/</font> + <font name='Mono'>/portal/wall</font> load <font name='Mono' color='#464f60'>[SA-PORTAL-48]</font>",
        "Confirm existing STIG Manager <font name='Mono'>/</font> works as before; record <font name='Mono'>RESULT</font>, <font name='Mono'>FULL LOG</font> path, and Backup Run ID below <font name='Mono' color='#464f60'>[SA-PORTAL-39, 43]</font>",
    ]
    y5l = _draw_items(c, x1, y5_top, col_w, p5_left)
    y5r = _draw_items(c, x2, y5_top, col_w, p5_right)
    y = min(y5l, y5r) - 6

    # Recovery quick reference box
    ref_h = 56
    c.saveState()
    c.setFillColor(REF_BG)
    c.setStrokeColor(RULE)
    c.setLineWidth(0.7)
    c.rect(m, y - ref_h, cw, ref_h, stroke=1, fill=1)
    c.setFillColor(RULE_DARK)
    c.rect(m, y - ref_h, 3.0, ref_h, stroke=0, fill=1)
    r1 = Paragraph(
        "<b>Hard stop in BEFORE:</b> 0 host changes were made (<font name='Mono'>changed=0</font>). Fix the <font name='Mono'>SA-PORTAL-nn</font> items at top of AAP Job Output "
        "(real error on <font name='Mono'>Cause:</font>; secrets redacted), then re-run <b>Site portal - check</b>.",
        ST_REF,
    )
    _, r1h = r1.wrap(cw - 16, 40)
    r1.drawOn(c, m + 8, y - 5 - r1h)
    c.setFont("Sans-Bold", 7.4)
    c.setFillColor(INK)
    c.drawString(m + 8, y - 28, "Manual Way A Rollback (in-place cp preserves bind-mount inode — never mv):")
    c.setFont("Mono", 6.8)
    c.drawString(m + 8, y - 39, "sudo cp /var/backups/site-portal/<run_id>/nginx.conf.bak <nginx_conf> && sudo rm -f <inc_dir>/")
    c.drawString(m + 8, y - 48, "site-portal.inc && sudo podman exec <nginx> nginx -t && sudo podman exec <nginx> nginx -s reload")
    c.restoreState()

    # Sign-off footer anchored at bottom
    sign_y = m + 36
    c.setStrokeColor(RULE_DARK)
    c.setLineWidth(1.1)
    c.line(m, sign_y + 12, pw - m, sign_y + 12)

    sfields = [("PORTAL URL", 1.35, False), ("PROXY WAY USED", 1.25, True), ("BACKUP RUN ID / FULL LOG", 1.15, False), ("VERIFIED BY / DATE", 1.15, False)]
    stot = sum(w for _, w, _ in sfields)
    savail = cw - gap * (len(sfields) - 1)
    sx = m
    for label, weight, is_way in sfields:
        sw = savail * (weight / stot)
        c.setFont("Sans-Bold", 6.8)
        c.setFillColor(MUTED)
        c.drawString(sx, sign_y, label)
        if is_way:
            wx = sx
            for wopt in ("A Include", "B Own", "C Paste"):
                _draw_checkbox(c, wx, sign_y - 12, 7.0)
                c.setFont("Sans-Bold", 7.4)
                c.setFillColor(INK)
                c.drawString(wx + 9.5, sign_y - 11.2, wopt)
                wx += 48
        else:
            c.setStrokeColor(colors.HexColor("#7f8a9c"))
            c.setLineWidth(0.7)
            c.line(sx, sign_y - 12, sx + sw, sign_y - 12)
        sx += sw + gap

    c.setFont("Sans", 6.8)
    c.setFillColor(MUTED)
    c.drawString(m, m - 4, "Site Portal Rollout Checklist  ·  1-Page Printable Field Sheet  ·  site-automation " + actpdf.SA_VERSION)
    c.drawRightString(pw - m, m - 4, "Placeholders only  ·  See docs/SITE_PORTAL.md for SA-PORTAL-01..48")

    c.showPage()
    c.save()
    print("wrote", OUT)


if __name__ == "__main__":
    build()
