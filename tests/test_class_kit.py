#!/usr/bin/env python3
"""Offline class kit contract tests. Real Git tree/archive and loader, fake registry and APIs."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "scripts/class-kit-build.sh"
CLIENT = ROOT / "scripts/stigman-api-client.sh"
LOAD = ROOT / "scripts/airgap-kit-load.sh"
GUIDE = "guides/Site-Automation-Class-Site-Build.pdf"
SCOPES = ["stig-manager:" + s for s in ("collection:read", "stig:read", "user:read", "collection")]


class ClassKit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.env = dict(os.environ, PATH=str(self.work) + os.pathsep + os.environ["PATH"],
                        TMPDIR=str(self.work), PYTHONDONTWRITEBYTECODE="1")
        for key in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
            self.env.pop(key, None)

    def call(self, *args, ok=True):
        result = subprocess.run(args, cwd=self.work, env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def stub(self, name, body):
        path = self.work / name
        path.write_text("#!/bin/bash\nset -eu\n" + body)
        path.chmod(0o755)

    def test_plans(self):
        plan = self.call(BUILD, "--dry-run", "--ee-all", "localhost/custom:3")
        for part in ("repo/", "images/", "collections/", "guides/", "localhost/custom:3", "nginx", "mysql:8.4"):
            self.assertIn(part, plan)
        self.assertIn("SKIPPED", self.call(BUILD, "--no-collections", "--dry-run"))
        plan = self.call(CLIENT, "--dry-run")
        for scope in SCOPES:
            self.assertIn(scope + " -", plan)
        self.assertNotIn("client_secret", plan)
        self.assertEqual(list(self.work.iterdir()), [])

    def fixture(self):
        self.repo = self.work / "source"
        self.repo.mkdir()
        self.call("git", "init", "-q", self.repo)
        for src in (BUILD, ROOT / "tests/check_public.py"):
            dst = self.repo / src.relative_to(ROOT)
            dst.parent.mkdir(exist_ok=True)
            shutil.copy(src, dst)
        for name in ("playbooks/group_vars/all.yml", "playbooks/host_vars/a.yml", "host_vars/site",
                     "inventories/site/hosts.yml", "poam/poam.csv", ".site-local", "logos/a.svg",
                     "files/site-logo.png", "roles/keep/tasks/main.yml", "inventories/example/group_vars/all.yml", "logos/README.md",
                     "docs/group_vars.md", "collections/requirements.yml", GUIDE):
            p = self.repo / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("fixture")
        (self.repo / "VERSION").write_text("1.2.3")
        # Map a pretend release ref to an index tree without committing or tagging.
        self.env["REAL_GIT"] = shutil.which("git")
        self.stub("git", """
case "$1" in
  show-ref) exit 0 ;;
  rev-parse) exec "$REAL_GIT" write-tree ;;
  cat-file) test "$3" = refs/tags/v1.2.3:collections/requirements.yml ;;
  *) exec "$REAL_GIT" "$@" ;;
esac
""")
        self.stub("podman", """
case "$1" in
  image) exit 0 ;;
  save) echo '[]' > manifest.json; tar -cf "$3" manifest.json ;;
  *) exit 1 ;;
esac
""")
        self.stub("ansible-galaxy", """
test "$1 $2" = "collection download"
test -f "$4"
test "$5" = -p
tar -czf "$6/example.tar.gz" --files-from /dev/null
""")
        self.kit = self.work / "site-automation-class-kit-1.2.3"

    def build(self, *flags, ok=True):
        self.call("git", "-C", self.repo, "add", "-A")
        return self.call(self.repo / "scripts" / BUILD.name, *flags, ok=ok)

    def test_archive(self):
        self.fixture()
        self.call("git", "-C", self.repo, "add", "-A")
        (self.repo / "playbooks/group_vars/untracked.yml").write_text("local")
        self.call(self.repo / "scripts" / BUILD.name, "--db-image", "localhost/mariadb:10.11")
        actual = {str(f.relative_to(self.kit / "repo")) for f in (self.kit / "repo").rglob("*") if f.is_file()}
        self.assertEqual(actual, {"playbooks/group_vars/all.yml", "playbooks/host_vars/a.yml", "host_vars/site",
                                  "inventories/site/hosts.yml", "poam/poam.csv", "roles/keep/tasks/main.yml",
                                  "inventories/example/group_vars/all.yml", "logos/README.md",
                                  "docs/group_vars.md", GUIDE, "collections/requirements.yml",
                                  "tests/check_public.py", "scripts/class-kit-build.sh", "VERSION"})
        self.assertIn("complete git archive of v1.2.3 including default settings", (self.kit / "KIT-INDEX.txt").read_text())
        self.assertIn("never copy repo/ over an existing site's tree", (self.kit / "README.txt").read_text())
        self.assertTrue((self.kit / GUIDE).exists())
        self.assertTrue((self.kit / "collections/example.tar.gz").exists())
        self.assertEqual(len(list((self.kit / "images").glob("*.tar"))), 7)
        self.assertIn("PASS", self.call("bash", LOAD, "--kit", self.kit, "--verify-only"))
        (self.kit / "repo/VERSION").write_text("tampered")
        self.assertIn("SA-KIT-03", self.call("bash", LOAD, "--kit", self.kit, "--verify-only", ok=False))

    def test_refusal(self):
        self.fixture()
        for name, value in (("credentials.yml", "data"), (".env", "data"), (".vault_pass", "data"), ("extra.yml", "client_secret: dummyvalue"),
                            ("somefile", "host." + "private" + ".mil")):
            path = self.repo / name
            path.write_text(value)
            self.assertIn(name, self.build("--no-collections", ok=False))
            self.assertFalse(self.kit.exists())
            path.unlink()

    def test_client(self):
        # Mock only the kcadm and HTTPS boundaries. Never persist the generated value.
        self.env.update(PYTHONPATH=str(self.work), SCOPES=json.dumps(SCOPES))
        (self.work / "sitecustomize.py").write_text("""
