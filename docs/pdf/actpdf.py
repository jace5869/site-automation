"""Shared ReportLab building blocks for the ACT guides (fonts, palette, styles, callouts, code
blocks, tables, diagram primitives, and the document template)."""
import os
import re
import sys
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.rl_accel import sameFrag
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Flowable, Frame, KeepTogether,
                                NextPageTemplate, PageBreak, PageTemplate, Paragraph as ReportParagraph,
                                Preformatted, Spacer, Table as ReportTable, TableStyle)
from reportlab.platypus.tableofcontents import TableOfContents

VERSION = "0.6.28"
SA_VERSION = "1.160.0"
# the month the PDF is built (SA_PDF_DATE="November 2026" to set it); it was fixed to October 2026 until 1.50.0
DATE = __import__("os").environ.get("SA_PDF_DATE") or __import__("datetime").date.today().strftime("%B %Y")

# ---------------------------------------------------------------------------- fonts
# Noto Sans + Noto Sans Mono TTFs (Fedora/RHEL: google-noto-sans-fonts, google-noto-sans-mono-fonts).
# Elsewhere set NOTO_FONT_DIR to the folder that holds NotoSans-Regular.ttf etc.
FD = os.path.join(os.environ.get("NOTO_FONT_DIR", "/usr/share/fonts/google-noto"), "")
for name, f in (("Sans", "NotoSans-Regular.ttf"), ("Sans-Bold", "NotoSans-Bold.ttf"),
                ("Sans-Italic", "NotoSans-Italic.ttf"), ("Sans-BoldItalic", "NotoSans-BoldItalic.ttf"),
                ("Sans-Semi", "NotoSans-SemiBold.ttf"), ("Mono", "NotoSansMono-Regular.ttf"),
                ("Mono-Bold", "NotoSansMono-Bold.ttf")):
    pdfmetrics.registerFont(TTFont(name, FD + f))
pdfmetrics.registerFontFamily("Sans", normal="Sans", bold="Sans-Bold", italic="Sans-Italic",
                              boldItalic="Sans-BoldItalic")
pdfmetrics.registerFontFamily("Mono", normal="Mono", bold="Mono-Bold", italic="Mono", boldItalic="Mono-Bold")

# ---------------------------------------------------------------------------- palette
NAVY = colors.HexColor("#20212C")
TEAL = colors.HexColor("#6246A8")
TEAL_L = colors.HexColor("#F2EFF8")
AMBER = colors.HexColor("#A86A0B")
AMBER_L = colors.HexColor("#FDF3E1")
RED = colors.HexColor("#A93226")
RED_L = colors.HexColor("#FBE9E7")
GREEN = colors.HexColor("#2E7D4F")
GREEN_L = colors.HexColor("#E6F4EC")
INK = colors.HexColor("#1F2933")
MUTED = colors.HexColor("#5B6770")
LINE = colors.HexColor("#D3DAE1")
PANEL = colors.HexColor("#F4F6F8")
CODEBG = colors.HexColor("#F6F8FA")
CODEINK = colors.HexColor("#513B83")

PAGE_W, PAGE_H = letter
MARGIN = 0.75 * inch
CONTENT_W = PAGE_W - 2 * MARGIN

# ---------------------------------------------------------------------------- styles
def style(name, **kw):
    base = dict(fontName="Sans", splitLongWords=0, uriWasteReduce=0, fontSize=10.5, leading=15, textColor=INK, spaceAfter=6)
    base.update(kw)
    if name in ("b", "p", "ask", "bluf"):
        # The landscape briefs put three columns across a letter page.
        faces = (("Brief", ""), ("Brief-Bold", "Bold"),
                 ("Brief-Italic", "Italic"), ("Brief-BoldItalic", "BoldItalic"))
        files = [(face, FD + "NotoSans-Condensed" + suffix + ".ttf") for face, suffix in faces]
        if all(os.path.isfile(path) for _, path in files):
            if "Brief" not in pdfmetrics.getRegisteredFontNames():
                for face, path in files:
                    pdfmetrics.registerFont(TTFont(face, path))
                pdfmetrics.registerFontFamily("Brief", normal="Brief", bold="Brief-Bold",
                                             italic="Brief-Italic", boldItalic="Brief-BoldItalic")
            base.update(fontName="Brief")
        else:
            # Custom font directories can contain only the original seven faces.
            base.update(horizontalScale=0.8)
        base.update(fontSize=10.5, leading=12.8)
    return ParagraphStyle(name, **base)


