#!/usr/bin/env python3
"""Proposed unittest for the site-code rule as T-1129ap states it:

    site code = characters 3 to 6 of a node name  (1-indexed, i.e. name[2:6])
    a code counts only when it is two letters then two digits: [a-z]{2}[0-9]{2}
    anything shorter, or not that shape, yields no site code

Cases are exactly the ones the task lists. Standalone - not added to tests/ by this task.
Run: python3 vdi-results/proposed-tests/test_sitecode_rule.py

WARNING, read before trusting a pass: this encodes the rule AS GIVEN IN THE TASK. It is NOT the rule the
repository implements. At v1.146.1 every site-from-name rule in the code is a PREFIX match,
"^([A-Za-z]{4}[0-9]{2})" - characters 1 to 6 - in roles/site_portal_stack/files/wall_model.py:26,
netapp_live.py:164 and ops_match.py:372,374. On nait03ntw the code returns NAIT03; this rule returns it03.
So a green run here does not mean the product agrees. See vdi-results/site-from-name.txt on branch
vdi-done-T-1129an.
"""
import re
import unittest

SITE_CODE = re.compile(r"^[a-z]{2}[0-9]{2}$")


def site_code(name):
    """Characters 3 to 6 of name when they are two letters then two digits, else None."""
    code = str(name or "")[2:6]
    return code if SITE_CODE.match(code) else None


class SiteCodeRuleTest(unittest.TestCase):
    def test_the_task_s_examples(self):
        for name, want in (("nait03ntw", "it03"),
                           ("nade02ntw", "de02"),
                           ("npms01ssn", "ms01"),
                           ("ntms01ib", "ms01"),
                           ("ndms01", "ms01")):
            with self.subTest(name=name):
                self.assertEqual(site_code(name), want)

    def test_a_short_name_has_no_code(self):
        self.assertIsNone(site_code("x"))

    def test_a_name_with_no_digits_has_no_code(self):
        self.assertIsNone(site_code("nahostname"))

    def test_the_rule_disagrees_with_the_code_in_this_repo(self):
        """Documents the conflict rather than hiding it: the repo's prefix rule gives a different answer."""
        repo_rule = re.compile(r"^([A-Za-z]{4}[0-9]{2})")
        m = repo_rule.match("nait03ntw")
        self.assertEqual(m.group(1), "nait03")   # what the product returns today
        self.assertEqual(site_code("nait03ntw"), "it03")   # what this rule returns
        self.assertNotEqual(m.group(1).lower(), site_code("nait03ntw"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