import io, json, os, subprocess, urllib.request
from pathlib import Path
scopes = json.loads(os.environ["SCOPES"])
state = Path("state")
s = json.loads(state.read_text()) if state.exists() else {"clients": [], "default": [], "rotations": 0}
def run(cmd, input, **kwargs):
    assert cmd[:5] == ["podman", "exec", "-i", "keycloak", "/opt/keycloak/bin/kcadm.sh"]
    verb, path = cmd[5:7]
    assert cmd[7:9] == ["-r", "stigman"]
    out = None
    if verb == "get":
        if path == "clients":
            out = s["clients"]
        elif path.endswith("client-secret"):
            out = {"value": "fixture" + str(991 + s["rotations"])}
        else:
            names = scopes if path == "client-scopes" else s["default"] if "default-" in path else []
            out = [{"name": n, "id": str(scopes.index(n))} for n in names]
    else:
        if path == "clients":
            s["clients"].append(dict(json.loads(input), id="uuid"))
        elif path == "clients/uuid":
            s["clients"][0].update(json.loads(input))
        elif path.endswith("client-secret"):
            s["rotations"] += 1
        else:
            assert path.startswith("clients/uuid/default-client-scopes/")
            s["default"].append(scopes[int(path.split("/")[-1])])
        state.write_text(json.dumps(s))
    return subprocess.CompletedProcess(cmd, 0, json.dumps(out))
subprocess.run = run
class Mock:
    def open(self, req, timeout):
        if req.full_url.endswith("/token"):
            assert b"grant_type=client_credentials" in req.data
            data = {"access_token": "mock", "scope": " ".join(s["default"])}
        else:
            assert req.get_header("Authorization") == "Bearer mock"
            data = {"collectionGrants": [{"collection": {"collectionId": 1}, "roleId": 3}]} if req.full_url.endswith("/user") else [{"name": "SITEA", "collectionId": "1"}]
        return io.BytesIO(json.dumps(data).encode())
urllib.request.build_opener = lambda *a: Mock()
""")
        self.assertIn("missing", self.call(CLIENT, "--check", ok=False))
        self.assertEqual(self.call(CLIENT).count("fixture991"), 1)
        state = self.work / "state"
        old = json.loads(state.read_text())
        self.assertFalse(old["clients"][0]["standardFlowEnabled"])
        self.assertTrue(old["clients"][0]["serviceAccountsEnabled"])
        old["default"].pop()
        state.write_text(json.dumps(old))
        self.assertIn("Missing default scope", self.call(CLIENT, "--check", ok=False))
        self.assertEqual(json.loads(state.read_text()), old)
        self.assertEqual(self.call(CLIENT).count("fixture991"), 1)
        check = self.call(CLIENT, "--check")
        self.assertIn("Manage", check)
        self.assertNotIn("fixture991", check)
        self.assertEqual(self.call(CLIENT, "--rotate-secret").count("fixture992"), 1)
        for p in self.work.rglob("*"):
            if p.is_file():
                self.assertNotRegex(p.read_bytes(), rb"fixture99[12]")

    def test_docs(self):
        doc = ROOT / "docs/CLASS_SITE_BUILD.md"
        text = doc.read_text()
        self.assertEqual(re.findall(r"^## (\d+)\.", text, re.M), list(map(str, range(12))))
        for ref in re.findall(r"\]\(([^)]+)\)", text):
            self.assertTrue((doc.parent / ref).exists(), ref)
        for ref in re.findall(r"(?:^|[ `])((?:aap|ee|scripts|tools|playbooks|inventories)/[\w./-]+)", text, re.M):
            if ref.startswith("inventories/site/"):
                continue
            self.assertTrue(list(ROOT.glob(ref)), ref)
        self.assertTrue((ROOT / GUIDE).is_file())
        settings = yaml.safe_load((doc.parent / "examples/class-site-all.yml").read_text())
        self.assertIs(settings["site_act_enabled"], False)

    def test_syntax(self):
        for script in BUILD, CLIENT:
            self.call("bash", "-n", script)
            if shutil.which("shellcheck"):
                self.call("shellcheck", script)


if __name__ == "__main__":
    unittest.main()
