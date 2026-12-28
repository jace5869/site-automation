#!/usr/bin/env python3
"""Check the VI monitoring SOP against the page, release notes and PDF renderer, offline."""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDE = "docs/VI_MONITORING_SOP.md"
CHAPTERS = ["1. What things are", "2. How to operate", "3. Change record"]


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def match(pattern, text, what):
    found = re.search(pattern, text, re.M | re.S)
    if not found:
        raise ValueError("cannot find " + what)
    return found[1]


def chapter(sop, number):
    title = CHAPTERS[number - 1]
    return match(r"^## " + re.escape(title) + r"\n(.*?)(?=^## |\Z)", sop, title)


def shape(sop):
    if re.findall(r"^##[ \t]+(.+)$", sop, re.M) != CHAPTERS:
        yield "SOP must have exactly these chapters in order: " + ", ".join(CHAPTERS)
    # Keep retired topics out even if brought back as subheadings.
    allowed = {"# SOP: monitoring VMware and NetApp", "### Every working day", "### Once a week",
               "### Pins", "### Sources", "### Hidden and ignored", "### Data looks old or Not read"}
    for heading in re.findall(r"^ *#{1,6}[ \t]+.+$", sop, re.M):
        if heading not in allowed and heading not in ["## " + t for t in CHAPTERS]:
            yield "unexpected SOP heading: " + heading
    # Count words and numbers, including table cells, but not rules or Markdown punctuation.
    count = sum(bool(re.search(r"\w", word)) for word in sop.replace("|", " ").split())
    if count > 900:
        yield "SOP has %d words (maximum 900)" % count


def table_names(text, header):
    rows = match(r"^" + re.escape(header) + r"\n\|[-: |]+\|\n((?:\|[^\n]+\|(?:\n|\Z))+)", text, header)
    names = set()
    for row in rows.splitlines():
        cells = [c.strip() for c in row.strip("|").split("|")]
        if len(cells) == 3 and all(cells):
            names.add(cells[0].replace("**", ""))
    return names


def page_parts(js, sop):
    def body(name):
        return match(r"^  function " + name + r"\(.*?\) \{(.*?)^  \}", js, name)

    # Check the labels at mount and after a refresh. An ID without a label must fail too.
    ids = re.findall(r'"([^"]+)"', match(r"var TABS = .*?:\s*\[([^]]+)\]", js, "tab IDs"))
    initial = match(r"var lbl = \{(.*?)\}\[t\]", body("mountShell"), "tab labels")
    refreshed = match(r"var defs = \{(.*?)\n    \};", body("renderHeaderState"), "tab counts")
    tabs = dict(re.findall(r'(\w+):\s*"([^"]+)"', initial))
    labels = dict(re.findall(r'(\w+):\s*\{\s*label:\s*"([^"]+)"', refreshed))
    for key in sorted(set(ids) | tabs.keys() | labels.keys()):
        if key not in ids or tabs.get(key) != labels.get(key) or key not in tabs:
            yield "inconsistent tab labels for %s (%s / %s)" % (key, tabs.get(key), labels.get(key))

    gauge_list = body("gaugeList")
    gauges = re.findall(r"""\b(?:share|fullest|nothing)\(\s*["'][^"']+["'],\s*["']([^"']+)["']""", gauge_list)
    gauges += re.findall(r"""\blabel:\s*["']([^"']+)["']""", gauge_list)
    states = re.findall(r"""word:\s*["']([^"']+)["']""", match(r"var SEV = \{(.*?)^  \};", js, "states"))
    toggle = match(r'text: on \? ("[^"]+" : "[^"]+")', body("objPinBtn"), "Pin control")
    pinned, pin = re.findall(r'"([^"]+)"', toggle)
    # Some sections have only an accessible name. Others put an icon or Guide tag before the title.
    overview = "\n".join(body(f) for f in ("renderOverview", "pinnedSection", "guideCard", "verdictLine", "gaugeStrip"))
    headings = re.findall(r'el\("(?:h2|h3|summary)", [^,]+, \[?(?:pinIcon\(\), |el\(.*?\]\), )?"([^"]+)"', overview)
    sections = re.findall(r'el\("section", [^\n]*?\s*"aria-label": "([^"]+)"', overview)
    sections = [s for s in sections if not any(h.startswith(s + ",") for h in headings)]
    strips = re.findall(r'\["\w+",\s*"([^"]+)"\]', body("gaugeStrip"))

    # Require the actual table entries, so an old mention in the change record cannot pass.
    reference = chapter(sop, 1)
    parts = table_names(reference, "| Part | What it shows | What a click does |")
    gauge_rows = table_names(reference, "| Gauge | Green means | Look when |")
    meanings = table_names(reference, "| State | Means | Do |")
    titles = headings + sections + [s for s in strips if s not in tabs.values()]
    for kind, names, rows in (("tab", tabs.values(), parts), ("gauge", gauges, gauge_rows),
                              ("state", states, meanings), ("heading", titles, parts)):
        if not names:
            yield "no %s names parsed from vi-netapp.js" % kind
        for name in sorted(set(names)):
            if name not in rows:
                yield "missing %s in SOP: %s" % (kind, name)
    # The other way round: a gauge or state row that the page no longer has is a dead row.
    for kind, names, rows in (("gauge", gauges, gauge_rows), ("state", states, meanings)):
        for name in sorted(set(rows) - set(names)):
            yield "SOP names a %s the page no longer has: %s" % (kind, name)
    # The TV view's pin limit is a number the SOP states.
    limit = int(match(r"\bwallPins\((\d+)\)", js, "TV view pin limit"))
    words = "zero one two three four five six seven eight nine ten eleven twelve".split()
    said = [str(limit)] + words[limit:limit + 1]
    if not any("up to %s pins" % w in reference for w in said):
        yield "SOP does not state the TV view limit of %d pins" % limit
    pins = match(r"^### Pins\n(.*?)(?=^### |\Z)", chapter(sop, 2), "Pins")
    for name in (pin, pinned):
        if "**" + name + "**" not in pins:
            yield "missing control in SOP: " + name
    # 1.199.0: Hide / Ignore controls and meanings checked against vi-netapp.js.
    for part_name in ("Hidden and ignored", "Hide"):
        if part_name not in parts:
            yield "missing hide part in SOP: " + part_name
    hx_sheet = body("hxSheetRoute")
    hx_form = body("hxForm")
    hx_pop = body("hxOpenPop")
    hx_cmp = body("hxCompareTable")
    if '"Hidden and ignored"' not in hx_sheet or "E-mail reports still list these objects." not in hx_cmp:
        yield "expected Hidden and ignored sheet/email notice not found in vi-netapp.js"
    for label in ("Hide", "Ignore", "Bring it back if it turns critical"):
        if '"' + label + '"' not in hx_form:
            yield "expected hide control %s not found in hxForm" % label
    for label in ("Unpin and hide", "Bring back"):
        if '"' + label + '"' not in hx_pop:
            yield "expected hide control %s not found in hxOpenPop" % label
    hide_sec = match(r"^### Hidden and ignored\n(.*?)(?=^### |\Z)", chapter(sop, 2), "Hidden and ignored")
    for term_txt in ("**Hide**", "**Ignore**", "**Bring it back if it turns critical**", "**Unpin and hide**", "**Bring back**"):
        if term_txt not in hide_sec:
            yield "missing hide control in SOP: " + term_txt
    if "e-mail reports still list these objects" not in hide_sec.lower():
        yield "SOP must state that e-mail reports still list hidden/ignored objects"


