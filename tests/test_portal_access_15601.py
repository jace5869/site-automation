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
    def test_row_without_guid_needs_ad_search(self):
        # 1.185.0: a row from all.yml (no objectGUID) cannot get new rights until its AD account is searched and picked
        js = open(os.path.join(HERE, "..", "roles", "site_portal_stack", "files", "static", "admin.js")).read()
        self.assertIn("!s.object_guid ? '<p class=\"hint\">Search AD and select the account to add new rights.</p>'", js)
        self.assertIn("(!s.object_guid && !direct(s,x)[r]) ? 'disabled'", js)
        self.assertIn("object_guid:current.object_guid || ''", js)


if __name__ == "__main__":
    unittest.main()
