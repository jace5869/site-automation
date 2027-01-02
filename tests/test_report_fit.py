"""1.21.0: every report page fits its window - no table scrolls sideways at 1280, 1366, 1440 and 1920 px and no page scrolls at
390 px (a phone; a table there may scroll inside its card) - in the atlas and brief looks, light and dark (the ops look,
1.69.0: at 1280 and 800 px - OpsFit). Each report's
document as its unit tests or its e2e run make it (tests/fixtures/report_fit, refreshed by tests/report_fit_docs.py), and
again with long values: names 22 characters longer, numbers wider. A table that does not fit first takes the script's
steps (f1 to f4: wrapping); one that scrolls before its last step fails here (after it: no word broken, fx - listed). At every width no date, time, IP address, number, heading word, word of up
to 12 characters, word of a short-value cell or a chip, or chip of up to 12 characters is split over two lines (a Range around each: more than one line box is a split). Many pages per browser
start: each width is one page of frames, the report pages in them at that width. And fit() is quick on a big table:
opening or closing a section that changes no table's width refits nothing.
  python tests/test_report_fit.py           (skips without google-chrome or chromium)"""
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(REPO, "tests", "fixtures", "report_fit")
WIDE = (1280, 1366, 1440, 1920)
PHONE = 390
BATCH = 40                       # report pages per browser start (each twice: light and dark)
BATCH_WALL = int(os.environ.get("FIT_BATCH_WALL") or 150)   # seconds for a batch (a few here; CI ten times that at most) ...
PAGE_WALL = 60                   # ... and, past it, for each of its pages alone

ID = re.compile(r'^(?=.*(\d|_|\.[a-z]))(?=.*[A-Za-z])[A-Za-z][\w.\-]{3,40}$')    # vc01, esx01.example.mil, ds_prod (not N-1)
NUM = re.compile(r'^(\d{2,})((?:\.\d+)?)$')


def _longer_word(t):
    lead = re.match(r'^[(\[{"\']*', t).group(0)
    trail = re.search(r'[)\]},;:"\'%]*$', t).group(0)
    core = t[len(lead):len(t) - len(trail)] if trail else t[len(lead):]
    if ID.match(core):
        core = core.replace('.', '-prod-east-rack12-0042.', 1) if '.' in core else core + '-prod-east-rack12-0042'
    elif NUM.match(core) and '%' not in trail:
        m = NUM.match(core)
        core = '{:,}'.format(int(m.group(1)) + 12000) + m.group(2)
    return lead + core + trail


def longer(v):
    """A cell with long values: a name 22 characters longer (vc01 -> vc01-prod-east-rack12-0042), a number of two or
    more digits wider (30 -> 12,030); percentages, prose and booleans as they are."""
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, int):
        return v * 1000 + 7 if abs(v) >= 10 else v
    if isinstance(v, float):
        return round(v * 1000 + 0.5, 2) if abs(v) >= 10 else v
    if isinstance(v, str):
        return v if '\n' in v or len(v) > 160 else ' '.join(_longer_word(t) for t in v.split(' '))
    if isinstance(v, list):
        return [longer(x) for x in v]
    return v


def long_doc(doc):
    return dict(doc, sections=[dict(s, rows=[longer(r) for r in s["rows"]]) if s.get("rows") else s
                               for s in doc["sections"]])


def render(look, doc):
    import jinja2
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(os.path.join(REPO, "roles", "site_email", "templates")),
                             autoescape=False)
    sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
    import site_filters as sf
    env.filters.update(report_sparkline=sf.report_sparkline, report_runway_bar=sf.report_runway_bar, report_hidden_columns=sf.report_hidden_columns,   # 1.57.0: the runway board
                       cause_overall_view=sf.cause_overall_view,
                       safe_link=sf.safe_link, report_tidy=sf.report_tidy, report_head=sf.report_head, safe_ref=sf.safe_ref, safe_site_url=sf.safe_site_url, safe_data=sf.safe_data)
    return env.get_template("report_%s.html.j2" % look).render(
        _report=doc, _email_footer="AAP job 9", _page_logo_cid="", _page_runs=[],
        report_email_header_text="Site automation report")


