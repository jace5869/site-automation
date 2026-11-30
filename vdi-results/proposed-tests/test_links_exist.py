#!/usr/bin/env python3
"""Proposed regression test for T-1129j: every relative markdown link in docs/*.md and README.md
must point to a file that exists. Standalone - not added to tests/ by this task.

Same logic as the T-1129j check:
  - scan [text](target) links in docs/*.md and README.md
  - skip http://, https:// and mailto: targets, and bare #anchor links
  - strip any #anchor from the target (anchors are checked by T-1129g, not here)
  - resolve the target relative to the directory of the file that holds the link
  - URL-decode %20 and friends so an escaped space resolves
Run: python3 vdi-results/proposed-tests/test_links_exist.py   (from the repo root)
"""
import glob
import os
import re
import unittest
from urllib.parse import unquote

REPO = os.environ.get("SA_REPO") or os.getcwd()
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
SKIP_SCHEME = ("http://", "https://", "mailto:", "tel:", "sms:")


def files_to_scan():
    out = sorted(glob.glob(os.path.join(REPO, "docs", "*.md")))
    readme = os.path.join(REPO, "README.md")
    if os.path.isfile(readme):
        out.append(readme)
    return out


def broken_links():
    """[(path_relative_to_repo, line_number, target)] for every link whose file is missing."""
    bad = []
    for path in files_to_scan():
        with open(path, encoding="utf-8", errors="replace") as fh:
            for lineno, line in enumerate(fh, 1):
                for target in LINK.findall(line):
                    if target.startswith(SKIP_SCHEME) or target.startswith("#"):
                        continue
                    rel = unquote(target.split("#", 1)[0])
                    if not rel:
                        continue
                    if not os.path.exists(os.path.join(os.path.dirname(path), rel)):
                        bad.append((os.path.relpath(path, REPO).replace(os.sep, "/"), lineno, target))
    return bad


class LinksExistTest(unittest.TestCase):
    def test_every_relative_markdown_link_resolves(self):
        self.assertTrue(files_to_scan(), "no docs/*.md or README.md found - wrong working directory?")
        bad = broken_links()
        self.assertEqual(bad, [], "broken relative links:\n" + "\n".join(
            "  %s:%d -> %s" % b for b in bad))


if __name__ == "__main__":
    unittest.main(verbosity=2)