ST = {
    "body": style("body"),
    "lead": style("lead", fontSize=11.5, leading=16.5, textColor=INK, spaceAfter=10),
    "small": style("small", fontSize=8.6, leading=11.8, textColor=MUTED),
    "h1": style("h1", fontName="Sans-Bold", fontSize=19, leading=24, textColor=NAVY, spaceBefore=4,
                spaceAfter=10, keepWithNext=1),
    "tochead": style("tochead", fontName="Sans-Bold", fontSize=19, leading=24, textColor=NAVY,
                     spaceAfter=10),
    "h2": style("h2", fontName="Sans-Bold", fontSize=13, leading=17, textColor=TEAL, spaceBefore=12,
                spaceAfter=5, keepWithNext=1),
    "h3": style("h3", fontName="Sans-Semi", fontSize=10.8, leading=14.5, textColor=NAVY, spaceBefore=8,
                spaceAfter=3, keepWithNext=1),
    "bullet": style("bullet", leftIndent=14, bulletIndent=3, spaceAfter=3),
    "cell": style("cell", fontSize=8.8, leading=11.8, spaceAfter=0),
    "cellb": style("cellb", fontName="Sans-Bold", fontSize=8.8, leading=11.8, spaceAfter=0),
    "head": style("head", fontName="Sans-Bold", fontSize=8.8, leading=11.8, textColor=INK,
                  spaceAfter=0),
    "code": style("code", fontName="Mono", fontSize=7.9, leading=10.4, textColor=INK, spaceAfter=0),
    "callout": style("callout", fontSize=10.5, leading=14.6, spaceAfter=0),
    "caption": style("caption", fontName="Sans-Italic", fontSize=8.4, leading=11, textColor=MUTED,
                     alignment=TA_CENTER, spaceBefore=2, spaceAfter=10),
    "toc1": style("toc1", fontSize=10.5, leading=17),
    "toc2": style("toc2", fontSize=9.4, leading=13.5, leftIndent=16, textColor=MUTED),
}


def break_opportunities(token):
    """Mark permissible breaks without changing any visible character."""
    return re.sub(r"(?<=[_./-])(?=\S)", "\u200b", token)


def _fit_fragment(frag, width):
    """Keep normal runs intact. Only measure break positions when a word cannot fit."""
    start = 0
    for match in re.finditer(r"\S+", frag.text):
        word = match.group()
        def measure(text):
            return pdfmetrics.stringWidth(text, frag.fontName, frag.fontSize)

        if measure(word) <= width:
            continue
        if start < match.start():
            yield frag.clone(text=frag.text[start:match.start()])
        line = ""
        for part in break_opportunities(word).split("\u200b"):
            if line and measure(line + part) > width:
                yield frag.clone(text=line, fontSize=min(1, width / measure(line)) * frag.fontSize)
                yield frag.clone(text="", lineBreak=True)
                line = ""
            line += part
        # A literal with no legal breakpoint (e.g. a digest) must still fit its cell.
        yield frag.clone(text=line, fontSize=min(1, width / measure(line)) * frag.fontSize)
        start = match.end()
    if not start:
        yield frag
    elif start < len(frag.text):
        yield frag.clone(text=frag.text[start:])


class Paragraph(ReportParagraph):
    """Resolve discretionary breaks against the actual frame or table column width."""

    def wrap(self, availWidth, availHeight):
        scale = getattr(self.style, "horizontalScale", 1)
        width, height = super().wrap(availWidth / scale, availHeight)
        return width * scale, height

    def draw(self):
        scale = getattr(self.style, "horizontalScale", 1)
        if scale == 1:
            return super().draw()
        self.canv.saveState()
        self.canv.scale(scale, 1)
        super().draw()
        self.canv.restoreState()

    def breakLines(self, width):
        # Platypus may rewrap the same paragraph at different widths or on a later TOC pass.
        # Continuations supplied by split() already contain measured fragments.
        if self.frags and hasattr(self.frags[0], "text") and not hasattr(self, "_source_frags"):
            # Entity references inside a URL arrive in separate parser fragments.
            # Rejoin identical styles before measuring the complete visible token.
            self._source_frags = []
            for frag in self.frags:
                previous = self._source_frags[-1] if self._source_frags else None
                if previous and previous.text and frag.text and sameFrag(previous, frag):
                    previous.text += frag.text
                else:
                    self._source_frags.append(frag.clone())
        if hasattr(self, "_source_frags"):
            available = min(width) if isinstance(width, (list, tuple)) else width
            if available > 0:
                self.frags = [piece for frag in self._source_frags for piece in _fit_fragment(frag, available)]
        return super().breakLines(width)


