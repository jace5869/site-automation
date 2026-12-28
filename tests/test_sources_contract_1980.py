#!/usr/bin/env python3
"""1.198.0: the portal page and the container command judge a source name the same way."""
import os
from pathlib import Path
import re
import sys
import unittest
from unittest import mock

import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.plugins.loader import init_plugin_loader
from ansible.template import Templar
try:
    from ansible.template import trust_as_template
except ImportError:  # core 2.16
    def trust_as_template(value):
        return value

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
    def test_single_label_domain(self):
        for domain in ("mil", "mil."):
            with mock.patch.dict(os.environ, PORTAL_SOURCES_DOMAINS=domain):
                self.assertEqual(ops_sources.parse_domains(domain), [])
                self.assertFalse(wall_sources.allowed("example.mil"))

    def test_deploy_domains(self):
        init_plugin_loader()
        tasks = yaml.safe_load((Path(REPO) / "roles/site_portal_stack/tasks/main.yml").read_text())
        pattern = next(t["vars"]["_domain_pattern"] for t in tasks if "_domain_pattern" in t.get("vars", {}))
        for domain in ("mil", "mil.", "corp.example.mil", "corp.example.mil."):
            with self.subTest(domain=domain):
                self.assertEqual(bool(re.match(pattern, domain)), bool(ops_sources.parse_domains(domain)))
        for server, vc, na in [("localhost", "", ""), ("localhost.localdomain", "", ""), ("example.mil.", "", ""),
                               ("portal.corp.example.mil", "", ""), ("example.mil", "vc.sitea.corp.example.mil", "na.corp.example.mil")]:
            with self.subTest(server=server):
                values = dict(ansible_facts=dict(fqdn=server), portal_sources_domains=[], portal_wall_vcenter_host="",
                              portal_wall_vcenters=vc, portal_wall_ontap_clusters=na,
                              _portal_wall_vc=bool(vc), _portal_wall_ontap=bool(na))
                for task in tasks:
                    for key, expr in task.get("ansible.builtin.set_fact", {}).items():
                        if key in ("_portal_wall_vc_list", "_portal_wall_ontap_list", "_portal_sources_domains"):
                            values[key] = Templar(loader=DataLoader(), variables=values).template(trust_as_template(expr))
                expected = ops_sources.default_domains({"vcenter": {"hosts": vc}, "ontap": {"clusters": na}}, server)
                self.assertEqual(values["_portal_sources_domains"], ",".join(expected))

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
