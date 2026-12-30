#!/usr/bin/env python3
"""Check the VI monitoring SOP against the page, release notes and PDF renderer, offline."""
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDE = "docs/VI_MONITORING_SOP.md"
CHAPTERS = [
    "1. The page at a glance",
    "2. How to check the page each day",
    "3. How to find and filter",
    "4. How to follow the storage chain both ways",
    "5. How to read a problem and decide",
    "6. Acknowledge, Hide, Ignore",
    "7. Where to expand a volume and clean up snapshots",
    "8. Right-sizing",
    "9. Pins",
    "10. Sources",
    "11. Wall screen, sharing, reports and Help",
    "12. When data looks old or shows Not read",
    "13. Reference tables",
    "14. Change record",
]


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


def body_without_change_record(sop):
    return match(r"^(.*?)(?=^## " + re.escape(CHAPTERS[-1]) + r"\n|\Z)", sop, "SOP body")


def shape(sop):
    if re.findall(r"^##[ \t]+(.+)$", sop, re.M) != CHAPTERS:
        yield "SOP must have exactly these chapters in order: " + ", ".join(CHAPTERS)
    # Count words and numbers, including table cells, but not rules, HTML comments, or Markdown punctuation.
    clean = re.sub(r"<!--.*?-->", " ", sop, flags=re.S)
    count = sum(bool(re.search(r"\w", word)) for word in clean.replace("|", " ").split())
    if count > 4000:
        yield "SOP has %d words (maximum 4000)" % count
    if not re.search(r"^### When things come back into view$", chapter(sop, 6), re.M):
        yield "missing return conditions in chapter 6"
    for word in ("find", "filter", "follow", "acknowledge", "hide", "ignore", "expand", "snapshot", "right-sizing"):
        found = [t for t in CHAPTERS if word in t.lower()]
        if not found:
            yield "SOP must have a chapter whose title includes %r" % word
        else:
            text = match(r"^## " + re.escape(found[0]) + r"\n(.*?)(?=^## |\Z)", sop, found[0])
            if len(re.findall(r"^1\.\s+", text, re.M)) < 1 or len(re.findall(r"^2\.\s+", text, re.M)) < 1:
                yield "SOP chapter %r must contain numbered steps" % found[0]
    # (c) Never start a sentence with "People with".
    if re.search(r"(?:^|[.!?]\s+|\|\s*|\n\s*)People with\b", sop, re.I):
        yield "SOP must not start a sentence with 'People with'"


def table_names(text, header):
    rows = match(r"^" + re.escape(header) + r"\n\|[-: |]+\|\n((?:\|[^\n]+\|(?:\n|\Z))+)", text, header)
    names = set()
    for row in rows.splitlines():
        cells = [c.strip() for c in row.strip("|").split("|")]
        if len(cells) >= 2 and all(cells):
            names.add(cells[0].replace("**", ""))
    return names