class Table(ReportTable):
    """Share header contrast with the guide-specific tables that use repeatRows."""
    def _addCommand(self, cmd):
        if self.repeatRows and cmd[:3] == ("BACKGROUND", (0, 0), (-1, 0)):
            cmd = (*cmd[:3], PANEL)
            for cell in self._cellvalues[0]:
                if isinstance(cell, ReportParagraph):
                    for frag in cell.frags:
                        if getattr(frag, "textColor", None) == colors.white:
                            frag.textColor = INK
        super()._addCommand(cmd)


def md(text, mono_size=None):
    """Tiny markup: `code`, **bold**, *italic*. Escapes & < > first."""
    spans = []

    def keep(m):
        spans.append(m.group(1))
        return "\x00%d\x00" % (len(spans) - 1)

    text = re.sub(r"`([^`]+)`", keep, text)
    text = escape(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", text)
    size = mono_size or 8.9

    def restore(m):
        return '<font name="Mono" size="%s" color="#513B83">%s</font>' % (size, escape(spans[int(m.group(1))]))

    text = re.sub(r"\x00(\d+)\x00", restore, text)
    # Noto Sans has no arrow glyph (it would render blank): show menu paths as breadcrumbs.
    text = text.replace("\u2192", "\u203a")
    # nor the triangles, the other arrows and the box lines: drawn in Noto Sans Mono, which has them (1.16.0)
    return re.sub("([%s]+)" % NOT_IN_SANS, r'<font name="Mono">\1</font>', text)


NOT_IN_SANS = "\u25b2\u25bc\u25b8\u2191\u2193\u2500\u2502\u2514\u250c\u2510\u2518\u251c\u2524"


def P(text, st="body"):
    return Paragraph(md(text), ST[st])


def bullets(items, st="bullet"):
    return [Paragraph(md(t), ST[st], bulletText="•") for t in items]


def numbered(items):
    return [Paragraph(md(t), ST["bullet"], bulletText="%d." % (i + 1)) for i, t in enumerate(items)]


def code(text, label=None):
    """Draw a code panel, fitting oversized lines in smaller monospace type."""
    lines = text.strip("\n").splitlines()
    cell = []
    if label:
        cell.append(Paragraph('<font color="#5B6770" size="7.6">%s</font>' % escape(label), ST["cell"]))
        cell.append(Spacer(1, 4))
    normal = ST["code"]
    available = CONTENT_W - 18  # left and right panel padding
    small = normal.clone("small-code", fontSize=6)
    columns = int(available / pdfmetrics.stringWidth("0", small.fontName, small.fontSize))
    regular = []
    for line in lines:
        if len(line) <= 98 or pdfmetrics.stringWidth(line, normal.fontName, normal.fontSize) <= available:
            regular.append(line)
            continue
        if regular:
            cell.append(Preformatted("\n".join(regular), normal))
            regular = []
        chunks = []
        hash_at = line.find(" #")                    # an inline comment: its continuation lines stay comments
        hash_at = len(line) if hash_at < 0 else hash_at
        start = 0
        while len(line) > columns:
            chunks.append(line[:columns - 1] + "\\")
            start += columns - 1
            line = line[columns - 1:]
            if start > hash_at and not line.startswith("#"):
                line = "# " + line
        chunks.append(line)
        cell.append(Preformatted("\n".join(chunks), small))
    if regular:
        cell.append(Preformatted("\n".join(regular), normal))
    t = Table([[cell]], colWidths=[CONTENT_W], spaceAfter=8)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), CODEBG),
        ("BOX", (0, 0), (-1, -1), 0.6, LINE),
        ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    return t


