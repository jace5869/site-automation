#!/usr/bin/env python3
"""Offline tests of the Sources command, volume and live reload."""
import fcntl
import json
import os
from pathlib import Path
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/site_portal_stack"
sys.path[:0] = [str(ROLE / "files"), str(ROOT / "plugins/module_utils"), str(ROOT / "plugins/filter")]
import site_portal as portal
import ops_sources
import wall_live as live
import wall_model as model
import wall_sources as sources

NAME = "vc01.sitea.corp.example.mil"
KEY = "vcenter:" + NAME
CANARY = "fictional-source-canary-1980"


def login(src):
    src.about = {"apiType": "VirtualCenter", "version": "8.0.3"}
    src.instance_uuid = "same"
    src.login_ok = True


class Sources(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data, self.secret = self.root / "data", self.root / "secret"
        self.data.mkdir()
        self.journal = self.data / "wall-backoff.json"
        self.path = self.secret / sources.SECRET
        env = patch.dict(os.environ, PORTAL_DATA=str(self.data), PORTAL_SOURCES_SECRET_DIR=str(self.secret),
                         PORTAL_SOURCES="1", PORTAL_SOURCES_DOMAINS="corp.example.mil",
                         PORTAL_WALL_VCENTER_LOGIN='{"verify":false}', PORTAL_WALL_ONTAP_LOGIN='{}')
        env.start()
        self.addCleanup(env.stop)
        portal.write_wall_token(str(self.data), "1" * 32)
        self.request = dict(op="add", kind="vcenter", name=NAME, user="svc-read", password=CANARY, by="SITEA",
                            job=123, cred_id=41, cred_name="SITEA read",
                            logins=[dict(id=41, name="SITEA read", kind="vcenter", user="svc-read")])
        self.logs = []
        self.c = live.Collector([], state_file=str(self.journal), log=self.logs.append, fleet=True)
        self.addCleanup(self.c.stop)

    def call(self, op="add", **kw):
        with patch.object(live.VcenterSource, "_login", login):
            return sources.run(dict(self.request, op=op, **kw))

    def test_plain_named_volume(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        argv = next(t["ansible.builtin.command"]["argv"] for t in tasks
                    if "site-portal-sources-secret" in t.get("ansible.builtin.command", {}).get("argv", []))
        self.assertEqual(argv, ["podman", "volume", "create", "--ignore", "site-portal-sources-secret"])

    def test_fresh_no_settings(self):
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        for arg in ("site-portal-data", "--wall-token"):
            task = next(t for t in tasks if arg in t.get("ansible.builtin.command", {}).get("argv", []))
            self.assertIn("or _portal_sources_on | bool", task["when"])
        self.assertTrue(self.journal.exists() and (self.data / live.TOKEN_FILE).exists())
        self.c.start()
        self.c.stop()
        self.assertFalse(self.c.stopped or self.c.off or self.c.sources)

    def test_cli_and_files(self):
        script = """
import sys, wall_sources as w
def login(src):
    src.about = {'apiType':'VirtualCenter','version':'8.0.3'}
    src.instance_uuid = 'same'
w.live.VcenterSource._login = login
sys.exit(w.main())
"""
        proc = subprocess.run([sys.executable, "-c", script], cwd=ROLE / "files", input=json.dumps(self.request),
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(CANARY not in proc.stdout + proc.stderr + str(proc.args))
        self.assertEqual(len(proc.stdout.splitlines()), 1)
        result = json.loads(proc.stdout)
        self.assertTrue(result["ok"])
        self.assertEqual([x["id"] for x in result["checks"]], ["dns", "port", "cert", "login", "version"])
        self.assertEqual(self.secret.stat().st_mode & 0o777, 0o700)
        for f in (self.path, self.data / sources.LIST, self.data / sources.PICKS):
            self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        for f in self.root.rglob("*"):
            if f.is_file():
                self.assertEqual(CANARY.encode() in f.read_bytes(), f == self.path)

    def test_no_journal_change_on_refusal_and_fixed_errors(self):
        before = self.journal.stat().st_mtime_ns, self.journal.read_bytes()
        for error, code in [(live.AuthError(CANARY), 3), (socket.gaierror(CANARY), 1), (TimeoutError(CANARY), 2),
                            (ssl.SSLCertVerificationError(CANARY), 5), (ValueError(CANARY), 4)]:
            with patch.object(live.VcenterSource, "_login", side_effect=error):
                answer = sources.run(dict(self.request, op="test"))
            self.assertEqual(answer["code"], "SA-SRC-%02d" % code)
            self.assertTrue(CANARY not in json.dumps(answer))
            self.assertEqual(before, (self.journal.stat().st_mtime_ns, self.journal.read_bytes()))
        self.assertFalse(self.c.stopped)
        self.assertFalse(sources.read_sources(self.secret, sources.SECRET))

    def test_domain_and_settings(self):
        for name in ("badcorp.example.mil", "192.0.2.1", "vc01", "bad-.corp.example.mil", NAME + ":443",
                     NAME + "..", "-a.corp.example.mil", "a" * 64 + ".corp.example.mil", "a@corp.example.mil"):
            self.assertEqual(self.call(name=name)["code"], "SA-SRC-13")
        self.assertTrue(self.call("test", name="CORP.EXAMPLE.MIL.")["ok"])
        with patch.dict(os.environ, PORTAL_WALL_VCENTER_LOGIN=json.dumps(dict(hosts=[NAME + ":443"]))):
            self.assertEqual(self.call()["code"], "SA-SRC-06")
        self.assertTrue(self.call(name=NAME.upper() + ".")["ok"])
        self.assertEqual(self.call()["code"], "SA-SRC-06")
        with patch.object(live.VcenterSource, "poll", return_value={}):
            self.c.cycle()
            self.assertTrue(self.c.sources[0].ctx.check_hostname)
            with patch.dict(os.environ, PORTAL_SOURCES_DOMAINS="other.corp.example.mil"):
                self.c.cycle()
                self.assertFalse(self.c.sources)
        self.assertTrue(self.call("remove")["ok"])

    def test_disabled_and_new_login_pick_list(self):
        with patch.dict(os.environ, PORTAL_SOURCES="0"):
            self.assertFalse(self.call()["ok"])
            self.assertFalse(self.path.exists())
        self.assertTrue(self.call("test", logins=[])["ok"])
        self.assertEqual(json.loads((self.data / sources.PICKS).read_text())["items"], self.request["logins"])
        self.assertFalse(sources.read_sources(self.secret, sources.SECRET))
        with patch.object(live.VcenterSource, "_login", side_effect=live.AuthError(CANARY)):
            self.assertFalse(sources.run(dict(self.request, op="test", logins=[]))["ok"])
        self.assertFalse(json.loads((self.data / sources.PICKS).read_text())["items"])

    def test_untrusted_fault_does_not_reach_live_log_or_journal(self):
        self.call()
        with patch.object(live.VcenterSource, "poll", side_effect=live.AuthError(CANARY)):
            self.c.cycle()
        self.assertTrue(self.c.stopped)
        self.assertTrue(CANARY not in self.journal.read_text() + str(self.logs) + str(self.c.view()))

    def test_ontap_metadata_fits_reader(self):
        self.call()
        for field in ("version", "uuid"):
            with self.subTest(field=field):
                cluster = dict(name="SITEA", version={"full": "9.12"}, uuid="id")
                cluster[field] = {"full": "9" * 129} if field == "version" else "u" * 129
                with patch.object(live.OntapSource, "_get", return_value=cluster):
                    result = self.call(kind="ontap", name=field + ".corp.example.mil")
                rows, damaged, err = ops_sources.SourcesStore(self.data).read_sources()
                self.assertFalse(damaged, err)
                self.assertIn(KEY, [r["id"] for r in rows])
                if result["ok"]:
                    self.assertLessEqual(len(rows[-1][field]), 128)
                else:
                    self.assertEqual(result["code"], "SA-SRC-04")

    def test_failed_construction(self):
        with patch.object(sources, "source", side_effect=ValueError()):
            self.assertEqual(self.call("test")["code"], "SA-SRC-04")

    def test_empty_settings(self):
        for raw in ("", "broken"):
            with self.subTest(raw=raw), patch.dict(os.environ, PORTAL_WALL_VCENTER_LOGIN=raw):
                self.assertTrue(self.call("test")["ok"])

    @patch.object(live.VcenterSource, "poll", return_value={})
    def test_interrupted_add_needs_both_files(self, poll):
        self.call()
        path = self.data / sources.LIST
        saved = path.read_bytes()
        path.unlink()
        self.c.cycle()
        poll.assert_not_called()
        path.write_bytes(saved)  # Add completes without another change to the secret
        self.c.cycle()
        poll.assert_called_once()
        sources.write(self.data, sources.LIST, {"sources": []})
        self.c.cycle()
        self.assertFalse(self.c.sources)
        self.call("logins")
        self.assertFalse(sources.read_sources(self.secret, sources.SECRET))

    def reads_a_writer_cannot_enter(self):
        """One collector cycle -> the files it read while a writer could not have had the lock."""
        real, blocked = sources.read_sources, []

        def reading(directory, filename):
            # A writer makes the lock file and asks for the exclusive lock first.
            fd = os.open(str(self.secret / ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                blocked.append(filename)
            finally:
                os.close(fd)
            return real(directory, filename)

        with patch.object(sources, "read_sources", reading):
            self.c.cycle()
        return blocked

    @patch.object(live.VcenterSource, "poll", return_value={})
    def test_first_read_without_a_lock_file_is_locked_too(self, poll):
        self.call()
        (self.secret / ".lock").unlink()                         # as on a first start: no writer has left its lock file
        self.assertEqual(self.reads_a_writer_cannot_enter(), [sources.SECRET, sources.LIST])
        self.assertEqual(stat.S_IMODE((self.secret / ".lock").stat().st_mode), 0o600)
        self.assertEqual(len(self.c.sources), 1)

    @patch.object(live.VcenterSource, "poll", return_value={})
    def test_retry_cannot_land_between_the_two_reads(self, poll):
        self.call()                                              # login A is saved ...
        sources.write(self.data, sources.LIST, {"sources": []})  # ... but its Add never reached the list
        self.c.cycle()
        poll.assert_not_called()
        os.utime(str(self.path), ns=(1, 1))
        self.assertEqual(self.reads_a_writer_cannot_enter(), [sources.SECRET, sources.LIST])
        # The retry with another login is at work: the collector keeps its list and blames no file.
        self.assertTrue(self.call(password="login-B")["ok"])
        fd = os.open(str(self.secret / ".lock"), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.c.cycle()
            self.assertFalse(self.c.sources)
        finally:
            os.close(fd)
        self.assertFalse([line for line in self.logs if "damaged" in str(line)])
        self.c.cycle()
        self.assertEqual([s.secret for s in self.c.sources], [("svc-read", "login-B")])
        poll.assert_called_once()

    def test_ontap_and_repair(self):
        with patch.object(live.OntapSource, "_get", return_value={"name": "SITEA", "version": {"full": "9.12"}}):
            self.assertTrue(self.call(kind="ontap")["ok"])
        self.path.unlink()
        self.call("logins")
        entry = json.loads((self.data / sources.LIST).read_text())["sources"][0]
        self.assertEqual(entry["state"], sources.MISSING)
        with patch.object(live.OntapSource, "_get", return_value={"name": "SITEA", "version": {"full": "9.12"}}):
            self.assertTrue(self.call("again", kind="ontap")["ok"])
        (self.data / sources.LIST).unlink()
        self.call("logins")
        self.assertFalse(sources.read_sources(self.secret, sources.SECRET))

    @patch.object(live.VcenterSource, "poll", return_value={})
    def test_reload_sessions_damage_replace_and_stop(self, poll):
        self.call()
        self.c.cycle()
        first = self.c.sources[0]
        self.assertTrue(first.fleet)
        self.c.cycle()
        self.assertIs(self.c.sources[0], first)
        saved = self.path.read_bytes()
        self.path.write_text("{")
        self.c.cycle()
        self.c.cycle()
        self.assertIs(self.c.sources[0], first)
        self.assertEqual(len([x for x in self.logs if x.get("state") == "sources unreadable"]), 1)
        self.path.write_bytes(saved)
        self.call("again", password="fictional-replacement")
        with patch.object(first, "forget") as forget:
            self.c.cycle()
            forget.assert_called_once()
        self.assertIsNot(self.c.sources[0], first)
        self.c._stop_all("stopped")
        poll.reset_mock()
        self.assertEqual(self.call("test", name="vc02.corp.example.mil")["code"], "SA-SRC-07")
        self.assertEqual(self.call(name="vc02.corp.example.mil")["code"], "SA-SRC-07")
        self.assertTrue(self.call("again")["ok"])
        self.c.cycle()
        self.assertEqual(self.c.st[KEY]["state"], "auth")
        self.call("remove")
        self.c.cycle()
        poll.assert_not_called()
        self.assertTrue(self.c.stopped)
        self.assertFalse(self.c.sources or self.c.st or self.c.instances)

    def test_remove_during_poll_and_add_back(self):
        self.call()
        start, resume = threading.Event(), threading.Event()

        def poll(src):
            src.instance_uuid = "same"
            start.set()
            resume.wait(5)
            return {}

        with patch.object(live.VcenterSource, "poll", poll):
            thread = threading.Thread(target=self.c.cycle)
            thread.start()
            self.assertTrue(start.wait(3))
            self.call("remove")
            self.assertIn(KEY, self.c.st)
            resume.set()
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertIn("same", self.c.instances)
            first = self.c.sources[0]
            self.c.cycle()
            self.assertFalse(self.c.sources or self.c.instances or self.c.st)
            self.call()
            self.c.cycle()
            self.assertIsNot(first, self.c.sources[0])

    def test_duplicate_uuid_inventory_and_settings_priority(self):
        self.call()
        other = "vc02.corp.example.mil"
        self.assertTrue(self.call(name=other)["ok"])
        settings = live.VcenterSource(NAME, "settings", "fictional")
        collector = live.Collector([settings])

        def poll(src):
            src.instance_uuid = "same"
            return {"hosts": [{"id": src.name, "name": src.name}]}

        with patch.object(live.VcenterSource, "poll", poll):
            collector.cycle()
            self.assertEqual(len(collector.sources), 2)
            self.assertIs(collector.sources[0], settings)
        with patch.object(live.VcenterSource, "poll", return_value={}):
            collector.cycle()
            collector.cycle()
            self.assertEqual(collector.sources, [settings])
            self.call("remove", name=other)
            collector.cycle()
            self.assertFalse(collector.st[KEY].get("aliases"))

    def test_alerts_close_on_explicit_removal_only(self):
        tracker = model.Tracker()
        tracker.reconcile_sources([KEY, "ontap:" + NAME], 10)
        tracker.update([dict(id="vc:" + NAME, vc=NAME), dict(id="node:" + NAME), dict(id="disk", feed="ontap:" + NAME),
                        dict(id="unrelated", vc="vc02")], 11)
        tracker.update([], 12)
        self.assertEqual(len(tracker.open), 4)
        model.build({"sources": {}, "portal_sources": []}, None, None, {}, tracker, 13)
        self.assertEqual(list(tracker.open), ["unrelated"])
        self.assertTrue(all(c["end"] == 13 and c["why"] == "source removed" for c in tracker.cleared.values()))


if __name__ == "__main__":
    unittest.main()