def extract_page_controls(js, src_js, portal_py):
    """Extract user-facing control labels directly from vi-netapp.js, vi-sources.js and site_portal.py."""
    def body(text, name):
        return match(r"^  function " + name + r"\(.*?\) \{(.*?)^  \}", text, name)

    controls = set()

    # Search box placeholder
    ph = match(r'placeholder:\s*"([^"]+)"', body(js, "createSearchBox"), "search placeholder")
    controls.add(ph.rstrip("\u2026").replace("\\u2026", "").strip())

    # Header buttons in mountShell
    ms = body(js, "mountShell")
    for lbl in re.findall(r'"(Guide on|Guide off|Help|TV view|More)"', ms):
        controls.add(lbl)

    # More menu items (label strings only, never toast messages)
    mi = body(js, "moreItems")
    for lbl in re.findall(r'label:\s*"([^"]+)"', mi):
        if lbl.startswith("Docs:"):
            continue
        controls.add(lbl.replace("\\u2026", "").strip())
    for lbl in re.findall(r'label:\s*[^,\n]*\?\s*"([^"]+)"\s*:\s*"([^"]+)"', mi):
        for x in lbl:
            controls.add(x)

    # Volume warnings CTA
    vw = body(js, "volWarnRow")
    if '"Show "' in vw:
        controls.add("Show all")
        controls.add("Show it")

    # NetApp filter bar & state chips
    fb = body(js, "filterBar")
    for lbl in re.findall(r'placeholder:\s*"([^"]+)"', fb):
        controls.add(lbl)
    for lbl in re.findall(r'\["",\s*"([^"]+)"\]', fb):
        controls.add(lbl)
    if '"Clear filters"' in fb:
        controls.add("Clear filters")
    vf_states = match(r"var VF_STATES = \[(.*?)\];", js, "VF_STATES")
    for lbl in re.findall(r'\["[^"]*",\s*"([^"]+)"\]', vf_states):
        controls.add(lbl)
    sc = body(js, "stateChips")
    for lbl in re.findall(r'\["[^"]+",\s*"([^"]+)"\]', sc):
        controls.add(lbl)
    for lbl in re.findall(r'el\("span",\s*null,\s*"([^"]+)"\)', sc):
        controls.add(lbl)
    if '"ignored"' in fb:
        controls.add("Ignored (grey)")

    # Grouping toolbar
    gb = body(js, "grpBar")
    for lbl in re.findall(r'\["[^"]+",\s*"([^"]+)",\s*"[^"]+"\]', gb):
        controls.add(lbl)
    for lbl in re.findall(r'el\("span",\s*"lb",\s*"([^"]+)"\)', gb):
        controls.add(lbl)
    for lbl in re.findall(r'"(Select to group|Edit groups\\u2026|Hide bar)"', gb):
        controls.add(lbl.replace("\\u2026", "").strip())

    # Problem details & actions
    cr = body(js, "causeRow")
    if '"Details"' in cr:
        controls.add("Details")
    dc = body(js, "detailCause")
    for lbl in ('"Next step"', '"What it hits"', '"Where it sits"'):
        if lbl in dc:
            controls.add(lbl.strip('"'))
    ab = body(js, "askActBtn")
    if '"Ask ACT about this"' in ab:
        controls.add("Ask ACT about this")
    sb = body(js, "shareButton")
    if '"Share to Teams"' in sb:
        controls.add("Share to Teams")
    fm = body(js, "feedbackMenu")
    for lbl in re.findall(r'label:\s*"([^"]+)"', fm):
        if lbl.startswith("Open "):
            controls.add(lbl)
        else:
            controls.add(lbl)
    if '"Feedback"' in fm:
        controls.add("Feedback")
    ff = body(js, "feedbackForm")
    if '"Send feedback"' in ff:
        controls.add("Send feedback")
    es = body(js, "ensureSheet")
    if '"Back"' in es:
        controls.add("Back")
    ar = body(js, "actionRow")
    for lbl in ('"Maintenance mode"', '"Unmanage / Re-manage"', '"NetApp snapshots"', '"SnapMirror page"'):
        if lbl in ar:
            controls.add(lbl.strip('"'))

    # Pins
    ps = body(js, "pinnedSection")
    for lbl in ('"Pinned"', '"Arrange"', '"Done"'):
        if lbl in ps:
            controls.add(lbl.strip('"'))
    ub = body(js, "unpinBtn")
    if '"Unpin"' in ub:
        controls.add("Unpin")
    tu = body(js, "toastUndo")
    if '"Undo"' in tu:
        controls.add("Undo")
    tb = body(js, "tickBar")
    if '"Clear ticks"' in tb:
        controls.add("Clear ticks")

    # Hide / ignore
    hf = body(js, "hxForm")
    for lbl in ('"Hide"', '"Ignore"', '"Why"', '"Until"', '"End date"', '"Bring it back if it turns critical"'):
        if lbl in hf:
            controls.add(lbl.strip('"'))
    hp = body(js, "hxOpenPop")
    for lbl in ('"Unpin and hide"', '"Bring back"', '"Save for the team"', '"Bring back only this one"'):
        if lbl in hp:
            controls.add(lbl.strip('"'))
    hs = body(js, "hxSheetRoute")
    for lbl in ('"Objects"', '"Rules"', '"History"', '"Hidden and ignored"'):
        if lbl in hs:
            controls.add(lbl.strip('"'))
    hr = body(js, "hxRulesTab")
    for lbl in ('"+ Add a rule"', '"Not this one"', '"Remove rule"'):
        if lbl in hr:
            controls.add(lbl.strip('"'))

    # Wall view
    rw = body(js, "renderWall")
    if '"Exit TV view"' in rw:
        controls.add("Exit TV view")

    # Sources panel (vi-sources.js)
    for lbl in ('"Sources"', '"+ Add a vCenter or NetApp"', '"Test"', '"Test again"', '"Remove\\u2026"', '"New login"', '"Read again"'):
        if lbl in src_js:
            controls.add(lbl.strip('"').replace("\\u2026", "").strip())
    for lbl in re.findall(r'filterBtn\("[^"]+",\s*"([A-Za-z ]+)"', src_js):
        controls.add(lbl.strip())

    # Report links from site_portal.py vi_report_links()
    vrl = match(r"^def vi_report_links\(.*?\n(.*?)(?=^def |\Z)", portal_py, "vi_report_links")
    for lbl in re.findall(r'"label":\s*"([^"]+)"', vrl):
        controls.add(lbl)

    return sorted(c for c in controls if c)


