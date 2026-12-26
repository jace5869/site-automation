#!/usr/bin/env python3
"""Tests for playbooks/site_portal_refresh_act_key.yml (fake podman + systemctl on PATH)."""
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLAYBOOK = "playbooks/site_portal_refresh_act_key.yml"


FAKE_PODMAN = r"""#!/bin/sh
STATE="$STATE"
case "$1 $2" in
  'version --format')
    cat "$STATE/podman_version"
    ;;
  'secret inspect')
    test "$3" = site-portal-act-key || exit 1
    if [ -f "$STATE/fail_inspect" ]; then
      echo "Error: database is locked" >&2
      exit 125
    fi
    if [ -f "$STATE/secret_missing" ]; then
      echo "Error: no such secret" >&2
      exit 1
    fi
    cat "$STATE/hash"
    ;;
  'secret rm')
    test "$3" = site-portal-act-key || exit 1
    echo rm >> "$STATE/events"
    test ! -f "$STATE/fail_rm" || exit 1
    rm -f "$STATE/hash"
    touch "$STATE/secret_missing"
    ;;
  'secret create')
    test "$(stat -c %a "$STATE/cfg/act-key-restart-pending" 2>/dev/null)" = 600 || {
      echo "pending marker missing or wrong mode" >&2
      exit 1
    }
    if [ "$3" = --replace ]; then
      echo create-replace >> "$STATE/events"
    else
      echo create >> "$STATE/events"
    fi
    if [ -f "$STATE/fail_create_once" ]; then
      rm -f "$STATE/fail_create_once"
      echo "Error: storage full; args: $*" >&2
      exit 125
    fi
    sha256sum | cut -d' ' -f1 > "$STATE/hash"
    rm -f "$STATE/secret_missing"
    ;;
  'exec site-portal-app')
    case "$*" in
      *healthz*)
        echo healthz >> "$STATE/events"
        if [ -f "$STATE/fail_health_once" ]; then
          rm -f "$STATE/fail_health_once"
          exit 1
        fi
        if [ -f "$STATE/fail_health" ]; then
          exit 1
        fi
        echo ok
        ;;
      */proc/1/environ*)
        if [ -f "$STATE/active_unreadable" ]; then
          exit 1
        fi
        cat "$STATE/active"
        ;;
      *)
        exit 1
        ;;
    esac
    ;;
  *)
    exit 1
    ;;
esac
"""

FAKE_SYSTEMCTL = r"""#!/bin/sh
STATE="$STATE"
case "$*" in
  *show*)
    echo "LoadState=loaded"
    if [ -f "$STATE/stopped" ]; then
      echo "ActiveState=inactive"
    else
      echo "ActiveState=active"
    fi
    ;;
  *stop*site-portal-app.service*)
    echo stop >> "$STATE/events"
    touch "$STATE/stopped"
    ;;
  *restart*site-portal-app.service*)
    echo restart >> "$STATE/events"
    if [ -f "$STATE/fail_restart_once" ]; then
      rm -f "$STATE/fail_restart_once"
      exit 1
    fi
    rm -f "$STATE/stopped"
    cp "$STATE/hash" "$STATE/active"
    ;;
  *start*site-portal-app.service*)
    echo start >> "$STATE/events"
    rm -f "$STATE/stopped"
    cp "$STATE/hash" "$STATE/active"
    ;;
  *)
    exit 1
    ;;
esac
"""