# in each frame, after the page's own script ran (sections open, a resize - its fit): the page wider than the frame,
# and each table whose box scrolls sideways (its section's title, how much)
HARNESS = r"""<!doctype html><html><body><pre id="out"></pre><script>
var W=%(w)d,P=%(pages)s,R={},n=0;
function measure(d){var de=d.documentElement,r={page:Math.max(0,de.scrollWidth-de.clientWidth),inner:[],last:[]};
  [].forEach.call(d.querySelectorAll('table'),function(t){if(!t.offsetParent)return;var a=t.parentElement;
    while(a&&a!==d.body){var o=getComputedStyle(a).overflowX;if(o==='auto'||o==='scroll'||o==='hidden')break;a=a.parentElement}
    if(a&&a!==d.body&&a.scrollWidth>a.clientWidth+1){var h=t.closest('details');h=h&&h.querySelector('h2');
      if(t.classList.contains('f4'))r.inner.push('(with f4) ');
      (t.classList.contains('fx')?r.last:r.inner).push((h?h.childNodes[0].textContent.trim():'?')+' +'+(a.scrollWidth-a.clientWidth))}});
  r.split=splits(d);r.torn=torn(d);return r}
// a phone's card: each cell is its label and ONE value - a value in pieces (its text beside a span) is torn apart
function torn(d){var out=[];[].forEach.call(d.querySelectorAll('td'),function(td){if(!td.offsetParent||getComputedStyle(td).display!=='grid')return;
  var n=[].filter.call(td.childNodes,function(c){return c.nodeType===1||(c.nodeType===3&&c.nodeValue.trim())}).length;
  if(n>1)out.push((td.getAttribute('data-l')||'?')+': '+td.textContent.trim().slice(0,40))});return out}
// a date, a time or an IP address in a cell, and a chip of up to 12 characters: on more than one line is a split
// (a word of its own: a date inside a file name - localhost_log.2026-11-11.txt, user@192.0.2.9, host:1688 - is part of that name)
// a number (16,210  6338  59%%  12,050.0) too: never broken inside its digits
var TOK=/(?<![\w.@\-:\/\\])(\d{4}-\d\d-\d\d(T[\d:.]+Z?)?|\d\d?\/\d\d?\/\d{4}|\d\d?:\d\d(:\d\d)?|(\d{1,3}\.){3}\d{1,3}(\/\d+|:\d+)?|\d[\d,.]*\d%%?)(?![\w@\-])/g;
function lines(rg){var tops=[];[].forEach.call(rg.getClientRects(),function(b){if(b.width<1)return;
  if(!tops.some(function(t){return Math.abs(t-b.top)<3}))tops.push(b.top)});return tops.length}
function splits(d){var out=[];
  [].forEach.call(d.querySelectorAll('td'),function(td){if(!td.offsetParent)return;
    var it=d.createTreeWalker(td,NodeFilter.SHOW_TEXT),n;
    while((n=it.nextNode())){var m,v=n.nodeValue;TOK.lastIndex=0;
      while((m=TOK.exec(v))){var rg=d.createRange();rg.setStart(n,m.index);rg.setEnd(n,m.index+m[0].length);
        if(lines(rg)>1)out.push(m[0])}}});
  // a word of up to 12 characters (not a path's or a command's), and any word of a short-value cell (k-nw) or a chip:
  // no run of its letters and digits on two lines
  [].forEach.call(d.querySelectorAll('td'),function(td){if(!td.offsetParent||td.matches('.k-path,.lk'))return;
    // a short value or a chip is whole at the wide widths; on a phone a value wider than its card breaks inside it
    var it=d.createTreeWalker(td,NodeFilter.SHOW_TEXT),n,short=td.matches('.k-nw,.nw')&&W!==%(phone)d;
    while((n=it.nextNode())){var v=n.nodeValue,m,re=/\S+/g,whole=short||(W!==%(phone)d&&!!(n.parentNode.closest&&n.parentNode.closest('.chip')));
      while((m=re.exec(v))){if(m[0].length>12&&!whole)continue;var q=/[A-Za-z0-9]{2,}/g,k;
        while((k=q.exec(m[0]))){var rg=d.createRange();rg.setStart(n,m.index+k.index);rg.setEnd(n,m.index+k.index+k[0].length);
          if(lines(rg)>1)out.push('word '+m[0])}}}});
  // a heading's words: each on one line
  [].forEach.call(d.querySelectorAll('th button'),function(b){if(!b.offsetParent)return;var x=b.firstChild;if(!x||x.nodeType!==3)return;
    var re=/\S+/g,m;while((m=re.exec(x.nodeValue))){var rg=d.createRange();rg.setStart(x,m.index);rg.setEnd(x,m.index+m[0].length);
      if(lines(rg)>1)out.push('heading '+m[0])}});
  [].forEach.call(d.querySelectorAll('td .chip'),function(c){if(!c.offsetParent)return;var x=c.lastElementChild;
    if(!x||x.textContent.length>12)return;var rg=d.createRange();rg.selectNodeContents(x);if(lines(rg)>1)out.push('chip '+x.textContent)});
  return out}
P.forEach(function(p){['light','dark'].forEach(function(s){var f=document.createElement('iframe');
  f.style.cssText='width:'+W+'px;height:900px;border:0;display:block';
  f.onload=function(){var d=f.contentDocument;d.documentElement.setAttribute('data-theme',s);
    [].forEach.call(d.querySelectorAll('details'),function(x){if(!x.classList.contains('cols'))x.open=true});
    f.contentWindow.dispatchEvent(new Event('resize'));
    setTimeout(function(){R[p+' '+s]=measure(d);f.remove();if(++n===P.length*2)document.getElementById('out').textContent=JSON.stringify(R)},600)};
  f.src=p;document.body.appendChild(f)})});
</script></body></html>"""


def _browser():
    for b in ("google-chrome", "chromium", "chromium-browser"):
        if shutil.which(b):
            return shutil.which(b)
    return None