def page_parts(js, src_js, portal_py, sop):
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
    glance = chapter(sop, 1)
    ref = chapter(sop, 13)
    parts = table_names(glance, "| Part | What it shows | What a click does |")
    gauge_rows = table_names(ref, "| Gauge | Green means | Look when |")
    meanings = table_names(ref, "| State | Means | Do |")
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
    sop_body = body_without_change_record(sop)
    if not any("up to %s pins" % w in sop_body.lower() for w in said):
        yield "SOP does not state the TV view limit of %d pins" % limit
    pins = chapter(sop, 9)
    for name in (pin, pinned):
        if "**" + name + "**" not in pins:
            yield "missing control in SOP Pins chapter: " + name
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
    hide_sec = chapter(sop, 6)
    for term_txt in ("**Hide**", "**Ignore**", "**Bring it back if it turns critical**", "**Unpin and hide**", "**Bring back**"):
        if term_txt not in hide_sec:
            yield "missing hide control in SOP Hide chapter: " + term_txt
    if "e-mail reports still list these objects" not in hide_sec.lower():
        yield "SOP must state that e-mail reports still list hidden/ignored objects"

    # (a) Every user-facing control label extracted from the page scripts must appear in the SOP body.
    sop_low = sop_body.lower()
    for label in extract_page_controls(js, src_js, portal_py):
        if label.lower() not in sop_low:
            yield "missing page control in SOP: " + label


def guide_links(js):
    # Check all portal page sources as well as the index, even without a browser.
    files = ROOT / "roles/site_portal_stack/files"
    paths = [ROOT / "docs/portal_docs_index.yml", ROOT / "docs/SITE_PORTAL.md"]
    for pattern in ("*.py", "static/*.js", "static/*.html"):
        paths.extend(files.glob(pattern))
    for path in paths:
        if re.search(r"vi[ _-]for[ _-]begin\w*", path.read_text(encoding="utf-8"), re.I):
            yield "retired VI guide named in " + str(path.relative_to(ROOT))
    entries = json.loads(read("docs/portal_docs_index.yml"))
    sop = [e for e in entries if e.get("file") == "VI_MONITORING_SOP.md"]
    if len(sop) != 1 or sop[0].get("slug") != "vi-monitoring-sop" or not sop[0].get("pdf"):
        yield "Docs must index the VI monitoring SOP and its PDF"
        return
    help_body = match(r"^  function detailHelp\(.*?\) \{(.*?)^  \}", js, "Help")
    if re.findall(r'href: BASE \+ "([^"]+)"', help_body) != [
            "docs/" + sop[0]["slug"], "docs/pdf/" + sop[0]["pdf"]]:
        yield "Help must link to the SOP and its PDF"