def callout(kind, title, body_items):
    """kind: note | warn | good | risk"""
    bar, bg = {"note": (TEAL, TEAL_L), "warn": (AMBER, AMBER_L), "good": (GREEN, GREEN_L),
               "risk": (RED, RED_L)}[kind]
    content = [Paragraph('<font name="Sans-Bold" color="%s">%s</font>' % (bar.hexval().replace("0x", "#"),
                                                                        escape(title)), ST["callout"])]
    for item in body_items:
        if isinstance(item, str):
            content.append(Paragraph(md(item), ST["callout"]))
        else:
            content.append(item)
    t = Table([[content]], colWidths=[CONTENT_W], spaceAfter=9)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), bg),
        ("LINEBEFORE", (0, 0), (0, -1), 3.2, bar),
        ("LEFTPADDING", (0, 0), (-1, -1), 11), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return t


def table(header, rows, widths, zebra=True, bold_first=False):
    w = [CONTENT_W * f for f in widths]
    data = [[Paragraph(md(h), ST["head"]) for h in header]]
    for r in rows:
        data.append([Paragraph(md(c, 7.6), ST["cellb" if (bold_first and i == 0) else "cell"])
                     for i, c in enumerate(r)])
    t = Table(data, colWidths=w, repeatRows=1)
    cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), PANEL),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE),
        ("BOX", (0, 0), (-1, -1), 0.5, LINE),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    if zebra:
        for i in range(1, len(data)):
            if i % 2 == 0:
                cmds.append(("BACKGROUND", (0, i), (-1, i), PANEL))
    t.setStyle(TableStyle(cmds))
    return t


def space(h=8):
    return Spacer(1, h)


# ---------------------------------------------------------------------------- diagrams
def _box(d, x, y, w, h, title, lines=(), fill=PANEL, stroke=LINE, tcolor=NAVY, tsize=9.2, lsize=7.6,
         radius=6):
    d.add(Rect(x, y, w, h, rx=radius, ry=radius, fillColor=fill, strokeColor=stroke, strokeWidth=0.9))
    n = len(lines)
    total = tsize + (n * (lsize + 2.6))
    top = y + h / 2 + total / 2 - tsize + 1
    d.add(String(x + w / 2, top, title, fontName="Sans-Bold", fontSize=tsize, fillColor=tcolor,
                 textAnchor="middle"))
    for i, ln in enumerate(lines):
        d.add(String(x + w / 2, top - (i + 1) * (lsize + 2.8) - 1, ln, fontName="Sans", fontSize=lsize,
                     fillColor=INK, textAnchor="middle"))


def _arrow(d, x1, y1, x2, y2, color=MUTED, width=1.2, label=None, lx=0, ly=4, lsize=7.2, head=6):
    d.add(Line(x1, y1, x2, y2, strokeColor=color, strokeWidth=width))
    import math
    ang = math.atan2(y2 - y1, x2 - x1)
    a1, a2 = ang + math.radians(152), ang - math.radians(152)
    d.add(Polygon([x2, y2, x2 + head * math.cos(a1), y2 + head * math.sin(a1),
                   x2 + head * math.cos(a2), y2 + head * math.sin(a2)],
                  fillColor=color, strokeColor=color, strokeWidth=0.5))
    if label:
        d.add(String((x1 + x2) / 2 + lx, (y1 + y2) / 2 + ly, label, fontName="Sans", fontSize=lsize,
                     fillColor=MUTED, textAnchor="middle"))


def figure(drawing, caption):
    """Drawing + caption as one unsplittable cell (no nested KeepTogether)."""
    t = Table([[[drawing, Paragraph(escape(caption), ST["caption"])]]], colWidths=[CONTENT_W],
              spaceBefore=4)
    t.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                           ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    return t


