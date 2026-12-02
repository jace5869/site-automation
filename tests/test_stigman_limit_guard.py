#!/usr/bin/env python3
"""1.148.4: Limit-proof localhost playbooks (SA-LIMIT-01 & stand-in), catalog coverage for every
localhost playbook, and AAP - set up job templates Limit cleanup + non-catalog detection.

    export TMPDIR=$HOME/.cache/sa-test-tmp PATH=$HOME/.cache/sa-venv222/bin:$PATH
    python3 tests/test_stigman_limit_guard.py
"""
import glob
import json
import os
import subprocess
import sys
import tempfile
import unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
AP = os.environ.get("ANSIBLE_PLAYBOOK", "ansible-playbook")

sys.path.insert(0, os.path.join(REPO, "plugins", "module_utils"))
sys.path.insert(0, os.path.join(REPO, "roles", "aap_templates", "library"))
import ansible.module_utils  # noqa: E402
import site_aap  # noqa: E402
sys.modules.setdefault("ansible.module_utils.site_aap", site_aap)
ansible.module_utils.site_aap = site_aap
import site_aap_workflows  # noqa: E402
sys.modules.setdefault("ansible.module_utils.site_aap_workflows", site_aap_workflows)
ansible.module_utils.site_aap_workflows = site_aap_workflows
import site_aap_templates as T  # noqa: E402
import site_aap_template_workflows as W  # noqa: E402

ENV = dict(
    os.environ,
    ANSIBLE_NOCOLOR="1",
    ANSIBLE_LOCALHOST_WARNING="False",
    ANSIBLE_INVENTORY_UNPARSED_WARNING="False",
    ANSIBLE_HOST_KEY_CHECKING="False",
    ANSIBLE_TIMEOUT="5",
    ANSIBLE_ROLES_PATH=os.pathsep.join(
        os.path.join(REPO, d) for d in ("roles", "vendor/act/ansible/roles")
    ),
)

SA_LIMIT_MSG = (
    "SA-LIMIT-01: this job runs on the AAP side and ignores no Limit - "
    "clear the Limit (template or workflow node) and run again"
)


def run_ap(playbook, inventory, *args):
    return subprocess.run(
        [AP, playbook, "-i", inventory] + list(args),
        cwd=REPO,
        env=ENV,
        capture_output=True,
        text=True,
        timeout=120,
    )


def plays_of(path):
    with open(path, encoding="utf-8") as fh:
        return [p for p in (yaml.safe_load(fh) or []) if isinstance(p, dict) and "hosts" in p]


def is_sa_limit_guard(play):
    h = str(play.get("hosts", "")).strip()
    if h != "all:localhost" and not ("ansible_limit" in h and "localhost" in h):
        return False
    if play.get("gather_facts") is not False or play.get("run_once") is not True:
        return False
    for t in play.get("tasks") or []:
        fail = (t or {}).get("ansible.builtin.fail") or (t or {}).get("fail") or {}
        if isinstance(fail, dict) and "SA-LIMIT-01" in str(fail.get("msg", "")):
            return True
    return False


def is_stand_in_delegate(play):
    hosts = str(play.get("hosts", ""))
    # 1.148.2 stand-in on a local connection (stigman_update.yml): nothing runs on the stand-in host itself
    if "ansible_limit" in hosts and "inventory_hostnames" in hosts and play.get("connection") == "local" \
            and (play.get("vars") or {}).get("ansible_connection") == "local":
        return True
    if "ansible_limit" not in hosts or play.get("run_once") is not True:
        return False
    for t in play.get("tasks") or []:
        inc = (t or {}).get("ansible.builtin.include_role") or (t or {}).get("include_role") or {}
        apply_cfg = inc.get("apply") or {} if isinstance(inc, dict) else {}
        if apply_cfg.get("delegate_to") == "localhost" and apply_cfg.get("run_once") is True:
            return True
    return False


class PlaybookLimitGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.inv = os.path.join(cls.tmp.name, "inv.yml")
        with open(cls.inv, "w", encoding="utf-8") as fh:
            fh.write(
                "all:\n"
                "  hosts:\n"
                "    somehost:\n"
                "      ansible_host: 192.0.2.10\n"
                "      ansible_port: 1\n"
            )

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_stigman_update_limit_uses_stand_in(self):
        """A Limit without localhost (the portal's recheck host) still runs both plays on a stand-in host, never 'no hosts matched'."""
        res = run_ap("playbooks/stigman_update.yml", self.inv, "--list-hosts", "--limit", "somehost")
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertIn("STIG Manager - update", out)
        self.assertIn("Site portal - written to STIG Manager", out)
        self.assertNotIn("hosts (0)", out)
        self.assertNotIn("SA-LIMIT-01", out)

    def test_stigman_update_without_limit_matches_both_plays(self):
        """Without a Limit (or with localhost included), both STIG Manager - update and Site portal plays target localhost."""
        for extra in ([], ["--limit", "somehost,localhost"]):
            res = run_ap("playbooks/stigman_update.yml", self.inv, "--list-hosts", *extra)
            out = res.stdout + res.stderr
            self.assertEqual(res.returncode, 0, out)
            self.assertIn("STIG Manager - update", out)
            self.assertIn("Site portal - written to STIG Manager", out)
            self.assertNotIn("hosts (0)", out)

    def test_report_web_copy_limit_fails_with_sa_limit_01(self):
        res = run_ap("playbooks/report_web_copy.yml", self.inv, "--check", "--limit", "somehost")
        out = res.stdout + res.stderr
        self.assertNotEqual(res.returncode, 0, out)
        self.assertIn("SA-LIMIT-01", out)
        self.assertNotIn("no hosts matched", out)

    def test_workflow_gate_survives_limit(self):
        fake = json.dumps({"workflow_gate_var": "stigman_update_plan", "stigman_update_plan": [{"rule": "V-1"}]})
        res = run_ap("playbooks/workflow_gate.yml", self.inv, "--limit", "somehost", "-e", fake)
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertIn("on to the approval", out)
        self.assertNotIn("no hosts matched", out)
        self.assertNotIn("UNREACHABLE", out)

    def test_vmware_cert_guards_only_localhost_without_limit_and_refuse_limit(self):
        """1.149.2: VMware cert SA-LIMIT-01 guard plays target only localhost when no Limit is set,
        and still fail with SA-VMCERT-01 / SA-LIMIT-01 when a Limit excludes localhost."""
        for pb in (
            "playbooks/vmware_cert_request.yml",
            "playbooks/vmware_cert_install_check.yml",
            "playbooks/vmware_cert_install_approved.yml",
        ):
            with self.subTest(playbook=pb):
                listed = run_ap(pb, self.inv, "--list-hosts")
                out_l = listed.stdout + listed.stderr
                self.assertEqual(listed.returncode, 0, out_l)
                self.assertIn("localhost", out_l)
                self.assertNotIn("somehost", out_l)

                bad = run_ap(pb, self.inv, "--limit", "somehost")
                out_b = bad.stdout + bad.stderr
                self.assertNotEqual(bad.returncode, 0, out_b)
                self.assertIn("SA-VMCERT-01", out_b)
                self.assertIn("SA-LIMIT-01", out_b)
                self.assertNotIn("no hosts matched", out_b)

                inc = run_ap(pb, self.inv, "--list-hosts", "--limit", "somehost,localhost")
                out_i = inc.stdout + inc.stderr
                self.assertEqual(inc.returncode, 0, out_i)
                self.assertNotIn("Could not match supplied host pattern", out_i)

    def test_servicenow_tickets_survives_limit(self):
        fake = json.dumps({
            "site_health": {"somehost": {"status": "ok", "checks": ["disk"], "findings": []}},
            "site_health_targets": ["somehost"],
        })
        res = run_ap("playbooks/servicenow_tickets.yml", self.inv, "--check", "--limit", "somehost", "-e", fake)
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertIn("No findings", out)
        self.assertNotIn("no hosts matched", out)
        self.assertNotIn("UNREACHABLE", out)