def version(v):
    return tuple(map(int, v.split(".")))


def change_record(changelog, sop):
    releases = re.findall(r"^## (\d+\.\d+\.\d+)\b(.*?)(?=^## |\Z)", changelog, re.M | re.S)
    known = {v for v, _ in releases}
    required = {v for v, section in releases if version(v) >= (1, 189, 0) and "VI & NetApp" in section}
    record = chapter(sop, 14).replace("**", "").replace("`", "")
    rows = re.findall(r"^\|\s*(\d+\.\d+\.\d+)\s*\|", record, re.M)
    if not required or not rows:
        yield "no VI & NetApp releases or change record rows found"
    for v in sorted(required.difference(rows), key=version):
        yield "missing change record row for " + v
    sa_ver = match(r'^SA_VERSION\s*=\s*"(\d+\.\d+\.\d+)"', read("docs/pdf/actpdf.py"), "SA_VERSION")
    if sa_ver not in rows:
        yield "missing change record row for current version " + sa_ver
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

    # Every figure marker must have a matching def fig_NAME and PNG file.
    for fig in re.findall(r"<!--\s*figure:(\w+)\s*-->", sop):
        if not re.search(r"^def fig_" + re.escape(fig) + r"\(", builder, re.M):
            yield "build_vi_sop.py is missing def fig_%s()" % fig
        png = ROOT / "docs/pdf/img" / (fig + ".png")
        if not png.is_file():
            yield "missing SOP picture file: " + str(png.relative_to(ROOT))

    # Run the real Markdown loop with stand-ins for layout. No ReportLab, fonts or PDF output.
    path = "docs/pdf/build_ops_guide.py"
    tree = ast.parse(read(path), filename=path)
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("inline", "render")]
    figs = {name: (lambda: None) for name in re.findall(r"<!--\s*figure:(\w+)\s*-->", sop)}
    env = dict(re=re, section=lambda *a: [], PageBreak=lambda: None, md_table=lambda rows: None,
               space=lambda n: None, P=lambda text: None, Paragraph=lambda *a, **kw: None,
               FIGURES=figs, md=str, ST=[""], LIST_ST=[0] * 3,
               H2=lambda title, **kw: title, H3=lambda title: title)
    exec(compile(tree, path, "exec"), env)
    title, body = sop.split("\n", 1)
    breaks = match(r're.split\(r"([^"]+)", body\)', builder, "SOP page breaks")
    pages = re.split(breaks, body)
    if "".join(pages) != body:
        yield "check the SOP page breaks for lost text"
    story = [item for block in pages for item in env["render"](block, title)]
    for heading in re.findall(r"^#{2,3} (.+)$", sop, re.M):
        if heading not in story:
            yield "PDF renderer dropped SOP heading: " + heading


def main():
    sop = read(GUIDE)
    js = read("roles/site_portal_stack/files/static/vi-netapp.js")
    src_js = read("roles/site_portal_stack/files/static/vi-sources.js")
    portal_py = read("roles/site_portal_stack/files/site_portal.py")
    failures = []
    for check, args in (
        (shape, (sop,)),
        (guide_links, (js,)),
        (page_parts, (js, src_js, portal_py, sop)),
        (change_record, (read("CHANGELOG.md"), sop)),
        (pdf_headings, (sop,)),
    ):
        try:
            failures.extend(check(*args))
        except ValueError as exc:
            failures.append(str(exc))
    for msg in failures:
        print("FAIL:", msg)
    if not failures:
        print("ok: VI page parts, controls, SOP change record and PDF headings")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