def version(v):
    return tuple(map(int, v.split(".")))


def change_record(changelog, sop):
    releases = re.findall(r"^## (\d+\.\d+\.\d+)\b(.*?)(?=^## |\Z)", changelog, re.M | re.S)
    known = {v for v, _ in releases}
    required = {v for v, section in releases if version(v) >= (1, 189, 0) and "VI & NetApp" in section}
    record = chapter(sop, 3).replace("**", "").replace("`", "")
    rows = re.findall(r"^\|\s*(\d+\.\d+\.\d+)\s*\|", record, re.M)
    if not required or not rows:
        yield "no VI & NetApp releases or change record rows found"
    for v in sorted(required.difference(rows), key=version):
        yield "missing change record row for " + v
    for v in sorted(set(rows) - known, key=version):
        yield "change record version absent from CHANGELOG.md: " + v
    if rows != sorted(set(rows), key=version, reverse=True):
        yield "change record versions must be unique and newest first"


def pdf_headings(sop):
    builder = read("docs/pdf/build_vi_sop.py")
    if ('GUIDE = "' + GUIDE + '"' not in builder or "import build_ops_guide as g" not in builder
            or not re.search(r'text = open\(.*GUIDE.*\)\.read\(\)\s+title, body = text.split', builder)
            or "g.render(block, title)" not in builder or "story.append(" not in builder
            or ".multiBuild(story)" not in builder):
        yield "check that build_vi_sop.py renders the whole SOP"
        return

    # Run the real Markdown loop with stand-ins for layout. No ReportLab, fonts or PDF output.
    path = "docs/pdf/build_ops_guide.py"
    tree = ast.parse(read(path), filename=path)
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("inline", "render")]
    env = dict(re=re, section=lambda *a: [], PageBreak=lambda: None, md_table=lambda rows: None,
               space=lambda n: None, P=lambda text: None, Paragraph=lambda *a, **kw: None,
               md=str, ST=[""], LIST_ST=[0] * 3, H2=lambda title, **kw: title, H3=lambda title: title)
    exec(compile(tree, path, "exec"), env)
    title, body = sop.split("\n", 1)
    breaks = match(r're.split\(r"([^"]+)", body\)', builder, "SOP page breaks")
    pages = re.split(breaks, body)
    if len(pages) > 3 or "".join(pages) != body:
        yield "check the SOP page breaks for lost text or more than three pages"
    story = [item for block in pages for item in env["render"](block, title)]
    for title in re.findall(r"^#{2,3} (.+)$", sop, re.M):
        if title not in story:
            yield "PDF renderer dropped SOP heading: " + title


def main():
    sop = read(GUIDE)
    js = read("roles/site_portal_stack/files/static/vi-netapp.js")
    failures = []
    for check, args in ((shape, (sop,)), (page_parts, (js, sop)), (change_record, (read("CHANGELOG.md"), sop)),
                        (pdf_headings, (sop,))):
        try:
            failures.extend(check(*args))
        except ValueError as exc:
            failures.append(str(exc))
    for msg in failures:
        print("FAIL:", msg)
    if not failures:
        print("ok: VI page parts, SOP change record and PDF headings")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
