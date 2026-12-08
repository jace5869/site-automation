"""Atlas guide pages, optional site logo and landscape leadership briefs."""
import os
import re
import sys
from xml.sax.saxutils import escape

from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth

import actpdf
from actpdf import *  # noqa: F401,F403 - fonts, palette, styles, helpers, GuideDoc

RULE = LINE
ZEBRA = PANEL
CHIP = PANEL

# ---------------------------------------------------------------------------- the logo
LOGO_FILE = os.environ.get("SITE_PDF_LOGO", "").strip()
if LOGO_FILE and not os.path.isfile(LOGO_FILE):
    sys.exit("SITE_PDF_LOGO: there is no file %s" % LOGO_FILE)
LOGO = ImageReader(LOGO_FILE) if LOGO_FILE else None


def draw_logo(c, x, y, height):
    """The logo with its bottom left corner at x, y, `height` points tall; returns its width."""
    iw, ih = LOGO.getSize()
    width = height * iw / ih
    c.drawImage(LOGO, x, y, width, height, mask="auto")
    return width


class Table(actpdf.Table):
    """Balance facing data tables in landscape briefs, preserving their column proportions."""

    def __init__(self, data, colWidths=None, **kw):
        if (len(data) == 1 and len(data[0]) == 3 and data[0][1] == ""
                and isinstance(data[0][0], actpdf.Table) and isinstance(data[0][2], actpdf.Table)
                and colWidths and all(isinstance(w, (int, float)) for w in colWidths)):
            left, _, right = data[0]
            total = colWidths[0] + colWidths[2]
            halves = [(left, list(left._argW)), (right, list(right._argW))]

            def resize(fraction):
                heights = []
                for (table, original), share in zip(halves, (fraction, 1 - fraction)):
                    width = total * share
                    table._argW = table._colWidths = [w * width / sum(original) for w in original]
                    table._width_calculated_once = 0
                    heights.append(table.wrap(width, PAGE_H)[1])
                return max(heights)

            fraction = min((n / 100 for n in range(35, 66, 2)), key=resize)
            resize(fraction)
            colWidths = [total * fraction, colWidths[1], total * (1 - fraction)]
        super().__init__(data, colWidths=colWidths, **kw)


COVER_SPACE = 2.45 * inch


def H1(text):
    number = re.match(r"(\d+\.|Appendix:)\s+(.*)$", text)
    if number:
        return Paragraph('<font color="#6246A8">%s</font> %s' %
                         (escape(number[1]), escape(number[2])), ST["h1"])
    return Paragraph(escape(text), ST["h1"])


def section(title, first):
    """H1 (keepWithNext) followed by its first block(s)."""
    return [CondPageBreak(2.2 * inch), H1(title)] + (first if isinstance(first, list) else [first])


def code(text, label=None):
    # 1.132.0: a TAB shown as spaces to the next stop of 8 (a PDF font draws none: the shield file's rows ran together)
    return actpdf.code(text.expandtabs(8), label)


def _fit(text, font, size, width, least=9):
    while size > least and stringWidth(text, font, size) > width:
        size -= 0.5
    return size


class SiteDoc(GuideDoc):
    eyebrow = "SITE AUTOMATION"
    version_text = "site-automation %s" % SA_VERSION
    cover_note = ""
    logo = staticmethod(draw_logo) if LOGO else None


class ActDoc(SiteDoc):
    """SiteDoc for the ACT guides: ACT's version in the chip, ACT's line at the foot of the cover."""
    eyebrow = "SITE AUTOMATION  \u00b7  ACT"
    version_text = "ACT %s" % VERSION
    cover_note = ("ACT-Linux and ACT-Windows %s (checked with site-automation %s). Example outputs in this guide are "
                  "illustrative; host names are placeholders." % (VERSION, SA_VERSION))


def rounded(t, radius=5, edge=None):
    """A table of a builder's own, rounded and edged like the others."""
    t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, edge or RULE), ("ROUNDEDCORNERS", [radius] * 4)]))
    return t


