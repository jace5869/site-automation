#!/usr/bin/env python3
"""Real Podman CLI projections, DB writer-to-reader contract and portal authorization."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml
import ansible.module_utils

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "roles/site_portal_stack/files"
UTIL = ROOT / "plugins/module_utils"
sys.path[:0] = list(map(str, [FILES, UTIL, ROOT / "plugins/filter", ROOT / "roles/podman_inventory/library"]))
ansible.module_utils.__path__.append(str(UTIL))
from ansible.module_utils import site_podman
import site_podman_action
import site_podman_db
import containers_page
import site_portal as sp
import site_portal_filters as rules


def sample(owner, limit=500):
    with patch.dict(os.environ, PATH=str(ROOT / "tests/podman") + ":" + os.environ["PATH"], TEST_OWNER=owner):
        return site_podman.collect("2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", limit, 10)


class Containers(unittest.TestCase):
    def test_owner_projection(self):
        snapshot = sample("ansible", 1)
        row = snapshot["containers"][0]
        self.assertNotIn("sentinel-secret", json.dumps(snapshot))
        self.assertEqual(row["env_names"], ["TOKEN"])
        self.assertEqual(row["last_health"], "check failed [redacted]")
        self.assertEqual(row["log_preview"], ["ready", "checking", "check failed [redacted]"])
        self.assertEqual(row["cpu"], "3.4%")
        self.assertEqual(snapshot["images"][0]["names"], ["app:latest"])
        self.assertEqual([e["Status"] for e in snapshot["events"]], ["start"])
        self.assertIn("Event limit reached", snapshot["errors"])

    def test_health_output_keeps_context(self):
        raw = {"Config":{"Env":["PORT=8080", "API_TOKEN=sensitive"]},
               "State":{"Health":{"Log":[{"Output":"older"}, {"Output":
                   " HTTP 503 on 8080 token=sensitive password=hidden " + "x"*300}]}}}
        output = site_podman.summary(raw)["last_health"]
        self.assertEqual(len(output), 300)
        self.assertTrue(output.startswith("HTTP 503 on 8080 token=[redacted] password=[redacted] "))

    def test_action_commands(self):
        class Exited(Exception):
            pass

        for action, args in [("start", ["start", "web"]), ("stop", ["stop", "web"]),
                             ("restart", ["restart", "web"]), ("logs", ["logs", "--tail", "1000", "web"]),
                             ("remove-unused-images", ["image", "prune", "--force"])]:
            module = Mock(check_mode=False, params=dict(action=action, owner="ansible", container="web", lines=1000))
            module.exit_json.side_effect = Exited
            with patch.object(site_podman_action, "AnsibleModule", return_value=module), \
                    patch.object(site_podman_action, "runtime") as runtime, \
                    patch.object(subprocess, "run", return_value=Mock(stdout=b"output")) as run:
                with self.assertRaises(Exited):
                    site_podman_action.main()
                self.assertEqual(run.call_args.args[0], ["podman", "--remote=false"] + args)
                runtime.assert_called_once_with("ansible")
                module.exit_json.assert_called_once_with(changed=action != "logs", output="output")

    def test_database_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "reports.sqlite"
            conn = sqlite3.connect(path)
            cur = conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("create table podman_run(id integer primary key, read_at text, job integer, settings text)")
            for kind in site_podman_db.KINDS:
                columns = "event_id integer primary key, container_id text, " if kind == "event" else ""
                cur.execute("create table podman_" + kind + "(" + columns + "run_id references podman_run(id) on delete cascade, host, owner, payload)")
            cur.execute("insert into podman_run values (1,'2000-01-01',0,'{}')")
            cur.execute("insert into podman_container values (1,'old','root','{}')")

            class Cursor:
                def execute(self, sql, args):
                    cur.execute(sql.replace("%s", "?").replace("UTC_TIMESTAMP()", "CURRENT_TIMESTAMP"), args)
                    self.lastrowid = cur.lastrowid

            reports = {"app01": {user: sample(user) for user in ("root", "ansible")},
                       "app02": {"root": {"errors": ["SA-PODINV-01"]}}}
            findings = site_podman_db.save(Cursor(), reports, 23, dict(interval=5, images=50, volumes=25), 7)
            self.assertEqual(len(findings["app01"]), 2)
            self.assertEqual(findings["app01"][0]["host"], "app01")
            self.assertNotIn("sentinel-secret", json.dumps(findings))
            self.assertEqual(cur.execute("select count(*) from podman_container where run_id=1").fetchone()[0], 0)
            conn.commit()
            conn.close()
            doc = containers_page.read(lambda: sqlite3.connect(path), "?")
            self.assertEqual([h["health"] for h in doc["hosts"]], ["unhealthy", "not read"])
            host = doc["hosts"][0]
            self.assertEqual((host["image_bytes"],host["cpu"],host["memory"]), (200,"6.8%","2.00 GiB"))
            self.assertEqual([len(host[k]) for k in ("owners","containers","images","volumes")], [2,2,2,2])
            self.assertIsNone(doc["hosts"][1]["volume_bytes"])
            _, data = containers_page.events(lambda: sqlite3.connect(path), "app01", "ansible", "a" * 64, "?")
            self.assertEqual([r["Status"] for r in data["events"]], ["start", "create"])
            _, data = containers_page.events(lambda: sqlite3.connect(path), "app01", "root", "a" * 64, "?")
            self.assertEqual(data["events"], [])

    def test_reader_page_and_server_launch_gate(self):
        from test_portal_vinetapp_153 import ViNetAppModelAndRoutesTests, VIEWER_CN, ADMIN_CN
        with tempfile.TemporaryDirectory() as tmp:
            actions = Path(tmp) / "actions.json"
            actions.write_text(json.dumps(yaml.safe_load((FILES / "actions.yml").read_text())))
            cfg = sp.Config(dict(PORTAL_DATA=tmp, PORTAL_REPORTS=tmp, PORTAL_ACTIONS=str(actions),
                                 PORTAL_READERS=json.dumps([VIEWER_CN, ADMIN_CN]), PORTAL_ADMINS=json.dumps([ADMIN_CN])))
            self.portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
            self.handler = sp.make_handler(cfg, self.portal, str(FILES / "static"))
            req = ViNetAppModelAndRoutesTests._req
            self.assertIn('id="containers"', req(self, "GET", "/containers")[2])
            self.assertEqual(req(self, "GET", "/api/containers", cn="")[0], 403)
            self.assertEqual(json.loads(req(self, "GET", "/api/containers")[2])["allowed"], [])
            launch = {"vars": {"podman_action": "start", "target": "app01", "podman_user": "ansible",
                               "podman_container": "a" * 64}}
            with patch.object(self.portal, "refresh"), patch.object(self.portal.aap, "call") as call:
                self.assertEqual(req(self, "POST", "/api/actions/podman_action", body=launch)[0], 403)
                launch["vars"]["podman_action"] = "stop"
                self.assertEqual(req(self, "POST", "/api/actions/podman_action", cn=ADMIN_CN, body=launch)[0], 403)
                call.assert_not_called()

    def test_launch_permissions_and_approval(self):
        actions, errors = rules.check_actions(yaml.safe_load((FILES / "actions.yml").read_text())["actions"])
        self.assertFalse(errors)
        cfg = Mock(ad_groups=None)
        cfg.admin_allowed.return_value = False
        for key in ("podman_action", "podman_approved"):
            self.assertFalse(sp.template_allowed(cfg, "viewer", actions[key], entry=({}, "")))
        portal = Mock(actions=actions)
        for act in ("stop","restart","remove-unused-images"):
            result = sp.Portal.launch(portal, "admin", "", "podman_action", {"podman_action": act})
            self.assertEqual(result[0], 403)
        portal.aap.call.assert_not_called()
        workflow = next(w for w in yaml.safe_load((FILES / "workflows.yml").read_text())["workflows"]
                        if w["name"] == actions["podman_approved"]["aap"]["name"])
        gate, apply = workflow["nodes"]
        self.assertIn("approval", gate)
        self.assertEqual(gate["success"], [apply["id"]])
        self.assertEqual(apply["template"], actions["podman_action"]["aap"]["name"])


if __name__ == "__main__":
    unittest.main()
