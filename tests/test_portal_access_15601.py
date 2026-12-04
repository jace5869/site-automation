#!/usr/bin/env python3
"""1.156.1: the Access tab says WHY a strict AD read did not complete (referral, page end marker, AD limit), and a row
from all.yml (no objectGUID) looks its name up in AD instead of sending a grant that is refused.
Run: python3 tests/test_portal_access_15601.py"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "roles", "site_portal_stack", "files"))
sys.path.insert(0, os.path.join(HERE, "..", "plugins", "module_utils"))
import portal_grants as pg  # noqa: E402


class R:
    @staticmethod
    def scrub(t):
        return t.replace("secret", "***")


class Reason(unittest.TestCase):
    def test_referral(self):
        e = LookupError("the search returned a reference it does not follow - not complete (base: DC=corp; referral: dc1 / DC=x)")
        self.assertIn("referral", pg._incomplete_reason(R, e))
        self.assertIn("DC=x", pg._incomplete_reason(R, e))

    def test_end_marker(self):
        e = LookupError("the paged search ended without its end marker - not complete")
        self.assertEqual(pg._incomplete_reason(R, e), "AD's paged answer had no end marker")

    def test_limits(self):
        self.assertIn("time limit", pg._incomplete_reason(R, LookupError("timeLimitExceeded")))
        self.assertIn("admin limit", pg._incomplete_reason(R, LookupError("adminLimitExceeded")))
        self.assertIn("size limit", pg._incomplete_reason(R, LookupError("sizeLimitExceeded")))

    def test_scrubbed(self):
        self.assertNotIn("secret", pg._incomplete_reason(R, LookupError("bind secret not complete")))

    def test_message_no_longer_says_ambiguous(self):
        src = open(pg.__file__).read()
        self.assertNotIn("was size-limited or incomplete (ambiguous)", src)
        self.assertIn("did not complete (%s); refusing grant.", src)


class BaselineRow(unittest.TestCase):
    def test_row_without_guid_runs_ad_search(self):
        js = open(os.path.join(HERE, "..", "roles", "site_portal_stack", "files", "static", "admin.js")).read()
        i = js.index("function wireAdRow(btn)")
        body = js[i:i + 1200]
        self.assertIn("if (!btn.dataset.objectGuid && adQuery)", body)
        self.assertIn("runAdSearch();", body)
        self.assertLess(body.index("runAdSearch();"), body.index("applyTarget({"))


if __name__ == "__main__":
    unittest.main()
