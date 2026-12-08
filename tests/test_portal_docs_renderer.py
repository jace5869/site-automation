#!/usr/bin/env python3
"""Exercise the documentation reader against its shipped Markdown and PDF catalog."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "roles/site_portal_stack/files"))
from portal_docs import Catalog, Renderer, breakable


class DocsRendererTests(unittest.TestCase):
    def setUp(self):
        self.renderer = Renderer("/ops/", {"SETUP.md": "setup"}, {"Reference.pdf"})

    def render(self, markdown):
        return self.renderer.blocks(markdown.splitlines())

    def test_escape_and_links(self):
        html = self.render('<script>alert(1)</script> [bad](JaVaScRiPt:alert) [bad](data:text/html,x) '
                           '[relative](./SETUP.md#before) [file](../guides/Reference.pdf) '
                           '[remote](https://example.org/a?x=1&y=2) [heading](#local)')
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html.replace("<wbr>", ""))
        self.assertNotIn("<script", html)
        self.assertNotIn("JaVaScRiPt", html)
        self.assertNotIn("data:text", html)
        for link in ("/ops/docs/setup#before", "/ops/docs/pdf/Reference.pdf",
                     "https://example.org/a?x=1&amp;y=2", "#local"):
            self.assertIn('href="%s"' % link, html)
        self.assertNotIn("href", self.renderer.inline(r"[bad](https:\\example.org/x)"))

    def test_block_structure_and_ids(self):
        html = self.render("# Guide\n\n## Set up\n\n> **Bring** a *copy*.\n> Here is the list.\n\n"
                           "1. Parent\n   - Child\n2. Next\n\n### Set up\n\n"
                           "```html\n<script>a_b();</script>\n```\n\n"
                           "| Name | Guide |\n| --- | :---: |\n| `one_two` | [Start](SETUP.md) |")
        self.assertIn("<blockquote><p><strong>Bring</strong> a <em>copy</em>.", html)
        self.assertRegex(" ".join(html.split()), r"<ol> <li><p>Parent</p> <ul> <li><p>Child</p></li> </ul></li>")
        self.assertIn('<h2 id="set-up">Set up</h2>', html)
        self.assertIn('<h3 id="set-up-1">Set up</h3>', html)
        self.assertIn('<pre><code>&lt;script&gt;a_b();&lt;/script&gt;</code></pre>', html)
        self.assertIn('<th scope="col">Name</th>', html)
        self.assertIn('<td data-label="Name"><code>one_<wbr>two</code></td>', html)
        self.assertEqual(["set-up", "set-up-1"], [h["id"] for h in self.renderer.headings])

    def test_breaks_at_separators(self):
        self.assertEqual("vmware_<wbr>esxi_<wbr>ssh_<wbr>inbox", breakable("vmware_esxi_ssh_inbox"))
        self.assertEqual("configuration", breakable("configuration"))
        self.assertEqual("a/<wbr>b.<wbr>c-<wbr>d", breakable("a/b.c-d"))
        self.assertEqual("&lt;tag&gt;", breakable("<tag>"))


class DocsCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = Catalog(ROOT / "docs", ROOT / "guides")

    def test_index_completeness(self):
        entries = self.catalog.entries
        files = {path.name for path in (ROOT / "docs").glob("*.md")}
        self.assertEqual({path.name for path in (ROOT / "guides").glob("*.pdf")}, self.catalog.pdf_names)
        self.assertEqual(files, {e["file"] for e in entries.values()})
        self.assertEqual({"Getting started", "VMware", "NetApp", "Portal", "Reports",
                          "Security/STIG", "ServiceNow", "AAP", "Reference"},
                         {e["area"] for e in entries.values()})
        for entry in entries.values():
            self.assertTrue(all(entry[k] for k in ("slug", "file", "title", "area", "lead")))
            self.assertNotIn("\n", entry["lead"])
            if "pdf" in entry:
                self.assertTrue(self.catalog.pdf_path(entry["pdf"]).is_file())

    def test_pdf_allowlist(self):
        name = next(iter(self.catalog.pdf_names))
        for bad in (".", "../guides/" + name, "sub/" + name, "/guides/" + name,
                    "%2e%2e%2f" + name, "Unlisted.pdf", "..\\" + name):
            self.assertIsNone(self.catalog.pdf_path(bad))

    def test_search_heading_targets(self):
        rows = self.catalog.search
        self.assertEqual(set(self.catalog.entries), {row["slug"] for row in rows})
        for slug in ("start-here", "netapp", "site-portal"):
            html, headings = self.catalog.read(slug)
            row = next(r for r in rows if r["slug"] == slug)
            self.assertEqual([h["id"] for h in headings], [s["id"] for s in row["sections"] if s["id"]])
            self.assertTrue(any(s["text"] for s in row["sections"]))
            for heading in headings:
                self.assertIn('id="%s"' % heading["id"], html)


if __name__ == "__main__":
    unittest.main()