class CatalogCoverage(unittest.TestCase):
    def test_every_localhost_playbook_is_covered(self):
        """Every pure-localhost playbook has ask_limit: false in the catalog (and portal spec), and every one
        that AAP may launch from a workflow with prompts.limit: true (or report_web_copy) is Limit-proof."""
        with open(os.path.join(REPO, "aap", "job_templates.yml"), encoding="utf-8") as fh:
            cat = yaml.safe_load(fh)
        with open(os.path.join(REPO, "roles", "site_portal_stack", "files", "workflows.yml"), encoding="utf-8") as fh:
            portal = yaml.safe_load(fh)

        jts_by_pb = {}
        pb_by_jt = {}
        for e in cat["job_templates"]:
            jts_by_pb.setdefault(e["playbook"], []).append(e)
            pb_by_jt[e["name"]] = e["playbook"]

        portal_jts_by_pb = {}
        portal_pb_by_jt = {}
        for t in portal["templates"]:
            portal_jts_by_pb.setdefault(t["playbook"], []).append(t)
            portal_pb_by_jt[t["name"]] = t["playbook"]

        limit_wf_pbs = set()
        for wf in cat.get("workflows") or []:
            if (wf.get("prompts") or {}).get("limit"):
                for n in wf.get("nodes") or []:
                    if n.get("template") in pb_by_jt:
                        limit_wf_pbs.add(pb_by_jt[n["template"]])
        for wf in portal.get("workflows") or []:
            if (wf.get("prompts") or {}).get("limit"):
                for n in wf.get("nodes") or []:
                    if n.get("template") in portal_pb_by_jt:
                        limit_wf_pbs.add(portal_pb_by_jt[n["template"]])

        pure_localhost_pbs = set()
        for path in sorted(glob.glob(os.path.join(REPO, "playbooks", "*.yml"))):
            rel = "playbooks/" + os.path.basename(path)
            plays = plays_of(path)
            if not plays:
                continue
            non_guard = [p for p in plays if not is_sa_limit_guard(p)]
            if non_guard and all(str(p.get("hosts", "")).strip() == "localhost" for p in non_guard):
                pure_localhost_pbs.add(rel)

        # Also include the rewritten stand-in pure-controller playbooks
        limit_launchable = (pure_localhost_pbs & limit_wf_pbs) | {
            "playbooks/stigman_update.yml",
            "playbooks/report_web_copy.yml",
            "playbooks/workflow_gate.yml",
            "playbooks/servicenow_tickets.yml",
        }
        all_controller_pbs = pure_localhost_pbs | limit_launchable

        self.assertGreater(len(pure_localhost_pbs), 80)

        for pb in sorted(all_controller_pbs):
            for e in jts_by_pb.get(pb, []):
                self.assertIs(e.get("ask_limit"), False, "%s (%s) must have ask_limit: false" % (e["name"], pb))
            for t in portal_jts_by_pb.get(pb, []):
                self.assertFalse((t.get("prompts") or {}).get("limit"), "%s (%s) must not prompt for limit" % (t["name"], pb))

        for pb in sorted(limit_launchable):
            path = os.path.join(REPO, pb)
            plays = plays_of(path)
            has_guard = bool(plays) and is_sa_limit_guard(plays[0])
            has_standin = bool(plays) and all(is_stand_in_delegate(p) for p in plays)
            self.assertTrue(
                has_guard or has_standin,
                "%s may be launched with a Limit and must have either an SA-LIMIT-01 guard play or stand-in + delegate_to: localhost" % pb,
            )
            with open(path, encoding="utf-8") as fh:
                self.assertIn("Limit-proof", fh.read(), "%s must justify its Limit-proof approach in a comment" % pb)

        # stigman_update.yml: stand-in hosts pattern, NO guard (the portal workflow passes a Limit)
        su_plays = plays_of(os.path.join(REPO, "playbooks", "stigman_update.yml"))
        self.assertEqual(len(su_plays), 2)
        self.assertFalse(any(is_sa_limit_guard(p) for p in su_plays))
        self.assertEqual(su_plays[0]["name"], "STIG Manager - update")
        self.assertEqual(su_plays[1]["name"], "Site portal - written to STIG Manager")


