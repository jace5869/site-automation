"""Render the role's deploy expressions with real ansible-core, entirely on localhost."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/site_portal_stack"
BASE = "Wall: VMware on, Storage on"


@unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook unavailable")
class Deploy(unittest.TestCase):
    def run_cases(self, invalid=False):
        tasks = {t["name"]: t for t in yaml.safe_load((ROLE / "tasks/main.yml").read_text())}
        switch = tasks["Settings | the SolarWinds wall feed (portal_wall_monitor)"]
        settings = tasks["Config | the service's settings"]["ansible.builtin.copy"]["content"]
        summary = tasks["Verify | summary"]["vars"]["_wall_line"]
        with tempfile.TemporaryDirectory() as tmp:
            plays = []

            def case(variables, enabled):
                values = dict(portal_wall=True, _portal_wall_vc=True, _portal_wall_ontap=True,
                              _settings={"PORTAL_WALL": "1", "PORTAL_PATH": "/portal/"},
                              portal_solarwinds_username="reader" if enabled else None, portal_solarwinds_password="fixture",
                              portal_solarwinds_url="https://swis.corp.example.mil", portal_solarwinds_ca_file="",
                              _portal_dirs={"results": [{}]}, **variables)
                steps = [switch]
                if enabled:
                    steps.append({"ansible.builtin.include_tasks": str(ROLE / "tasks/wall_monitor.yml")})
                steps.extend([{"ansible.builtin.set_fact": {"rendered": settings, "summary": summary}},
                              {"ansible.builtin.assert": {"that": [
                                  "summary == expected", "(_portal_wall_monitor | bool) == enabled",
                                  "('PORTAL_WALL_MONITOR_OPTS' in (rendered | from_json)) == enabled",
                                  "enabled or rendered == (_settings | to_nice_json) ~ '\\n'",
                                  "not enabled or (rendered | from_json).PORTAL_WALL_MONITOR_OPTS == expected_opts"]}}])
                values.update(enabled=enabled, expected=BASE + (", Ops monitor on (by groups)" if enabled else ""),
                              expected_opts=dict(seconds=60, max_nodes=10000, poll_stale_minutes=15, group_by="groups",
                                                 groups=[], vm_match=["*VMware*"],
                                                 vm_exclude=["*ESX*", "*ESXi*", "*vCenter*", "*VCSA*", "*vSphere*", "*Photon*", "*vCenter Server*"],
                                                 service_from="group:svc_*", site_from="group:loc_*",
                                                 owner_property="Owner",
                                                 ca="", swis_url=values["portal_solarwinds_url"]))
                overrides = Path(tmp) / ("case-%d.yml" % len(plays))
                overrides.write_text(yaml.safe_dump(values))
                plays.append(dict(hosts="localhost", gather_facts=False,
                                  vars_files=[str(ROLE / "defaults/main.yml"), str(overrides)], tasks=steps))

            if not invalid:
                case(dict(portal_wall_monitor=False), False)
                for switch_value in (False, "no", None):
                    for bad in (float("inf"), None, {"a": 1}, [1], "x"):
                        values = {"portal_wall_monitor_" + k: bad for k in
                                  ("seconds", "group_by", "groups", "vm_match", "max_nodes", "poll_stale_minutes")}
                        values["portal_wall_monitor"] = switch_value
                        case(values, False)
                case({}, True)
            case(dict(portal_wall_monitor=True, portal_wall_monitor_seconds=float("inf") if invalid else 60), True)
            path = Path(tmp) / "play.yml"
            path.write_text(yaml.safe_dump(plays, sort_keys=False))
            env = dict(os.environ, ANSIBLE_LOCAL_TEMP=tmp, ANSIBLE_REMOTE_TEMP=tmp,
                       ANSIBLE_FILTER_PLUGINS=str(ROOT / "plugins/filter"), ANSIBLE_NOCOLOR="1")
            return subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(path)],
                                  cwd=ROOT, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def check_disabled_monitor_ca(self, ad_ca):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        names = [task["name"] for task in tasks]
        steps = tasks[names.index("Settings | prepare the SolarWinds wall feed"):
                      names.index("Files | the service, its pages, the actions' rules, AAP's client")]
        from ansible.parsing.dataloader import DataLoader
        from ansible.template import Templar
        ca = "/etc/site-portal/app/solarwinds-monitor.pem"
        values = dict(portal_own_nginx=True, _portal_swis_ad=False,
                      _portal_wall_monitor=False, portal_config_dir="/etc/site-portal",
                      portal_ca_file=ca, portal_solarwinds_ca_file=trust_as_template(ad_ca))
        for task in steps:
            for item in task.get("loop", [None]):
                templar = Templar(loader=DataLoader(), variables=dict(values, item=item))
                if templar.template(trust_as_template("{{ true if (" + str(task.get("when", "true")) + ") else false }}")):
                    file = task["ansible.builtin.file"]
                    path = templar.template(trust_as_template(file["path"]))
                    self.assertNotEqual(path, ca, task["name"])

    def test_disabled_monitor_preserves_nginx_ca(self):
        self.check_disabled_monitor_ca("")

    def test_disabled_monitor_allows_undefined_ad_ca(self):
        self.check_disabled_monitor_ca("{{ sitea_swis_ca }}")

    def test_switch_settings_and_summary(self):
        result = self.run_cases()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_enabled_invalid_interval(self):
        result = self.run_cases(invalid=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("portal_wall_monitor_seconds 60 to 3600", result.stdout)
        self.assertIn("portal_wall_monitor_seconds | string", result.stdout)


try:
    from ansible.template import trust_as_template
except ImportError:                       # ansible-core 2.16: every string is a template
    def trust_as_template(value):
        return value


class SharedSolarWinds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ansible.plugins.loader import init_plugin_loader
        init_plugin_loader()
        cls.tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        cls.settings = next(t["vars"]["_settings"] for t in cls.tasks if "_settings" in t.get("vars", {}))
        cls.defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())

    def render(self, expr, **values):
        if not isinstance(expr, str):
            return expr
        from ansible.parsing.dataloader import DataLoader
        from ansible.template import Templar
        return Templar(loader=DataLoader(), variables=values).template(trust_as_template(expr))

    def test_retired_view(self):
        check = next(c for t in self.tasks for c in t.get("ansible.builtin.assert", {}).get("that", [])
                     if "portal_wall_view" in c)
        self.assertTrue(self.render("{{ " + check + " }}", portal_wall_view="netmap"))
        self.assertEqual(self.render(self.settings["PORTAL_WALL_VIEW"], portal_wall_view="netmap"), "opsboard")

    def test_wall_connection(self):
        from unittest.mock import patch
        with patch.dict(os.environ, SOLARWINDS_URL="", SOLARWINDS_VERIFY=""):
            url = self.defaults["portal_solarwinds_url"]
            verify = self.defaults["portal_solarwinds_validate_certs"]
            self.assertEqual(self.render(url, netmap_solarwinds_url="https://sw.corp.example.mil"), "https://sw.corp.example.mil")
            self.assertIs(self.render(verify, netmap_validate_certs=False), False)
            self.assertIs(self.render(verify), True)

    def test_snapshot_and_watch(self):
        snapshot = yaml.safe_load((ROLE.parent / "solarwinds_snapshot/defaults/main.yml").read_text())
        tasks = yaml.safe_load((ROLE.parent / "vmware_vm/tasks/watch.yml").read_text())
        watch = next(t["site_vmware_watch"]["solarwinds"] for t in tasks if "site_vmware_watch" in t)
        context = next(b["site_vm_outage_context"] for t in tasks for b in t.get("block", []) if "site_vm_outage_context" in b)
        for values, expected in [({}, dict(url="", validate_certs=True, ca_path="")),
                                 (dict(netmap_solarwinds_url="sw", netmap_validate_certs=False, netmap_ca_path="ca.pem",
                                       netmap_timeout=45), dict(url="sw", validate_certs=False, ca_path="ca.pem"))]:
            for key, value in expected.items():
                self.assertEqual(self.render(snapshot["solarwinds_" + key], **values), value)
                self.assertEqual(self.render(context[key], **values), value)
            self.assertEqual(self.render(watch, vm_watch_solarwinds_unmanaged=True, **values),
                             dict(expected, enabled=True, timeout=values.get("netmap_timeout", 30)))

    def test_ad_placement(self):
        tasks = yaml.safe_load((ROLE.parent / "ad_report/tasks/swis.yml").read_text())
        expr = next(t["site_ad_swis"]["placement"] for t in tasks if "site_ad_swis" in t)
        expected = dict(site_by="Office", site_split="/", sites={"SITEA": {"lat": 51, "lon": 10}},
                        site_pattern="^(SITE.)", hierarchy=[{"from": "location"}], roles={"router": "R*"},
                        properties=["Office"], lat_property="Lat", lon_property="Lon", discover=False, max_nodes=8000)
        values = {"netmap_" + k: v for k, v in expected.items()}
        self.assertEqual(self.render(expr, ad_repl_map_web=True, **values), dict(expected, max_age=20))
        for key, value in expected.items():
            # ansible-core 2.16 writes a number as a string; the portal reads both
            self.assertEqual(str(self.render(self.settings["PORTAL_AD_OPTS"][key], **values)), str(value))
        self.assertEqual(self.render(self.defaults["portal_wall_site_pattern"], **values), expected["site_pattern"])
        self.assertEqual(self.render(self.settings["PORTAL_WALL_OPTS"]["netmap_sites"], **values), expected["sites"])

    def test_health_limits(self):
        health = self.settings["PORTAL_WALL_HEALTH_OPTS"]
        for expr, key, default in [(health["max_nodes"], "netmap_max_nodes", 5000),
                                   (health["page"], "netmap_page_size", 1000),
                                   (self.settings["PORTAL_SWIS_TIMEOUT"], "netmap_timeout", 60)]:
            self.assertEqual(int(self.render(expr)), default)
            self.assertEqual(int(self.render(expr, **{key: default * 2})), default * 2)


if __name__ == "__main__":
    unittest.main()