# ---------------------------------------------------------------------------- the landscape briefs (5W's)
def brief_page(c, pw, ph, band, margin, title, sub, chip, foot, page):
    """Atlas heading and footer for the two-page briefs."""
    c.saveState()
    c.setStrokeColor(RULE)
    c.line(margin, ph - band, pw - margin, ph - band)
    tx = margin
    if LOGO:
        tx += draw_logo(c, margin, ph - band + 0.13 * inch, band - 0.26 * inch) + 14
    cw = stringWidth(chip, "Sans-Semi", 8.2) + 20
    cx = pw - margin - cw
    c.setFillColor(NAVY)
    size = _fit(title, "Sans-Bold", 19, cx - tx - 14, least=13)
    c.setFont("Sans-Bold", size)
    c.drawString(tx, ph - 0.47 * inch, title)
    c.setFillColor(MUTED)
    c.setFont("Sans", 9.5)
    c.drawString(tx, ph - 0.68 * inch, sub)
    c.setFillColor(PANEL)
    c.setFillAlpha(1)
    c.setStrokeColor(colors.white)
    c.roundRect(cx, ph - band / 2 - 10, cw, 20, 10, stroke=1, fill=1)
    c.setFillAlpha(1)
    c.setFillColor(NAVY)
    c.setFont("Sans-Semi", 8.2)
    c.drawString(cx + 10, ph - band / 2 - 3.2, chip)
    c.setStrokeColor(RULE)
    c.setLineWidth(0.6)
    c.line(margin, 0.42 * inch, pw - margin, 0.42 * inch)
    c.setFont("Sans", 7.4)
    c.setFillColor(MUTED)
    c.drawString(margin, 0.28 * inch, foot)
    c.drawRightString(pw - margin, 0.28 * inch, page.replace("Page ", "").replace(" of ", " / "))
    c.restoreState()


def cards_row(cards, width, gap=8):
    """Cards side by side, as tall as the tallest: each (head, colour, body) - head the flowables on the
    coloured strip, body the flowables under it on a white card."""
    w = (width - gap * (len(cards) - 1)) / len(cards)
    pad = [("LEFTPADDING", (0, 0), (-1, 0), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("LEFTPADDING", (0, 1), (-1, 1), 4),
           ("TOPPADDING", (0, 0), (-1, 0), 5), ("BOTTOMPADDING", (0, 0), (-1, 0), 6),
           ("TOPPADDING", (0, 1), (-1, 1), 5), ("BOTTOMPADDING", (0, 1), (-1, 1), 2), ("VALIGN", (0, 0), (-1, -1), "TOP")]

    def card(head, color, body, heights=None):
        for label in head:
            for frag in label.frags:
                if hasattr(frag, "textColor"):
                    frag.textColor = INK
        t = Table([[head], [body]], colWidths=[w], rowHeights=heights)
        t.setStyle(TableStyle(pad + [("BACKGROUND", (0, 0), (-1, 0), PANEL), ("LINEABOVE", (0, 0), (-1, 0), 1.5, color), ("BACKGROUND", (0, 1), (-1, 1), colors.white),
                                     ("BOX", (0, 0), (-1, -1), 0.6, RULE), ("ROUNDEDCORNERS", [6, 6, 6, 6])]))
        return t
    sizes = []
    for head, color, body in cards:
        t = card(head, color, body)
        t.wrap(w, 10000)
        sizes.append(t._rowHeights)
    top = max(h[0] for h in sizes)
    tall = max(h[0] + h[1] for h in sizes)
    row, widths = [], []
    for i, (head, color, body) in enumerate(cards):
        row.append(card(head, color, body, [top, tall - top]))
        widths.append(w)
        if i < len(cards) - 1:
            row += [""]
            widths.append(gap)
    t = Table([row], colWidths=widths)
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    return t


def brief_panel(content, width, kind):
    """A rounded panel across the page in a kind's colours (note | warn | good | risk), like the callouts."""
    bg = {"note": TEAL_L, "warn": AMBER_L, "good": GREEN_L, "risk": RED_L}[kind]
    edge = {"note": "#8CC6CB", "warn": "#DDBB86", "good": "#97C9AB", "risk": "#DDA39C"}[kind]
    t = Table([[content]], colWidths=[width])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), bg), ("BOX", (0, 0), (-1, -1), 0.5, RULE),
                           ("LINEBEFORE", (0, 0), (0, -1), 3, colors.HexColor(edge)),
                           ("LEFTPADDING", (0, 0), (-1, -1), 12), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                           ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    return t
