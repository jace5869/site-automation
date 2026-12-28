#!/usr/bin/env python3
"""1.198.0: the portal page and the container command judge a source name the same way."""
import os
import sys
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(REPO, "roles", "site_portal_stack", "files"),
                os.path.join(REPO, "plugins", "module_utils"), os.path.join(REPO, "plugins", "filter")]

import ops_sources  # noqa: E402
import wall_sources  # noqa: E402

DOMAINS = ["corp.example.mil", "lab.example.mil"]
NAMES = [
    ("vc1.corp.example.mil", True),
    ("VC1.Corp.Example.MIL.", True),              # the page sends the lower-case name without the last dot
    ("corp.example.mil", True),
    ("a.b.lab.example.mil", True),
    ("vc1.other.example.mil", False),
    ("evilcorp.example.mil", False),              # the end of a name is not a domain
    ("vc1.corp.example.mil.attacker.example", False),
    ("192.0.2.10", False),
    ("vc1", False),
    ("vc1.corp.example.mil:8443", False),
    ("https://vc1.corp.example.mil", False),
    ("user@vc1.corp.example.mil", False),
    ("vc1.corp.example.mil/sdk", False),
    ("vc_1.corp.example.mil", False),
    ("-vc1.corp.example.mil", False),
    ("vc1..corp.example.mil", False),
    ("", False),
    ("vc1.corp.example.mil ", True),              # the page cuts spaces around the name before it is sent
    ("vc 1.corp.example.mil", False),
    ("vc1.cоrp.example.mil", False),          # a look-alike letter
]


class SameRule(unittest.TestCase):
    def test_names(self):
        env = {"PORTAL_SOURCES_DOMAINS": ",".join(DOMAINS)}
        for name, good in NAMES:
            with self.subTest(name=name):
                host, err = ops_sources.validate_source_name(name, ops_sources.parse_domains(env["PORTAL_SOURCES_DOMAINS"]))
                self.assertEqual(err is None, good, err)
                with mock.patch.dict(os.environ, env):
                    # What the page would send on (its normalized name); a refused name is tried as typed.
                    self.assertEqual(bool(wall_sources.allowed(host if good else name.strip().lower())), good)
                    if good:
                        self.assertEqual(wall_sources.dns(host), host)

    def test_no_domains_nothing_allowed(self):
        self.assertIsNotNone(ops_sources.validate_source_name("vc1.corp.example.mil", [])[1])
        with mock.patch.dict(os.environ, {"PORTAL_SOURCES_DOMAINS": ""}):
            self.assertFalse(wall_sources.allowed("vc1.corp.example.mil"))


if __name__ == "__main__":
    unittest.main()
