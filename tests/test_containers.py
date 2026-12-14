#!/usr/bin/env python3
"""Real Podman CLI projections, DB writer-to-reader contract and portal authorization."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from page_access_fixture import grant_pages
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


class EnvValueEdges(unittest.TestCase):
    # 1.162.0 gate4/gate5: env values with newlines or spaces, overlapping matches
    def test_no_health_output_text_is_kept(self):
        raw = {"Name": "/web", "Config": {"Env": ["API_TOKEN=abcdef-token-123\n"]},
               "State": {"Status": "running", "Health": {"Status": "unhealthy",
                                                         "Log": [{"ExitCode": 1, "Output": "auth abcdef-token-123\nsecond"}]}}}
        row = site_podman.summary(raw)
        self.assertNotIn("last_health", row)
        self.assertEqual(row["health_exit_code"], 1)
        self.assertNotIn("abcdef", json.dumps(row))

    def test_log_scrub_edges(self):
        for env, text, secret in [("abcdef-token-123\n", "auth abcdef-token-123\nsecond", "abcdef-token-123"),
                                  (" abcde", "x abcde y", "abcde"), ("abcde\n", "x abcde\ny", "abcde"),
                                  ("abc\r\ndef", "x abc\r\ndef y", "abc\r\ndef"),
                                  ("-sample-", "-sample-sample-", "sample")]:
            out = site_podman.scrub(text, site_podman.env_values({"Config": {"Env": ["V=" + env]}}))
            self.assertNotIn(secret, out, (env, out))
            self.assertIn("[redacted]", out)


class ScrubPathsAndTokens(unittest.TestCase):
    # 1.162.2 gate: paths readable segment by segment, tokens still redacted in free text and in paths
    def test_cases(self):
        token = "rQmZ/awVpsJthLnGxCbfDeOkUzvyAaWnQPsHiFjB"
        hexid = "a1" * 32
        for value, path, hidden, shown in [
                ("log " + token, False, token, None),
                ("eyJhbGciOi.eyJzdWIi.sig", False, "eyJhbGciOi", None),
                ("eyJabcde/fghijklmnopqrstuvwxyzABCD12", False, "fghijklmnop", None),
                ("A" * 32 + "eyJa.eyJb.c.signature", False, "signature", None),
                ("/srv/password=sample-value", True, "sample-value", "/srv/password="),
                ("/var/lib/containers/storage/volumes/pgdata/_data", True, None, "/var/lib/containers/storage/volumes/pgdata/_data"),
                ("/home/ansible/.local/share/containers/storage/volumes/x/_data", True, None, "/home/ansible/.local/share/containers"),
                ("/var/lib/containers/storage/volumes/" + hexid + "/_data", True, None, hexid),
                ("/srv/" + "A" * 40, True, "A" * 40, "/srv/")]:
            out = site_podman.scrub(value, (), path=path)
            if hidden:
                self.assertNotIn(hidden, out, value)
                self.assertIn("[redacted]", out, value)
            else:
                self.assertNotIn("[redacted]", out, value)
            if shown:
                self.assertIn(shown, out, value)

    def test_mounts_use_path_rules(self):
        raw = {"Mounts": [{"Type": "volume", "Source": "/var/lib/containers/storage/volumes/pgdata/_data",
                           "Destination": "/run/secrets/password=sample-value", "RW": True}]}
        mount = site_podman.summary(raw)["mounts"][0]
        self.assertEqual(mount["Source"], "/var/lib/containers/storage/volumes/pgdata/_data")
        self.assertNotIn("sample-value", mount["Destination"])


class Containers(unittest.TestCase):
    def test_workflow_44_routes_windows_only(self):
        from jinja2.nativetypes import NativeEnvironment
        spec = yaml.safe_load((FILES / "workflows.yml").read_text())
        workflow = next(w for w in spec["workflows"] if w["number"] == 44)
        route, linux, windows = workflow["nodes"]
        self.assertEqual(linux, {"id": "linux", "template": "ACT - triage finding"})
        self.assertEqual(windows, {"id": "windows", "template": "Windows ACT - triage finding"})
        self.assertNotIn("always", route)
        template = next(t for t in spec["templates"] if t["name"] == route["template"])
        self.assertIn(template["playbook"], sp.LOCAL_ONLY_PLAYBOOKS)
        self.assertEqual(template["inventory"], "windows")
        self.assertEqual(template["prompts"], {"variables": True})
        play = yaml.safe_load((ROOT / template["playbook"]).read_text())[0]
        env = NativeEnvironment()
        hosts = {"app01": {"ansible_connection": "ssh"}, "win01": {"ansible_connection": "winrm"},
                 "win02": {"ansible_shell_type": "powershell"}}
        for target, finding, expected in (("app01", "container:root:abc", "linux"),
                                          ("win01", "container:root:abc", "linux"),
                                          ("app01", "eventlog:test", "linux"),
                                          ("unknown", "eventlog:test", "linux"),
                                          ("win01", "eventlog:test", "windows"),
                                          ("win02", "eventlog:test", "windows")):
            data = dict(hostvars=hosts, target=target, finding_id=finding, groups={"all": list(hosts)})
            data["candidate"] = env.from_string(play["vars"]["candidate"]).render(data)
            checks = play["tasks"][0]["ansible.builtin.assert"]["that"]
            passed = all(env.compile_expression(expr)(**data) for expr in checks)
            self.assertEqual(route["success" if passed else "failure"], [expected])

    def test_created_and_pod(self):
        row = site_podman.summary({"Created": "2026-01-01", "Pod": "abc"})
        self.assertEqual((row["created"], row["pod"]), ("2026-01-01", "abc"))

    def test_owner_projection(self):
        snapshot = sample("ansible", 1)
        row = snapshot["containers"][0]
        self.assertNotIn("sentinel-secret", json.dumps(snapshot))
        self.assertEqual(row["env_names"], ["TOKEN"])
        self.assertNotIn("last_health", row)
        self.assertEqual(row["health_exit_code"], 1)
        self.assertNotIn("log_preview", row)
        self.assertEqual(row["cpu"], "3.4%")
        self.assertEqual(snapshot["images"][0]["names"], ["app:latest"])
        self.assertEqual([e["Status"] for e in snapshot["events"]], ["start"])
        self.assertEqual(snapshot["notes"], ["Event limit reached"])
        self.assertEqual(snapshot["errors"], [])

    def test_paths_and_tokens(self):
        for path in ("/var/lib/containers/storage/volumes/pgdata/_data",
                     "/home/ansible/.local/share/containers/storage/volumes/x/_data",
                     "registry.corp.example.mil/site-ee-all:2"):
            self.assertEqual(site_podman.scrub(path, path=True), path)
            raw = {"Config": {"Env": ["KEY=secret-value"]},
                   "Mounts": [{"Source": path, "Destination": "/data/secret-value"}]}
            mount = site_podman.summary(raw)["mounts"][0]
            self.assertEqual((mount["Source"], mount["Destination"]), (path, "/data/[redacted]"))
        for token in ("Ab3+/Xyz" * 5, "eyJheader.eyJbody.signature"):
            self.assertEqual(site_podman.scrub(token), "[redacted]")

    def test_multiline_health(self):
        for output in ['password: |\n  sample-password', '{"api_key":\r\n "sample-key"}', '\nsecond line']:
            logs = [{"ExitCode": 1, "Output": "older"}, {"ExitCode": 0, "Output": output}]
            row = site_podman.summary({"State": {"Health": {"Log": logs}}})
            self.assertEqual(row["health_exit_code"], 0)
            self.assertNotIn("sample", json.dumps(row))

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
            for value in (site_podman.scrub(sample, site_podman.env_values(raw)),):
                self.assertIn("[redacted]", value)
                self.assertNotIn("hidden", value)
            self.assertEqual([row[k] for k in ("name","id","image","state")], ["web1",cid,"app:stable","running"])
            self.assertEqual(row["command"], ["serve","+3 args"])
            self.assertEqual(row["labels"], {"password":"[redacted]","io.podman.note":"result [redacted]","PODMAN_SYSTEMD_UNIT":"web.service"})
        # 1.168.0 field: image-description labels are shown; secret-looking keys and unknown labels stay hidden
        raw["Config"]["Labels"] = {"name": "ubi9/ee", "version": "2.6", "vendor": "Red Hat", "io.k8s.display-name": "EE",
                                   "com.redhat.component": "ee-container", "build-date": "2026-08-20T14:21:33Z",
                                   "io.openshift.tags": "ansible", "custom.thing": "x", "com.redhat.api_token": "hidden"}
        got = site_podman.summary(raw)["labels"]
        for k in ("name", "version", "vendor", "io.k8s.display-name", "com.redhat.component", "build-date", "io.openshift.tags"):
            self.assertNotEqual(got[k], "[redacted]", k)
        self.assertEqual(got["custom.thing"], "[redacted]")
        self.assertEqual(got["com.redhat.api_token"], "[redacted]")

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
            self.assertNotIn(secret, json.dumps(row))
            for output in (site_podman.scrub(line),):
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
        module = Mock(check_mode=False, params=dict(cursors=False, hosts={}, performance={}, job=1, settings={}, days=7,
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
            cur.execute("create table podman_perf_status(host,read_at,mount_at,mounts)")
            cur.execute("insert into podman_perf_status values ('app01',3670,3660,?)",
                        (json.dumps({"/":{"used_kib":45,"capacity_kib":100}}),))
            cur.execute("create table podman_perf(host,minute,metric,instance,value)")
            cur.executemany("insert into podman_perf values ('app01',?,'cpu_total','',?)",
                            [(0, 3), (3600, 7), (3660, 8)])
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
                        self.execute(sql.replace(" ON DUPLICATE KEY UPDATE run_id=run_id",
                                                 " ON CONFLICT(host,owner,payload) DO NOTHING"), args)

                def execute(self, sql, args=()):
                    sql = sql.replace("@@max_allowed_packet", "16000")
                    cur.execute(sql.replace("%s", "?").replace("UTC_TIMESTAMP()", "CURRENT_TIMESTAMP"), args)
                    self.lastrowid = cur.lastrowid

            reports = {"app01": {user: sample(user) for user in ("root", "ansible")},
                       "app02": {"root": {"errors": ["SA-PODINV-01"]}}}
            reports["app01"]["root"]["pcp"] = {"note": ""}
            reports["app01"]["ansible"]["errors"] = ["Event limit reached"]  # older snapshot
            reports["app01"]["root"]["notes"] = ["Event limit reached"]
            reports["app01"]["root"]["containers"][0]["labels"] = {"label": "'" * 20000}
            container = reports["app01"]["root"]["containers"][0]
            container["log_preview"] = ["legacy preview"]
            events = reports["app01"]["root"]["events"]
            events.extend(events[:])
            findings = site_podman_db.save(Cursor(), reports, 23, dict(interval=5, images=50, volumes=25, disk_mbps=200), 7)
            self.assertIn("... truncated", json.dumps(findings))
            self.assertEqual(cur.execute("select count(*) from podman_event where owner='root'").fetchone()[0], 2)
            self.assertEqual(len(findings["app01"]), 2)
            self.assertEqual(findings["app01"][0]["host"], "app01")
            self.assertNotIn("sentinel-secret", json.dumps(findings))
            self.assertEqual(cur.execute("select count(*) from podman_container where run_id=1").fetchone()[0], 0)
            payload = cur.execute("select payload from podman_container where owner='root'").fetchone()[0]
            self.assertNotIn("log_preview", json.loads(payload))
            self.assertNotIn("last_health", json.loads(payload))
            self.assertNotIn("private detail", payload)
            ansible = cur.execute("select payload from podman_container where owner='ansible'").fetchone()[0]
            self.assertNotIn("last_health", json.loads(ansible))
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
            self.assertEqual(next(o for o in host["owners"] if o["owner"] == "root")["notes"], ["Event limit reached"])
            self.assertEqual(host["sparks"]["cpu_total"], [[3600, 7], [3660, 8]])
            self.assertEqual(host["pcp"]["mounts"]["filesystems"]["/"]["used_kib"], 45)
            self.assertFalse(host["partial"])
            self.assertEqual((host["image_bytes"],host["cpu"],host["memory"]), (200,"6.8%","2.00 GiB"))
            self.assertEqual([len(host[k]) for k in ("owners","containers","images","volumes")], [2,2,2,2])
            self.assertIsNone(doc["hosts"][1]["volume_bytes"])
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("update podman_container set payload=? where owner='ansible'",
                           (json.dumps(dict(json.loads(ansible), cpu=None, memory=None, health="healthy")),))
                db.execute("update podman_container set payload=? where owner='root'",
                           (json.dumps(dict(legacy, health="healthy")),))
                db.execute("update podman_owner set payload=? where host='app01' and owner='ansible'",
                           (json.dumps({"errors": ["stats failed"], "notes": ["Event limit reached"]}),))
            partial = next(h for h in containers_page.read(lambda: sqlite3.connect(path), "?")["hosts"]
                           if h["name"] == "app01")
            self.assertEqual((partial["cpu"], partial["memory"], partial["image_bytes"], partial["volume_bytes"]),
                             ("3.4%", "1.00 GiB", 100, 50))
            self.assertEqual(partial["health"], "healthy")
            self.assertTrue(partial["partial"])
            self.assertIn("ansible · stats failed", partial["partial_reason"])
            self.assertIn("CPU missing", partial["partial_reason"])
            _, data = containers_page.events(lambda: sqlite3.connect(path), "app01", "ansible", "a" * 64, "?")
            self.assertEqual([r["Status"] for r in data["events"]], ["start", "create"])
            _, data = containers_page.events(lambda: sqlite3.connect(path), "app01", "root", "a" * 64, "?")
            self.assertEqual(data["events"], [])

    def test_reader_page_and_server_launch_gate(self):
        from test_portal_vinetapp_153 import ViNetAppModelAndRoutesTests, VIEWER_CN, ADMIN_CN
        with tempfile.TemporaryDirectory() as tmp:
            actions = Path(tmp) / "actions.json"
            acts = yaml.safe_load((FILES / "actions.yml").read_text())
            # 1.163.0 gate: a site's own portal_actions naming the PCP template is refused at launch too
            acts["actions"]["site_pcp"] = {"title": "PCP enable", "summary": "x", "area": "Linux",
                                           "aap": {"type": "job", "name": "Linux - PCP enable"}, "vars": {}}
            actions.write_text(json.dumps(acts))
            cfg = sp.Config(dict(PORTAL_DATA=tmp, PORTAL_REPORTS=tmp, PORTAL_ACTIONS=str(actions),
                                 PORTAL_READERS=json.dumps([VIEWER_CN, ADMIN_CN]), PORTAL_ADMINS=json.dumps([ADMIN_CN])))
            self.portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
            self.handler = sp.make_handler(cfg, self.portal, str(FILES / "static"))
            req = ViNetAppModelAndRoutesTests._req
            cfg.page_access_enforce = True
            self.assertEqual(req(self, "GET", "/containers")[0], 403)
            grant_pages(cfg, ["containers"], [VIEWER_CN])
            self.assertIn('id="containers"', req(self, "GET", "/containers")[2])
            self.assertEqual(req(self, "GET", "/api/containers", cn="")[0], 403)
            self.assertEqual(json.loads(req(self, "GET", "/api/containers")[2])["allowed"], [])
            launch = {"vars": {"podman_action": "start", "target": "app01", "podman_user": "ansible",
                               "podman_container": "a" * 64}}
            with patch.object(self.portal, "refresh"), patch.object(self.portal.aap, "call") as call:
                self.assertNotIn("pcp_enable", self.portal.actions)
                self.assertEqual(req(self, "POST", "/api/actions/pcp_enable", cn=ADMIN_CN, body={})[0], 404)
                if "site_pcp" in self.portal.actions:
                    for who in (VIEWER_CN, ADMIN_CN):
                        self.assertIn(req(self, "POST", "/api/actions/site_pcp", cn=who, body={"vars": {}})[0], (403, 404))
                for name, playbook in (("Linux - PCP enable", ""), ("Renamed template", "playbooks/linux_pcp_enable.yml")):
                    row = {"id": 123, "playbook": playbook}
                    result = self.portal.aap._read_labelled("job", "job_templates", row, {}, name, [])
                    self.assertIn("AAP", result.skipped)
                self.assertEqual(req(self, "POST", "/api/actions/podman_action", body=launch)[0], 403)
                launch["vars"]["podman_action"] = "unknown"
                self.assertEqual(req(self, "POST", "/api/actions/podman_action", cn=ADMIN_CN, body=launch)[0], 403)
                call.assert_not_called()

    def test_pcp_link_opens_template_details(self):
        portal = Mock()
        portal.cfg.aap_ui = "https://controller.corp.example.mil"
        portal.aap.call.return_value = (200, {"results": [{"id": 123, "name": "Linux - PCP enable"}]})
        for api, path in (("api/controller/v2/", "/execution/templates/job-template/123/details"),
                          ("api/v2/", "/#/templates/job_template/123/details")):
            portal.aap.api.base = api
            self.assertEqual(sp.Portal.pcp_template_link(portal), portal.cfg.aap_ui + path)
            portal.aap.call.assert_called_with("GET", "job_templates/?name=Linux%20-%20PCP%20enable")

    def test_launch_permissions(self):
        actions, errors = rules.check_actions(yaml.safe_load((FILES / "actions.yml").read_text())["actions"])
        self.assertFalse(errors)
        cfg = Mock(ad_groups=None)
        cfg.admin_allowed.return_value = False
        self.assertFalse(sp.template_allowed(cfg, "viewer", actions["podman_action"], entry=({}, "")))


if __name__ == "__main__":
    unittest.main()
