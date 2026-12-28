#!/usr/bin/env python3
"""Exercise the actual Admin HTML and assets in Chromium, using in-process portal responses."""
import html
import json
import os
import re
import shutil
import subprocess
import unittest

import test_page_access_1680 as support

BROWSER = os.environ.get("CHROME_BIN") or shutil.which("google-chrome") or shutil.which("chromium")
CHECK = """
const find = selector => document.querySelector(selector);
const report = {};
try {
  document.getElementById('theme-' + THEME).click();
  report.width = window.innerWidth;
  report.theme = document.documentElement.dataset.theme;
  report.rows = document.querySelectorAll('#pa-rows article').length;
  report.cats = [...document.querySelectorAll('#pa-rows .category')].map(e => e.textContent.trim());
  report.wallNote = find('[data-page-id="wall"] .page-note')?.textContent.trim() || '';
  report.chips = find('[data-page-id="zta"] .chip').textContent === "Not set - today's access" &&
    find('[data-page-id="ops"] .chip').textContent === "Applied";
  report.seed = find('#pa-rows').innerText.includes('Reviewers · from settings');
  const personFromRows = () => find('[data-page-id="zta"] [data-level="Edit"] [data-kind=person]');
  personFromRows().click();
  report.dialog = find('#pa-picker').open;
  const entry = find('#pa-entry');
  entry.value = 'Alex Rivera';
  entry.dispatchEvent(new Event('input'));
  await new Promise(resolve => setTimeout(resolve, 400));
  const picks = document.querySelectorAll('#pa-matches button');
  report.search = picks.length === 1 && picks[0].textContent === 'Alex Rivera · arivera · RIVERA.ALEX.M.1234567890';
  picks[0].click();
  find('#pa-add').click();
  report.picked = find('[data-page-id="zta"] .tokens .person').textContent === 'RIVERA.ALEX.M.1234567890 ×';
  personFromRows().click();
  entry.value = 'PAGE.READER';
  entry.dispatchEvent(new Event('input'));
  find('#pa-add').click();
  report.inherited = find('[data-page-id="zta"]').innerText.includes('Includes grants from Edit');
  find('#pa-save').click();
  report.confirm = find('#pa-confirm').open &&
    find('#pa-changes').textContent.includes('Applies now: only these people and portal admins');
  find('#pa-submit').addEventListener('submit', event => {
    event.preventDefault();
    report.form = Object.fromEntries(new FormData(event.target));
  });
  find('#pa-commit').click();
  find('#pa-confirm').close();
  report.overflow = [document.documentElement, ...document.body.querySelectorAll('*')]
    .filter(e => e.clientWidth && getComputedStyle(e).display !== 'inline' && e.scrollWidth > e.clientWidth + 1)
    .map(e => [e.tagName, e.className, e.clientWidth, e.scrollWidth]);
  report.checked = find('#pa-results').innerText.includes('portal admin');
} catch (error) {
  report.error = String(error);
}
const output = document.createElement('pre');
output.id = 'browser-result';
output.textContent = JSON.stringify(report);
document.body.append(output);
"""


@unittest.skipUnless(BROWSER, "Chromium required")
class PageAccessBrowser(unittest.TestCase):
    def test_editor(self):
        harness = support.PageAccess()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        harness.cfg.page_access_enforce = False
        harness.seed_pages({"ops": {"View": {"person": [support.PERSON], "group": []}}})
        harness.cfg.page_seeds = {"demands": {"View": ["Reviewers"]}}
        status, page, _ = harness.http("/admin?tab=page-access")
        self.assertEqual(status, 200)
        grants = json.loads(harness.http("/api/admin/page-access?q=" + support.ADMIN)[1])
        # Serve assets and both directory replies offline.
        page = page.replace('/portal/static/banner.css', 'data:text/css,')
        page = page.replace('/portal/static/', support.STATIC.as_uri() + '/')
        directory = dict(results=[dict(target_type="group", cn="Reviewers"),
                                  dict(target_type="person", name="Alex Rivera", sam="arivera", cn="RIVERA.ALEX.M.1234567890")])
        replies = """window.fetch = async url => new Response(JSON.stringify(
          String(url).endsWith("api/admin/ad-search?q=Alex%%20Rivera") ? %s :
          String(url).includes("api/admin/page-access") ? %s : {}));""" % (json.dumps(directory), json.dumps(grants))
        page = page.replace('<head>', '<head><script>' + replies + '</script>')
        for width in (1280, 800):
            for theme in ("light", "dark"):
                with self.subTest(width=width, theme=theme):
                    driver = 'addEventListener("load", () => setTimeout(async () => {' + CHECK.replace("THEME", json.dumps(theme)) + '}, 600));'
                    source = harness.root / ("editor-%s-%s.html" % (width, theme))
                    source.write_text(page.replace("</body>", "<script>" + driver + "</script></body>"))
                    run = subprocess.run([BROWSER, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                                          "--disable-background-networking", "--dump-dom",
                                          "--virtual-time-budget=2000", "--window-size=%d,900" % width,
                                          "--user-data-dir=" + str(harness.root / "profile"), source.as_uri()],
                                         capture_output=True, timeout=30)
                    self.assertEqual(run.returncode, 0, run.stderr.decode(errors="replace")[-1200:])
                    match = re.search(r'<pre id="browser-result">([^<]*)</pre>', run.stdout.decode())
                    self.assertIsNotNone(match, "Chromium did not complete the editor exercise")
                    result = json.loads(html.unescape(match[1]))
                    self.assertNotIn("error", result)
                    self.assertEqual((result["width"], result["theme"], result["rows"]), (width, theme, 10))  # Network map retired in 1.174.0; Ticket insights added in 1.181.0
                    self.assertEqual(result["cats"], ["Operations7 pages", "Zero Trust & Demands2 pages", "Data rights1 right"])
                    self.assertIn("No page of its own:", result["wallNote"])
                    for key in ("chips", "seed", "dialog", "search", "picked", "inherited", "confirm", "checked"):
                        self.assertTrue(result[key], key)
                    self.assertEqual(result["overflow"], [])
        code, body, _ = harness.http("/admin", form=result["form"], csrf=False)
        self.assertEqual(code, 400)
        self.assertIn("Use the Access tab", body)
        self.assertFalse(harness.cfg.page_allowed("RIVERA.ALEX.M.1234567890", "zta", "Edit"))
        self.assertFalse(harness.cfg.page_allowed("PAGE.READER", "zta", "Edit"))


if __name__ == "__main__":
    unittest.main()