class TestRefreshActKey(unittest.TestCase):
    def setUp(self):
        self.ap = shutil.which("ansible-playbook")
        if not self.ap:
            self.skipTest("ansible-playbook not on PATH")

    def _setup_env(self, tmp, podman_version="4.9.4", unit_line="Secret=site-portal-act-key,type=env,target=GENAI_KEY",
                   write_unit=True, secret_hash=None, active_hash=None, key_env=None):
        bindir = os.path.join(tmp, "bin")
        cfg = os.path.join(tmp, "cfg")
        home = os.path.join(tmp, "home")
        qdir = os.path.join(home, ".config", "containers", "systemd")
        os.makedirs(bindir, exist_ok=True)
        os.makedirs(cfg, exist_ok=True)
        os.makedirs(qdir, exist_ok=True)
        for name, body in (("podman", FAKE_PODMAN), ("systemctl", FAKE_SYSTEMCTL)):
            path = os.path.join(bindir, name)
            with open(path, "w") as fh:
                fh.write(body)
            os.chmod(path, 0o755)
        with open(os.path.join(tmp, "podman_version"), "w") as fh:
            fh.write(podman_version + "\n")
        with open(os.path.join(tmp, "hash"), "w") as fh:
            fh.write((secret_hash or "old-hash") + "\n")
        with open(os.path.join(tmp, "active"), "w") as fh:
            fh.write((active_hash if active_hash is not None else (secret_hash or "old-hash")) + "\n")
        with open(os.path.join(tmp, "events"), "w") as fh:
            fh.write("")
        if write_unit:
            with open(os.path.join(qdir, "site-portal-app.container"), "w") as fh:
                fh.write("[Container]\nContainerName=site-portal-app\n")
                if unit_line:
                    fh.write(unit_line + "\n")
        env = {k: v for k, v in os.environ.items()
               if k not in ("GENAI_KEY", "GENAI_BETA_KEY", "ASKSAGE_API_KEY", "ASKSAGE_KEY")}
        env.update(
            PATH=bindir + ":" + env.get("PATH", ""),
            STATE=tmp,
            ANSIBLE_NOCOLOR="1",
            ANSIBLE_LOCAL_TEMP=os.path.join(tmp, "ans_local"),
            ANSIBLE_REMOTE_TEMP=os.path.join(tmp, "ans_remote"),
        )
        if key_env:
            env.update(key_env)
        return env, cfg, home

    def _run(self, env, cfg, home, extra_vars=None, args=None):
        cmd = [
            self.ap, "-i", "localhost,", "-c", "local", PLAYBOOK,
            "-e", "target=localhost",
            "-e", "ansible_become=false",
            "-e", "portal_scope=user",
            "-e", "ansible_user_dir=" + home,
            "-e", "portal_config_dir=" + cfg,
            "-e", "portal_ready_retries=1",
            "-e", "portal_ready_delay=0",
        ]
        for ev in (extra_vars or []):
            cmd.extend(["-e", ev])
        if args:
            cmd.extend(args)
        return subprocess.run(cmd, cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def _read(self, path):
        with open(path) as fh:
            return fh.read().strip()

    def _events(self, tmp):
        with open(os.path.join(tmp, "events")) as fh:
            return fh.read().splitlines()

    def _hash_of(self, value):
        return hashlib.sha256(value.encode()).hexdigest()

    def _assert_no_secret(self, output, secret):
        self.assertNotIn(secret, output)
        self.assertNotIn(self._hash_of(secret), output)

    def test_unchanged(self):
        secret = "fake-act-key-unchanged-12345"
        digest = self._hash_of(secret)
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, secret_hash=digest, active_hash=digest, key_env={"GENAI_KEY": secret})
            r = self._run(env, cfg, home, args=["-vv"])
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertIn("ACT key unchanged", r.stdout)
            self.assertEqual(self._events(tmp), [])
            self._assert_no_secret(r.stdout, secret)

    def test_updated_podman_47_plus(self):
        secret = "fake-act-key-rotated-67890"
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, podman_version="4.9.4", secret_hash=self._hash_of("old"),
                                             active_hash=self._hash_of("old"), key_env={"GENAI_KEY": secret})
            r = self._run(env, cfg, home, args=["-vv"])
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertIn("ACT key updated - portal restarted (", r.stdout)
            self.assertEqual(self._events(tmp), ["create-replace", "restart", "healthz"])
            self.assertEqual(self._read(os.path.join(tmp, "hash")), self._hash_of(secret))
            self.assertFalse(os.path.exists(os.path.join(cfg, "act-key-restart-pending")))
            self._assert_no_secret(r.stdout, secret)

    def test_no_key_keeps_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, secret_hash="keep-this-hash", key_env={"GENAI_KEY": "   "})
            r = self._run(env, cfg, home)
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertIn("SA-ASK-10", r.stdout)
            self.assertEqual(self._read(os.path.join(tmp, "hash")), "keep-this-hash")
            self.assertEqual(self._events(tmp), [])

    def test_unknown_provider_stops_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, secret_hash="keep-this-hash", key_env={"GENAI_KEY": "fake-k"})
            r = self._run(env, cfg, home, extra_vars=["site_act_provider=bogus"])
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertIn("SA-ASK-10", r.stdout)
            self.assertEqual(self._read(os.path.join(tmp, "hash")), "keep-this-hash")
            self.assertEqual(self._events(tmp), [])

    def test_site_act_enabled_false(self):
        secret = "fake-act-key-disabled"
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, secret_hash="keep-this-hash", key_env={"GENAI_KEY": secret})
            r = self._run(env, cfg, home, extra_vars=["site_act_enabled=false"])
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertIn("SA-ASK-09", r.stdout)
            self.assertEqual(self._read(os.path.join(tmp, "hash")), "keep-this-hash")
            self.assertEqual(self._events(tmp), [])
            self._assert_no_secret(r.stdout, secret)

    def test_not_deployed_unit_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, write_unit=False, key_env={"GENAI_KEY": "fake-k"})
            r = self._run(env, cfg, home)
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertIn("SA-ASK-11", r.stdout)
            self.assertEqual(self._events(tmp), [])

    def test_not_deployed_secret_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, key_env={"GENAI_KEY": "fake-k"})
            open(os.path.join(tmp, "secret_missing"), "w").close()
            r = self._run(env, cfg, home)
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertIn("SA-ASK-11", r.stdout)
            self.assertEqual(self._events(tmp), [])

    def test_unit_without_secret_or_wrong_env(self):
        for label, line in (
            ("missing", ""),
            ("commented", "# Secret=site-portal-act-key,type=env,target=GENAI_KEY"),
            ("wrong-env", "Secret=site-portal-act-key,type=env,target=ASKSAGE_API_KEY"),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                env, cfg, home = self._setup_env(tmp, unit_line=line, secret_hash="keep-this-hash",
                                                 key_env={"GENAI_KEY": "fake-k"})
                r = self._run(env, cfg, home)
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertIn("SA-ASK-12", r.stdout)
                self.assertIn("Site portal - deploy once", r.stdout)
                self.assertEqual(self._read(os.path.join(tmp, "hash")), "keep-this-hash")
                self.assertEqual(self._events(tmp), [])

    def test_restart_failure_then_rerun_restarts(self):
        secret = "fake-act-key-restart-retry"
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, secret_hash=self._hash_of("old"), active_hash=self._hash_of("old"),
                                             key_env={"GENAI_KEY": secret})
            open(os.path.join(tmp, "fail_restart_once"), "w").close()

            r1 = self._run(env, cfg, home)
            self.assertNotEqual(r1.returncode, 0, r1.stdout)
            self.assertTrue(os.path.exists(os.path.join(cfg, "act-key-restart-pending")))
            self.assertEqual(self._read(os.path.join(tmp, "hash")), self._hash_of(secret))
            self.assertEqual(self._events(tmp), ["create-replace", "restart"])
            self._assert_no_secret(r1.stdout, secret)

            r2 = self._run(env, cfg, home)
            self.assertEqual(r2.returncode, 0, r2.stdout)
            self.assertIn("ACT key loaded - portal restarted (", r2.stdout)
            self.assertFalse(os.path.exists(os.path.join(cfg, "act-key-restart-pending")))
            self.assertEqual(self._events(tmp), ["create-replace", "restart", "restart", "healthz"])
            self._assert_no_secret(r2.stdout, secret)

            r3 = self._run(env, cfg, home)
            self.assertEqual(r3.returncode, 0, r3.stdout)
            self.assertIn("ACT key unchanged", r3.stdout)
            self.assertEqual(self._events(tmp), ["create-replace", "restart", "restart", "healthz"])
            self._assert_no_secret(r3.stdout, secret)

    def test_health_failure_then_rerun_restarts(self):
        secret = "fake-act-key-health-retry"
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, secret_hash=self._hash_of("old"), active_hash=self._hash_of("old"),
                                             key_env={"GENAI_KEY": secret})
            fail_health = os.path.join(tmp, "fail_health")
            open(fail_health, "w").close()

            r1 = self._run(env, cfg, home)
            self.assertNotEqual(r1.returncode, 0, r1.stdout)
            self.assertIn("/healthz", r1.stdout)
            self.assertTrue(os.path.exists(os.path.join(cfg, "act-key-restart-pending")))
            self.assertEqual(self._events(tmp), ["create-replace", "restart", "healthz", "healthz"])
            self._assert_no_secret(r1.stdout, secret)

            os.unlink(fail_health)
            r2 = self._run(env, cfg, home)
            self.assertEqual(r2.returncode, 0, r2.stdout)
            self.assertIn("ACT key loaded - portal restarted (", r2.stdout)
            self.assertFalse(os.path.exists(os.path.join(cfg, "act-key-restart-pending")))
            self.assertEqual(self._events(tmp), ["create-replace", "restart", "healthz", "healthz", "restart", "healthz"])
            self._assert_no_secret(r2.stdout, secret)

    def test_check_mode_changes_nothing(self):
        secret = "fake-act-key-check-mode"
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, secret_hash=self._hash_of("old"), active_hash=self._hash_of("old"),
                                             key_env={"GENAI_KEY": secret})
            r1 = self._run(env, cfg, home, args=["--check"])
            self.assertEqual(r1.returncode, 0, r1.stdout)
            self.assertIn("ACT key would be updated", r1.stdout)
            self.assertEqual(self._read(os.path.join(tmp, "hash")), self._hash_of("old"))
            self.assertFalse(os.path.exists(os.path.join(cfg, "act-key-restart-pending")))
            self.assertEqual(self._events(tmp), [])
            self._assert_no_secret(r1.stdout, secret)

            with open(os.path.join(tmp, "hash"), "w") as fh:
                fh.write(self._hash_of(secret) + "\n")
            with open(os.path.join(tmp, "active"), "w") as fh:
                fh.write(self._hash_of(secret) + "\n")
            r2 = self._run(env, cfg, home, args=["--check"])
            self.assertEqual(r2.returncode, 0, r2.stdout)
            self.assertIn("ACT key unchanged", r2.stdout)
            self.assertEqual(self._events(tmp), [])
            self._assert_no_secret(r2.stdout, secret)

    def test_podman_before_47_path(self):
        secret = "fake-act-key-old-podman"
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, podman_version="4.6.2", secret_hash=self._hash_of("old"),
                                             active_hash=self._hash_of("old"), key_env={"GENAI_KEY": secret})
            r = self._run(env, cfg, home, args=["-vv"])
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertIn("ACT key updated - portal restarted (", r.stdout)
            self.assertEqual(self._events(tmp), ["stop", "rm", "create", "start", "healthz"])
            self.assertEqual(self._read(os.path.join(tmp, "hash")), self._hash_of(secret))
            self.assertFalse(os.path.exists(os.path.join(cfg, "act-key-restart-pending")))
            self._assert_no_secret(r.stdout, secret)

    def test_asksage_fallback_key(self):
        secret = "fake-asksage-fallback-key"
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(
                tmp,
                unit_line="Secret=site-portal-act-key,type=env,target=ASKSAGE_API_KEY",
                secret_hash=self._hash_of("old"),
                active_hash=self._hash_of("old"),
                key_env={"ASKSAGE_KEY": secret},
            )
            r = self._run(env, cfg, home, extra_vars=["site_act_provider=asksage"])
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertIn("ACT key updated - portal restarted (", r.stdout)
            self.assertEqual(self._events(tmp), ["create-replace", "restart", "healthz"])
            self.assertEqual(self._read(os.path.join(tmp, "hash")), self._hash_of(secret))
            self._assert_no_secret(r.stdout, secret)

    def _old_podman(self, tmp, secret, flag):
        open(os.path.join(tmp, flag), "w").close()
        return self._setup_env(tmp, podman_version="4.6.2", secret_hash=self._hash_of("old"),
                               active_hash=self._hash_of("old"), key_env={"GENAI_KEY": secret})

    def test_old_podman_failed_remove_keeps_portal_running(self):
        secret = "fake-act-key-rm-fails"
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._old_podman(tmp, secret, "fail_rm")
            r = self._run(env, cfg, home, args=["-vvv"])
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertIn("the portal runs on the old key", r.stdout)
            self.assertEqual(self._events(tmp), ["stop", "rm", "start"])
            self.assertFalse(os.path.exists(os.path.join(tmp, "stopped")))
            self.assertEqual(self._read(os.path.join(tmp, "hash")), self._hash_of("old"))
            self._assert_no_secret(r.stdout, secret)

    def test_old_podman_failed_create_then_rerun_recovers(self):
        secret = "fake-act-key-create-fails"
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._old_podman(tmp, secret, "fail_create_once")
            r = self._run(env, cfg, home, args=["-vvv"])
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertIn("storage full", r.stdout)
            self.assertIn("rerun Site portal - refresh ACT key", r.stdout)
            self._assert_no_secret(r.stdout, secret)
            open(os.path.join(tmp, "active_unreadable"), "w").close()    # the portal is stopped
            r2 = self._run(env, cfg, home, args=["-vvv"])
            self.assertEqual(r2.returncode, 0, r2.stdout)
            self.assertEqual(self._events(tmp), ["stop", "rm", "create", "create", "start", "healthz"])
            self.assertEqual(self._read(os.path.join(tmp, "hash")), self._hash_of(secret))
            self.assertFalse(os.path.exists(os.path.join(tmp, "stopped")))
            self._assert_no_secret(r2.stdout, secret)

    def test_failed_inspect_is_not_a_missing_secret(self):
        secret = "fake-act-key-inspect-fails"
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._old_podman(tmp, secret, "fail_create_once")
            self._run(env, cfg, home)                                    # leaves the marker behind
            before = self._events(tmp)
            open(os.path.join(tmp, "fail_inspect"), "w").close()
            r = self._run(env, cfg, home)
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertIn("database is locked", r.stdout)
            self.assertIn("Nothing was changed", r.stdout)
            self.assertNotIn("SA-ASK-11", r.stdout)
            self.assertEqual(self._events(tmp), before)

    def test_health_never_answers_says_so(self):
        secret = "fake-act-key-health-down"
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, secret_hash=self._hash_of("old"), key_env={"GENAI_KEY": secret})
            open(os.path.join(tmp, "fail_health"), "w").close()
            r = self._run(env, cfg, home)
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertIn("did not answer /healthz after restart", r.stdout)

    def test_unreadable_active_restarts(self):
        secret = "fake-act-key-unreadable-active"
        digest = self._hash_of(secret)
        with tempfile.TemporaryDirectory() as tmp:
            env, cfg, home = self._setup_env(tmp, secret_hash=digest, active_hash=digest, key_env={"GENAI_KEY": secret})
            open(os.path.join(tmp, "active_unreadable"), "w").close()
            r = self._run(env, cfg, home, args=["--check"])
            self.assertIn("the portal would be restarted to load it", r.stdout)
            self.assertEqual(self._events(tmp), [])
            r = self._run(env, cfg, home)
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertIn("ACT key loaded - portal restarted (", r.stdout)
            self.assertEqual(self._events(tmp), ["restart", "healthz"])
            self._assert_no_secret(r.stdout, secret)


if __name__ == "__main__":
    unittest.main()
