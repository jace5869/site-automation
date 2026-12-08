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
import site_podman_inventory
import site_podman_action
import site_podman_db
import containers_page
import site_portal as sp
import site_portal_filters as rules


def sample(owner, limit=500):
    with patch.dict(os.environ, PATH=str(ROOT / "tests/podman") + ":" + os.environ["PATH"], TEST_OWNER=owner):
        return site_podman.collect("2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", limit, 10)


class EnvValueWithNewline(unittest.TestCase):
    def test_a_token_ending_in_a_newline_is_still_redacted_in_health_output(self):
        # 1.162.0 gate4: the env value "abcdef-token\n" against the first line of the health output
        raw = {"Name": "/web", "Config": {"Env": ["API_TOKEN=abcdef-token-123\n"]},
               "State": {"Status": "running", "Health": {"Status": "unhealthy",
                                                         "Log": [{"ExitCode": 1, "Output": "auth abcdef-token-123\nsecond"}]}}}
        self.assertNotIn("abcdef-token-123", site_podman.summary(raw)["last_health"])


class Containers(unittest.TestCase):
    def test_owner_projection(self):
        snapshot = sample("ansible", 1)
        row = snapshot["containers"][0]
        self.assertNotIn("sentinel-secret", json.dumps(snapshot))
        self.assertEqual(row["env_names"], ["TOKEN"])
        self.assertEqual(row["last_health"], "check failed [redacted] password: [redacted]")
        self.assertEqual(row["health_exit_code"], 1)
        self.assertNotIn("log_preview", row)
        self.assertEqual(row["cpu"], "3.4%")
        self.assertEqual(snapshot["images"][0]["names"], ["app:latest"])
        self.assertEqual([e["Status"] for e in snapshot["events"]], ["start"])
        self.assertIn("Event limit reached", snapshot["errors"])

    def test_health_output_keeps_context(self):
        raw = {"Config":{"Env":["PORT=8080", "API_TOKEN=sensitive"]},
               "State":{"Health":{"Log":[{"Output":"older"}, {"Output":
                   " HTTP 503 on 8080 token=sensitive password=hidden " + "x "*300}]}}}
        output = site_podman.summary(raw)["last_health"]
        self.assertEqual(len(output), 120)
        self.assertTrue(output.startswith("HTTP 503 on 8080 token=[redacted] password=[redacted] "))

    def test_multiline_health(self):
        for output, expected in [('password: |\n  sample-password', 'password: [redacted]'),
                                 ('{"api_key":\r\n "sample-key"}', '{"api_key":'),
                                 ('\nsecond line', '')]:
            logs = [{"ExitCode": 1, "Output": "older"}, {"ExitCode": 0, "Output": output}]
            row = site_podman.summary({"State": {"Health": {"Log": logs}}})
            self.assertEqual((row["health_exit_code"], row["last_health"]), (0, expected))

    def test_scrub_free_text_only(self):
        cid = "a" * 64
        raw = {"Name":"web1", "Id":cid, "ImageName":"app:stable", "State":{"Status":"running"},
               "Config":{"Env":["N=1","TAG=stable","STATE=running","DATABASE=unusual-value"],
                         "Cmd":["serve","--session-key","two words","--auth=other value"],
                         "Labels":{"password":"short","io.podman.note":"result unusual-value","PODMAN_SYSTEMD_UNIT":"web.service"}}}
        for sample in ["pwd=hidden", "private: hidden", "--cookie=hidden", "--key hidden",
                       "Authorization: Basic hidden", "Authorization: Bearer hidden", "https://user:hidden@example.org",
                       "eyJhidden.ab.cd", "A"*32, "unusual-value"]:
            raw["State"]["Health"] = {"Log":[{"Output":sample}]}
            row = site_podman.summary(raw)
            for value in (row["last_health"], site_podman.scrub(sample, site_podman.env_values(raw))):
                self.assertIn("[redacted]", value)
                self.assertNotIn("hidden", value)
            self.assertEqual([row[k] for k in ("name","id","image","state")], ["web1",cid,"app:stable","running"])
            self.assertEqual(row["command"], ["serve","+3 args"])
            self.assertEqual(row["labels"], {"password":"[redacted]","io.podman.note":"result [redacted]","PODMAN_SYSTEMD_UNIT":"web.service"})

    def test_command_projection(self):
        for exe, flag in [("redis-server", "--requirepass"), ("redis-cli", "-a")]:
            for raw in [{"Config": {"Cmd": [exe, flag, "x"]}},
                        {"Config": {"Entrypoint": ["/usr/bin/" + exe], "Cmd": [flag, "x"]}},
                        {"Path": "/usr/bin/" + exe, "Args": [flag, "x"]}]:
                self.assertEqual(site_podman.summary(raw)["command"], [exe, "+2 args"])

    def test_structured_secrets_in_health_and_logs(self):
        for line, secret in [('log {"password":"sample-password"}', "sample-password"),
                             ('log {"api_key": "abc"}', "abc"),
                             ("'token':'xyz'", "xyz"), ("password: xyz", "xyz")]:
            row = site_podman.summary({"State": {"Health": {"Log": [{"Output": line}]}}})
            for output in (row["last_health"], site_podman.scrub(line)):
                self.assertNotIn(secret, output)
                self.assertIn("[redacted]", output)

    def test_inspect_retry(self):
        good, gone = "a"*64, "b"*64
        def run(args, timeout):
            self.assertNotEqual(args[0], "logs")
            if args[0] == "ps":
                return json.dumps([{"Id":cid} for cid in (good,gone)])
            if gone in args:
                raise subprocess.CalledProcessError(1, args)
            if args[0] == "container":
                return json.dumps([{"Id":good,"Name":"web1","Config":{"Env":["N=1"]}}])
            if args[0] == "stats":
                return '[{"name":"web1","cpu_percent":"4%"}]'
            return "[]"
        snapshot = site_podman.collect("", "", 3, 10, run, lambda *args: [])
        self.assertEqual([(r["id"],r["cpu"]) for r in snapshot["containers"]], [(good,"4%")])
        self.assertTrue(snapshot["errors"])

    def test_cursor_gap(self):
        import datetime
        module = Mock(params=dict(discover=False, owner="root", since="", hours=24, cursor_failed=True, limit=500, timeout=30))
        with patch.object(site_podman_inventory, "AnsibleModule", return_value=module), \
                patch.object(site_podman_inventory, "runtime"), patch.object(site_podman_inventory, "collect", return_value={"errors":[]}) as collect:
            site_podman_inventory.main()
        start, end = [datetime.datetime.fromisoformat(t) for t in collect.call_args.args[:2]]
        self.assertEqual(end-start, datetime.timedelta(minutes=15))
        self.assertIn("events gap", str(module.exit_json.call_args.kwargs))

    def test_action_commands(self):
        class Exited(Exception):
            pass

        for action, args in [("start", ["start", "web"]), ("logs", ["logs", "--tail", "1000", "web"])]:
            module = Mock(check_mode=False, params=dict(action=action, owner="ansible", container="web", lines=1000))
            module.exit_json.side_effect = Exited
            with patch.object(site_podman_action, "AnsibleModule", return_value=module), \
                    patch.object(site_podman_action, "call", return_value='[{"State":{"Status":"exited"},"Config":{"Env":["X=hidden-value"]}}]'), \
                    patch.object(site_podman_action, "runtime") as runtime, \
                    patch.object(subprocess, "run", return_value=Mock(stdout=b"hidden-value" if action == "logs" else b"output")) as run:
                with self.assertRaises(Exited):
                    site_podman_action.main()
                self.assertEqual(run.call_args.args[0], ["podman", "--remote=false"] + args)
                runtime.assert_called_once_with("ansible")
                module.exit_json.assert_called_once_with(changed=action != "logs", output="[redacted]" if action == "logs" else "output")

        module.params["action"] = "start"
        with patch.object(site_podman_action, "AnsibleModule", return_value=module), patch.object(site_podman_action, "runtime"), \
                patch.object(site_podman_action, "call", return_value='[{"State":{"Status":"running"}}]'), patch.object(subprocess, "run") as run:
            with self.assertRaises(Exited):
                site_podman_action.main()
            module.exit_json.assert_called_with(changed=False, output="already running")
            run.assert_not_called()

        module.fail_json.side_effect = Exited
        for state in ("paused", "restarting", None):
            with patch.object(site_podman_action, "AnsibleModule", return_value=module), patch.object(site_podman_action, "runtime"), \
                    patch.object(site_podman_action, "call", return_value=json.dumps([{"State":{"Status":state}}])), patch.object(subprocess, "run") as run:
                with self.assertRaises(Exited):
                    site_podman_action.main()
                run.assert_not_called()
                self.assertIn("SA-PODINV-05", module.fail_json.call_args.kwargs["msg"])

    def test_database_commit_failure(self):
        module = Mock(check_mode=False, params=dict(cursors=False, hosts={}, job=1, settings={}, days=7,
                                                    host="db", password="", tls=False))
        module.fail_json.side_effect = SystemExit
        conn = Mock()
        conn.commit.side_effect = RuntimeError("commit denied\nmore details")
        with patch.object(site_podman_db, "AnsibleModule", return_value=module), \
                patch.object(site_podman_db.db, "connect", return_value=(conn, "")), patch.object(site_podman_db, "save"):
            with self.assertRaises(SystemExit):
                site_podman_db.main()
        msg = module.fail_json.call_args.kwargs["msg"]
        self.assertIn("SA-PODINV-03", msg)
        self.assertTrue(msg.endswith("commit denied"))
        conn.close.assert_called_once()
        module.exit_json.assert_not_called()

    def test_inspect_detail_limit(self):
        for config, mounts in [({"Labels":{"io.podman.note":"word "*4000}}, []),
                               ({"Cmd":["word "*4000]}, []), ({}, [{"Source":"dir/ "*4000}])]:
            summary = site_podman.summary({"Id":"a"*64, "Name":"web1", "Config":config, "Mounts":mounts})
            self.assertLessEqual(len(json.dumps(summary).encode()), 16384)
            self.assertIn("... truncated", json.dumps(summary))
            self.assertEqual(summary["name"], "web1")

    def test_db_packet_batches(self):
        raw = {"id":"a"*64, "name":"web1", "health":"healthy", "command":["with quotes ' "*450]}
        cur = Mock(lastrowid=1)
        cur.fetchone.return_value = (8192,)
        cur.mogrify.side_effect = lambda stmt, args: stmt % tuple(repr(v) for v in args)
        small = dict(raw, command=["arg "*500])
        findings = site_podman_db.save(cur, {"app01":{"root":{"containers":[raw]+[small]*12}}}, 1, {}, 7)
        inserts = [c.args for c in cur.executemany.call_args_list if "podman_container" in c.args[0]]
        self.assertGreater(len(inserts), 1)
        self.assertTrue(any(len(batch) > 1 for _, batch in inserts))
        for sql, batch in inserts:
            prefix, values = sql.split(" VALUES ")
            wire = prefix + " VALUES " + ",".join(cur.mogrify(values, args) for args in batch)
            self.assertLess(len(wire.encode()), 8192)
        self.assertEqual(len(findings["app01"]), 13)
        self.assertIn("... truncated", str(findings["app01"][0]))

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
            cur.execute("create unique index event_identity on podman_event(host,owner,payload)")
            cur.execute("insert into podman_run values (1,'2000-01-01',0,'{}')")
            cur.execute("insert into podman_container values (1,'old','root','{}')")

            class Cursor:
                def fetchone(self):
                    return cur.fetchone()

                def mogrify(self, sql, args):
                    return sql % tuple(repr(v) for v in args)

                def executemany(self, sql, batch):
                    assert sum(len(self.mogrify(sql, args)) for args in batch) < 16000
                    for args in batch:
                        self.execute(sql.replace(" ON DUPLICATE KEY UPDATE event_id=event_id",
                                                 " ON CONFLICT(host,owner,payload) DO NOTHING"), args)

                def execute(self, sql, args=()):
                    sql = sql.replace("@@max_allowed_packet", "16000")
                    cur.execute(sql.replace("%s", "?").replace("UTC_TIMESTAMP()", "CURRENT_TIMESTAMP"), args)
                    self.lastrowid = cur.lastrowid

            reports = {"app01": {user: sample(user) for user in ("root", "ansible")},
                       "app02": {"root": {"errors": ["SA-PODINV-01"]}}}
            reports["app01"]["root"]["containers"][0]["labels"] = {"label": "'" * 20000}
            container = reports["app01"]["root"]["containers"][0]
            container["log_preview"] = ["legacy preview"]
            events = reports["app01"]["root"]["events"]
            events.extend(events[:])
            findings = site_podman_db.save(Cursor(), reports, 23, dict(interval=5, images=50, volumes=25), 7)
            self.assertIn("... truncated", json.dumps(findings))
            self.assertEqual(cur.execute("select count(*) from podman_event where owner='root'").fetchone()[0], 2)
            self.assertEqual(len(findings["app01"]), 2)
            self.assertEqual(findings["app01"][0]["host"], "app01")
            self.assertNotIn("sentinel-secret", json.dumps(findings))
            self.assertEqual(cur.execute("select count(*) from podman_container where run_id=1").fetchone()[0], 0)
            payload = cur.execute("select payload from podman_container where owner='root'").fetchone()[0]
            self.assertNotIn("log_preview", json.loads(payload))
            self.assertEqual(json.loads(payload)["last_health"], '{"api_key":')
            self.assertNotIn("private detail", payload)
            ansible = cur.execute("select payload from podman_container where owner='ansible'").fetchone()[0]
            self.assertEqual(json.loads(ansible)["last_health"], "check failed [redacted] password: [redacted]")
            self.assertNotIn("private detail", ansible)
            legacy = dict(json.loads(payload), log_preview=["legacy preview"], last_health="old\nprivate detail")
            del legacy["health_exit_code"]
            cur.execute("update podman_container set payload=? where owner='root'", (json.dumps(legacy),))
            conn.commit()
            conn.close()
            doc = containers_page.read(lambda: sqlite3.connect(path), "?")
            self.assertEqual([h["health"] for h in doc["hosts"]], ["unhealthy", "not read"])
            self.assertNotIn("legacy preview", json.dumps(doc))
            self.assertNotIn("private detail", json.dumps(doc))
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
                launch["vars"]["podman_action"] = "unknown"
                self.assertEqual(req(self, "POST", "/api/actions/podman_action", cn=ADMIN_CN, body=launch)[0], 403)
                call.assert_not_called()

    def test_launch_permissions(self):
        actions, errors = rules.check_actions(yaml.safe_load((FILES / "actions.yml").read_text())["actions"])
        self.assertFalse(errors)
        cfg = Mock(ad_groups=None)
        cfg.admin_allowed.return_value = False
        self.assertFalse(sp.template_allowed(cfg, "viewer", actions["podman_action"], entry=({}, "")))


if __name__ == "__main__":
    unittest.main()