class AapTemplatesLimitCleanup(unittest.TestCase):
    """site_aap_templates corrects non-empty Limit / ask_limit_on_launch on no-Limit catalog templates and
    reports non-catalog templates running the same playbook as 'not from the catalog - check Limit'."""

    def setUp(self):
        self.catalog = [
            {
                "name": "STIG Manager - update",
                "playbook": "playbooks/stigman_update.yml",
                "credentials": ["stigman_api_writer"],
                "optional_credentials": [],
                "ask_limit": False,
                "ask_variables": True,
                "ask_inventory": False,
                "ee": "all",
                "made_by": "AAP - set up portal actions",
            },
            {
                "name": "Report website - copy",
                "playbook": "playbooks/report_web_copy.yml",
                "credentials": ["aap"],
                "optional_credentials": [],
                "ask_limit": False,
                "ask_variables": False,
                "ask_inventory": False,
                "ee": "all",
            },
            {
                "name": "Health check",
                "playbook": "playbooks/health_check.yml",
                "credentials": [],
                "optional_credentials": [],
                "ask_limit": True,
                "ask_variables": False,
                "ask_inventory": False,
                "ee": "all",
            },
        ]
        self.params = dict(
            catalog=self.catalog,
            organization="Site",
            project="Project",
            inventory="Site hosts",
            inventory_windows="",
            ee={},
            credentials={"stigman_api_writer": "STIG writer", "aap": "AAP cred"},
            label_portal="none",
            only=[],
            overwrite=False,
            create_alias=False,
            needed=["STIG Manager - update"],
            variables_dir=REPO,
        )
        self.templates = []
        self.writes = []
        self.rows = {
            "organizations": [{"id": 1, "name": "Site"}],
            "projects": [{"id": 3, "name": "Project", "organization": 1}],
            "inventories": [{"id": 4, "name": "Site hosts", "organization": 1}],
            "credentials": [
                {"id": 7, "name": "STIG writer", "credential_type": 2, "organization": 1},
                {"id": 8, "name": "AAP cred", "credential_type": 3, "organization": 1},
            ],
            "job_templates": self.templates,
        }

    def call(self, method, path, body=None):
        clean = path.split("?")[0].strip("/")
        if method != "GET":
            self.writes.append((method, clean, body))
            if clean == "job_templates":
                row = dict(body, id=10 + len(self.templates))
                self.templates.append(row)
                return 201, row
            if method == "PATCH":
                next(t for t in self.templates if t["id"] == int(clean.split("/")[1])).update(body)
            return 200, {}
        if clean == "projects/3/playbooks":
            return 200, {"results": [e["playbook"] for e in self.catalog]}
        if clean.endswith("/credentials"):
            tid = int(clean.split("/")[1])
            tpl = next(t for t in self.templates if t["id"] == tid)
            cids = tpl.get("_creds", [])
            return 200, {"results": [c for c in self.rows["credentials"] if c["id"] in cids]}
        return 200, {"results": self.rows[clean]}

    def run_setup(self, check=False, **extra):
        role = T.Templates(self, dict(self.params, **extra), check)
        role.run()
        self.assertEqual(role.problems, [])
        return role

    def test_clears_limit_and_ask_limit_without_overwrite(self):
        self.templates.extend([
            {
                "id": 20,
                "name": "STIG Manager - update",
                "organization": 1,
                "project": 3,
                "playbook": "playbooks/stigman_update.yml",
                "inventory": 4,
                "limit": "somehost",
                "ask_limit_on_launch": True,
                "ask_variables_on_launch": True,
                "ask_inventory_on_launch": False,
                "ask_job_type_on_launch": False,
                "job_type": "run",
                "execution_environment": None,
                "_creds": [7],
            },
            {
                "id": 21,
                "name": "Report website - copy",
                "organization": 1,
                "project": 3,
                "playbook": "playbooks/report_web_copy.yml",
                "inventory": 4,
                "limit": "web01",
                "ask_limit_on_launch": False,
                "ask_variables_on_launch": False,
                "ask_inventory_on_launch": False,
                "ask_job_type_on_launch": False,
                "job_type": "run",
                "execution_environment": None,
                "_creds": [8],
            },
            {
                "id": 22,
                "name": "Health check",
                "organization": 1,
                "project": 3,
                "playbook": "playbooks/health_check.yml",
                "inventory": 4,
                "limit": "linux",
                "ask_limit_on_launch": True,
                "ask_variables_on_launch": False,
                "ask_inventory_on_launch": False,
                "ask_job_type_on_launch": False,
                "job_type": "run",
                "execution_environment": None,
                "_creds": [],
            },
        ])

        # Check mode: no writes, both no-Limit templates planned for fix, host-targeted Health check untouched
        r_check = self.run_setup(check=True)
        self.assertEqual(self.writes, [])
        self.assertEqual(r_check.refused, [])
        by_name = {r["name"]: r for r in r_check.results}
        self.assertEqual(by_name["STIG Manager - update"]["action"], "fix")
        self.assertIn("would clear Limit 'somehost' and would untick prompt for Limit", by_name["STIG Manager - update"]["limit_change"])
        self.assertEqual(by_name["Report website - copy"]["action"], "fix")
        self.assertIn("would clear Limit 'web01'", by_name["Report website - copy"]["limit_change"])
        self.assertEqual(by_name["Health check"]["action"], "right")
        self.assertNotIn("limit_change", by_name["Health check"])

        # Workflow check-mode view sees fixed Limit too
        w = W.Workflows(None, {"overwrite": False, "fixing": {"STIG Manager - update": list(by_name["STIG Manager - update"]["diff"])}}, True)
        w.project_id = 3
        fixed_row = w.fixed(self.templates[0], self.catalog[0])
        self.assertEqual(fixed_row["limit"], "")
        self.assertFalse(fixed_row["ask_limit_on_launch"])

        # Run mode: PATCHes both no-Limit templates, leaves Health check alone
        r_run = self.run_setup(check=False)
        self.assertEqual(
            self.writes,
            [
                ("PATCH", "job_templates/20", {"limit": "", "ask_limit_on_launch": False}),
                ("PATCH", "job_templates/21", {"limit": ""}),
            ],
        )
        self.assertEqual(self.templates[0]["limit"], "")
        self.assertFalse(self.templates[0]["ask_limit_on_launch"])
        self.assertEqual(self.templates[1]["limit"], "")
        self.assertEqual(self.templates[2]["limit"], "linux")
        by_name_run = {r["name"]: r for r in r_run.results}
        self.assertIn("cleared Limit 'somehost' and unticked prompt for Limit", by_name_run["STIG Manager - update"]["limit_change"])
        self.assertIn("cleared Limit 'web01'", by_name_run["Report website - copy"]["limit_change"])

        # Repeat Run: idempotent (zero writes)
        self.writes.clear()
        r_again = self.run_setup(check=False)
        self.assertEqual(self.writes, [])
        self.assertEqual({r["name"]: r["action"] for r in r_again.results}["Report website - copy"], "right")

    def test_detects_non_catalog_handmade_template(self):
        """A hand-made 'STIG Manager update' running playbooks/stigman_update.yml is reported as
        'not from the catalog - check Limit' and never mutated."""
        self.templates.extend([
            {
                "id": 20,
                "name": "STIG Manager - update",
                "organization": 1,
                "project": 3,
                "playbook": "playbooks/stigman_update.yml",
                "inventory": 4,
                "limit": "",
                "ask_limit_on_launch": False,
                "ask_variables_on_launch": True,
                "job_type": "run",
                "execution_environment": None,
                "_creds": [7],
            },
            {
                "id": 99,
                "name": "STIG Manager update",
                "organization": 1,
                "project": 3,
                "playbook": "playbooks/stigman_update.yml",
                "inventory": 4,
                "limit": "somehost",
                "ask_limit_on_launch": True,
                "job_type": "run",
                "execution_environment": None,
                "_creds": [7],
            },
        ])
        role = self.run_setup(check=False, only=["STIG Manager - update"])
        self.assertEqual(self.writes, [])
        self.assertEqual(len(role.non_catalog_templates), 1)
        line = role.non_catalog_templates[0]
        self.assertIn("STIG Manager update", line)
        self.assertIn("playbooks/stigman_update.yml", line)
        self.assertIn("not from the catalog - check Limit", line)
        self.assertEqual(self.templates[1]["limit"], "somehost")


class DocsEntry(unittest.TestCase):
    def test_sa_limit_01_documented(self):
        with open(os.path.join(REPO, "docs", "SETUP_AAP.md"), encoding="utf-8") as fh:
            setup = fh.read()
        self.assertIn("SA-LIMIT-01", setup)
        self.assertIn("not from the catalog - check Limit", setup)
        with open(os.path.join(REPO, "docs", "STIG_DRIFT.md"), encoding="utf-8") as fh:
            drift = fh.read()
        self.assertIn("SA-LIMIT-01", drift)


if __name__ == "__main__":
    unittest.main(verbosity=1)