def _run(browser, h, width, wall):
    """One browser start on a harness page: its result ({} when it gave none), or None when it ran past wall seconds
    (the browser and its helpers are stopped: a group of their own)."""
    import html as htmllib
    prof = tempfile.mkdtemp()
    try:
        r = subprocess.Popen([browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--user-data-dir=" + prof,
                              "--allow-file-access-from-files", "--window-size=%d,900" % (width + 40),
                              "--virtual-time-budget=120000", "--dump-dom", "file://" + h],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            stdout, stderr = r.communicate(timeout=wall)
        except subprocess.TimeoutExpired:
            os.killpg(r.pid, signal.SIGKILL)
            r.communicate()
            return None, ""
    finally:
        shutil.rmtree(prof, ignore_errors=True)
    m = re.search(r'<pre id="out">(.*?)</pre>', stdout, re.S)
    return (json.loads(htmllib.unescape(m.group(1))) if m and m.group(1) else {}), stderr[-600:]


def measure(browser, folder, pages, width):
    """{page name + ' light'|' dark': {page: px, inner: [title +px]}} for these pages at this width. Each batch's pages,
    width and seconds are printed. A batch past BATCH_WALL seconds runs again a page at a time, each with PAGE_WALL: a
    page that hangs alone is named (its script, in that browser - a user's could too); when every page alone is quick,
    the batch was the runner's browser, and their results count (1.24.0d: CI's one 600 s wall named nothing)."""
    out = {}
    for i in range(0, len(pages), BATCH):
        part = pages[i:i + BATCH]
        h = os.path.join(folder, "fit-%d-%d.html" % (width, i))
        with open(h, "w") as f:
            f.write(HARNESS % {"w": width, "pages": json.dumps(part), "phone": PHONE})
        t = time.time()
        got, err = _run(browser, h, width, BATCH_WALL)
        print("  fit %d px: pages %d-%d (%s .. %s) %.1f s%s" % (width, i + 1, i + len(part), part[0], part[-1], time.time() - t,
                                                             "" if got is not None else " - past %d s" % BATCH_WALL), file=sys.stderr)
        if got is None:
            got, slow = {}, []
            for p in part:
                hp = os.path.join(folder, "fit-%d-%s" % (width, p))
                with open(hp, "w") as f:
                    f.write(HARNESS % {"w": width, "pages": json.dumps([p]), "phone": PHONE})
                t = time.time()
                one, err = _run(browser, hp, width, PAGE_WALL)
                print("    %s alone: %.1f s%s" % (p, time.time() - t, "" if one is not None else " - HANGS"), file=sys.stderr)
                if one is None:
                    slow.append(p)
                elif not one:
                    raise AssertionError("no result at %d px (page %s): %s" % (width, p, err))
                else:
                    got.update(one)
            if slow:
                raise AssertionError("at %d px these pages gave no result in %d s each, alone: %s" % (width, PAGE_WALL, ", ".join(slow)))
            print("    every page alone gave its result: the batch's browser stalled, not a page", file=sys.stderr)
        elif not got:
            raise AssertionError("no result at %d px (pages %s...): %s" % (width, part[:2], err))
        out.update(got)
    return out


class Fit(unittest.TestCase):
    def test_expanded_stig_failure_card_fits(self):
        browser = _browser()
        if not browser:
            self.skipTest("no headless browser here")
        sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
        from server_view_filters import stig_recheck_server_view
        from test_report_web import rw

        why = "Evaluate-STIG was not run: its answer files could not be read (check_stig_evaluate_answers)"
        doc = {"title": "STIG recheck", "status": "warning", "sections": [stig_recheck_server_view([{
            "host": "app01", "benchmark": "RHEL_8_STIG", "why": why,
            "findings": [{"id": "stig:not-scanned", "summary": "the STIG recheck did not run: " + why}],
        }])]}
        # Exercise wrapping even when a label has no natural break points.
        sub = doc["sections"][0]["servers"][0]["subs"][0]
        sub["items"].append(dict(sub["items"][0], meta="stig:" + "long" * 60))
        sub["count"] = len(sub["items"])
        expand = "    d.querySelector('.srv-tbl .xb').click();\n"
        checks = """
  var t=d.querySelector('.srv-tbl'), wrap=t.parentElement;
  var cards=d.querySelectorAll('.srv-sub .srv-finding');
  r.stigFailures=[];
  function fits(name,el){
    if(el.scrollWidth>el.clientWidth+1)
      r.stigFailures.push(name+'.scrollWidth '+el.scrollWidth+' > clientWidth '+el.clientWidth+' + 1');
  }
  if(cards.length!==2)r.stigFailures.push('cards.length '+cards.length+' != 2');
  fits('wrap',wrap);
  cards.forEach(function(card,i){
    var name='card['+i+']', right=card.getBoundingClientRect().right, edge=wrap.getBoundingClientRect().right;
    fits(name,card);
    if(right>edge+1)r.stigFailures.push(name+'.right '+right+' > wrap.right '+edge+' + 1');
    var meta=card.querySelector('.srv-fmeta'), range=d.createRange();
    if(!meta||!meta.offsetWidth){r.stigFailures.push(name+(meta?' meta.offsetWidth 0':' missing meta (0 found)'));return}
    fits(name+' meta',meta);
    range.selectNodeContents(meta);
    var textRight=range.getBoundingClientRect().right;
    if(textRight>right)r.stigFailures.push(name+' meta text.right '+textRight+' > card.right '+right);
  });
"""
        harness = HARNESS.replace("    f.contentWindow.dispatchEvent", expand + "    f.contentWindow.dispatchEvent")
        harness = harness.replace("  r.split=splits", checks + "  r.split=splits")
        with tempfile.TemporaryDirectory() as folder:
            shutil.copyfile(os.path.join(REPO, "roles", "site_email", "templates", "site_report.js"),
                            os.path.join(folder, "site-report.js"))
            pages = []
            for look in ("atlas", "brief", "ops"):
                name = look + "-stig.html"
                html, css_name, css = rw.review_page_assets(render(look, doc), name)
                with open(os.path.join(folder, css_name), "w") as output:
                    output.write(css)
                with open(os.path.join(folder, name), "w") as output:
                    output.write(html)
                pages.append(name)
                # Wider glyphs can push the row's Share button past the wrapper even when both cards fit.
                # Each look has its own width: this is the spacing at which its button stuck out before the label could wrap.
                gap = {"atlas": "1", "brief": "1.5", "ops": "2"}[look]
                wide = "<style>table.srv-tbl *{font-family:monospace!important;letter-spacing:%spx!important}</style>" % gap
                name = look + "-stig-wide.html"
                with open(os.path.join(folder, name), "w") as output:
                    output.write(html.replace("</head>", wide + "</head>"))
                pages.append(name)
            path = os.path.join(folder, "fit.html")
            for width in (1280, 800):
                with open(path, "w") as output:
                    output.write(harness % {"w": width, "pages": json.dumps(pages), "phone": PHONE})
                results, err = _run(browser, path, width, PAGE_WALL)
                self.assertTrue(results, err)
                self.assertEqual(set(results), {name + " " + theme for name in pages for theme in ("light", "dark")})
                for name, result in results.items():
                    self.assertEqual(result["page"], 0, (name, width, result))
                    self.assertEqual(result["stigFailures"], [], (name, width, result))

    def test_temperature_atlas_markup(self):
        sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
        import ontap_filters as of
        probe = dict(value=56, units="C", name="CPU", state="ok", warn_high=50, crit_high=55, node="n1")
        data = {"sensors": {"records": [probe, dict(probe, value=20, node="n2")]}}
        doc = of.ontap_report({"clusters": [{"address": "cluster1", "reachable": True, "data": data}]})["report"]
        html = render("atlas", doc).split("<table data-temperature", 1)[1].split("</details>", 1)[0]
        self.assertIn('class="pt-fold tg-ok"', html)
        self.assertIn('class="tg-bar"', html)
        self.assertIn('class="lw" x=', html)
        self.assertIn('class="lc" x=', html)
        self.assertIn('102%', html)
        self.assertIn('class="chip s-critical', html)

    def test_temperature_and_hosts_fit(self):
        browser = _browser()
        if not browser:
            self.skipTest("no headless browser here")
        sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
        import vmware_health_filters as hf
        from test_report_web import rw
        host = dict(name="esx01.corp.example.mil", cluster="cluster1", datacenter="SITEA", connection="connected",
                    power="poweredOn", status="green", uptime_days=123, version="8.0.3", build="12345678",
                    cpu_mhz=100, cpu_used_mhz=54, mem_mb=100, mem_used_mb=42,
                    temp_sensors=[dict(name="CPU temperature", celsius=80, state="yellow")])
        page = hf.vm_health_report({"hosts": [host, dict(host, name="esx02.corp.example.mil", connection="notResponding")]})
        page["sections"] = [s for s in page["sections"] if s["title"] in ("Hosts", "Temperature")]
        with tempfile.TemporaryDirectory() as folder:
            shutil.copyfile(os.path.join(REPO, "roles", "site_email", "templates", "site_report.js"),
                            os.path.join(folder, "site-report.js"))
            html, css_name, css = rw.review_page_assets(render("atlas", page), "review.html")
            self.assertIn('class="tg-gb"', html)
            for name, content in ((css_name, css), ("review.html", html)):
                with open(os.path.join(folder, name), "w") as output:
                    output.write(content)
            results = measure(browser, folder, ["review.html"], 800)
            self.assertEqual(len(results), 2)
            for result in results.values():
                self.assertEqual(result, dict(page=0, inner=[], last=[], split=[], torn=[]))

    def test_outage_review_issue_rows_fit(self):
        browser = _browser()
        if not browser:
            self.skipTest("no headless browser here")
        from test_outage_timeline import WATCH, director_outage, ot
        events, tickets, opts = director_outage()
        page = ot.outage_timeline_doc(WATCH, ot.outage_timeline(events, tickets, opts), True, True)
        with tempfile.TemporaryDirectory() as folder:
            pages = []
            from test_report_web import rw
            shutil.copyfile(os.path.join(REPO, "roles", "site_email", "templates", "site_report.js"),
                            os.path.join(folder, "site-report.js"))
            for look in ("atlas", "brief", "ops"):
                html, css_name, css = rw.review_page_assets(render(look, page), "review.html")
                with open(os.path.join(folder, css_name), "w") as output:
                    output.write(css)
                for view in ("out", "all"):
                    name = "%s-%s-outage.html" % (look, view)
                    selected = html
                    if view == "all":
                        selected = selected.replace('id="tlv-out" class="ibk-r" checked', 'id="tlv-out" class="ibk-r"')
                        selected = selected.replace('id="tlv-all" class="ibk-r"', 'id="tlv-all" class="ibk-r" checked')
                    with open(os.path.join(folder, name), "w") as output:
                        output.write(selected)
                    pages.append(name)
            for width in (1280, 800):
                results = measure(browser, folder, pages, width)
                self.assertEqual(set(results), {name + " " + theme for name in pages for theme in ("light", "dark")})
                for name, result in results.items():
                    self.assertEqual(result["page"], 0, (name, width, result))

    def test_every_report_fits(self):
        b = _browser()
        if not b:
            self.skipTest("no headless browser here")
        docs = sorted(glob.glob(os.path.join(DOCS, "*.json")))
        self.assertGreater(len(docs), 50, "the reports' documents (tests/report_fit_docs.py)")
        bad, last = [], {}
        with tempfile.TemporaryDirectory() as d:
            pages = []
            for f in docs:
                name = os.path.basename(f)[:-5]
                with open(f) as fh:
                    doc = json.load(fh)
                for look in ("atlas", "brief"):
                    for kind, dd in (("", doc), ("-long", long_doc(doc))):
                        p = "%s-%s%s.html" % (look, name, kind)
                        with open(os.path.join(d, p), "w") as o:
                            o.write(render(look, dd))
                        pages.append(p)
            for w in WIDE + (PHONE,):
                for k, r in sorted(measure(b, d, pages, w).items()):
                    if r["page"]:
                        bad.append("%s at %d px: the page scrolls sideways (+%d px)" % (k, w, r["page"]))
                    if w != PHONE and r["inner"]:
                        bad.append("%s at %d px: a table scrolls sideways: %s" % (k, w, "; ".join(r["inner"])))
                    if r["split"]:
                        bad.append("%s at %d px: split over two lines: %s" % (k, w, ", ".join(r["split"][:6])))
                    if r["torn"]:
                        bad.append("%s at %d px: a value in pieces on the phone's card: %s" % (k, w, "; ".join(r["torn"][:4])))
                    if w != PHONE and r["last"]:
                        last.setdefault(k.rsplit(" ", 1)[0].replace("-long.html", ".html"), set()).add(
                            "%d px: %s" % (w, "; ".join(x.rsplit(" +", 1)[0] for x in r["last"])))
        self.assertEqual(bad, [], "\n".join(bad[:40]) + ("\n... %d in all" % len(bad) if len(bad) > 40 else ""))
        for k in sorted(last):          # only after every step: a table that cannot fit with its values whole
            print("  scrolls inside its card: %s - %s" % (k, ", ".join(sorted(last[k]))), file=sys.stderr)
        print("ok: %d report pages (%d documents, atlas and brief, as tested and with long values) fit at %s px and %d px, "
              "light and dark" % (len(pages), len(docs), "/".join(map(str, WIDE)), PHONE), file=sys.stderr)


class OpsFit(unittest.TestCase):
    """1.69.0: the ops look (report_web_theme: ops) - every report's document, as tested and with long values, at 1280 and
    800 px, light and dark: the page never scrolls sideways, no table scrolls before its last fit step, no date, number,
    short word or chip split over two lines. Its cards side by side at 1280 px (2 or 3 to a row), one at 800 px; no phone
    layout of its own (the atlas look's tables there)."""
    WIDTHS = (1280, 800)

    def test_every_report_fits_in_ops(self):
        b = _browser()
        if not b:
            self.skipTest("no headless browser here")
        docs = sorted(glob.glob(os.path.join(DOCS, "*.json")))
        bad, last = [], {}
        with tempfile.TemporaryDirectory() as d:
            pages = []
            for f in docs:
                name = os.path.basename(f)[:-5]
                with open(f) as fh:
                    doc = json.load(fh)
                for kind, dd in (("", doc), ("-long", long_doc(doc))):
                    p = "ops-%s%s.html" % (name, kind)
                    with open(os.path.join(d, p), "w") as o:
                        o.write(render("ops", dd))
                    pages.append(p)
            for w in self.WIDTHS:
                for k, r in sorted(measure(b, d, pages, w).items()):
                    if r["page"]:
                        bad.append("%s at %d px: the page scrolls sideways (+%d px)" % (k, w, r["page"]))
                    if r["inner"]:
                        bad.append("%s at %d px: a table scrolls sideways: %s" % (k, w, "; ".join(r["inner"])))
                    if r["split"]:
                        bad.append("%s at %d px: split over two lines: %s" % (k, w, ", ".join(r["split"][:6])))
                    if r["last"]:
                        last.setdefault(k.rsplit(" ", 1)[0].replace("-long.html", ".html"), set()).add(
                            "%d px: %s" % (w, "; ".join(x.rsplit(" +", 1)[0] for x in r["last"])))
        self.assertEqual(bad, [], "\n".join(bad[:40]) + ("\n... %d in all" % len(bad) if len(bad) > 40 else ""))
        for k in sorted(last):
            print("  scrolls inside its card: %s - %s" % (k, ", ".join(sorted(last[k]))), file=sys.stderr)
        print("ok: %d ops pages (%d documents, as tested and with long values) fit at %s px, light and dark"
              % (len(pages), len(docs), "/".join(map(str, self.WIDTHS))), file=sys.stderr)


class EmailTiles(unittest.TestCase):
    def _env(self):
        import importlib
        import jinja2
        sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
        env = jinja2.Environment(loader=jinja2.FileSystemLoader(os.path.join(REPO, "roles", "site_email", "templates")), autoescape=False)
        for f in glob.glob(os.path.join(REPO, "plugins", "filter", "*.py")):
            try:
                env.filters.update(importlib.import_module(os.path.basename(f)[:-3]).FilterModule().filters())
            except Exception:                    # noqa: BLE001 - a filter file this test does not need
                pass
        return env

    def _render(self, env, doc):
        return env.get_template("report.html.j2").render(_report=doc, _email_footer="AAP job 9",
                                                         report_email_header_text="Site automation report")

    def test_tiles_in_rows_of_four(self):
        """1.30.0 (test 1.44.0): the standard email look puts four or more tiles four to a row in even columns, a short
        last row kept by empty cells; fewer than four are one row. Every report, no setting (summary_per_row, 1.31.0b,
        is gone)."""
        env = self._env()
        doc = json.load(open(os.path.join(DOCS, "vm_rightsize_doc.json")))
        self.assertGreater(len(doc["summary"]), 4, "the right-sizing document has more than 4 tiles")
        for n in (1, 3, 4, 5, 8, len(doc["summary"])):
            html = self._render(env, dict(doc, summary=(doc["summary"] * 3)[:n]))
            tiles = html.count('<div style="font-size:22px')
            self.assertEqual(tiles, n)
            if n < 4:
                self.assertNotIn('width="25%"', html, n)
                continue
            cells = re.findall(r'<td width="25%" style="padding:0 8px 8px 0;', html)
            self.assertEqual(len(cells), -(-n // 4) * 4, n)              # whole rows of 4: the last one padded
            self.assertEqual(html.count('<td width="25%" style="padding:0 8px 8px 0;"></td>'), (-n) % 4, n)
            self.assertNotIn("summary_per_row", html)
        self.assertNotIn("summary_per_row", doc)

    def test_tiles_never_scroll_sideways(self):
        """1.31.0b: the right-sizing report's 10 tiles once widened the email (+58 px at 1280): no sideways scroll at
        1280 or 800."""
        b = _browser()
        if not b:
            self.skipTest("no headless browser here")
        env = self._env()
        with tempfile.TemporaryDirectory() as d:
            pages = []
            for f in [os.path.join(DOCS, "vm_rightsize_doc.json")]:
                doc = json.load(open(f))
                p = "mail-" + os.path.basename(f)[:-5] + ".html"
                with open(os.path.join(d, p), "w") as o:
                    o.write(self._render(env, doc))
                pages.append(p)
            for w in (1280, 800):
                for k, r in sorted(measure(b, d, pages, w).items()):
                    self.assertEqual(r["page"], 0, "%s at %d px: the email scrolls sideways (+%d px)" % (k, w, r["page"]))


# the emails of the glass look that still scroll at 1280 px: tables of 9 to 16 columns wider than glass's 900 px frame
# even with every long word wrapped (1.45.0, left for a glass change of its own). The test fails when one fits too.
EMAIL_KNOWN = set()                     # 1.46.0: the six glass emails of 1.45.0 fit (a wide table tighter, or stacked)
EMAIL_LOOKS = {"standard": "report.html.j2", "command": "report_command.html.j2", "portal": "report_portal.html.j2",
               "glass": "report_glass.html.j2"}


class EmailFit(unittest.TestCase):
    def test_every_email_fits_at_1280_and_800(self):
        """1.45.0: every report's email, in each email look (standard, command, portal, glass), with its values as tested
        and long, never scrolls sideways at 1280 px, light and dark. Fit tests only the website's looks (atlas, brief)
        and EmailTiles only the right-sizing email: a Checklist import email 227 px too wide (a 10-column table of long
        collection, STIG and host names) passed both. EMAIL_KNOWN: those that do not fit yet. 1.55.0: at 800 px too
        (380 of 1376 scrolled on int-9: wide tables, long words; see test_a_wide_table_stacks_in_every_look)."""
        b = _browser()
        if not b:
            self.skipTest("no headless browser here")
        env = EmailTiles()._env()
        docs = sorted(glob.glob(os.path.join(DOCS, "*.json")))
        self.assertGreater(len(docs), 50, "the reports' documents (tests/report_fit_docs.py)")
        with tempfile.TemporaryDirectory() as d:
            pages = []
            for f in docs:
                with open(f) as fh:
                    doc = json.load(fh)
                for kind, dd in (("", doc), ("-long", long_doc(doc))):
                    for look, tpl in sorted(EMAIL_LOOKS.items()):
                        p = "%s-%s%s.html" % (look, os.path.basename(f)[:-5], kind)
                        with open(os.path.join(d, p), "w") as o:
                            o.write(env.get_template(tpl).render(_report=dd, _email_footer="AAP job 9",
                                                                 report_email_header_text="Site automation report"))
                        pages.append(p)
            got = dict(((w, k), r) for w in (1280, 800) for k, r in measure(b, d, pages, w).items())
        wide = dict((k, r["page"]) for k, r in got.items() if r["page"])
        bad = ["%s at %d px: the email scrolls sideways (+%d px)" % (k, w, px) for (w, k), px in sorted(wide.items())
               if k.rsplit(" ", 1)[0].replace("-long.html", "").replace(".html", "") not in EMAIL_KNOWN]
        self.assertEqual(bad, [], "\n".join(bad[:40]))
        fits = sorted(k for k in EMAIL_KNOWN if not any(x.startswith(k + ".html") or x.startswith(k + "-long.html") for _, x in wide))
        self.assertEqual(fits, [], "these emails fit now - take them out of EMAIL_KNOWN")
        print("ok: %d emails (%d documents, 4 looks, as tested and long) fit at 1280 and 800 px, light and dark; %d known not to"
              % (len(pages), len(docs), len(EMAIL_KNOWN)), file=sys.stderr)

    def test_a_wide_table_stacks_in_every_look(self):
        """1.55.0 (glass 1.46.0): a table of 9 columns or more carries a stack class and a hidden, unselectable label in
        each cell (shown below 861 px; mso-hide for classic Outlook), an empty cell hidden there; 11 or more a tighter
        padding. Under 9 columns a word of 25 characters or more makes the table long (broken below 861 px); in glass
        7 or 8 columns too (snug headings). The rules come only with such a table: a report of narrow tables and short
        words is the email it was, with no style block in standard, command and portal."""
        env = EmailTiles()._env()

        def sec(n, word="v"):
            return {"title": "%d columns %s" % (n, word[:4]), "columns": ["Col %d" % i for i in range(n)],
                    "rows": [[word + str(i) if i != 2 else "" for i in range(n)]]}
        long_word = "vsphere-management-cluster-east.example.mil"
        doc = {"title": "Stack test", "status": "ok", "summary": [],
               "sections": [sec(6), sec(6, long_word), sec(8), sec(9), sec(11)]}
        narrow = {"title": "Narrow", "status": "ok", "summary": [], "sections": [sec(4), sec(6)]}
        marks = {"glass": ("g-stack", "g-head", "g-none", "g-lab", "g-long"), "other": ("sa-stack", "sa-head", "sa-none", "sa-lab", "sa-long")}
        pads = {"standard": ("5px 8px", "5px 5px"), "command": ("5px 8px", "5px 5px"), "portal": ("7px 12px 7px 0", "7px 8px 7px 0"),
                "glass": ("9px 12px", "9px 7px")}
        for look, tpl in EMAIL_LOOKS.items():
            stack, head, none, lab, long_ = marks["glass" if look == "glass" else "other"]
            h = env.get_template(tpl).render(_report=doc, _email_footer="AAP job 9", report_email_header_text="x")
            parts = re.split(r"\b(?:6|8|9|11) columns ", h)
            six, six_long, eight, nine, eleven = parts[1:6]
            for part in (six, six_long, eight):
                self.assertNotIn(stack, part, look)
                self.assertNotIn(lab, part, look)
                self.assertIn("padding:%s;" % pads[look][0], part, look)
            self.assertNotIn(long_, six, look)
            self.assertIn('class="%s"' % long_, six_long, look)
            self.assertEqual('class="%s"' % long_ in eight, look == "glass", look)
            for part, pad in ((nine, pads[look][0]), (eleven, pads[look][1])):
                self.assertIn('class="%s"' % stack, part, look)
                self.assertIn('<tr class="%s">' % head, part, look)
                self.assertIn('<td class="%s"' % none, part, look)
                self.assertIn("padding:%s;" % pad, part, look)
                self.assertIn('<span class="%s" style="display:none;mso-hide:all;' % lab, part, look)
            self.assertIn("@media (max-width:860px)", h, look)
            self.assertIn("user-select:none", h, look)
            o = env.get_template(tpl).render(_report=narrow, _email_footer="AAP job 9", report_email_header_text="x")
            for m in ("sa-", "g-long", 'class="g-stack"', 'class="g-lab"'):
                self.assertNotIn(m, o, look)
            if look != "glass":
                self.assertNotIn("<style", o, look)

    def test_a_stacked_cell_copies_its_value(self):
        """1.55.0: below 861 px a stacked cell shows its column's label; the label is not selectable, so a cell copied
        out of a stacked table is its value alone, byte for byte (each look, at 800 and 1280 px). In glass a table with a
        word of 25 characters or more stacks at every width (g-wst), so it fits the 900 px card. No soft hyphen,
        zero-width character or <wbr> in the email; the long name whole in a span with a class and no style of its own,
        so classic Outlook (which ignores the class's rules) shows it as it is."""
        b = _browser()
        if not b:
            self.skipTest("no headless browser here")
        env = EmailTiles()._env()
        values = ["app01.vsphere-management.example.mil", "2026-11-12 06:00", "192.0.2.10", "svc_x", "SITEA", "C:\\Temp\\a b.log",
                  "ok", "16,384 GB", "/var/lib/site-automation"]
        doc = {"title": "Copy test", "status": "ok", "summary": [],
               "sections": [{"title": "Nine", "columns": ["Column %d" % i for i in range(9)], "rows": [values]}]}
        probe = ('<script>addEventListener("load",function(){var s=getSelection(),r=document.createRange(),o=[];'
                 '[].forEach.call(document.querySelectorAll("td"),function(td){var l=td.querySelector(":scope>.sa-lab,:scope>.g-lab");if(!l)return;'
                 'o.push([getComputedStyle(l).display]);r.selectNodeContents(td);s.removeAllRanges();'
                 's.addRange(r);o[o.length-1].push(s.toString())});var p=document.createElement("pre");p.id="out";'
                 'p.textContent=JSON.stringify(o);document.body.appendChild(p)})</script></body>')
        with tempfile.TemporaryDirectory() as d:
            for look, tpl in EMAIL_LOOKS.items():
                h = env.get_template(tpl).render(_report=doc, _email_footer="AAP job 9", report_email_header_text="x")
                self.assertFalse(re.search("[\u00ad\u200b-\u200d\u2060\ufeff]|<wbr", h), look)
                if look == "glass":
                    self.assertIn('<span class="g-brk">%s</span>' % values[0], h)
                    self.assertIn('class="g-stack g-wst"', h)
                page = os.path.join(d, look + ".html")
                with open(page, "w", encoding="utf-8") as f:
                    f.write(h.replace("</body>", probe))
                for w, shown in ((760, "inline"), (1240, "inline" if look == "glass" else "none")):   # 800 and 1280 px
                    got, err = _run(b, page, w, 60)
                    self.assertEqual([g[0] for g in got or []], [shown] * 9, (look, w, err))
                    self.assertEqual([g[1].strip().encode("utf-8") for g in got], [v.encode("utf-8") for v in values], (look, w))

    def test_a_long_word_wraps_in_a_cell(self):
        """1.45.0: report_cell_html - a token of 21 characters or more takes a <wbr> after each _ . / \\ - and comma;
        shorter words, dates and times as they are; every value escaped."""
        sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
        import site_filters as sf
        self.assertEqual(sf.report_cell_html("VMware_vSphere_8_Management_Clusters"),
                         "VMware_<wbr>vSphere_<wbr>8_<wbr>Management_<wbr>Clusters")
        self.assertEqual(sf.report_cell_html("app01.vsphere-management.example.mil"),
                         "app01.<wbr>vsphere-<wbr>management.<wbr>example.<wbr>mil")
        for v in ("2026-11-12T06:00:00Z", "VRPE-8X-000001", "rhel01.example.mil", "short words stay", "192.0.2.10"):
            self.assertEqual(sf.report_cell_html(v), v)
        self.assertEqual(sf.report_cell_html("<b> & a_very_long_name_with_parts"), "&lt;b&gt; &amp; a_<wbr>very_<wbr>long_<wbr>name_<wbr>with_<wbr>parts")
        self.assertEqual((sf.report_cell_html(None), sf.report_cell_html(12)), ("", "12"))

    def test_a_long_name_copies_back_byte_for_byte(self):
        """1.45.0: the wrap points are <wbr> tags, never a character, and only in a section marked "wrap" (the checklist
        import's tables): a long host name, path or collection copied out of a rendered email (each look) is the name
        byte for byte; the email holds no zero-width or soft-hyphen character; the plain-text part and the workbook's rows
        are the values as they are; a section not marked has no <wbr>."""
        sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
        import site_filters as sf
        names = ["app01.vsphere-management.example.mil", "VMware_vSphere_8_Management_Clusters_East",
                 "C:\\Program Files\\Site_Agent\\collector-service.exe", "/var/lib/site-automation/reports/stig_ckl.json",
                 "svc_x@yoursite.mil,svc_y@yoursite.mil"]
        doc = {"title": "Copy test", "status": "warning", "summary": [{"label": "Hosts", "value": 1}],
               "sections": [{"title": "Long names", "status": "warning", "columns": ["Name", "Status"],
                             "rows": [[n, "warning"] for n in names], "row_status": ["warning"] * len(names), "wrap": True}]}
        hidden = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u00ad]")
        text = sf.report_text(doc)
        self.assertFalse(hidden.search(text) or "<wbr" in text, "the plain-text part")
        for n in names:
            self.assertIn(n, text)
        self.assertEqual([r[0] for r in sf.report_xlsx_sheets(doc)[0]["rows"]], names)
        env = EmailTiles()._env()
        b = _browser()
        probe = ('<script>addEventListener("load",function(){var s=getSelection(),r=document.createRange(),o=[];'
                 '[].forEach.call(document.querySelectorAll("td"),function(td){r.selectNodeContents(td);s.removeAllRanges();s.addRange(r);'
                 'o.push(s.toString())});var p=document.createElement("pre");p.id="out";p.textContent=JSON.stringify(o);'
                 'document.body.appendChild(p)})</script></body>')
        with tempfile.TemporaryDirectory() as d:
            for look, tpl in EMAIL_LOOKS.items():
                h = env.get_template(tpl).render(_report=doc, _email_footer="AAP job 9", report_email_header_text="Site automation report")
                self.assertIn("<wbr>", h, look)
                self.assertFalse(hidden.search(h), look)
                plain = dict(doc, sections=[dict(doc["sections"][0], wrap=False)])
                self.assertNotIn("<wbr>", env.get_template(tpl).render(_report=plain, _email_footer="AAP job 9",
                                                                       report_email_header_text="Site automation report"), look)
                if not b:
                    continue
                page = os.path.join(d, look + ".html")
                with open(page, "w", encoding="utf-8") as f:
                    f.write(h.replace("</body>", probe))
                got, err = _run(b, page, 1280, 60)
                cells = [c.strip() for c in got or []]
                for n in names:
                    self.assertIn(n.encode("utf-8"), [c.encode("utf-8") for c in cells], (look, n, err))

# a big table's page in a frame: once it is loaded (its script ran), timed at once, synchronously: a section closed (the
# page's toggle handler: fit) and the rows' height changed (every table fitted again)
TIMING = r"""<!doctype html><html><body><pre id="out"></pre><script>
var f=document.createElement('iframe');f.style.cssText='width:1280px;height:900px;border:0';
f.onload=function(){var d=f.contentDocument,w=f.contentWindow,secs=d.querySelectorAll('details.sec'),small=secs[secs.length-1];
  var big=d.querySelector('.tw table'),t0=w.performance.now();
  small.open=false;small.dispatchEvent(new Event('toggle'));void d.body.offsetHeight;var t1=w.performance.now();
  var c=d.querySelector('#density-compact');c.checked=true;c.dispatchEvent(new Event('change',{bubbles:true}));void d.body.offsetHeight;
  var t2=w.performance.now();
  document.getElementById('out').textContent=JSON.stringify({toggle:t1-t0,refit:t2-t1,steps:big.className,rows:big.tBodies[0].rows.length})};
f.src='%(page)s';document.body.appendChild(f);
</script></body></html>"""


class Quick(unittest.TestCase):
    def test_fit_is_quick_on_a_big_table(self):
        """2,000 rows of 14 columns at 1280 px: closing another section refits nothing (under 100 ms here; 300 ms
        allowed for a slow runner); the rows' height changed refits it (printed, for the record)."""
        b = _browser()
        if not b:
            self.skipTest("no headless browser here")
        cols = ["Cluster", "Datacenter", "Hosts", "CPU used", "Memory used", "Memory after host failure", "vCPU per core",
                "VMs on", "Average VM", "Memory growth", "Memory runway", "Room for more VMs", "Hosts recommended",
                "Last read"]
        rows = [["PROD-%04d (vc01 / DC1)" % i, "vc01 / DC1", "3 of 4", "25%%", "78%%", "117%%", 1.88, 30 + i,
                 "4.0 vCPU, 50.0 GB", "+120.0 GB / month", "80%% N-1 reached", "0 (memory)",
                 "1 now (memory 59%% on average then); 5 within 12 months", "2026-10-20 18:14"] for i in range(2000)]
        rows = [[c.replace("%%", "%") if isinstance(c, str) else c for c in r] for r in rows]
        doc = {"title": "Big", "status": "info", "sections": [
            {"title": "Clusters", "columns": cols, "rows": rows, "cell_status": [["", "", "warning"] + [""] * 11] * 2000},
            {"title": "Notes", "lines": ["one", "two"]}]}
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "big.html"), "w") as o:
                o.write(render("atlas", doc))
            h = os.path.join(d, "timing.html")
            with open(h, "w") as o:
                o.write(TIMING % {"page": "big.html"})
            with tempfile.TemporaryDirectory() as prof:
                r = subprocess.run([b, "--headless=new", "--disable-gpu", "--no-sandbox", "--user-data-dir=" + prof,
                                    "--allow-file-access-from-files", "--window-size=1320,900", "--dump-dom", "file://" + h],
                                   capture_output=True, text=True, timeout=300)
        m = re.search(r'<pre id="out">(.*?)</pre>', r.stdout, re.S)
        self.assertTrue(m and m.group(1), r.stderr[-600:])
        import html as htmllib
        t = json.loads(htmllib.unescape(m.group(1)))
        self.assertEqual(t["rows"], 2000)
        self.assertLess(t["toggle"], 300, t)
        print("ok: fit on 2,000 rows x 14 columns at 1280 px (%s): a section closed %.0f ms, every table again (rows' "
              "height) %.0f ms" % (t["steps"] or "no step", t["toggle"], t["refit"]), file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
