"""Server-rendered documentation reader inside the portal shell."""
from html import escape
from urllib.parse import quote

from portal_docs import breakable

AREAS = ("Getting started", "VMware", "NetApp", "Portal", "Reports",
         "Security/STIG", "ServiceNow", "AAP", "Reference")


def page_head(base):
    static = escape(base + "static/")
    return ('<link rel="stylesheet" href="%sdocs.css">'
            '<script defer src="%sdocs.js"></script>') % (static, static)


def page_body(base, entries, entry, article_html, headings, version):
    docs = escape(base + "docs/")
    entries = list(entries)
    groups = []
    for area in AREAS:
        links = []
        for doc in entries:
            if doc["area"] == area:
                current = ' aria-current="page"' if doc["slug"] == entry["slug"] else ""
                links.append('<a href="%s%s"%s>%s</a>' %
                             (docs, quote(doc["slug"], safe=""), current, breakable(doc["title"])))
        groups.append('<details%s><summary>%s</summary>%s</details>' %
                      (" open" if area == entry["area"] else "", escape(area), "".join(links)))

    toc = "".join('<a class="doc-level-%d" href="#%s">%s</a>' %
                  (h["level"], quote(h["id"]), breakable(h["title"]))
                  for h in headings if h["level"] in (2, 3))
    download = ('<a class="doc-download" download href="%spdf/%s">↓ Download PDF</a>' %
                (docs, quote(entry["pdf"], safe=""))) if entry.get("pdf") else ""
    related = "".join('<a download href="%spdf/%s">%s (PDF)</a>' %
                      (docs, quote(name, safe=""), escape(name[:-4].replace("-", " ")))
                      for name in entry.get("related_pdfs", []))
    if related:
        related = '<nav class="doc-related" aria-label="Related PDF guides">%s</nav>' % related
    return (
        '<header class="docs-mast"><p>Site portal <span aria-hidden="true">/</span> Docs</p>'
        '<h1>Documentation</h1></header>'
        '<div class="docs-layout"><nav class="docs-menu" aria-label="Documentation library">'
        '<form id="docs-search" role="search" data-base="%s"><label for="docs-query">Search docs</label>'
        '<input type="search" id="docs-query" placeholder="Search docs" autocomplete="off"></form>'
        '<div id="docs-results" hidden></div><div id="docs-groups">%s</div></nav>'
        '%s<article class="docs-reader"><header><p class="doc-area">%s</p><h2>%s</h2>'
        '<p class="doc-lead">%s</p><div class="doc-byline"><span>docs/%s · v%s</span>%s</div></header>'
        '%s<div class="docs-text">%s</div></article></div>'
        % (docs, "".join(groups),
           '<nav class="docs-toc" aria-label="On this page"><strong>On this page</strong>%s</nav>' % toc if toc else "",
           escape(entry["area"]), breakable(entry["title"]), breakable(entry["lead"]), breakable(entry["file"]),
           escape(str(version)), download, related, article_html))