# ---------------------------------------------------------------------------- document
class GuideDoc(BaseDocTemplate):
    """Letter-size document: a cover page template and a content page template with a header
    line, footer and page numbers. Headings (h1/h2) feed the outline and the TOC."""
    version_text = "ACT %s" % VERSION
    cover_note = ""
    cover_title = "ACT Automated Triage"
    cover_lines = ("Health checks, AI diagnosis and approved fixes", "with Ansible Automation Platform")
    cover_meta = "Overview, setup guide and examples"
    header_title = "ACT Automated Triage  -  Overview and Setup Guide"
    pdf_title = "ACT Automated Triage - Overview and Setup Guide"

    def __init__(self, path):
        super().__init__(path, pagesize=letter, leftMargin=MARGIN, rightMargin=MARGIN,
                         topMargin=0.85 * inch, bottomMargin=0.8 * inch,
                         title=self.pdf_title,
                         author="ACT", subject="ACT %s with Ansible Automation Platform" % VERSION)
        # Mixed-font paragraphs can draw spaces wider than their line-break measurement.
        # Keep the standard six-point frame inset on the right.
        frame = Frame(MARGIN, 0.8 * inch, CONTENT_W, PAGE_H - 1.65 * inch, id="f", leftPadding=0,
                      rightPadding=6, topPadding=0, bottomPadding=0)
        cover_frame = Frame(MARGIN, 0.8 * inch, CONTENT_W, PAGE_H - 1.6 * inch, id="c", leftPadding=0,
                            rightPadding=0)
        self.addPageTemplates([PageTemplate("cover", [cover_frame], onPage=GuideDoc.cover_bg),
                               PageTemplate("content", [frame], onPage=GuideDoc.chrome)])
        self._h1_count = 0

    def _allSatisfied(self):
        # The TOC already needs multiple passes. Reuse its stable pagination.
        previous = getattr(self, "page_total", 0)
        self.page_total = self.page
        return super()._allSatisfied() and previous == self.page_total

    @staticmethod
    def cover_bg(c, doc):
        c.saveState()
        x = MARGIN
        if getattr(doc, "logo", None):
            x += doc.logo(c, MARGIN, PAGE_H - 90, 34) + 12
        c.setFillColor(TEAL)
        c.setFont("Sans-Bold", 9)
        c.drawString(x, PAGE_H - 70, getattr(doc, "eyebrow", "SITE AUTOMATION"))
        y = PAGE_H - 86
        for text, name, size, leading in ((doc.cover_title, "Sans-Bold", 29, 34),
                                           (" ".join(doc.cover_lines), "Sans", 13, 19)):
            para = Paragraph(escape(text), style("cover", fontName=name, fontSize=size, leading=leading))
            _, height = para.wrap(PAGE_W - MARGIN - x, PAGE_H)
            y -= height
            para.drawOn(c, x, y)
            y -= 10
        c.setStrokeColor(LINE)
        c.line(MARGIN, 55, PAGE_W - MARGIN, 55)
        c.setFont("Sans", 9)
        c.setFillColor(MUTED)
        c.drawString(MARGIN, 39, doc.version_text + "   ·   Issued " + DATE)
        if doc.cover_note:
            size = 7.5 * min(1, CONTENT_W / pdfmetrics.stringWidth(doc.cover_note, "Sans", 7.5))
            c.setFont("Sans", size)
            c.drawString(MARGIN, 24, doc.cover_note)
        c.restoreState()

    @staticmethod
    def chrome(c, doc):
        c.saveState()
        y = PAGE_H - 38
        x = MARGIN
        if getattr(doc, "logo", None):
            x += doc.logo(c, x, y - 4, 17) + 7
        c.setFillColor(MUTED)
        c.setFont("Sans", 8)
        title = re.sub(r"^Site Automation\s*-\s*", "", doc.header_title)
        c.drawString(x, y, "Site Automation   ·   " + title)
        c.setStrokeColor(LINE)
        c.setLineWidth(0.55)
        for rule in (y - 7, 42):
            c.line(MARGIN, rule, PAGE_W - MARGIN, rule)
        c.drawString(MARGIN, 30, doc.cover_title + "   ·   " + doc.version_text)
        c.setFillColor(TEAL)
        c.drawRightString(PAGE_W - MARGIN, 30, "%d / %d" % (doc.page, getattr(doc, "page_total", doc.page)))
        c.restoreState()

    def afterFlowable(self, flowable):
        if isinstance(flowable, Paragraph) and flowable.style.name in ("h1", "h2"):
            level = 0 if flowable.style.name == "h1" else 1
            text = flowable.getPlainText()
            key = "k%d" % id(flowable)
            self.canv.bookmarkPage(key)
            self.canv.addOutlineEntry(text, key, level=level, closed=level > 0)
            if level == 0 or getattr(flowable, "_toc", False):
                self.notify("TOCEntry", (level, text, self.page, key))


def H1(text):
    return Paragraph(escape(text), ST["h1"])


def H2(text, toc=False):
    p = Paragraph(escape(text), ST["h2"])
    p._toc = toc
    return p


def H3(text):
    return Paragraph(escape(text), ST["h3"])


def section(title, first):
    """H1 (keepWithNext) followed by its first block(s)."""
    return [CondPageBreak(2.2 * inch), H1(title)] + (first if isinstance(first, list) else [first])


