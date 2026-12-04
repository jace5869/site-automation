#!/usr/bin/env python3
"""1.156.1: an expected vCenter alarm (vm_health_alarm_info) is info in the VMware health report, and the host's red
status it causes is not reported as critical; any other red alarm still is.
Run: python3 tests/test_vmware_alarm_expected_15601.py"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "filter"))
import vmware_health_filters as f  # noqa: E402

CERT = "When ESXi Certificate Mode is set to custom it is mandatory to add the custom CA certificates to vCenter trusted root store before updating the host certificates"
OPTS = {"alarm_info": ["When ESXi Certificate Mode is set to custom*"]}


def host(alarms, status="red"):
    return {"name": "esx01.corp.example.mil", "connection": "connected", "power": "poweredOn", "status": status,
            "alarms": alarms}


class Expected(unittest.TestCase):
    def sevs(self, h, opts):
        return [p[0] for p in f.host_problems(h, None, f._opts(opts))]

    def test_cert_mode_alarm_is_info(self):
        ps = f.host_problems(host([{"alarm": CERT, "status": "red"}]), None, f._opts(OPTS))
        self.assertTrue(any(p[0] == "info" and "expected" in p[1] for p in ps), ps)
        self.assertNotIn("critical", [p[0] for p in ps])

    def test_any_case(self):
        self.assertNotIn("critical", self.sevs(host([{"alarm": CERT.upper(), "status": "red"}]), OPTS))

    def test_other_red_alarm_stays_critical(self):
        s = self.sevs(host([{"alarm": CERT, "status": "red"}, {"alarm": "Host connection failure", "status": "red"}]), OPTS)
        self.assertIn("critical", s)

    def test_red_status_without_alarms_stays_critical(self):
        self.assertIn("critical", self.sevs(host([]), OPTS))

    def test_empty_setting_keeps_colour(self):
        self.assertIn("critical", self.sevs(host([{"alarm": CERT, "status": "red"}]), {"alarm_info": []}))

    def test_default_lists_the_cert_alarm(self):
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "roles", "vmware_vm", "defaults", "main.yml")
        self.assertIn('vm_health_alarm_info: ["When ESXi Certificate Mode is set to custom*"]', open(here).read())


if __name__ == "__main__":
    unittest.main()
