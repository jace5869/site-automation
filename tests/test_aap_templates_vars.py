#!/usr/bin/env python3
"""AAP - set up job templates: a catalog template's fixed Variables (1.83.1, P2-1). A template in AAP whose
fixed settings are missing or changed differs (never "already right"); bringing it right sets only those keys, the rest of
its Variables kept. tests/portal_setup/run_aap_templates_test.sh runs it against a stand-in AAP.
    python3 tests/test_aap_templates_vars.py"""
import json
import os
import sys
import unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "roles", "aap_templates", "library"))
sys.path.insert(0, os.path.join(REPO, "plugins", "module_utils"))
import ansible.module_utils  # noqa: E402
import site_aap  # noqa: E402
sys.modules.setdefault("ansible.module_utils.site_aap", site_aap)
ansible.module_utils.site_aap = site_aap
import site_aap_workflows  # noqa: E402 - 1.92.0: site_aap_templates takes NEVER_ALONE from it
sys.modules.setdefault("ansible.module_utils.site_aap_workflows", site_aap_workflows)
ansible.module_utils.site_aap_workflows = site_aap_workflows
import site_aap_templates as T  # noqa: E402

FIXED = {"check_stig_update_workflow": "true", "check_stig_update_plan_var": "stigman_update_plan_windows"}


class ActCredentials(unittest.TestCase):
    def test_catalog_setup(self):
        with open(os.path.join(REPO, "aap/job_templates.yml")) as fh:
            catalog = yaml.safe_load(fh)["job_templates"]
        entries = [e for e in catalog if "act_model_key" in (e.get("credentials") or [])]
        self.assertEqual(len(entries), 10)
        kinds = sorted({k for e in entries for k in e["credentials"]})

        from jinja2.nativetypes import NativeEnvironment
        env = NativeEnvironment()
        env.filters["bool"] = bool
        with open(os.path.join(REPO, "roles/aap_templates/tasks/main.yml")) as fh:
            report = next(t for t in yaml.safe_load(fh) if t["name"] == "Job templates | what was done")
        template = env.from_string(report["ansible.builtin.debug"]["msg"])

        def lines(t, **settings):
            return template.render(_at=dict(results=t.results, act_off_count=t.act_off_count()),
                                   ansible_check_mode=t.check, **settings)

        def plan(enabled, key=True, existing=()):
            params = dict(catalog=entries, credentials={k: k for k in kinds if key or k != "act_model_key"},
                          only=[], label_portal="none", variables_dir="", overwrite=False, match=["credentials"],
                          project="SITEA", inventory="SITEA", organization="SITEA", ee={}, create_alias=False)
            if enabled is not None:
                params["site_act_enabled"] = enabled

            writes = []

            class Api:
                def call(self, method, path, body=None):
                    if method != "GET":
                        writes.append((method, path, body))
                        return 201, {"id": len(writes)}
                    if path.endswith("/playbooks/"):
                        return 200, {"results": [e["playbook"] for e in entries]}
                    if path.startswith("job_templates/"):
                        return 200, {"results": list(existing) if path.startswith("job_templates/?") else []}
                    return 200, {"results": [dict(id=1, name="SITEA", organization=1)]}

            t = T.Templates(Api(), params, enabled is not False)

            def credential(name, what):
                if enabled is False:
                    self.assertNotEqual(name, "act_model_key")
                i = kinds.index(name) + 1
                return dict(id=i, name=name, credential_type=i)

            t.cred = credential
            steps = t.plan()
            self.assertFalse(t.problems, t.problems)
            t.steps(steps)
            self.assertFalse(t.problems, t.problems)
            if enabled is False:
                attached = [(path, body["id"]) for _, path, body in writes if path.endswith("/credentials/")]
                self.assertEqual(len(set(path for path, _ in attached)), 10)
                self.assertNotIn(kinds.index("act_model_key") + 1, [i for _, i in attached])
            return t, steps

        for key in (False, True):
            off, steps = plan(False, key)
            self.assertEqual(off.act_off_count(), 10, off.results)
            self.assertEqual(len(steps), 10)
            self.assertEqual(lines(off, site_act_enabled=False)[0], "ACT off: 10 templates set up without the ACT model key")
            existing = []
            for i, (_, entry, fields, creds, _, _) in enumerate(steps):
                expected = entries[i]["credentials"] + entries[i].get("optional_credentials", [])
                self.assertEqual([c[1] for c in creds], [k for k in expected if k != "act_model_key" and k in kinds])
                existing.append(dict(fields, id=i + 1, organization=1, inventory=1, name=entry["name"]))
            updated, fixes = plan(False, key, existing)
            self.assertEqual(updated.act_off_count(), 10)
            self.assertEqual([s[0] for s in fixes], ["fix"] * 10)
            default, original = plan(None, key)
            on, current = plan(True, key)
            self.assertEqual((on.results, current), (default.results, original))
            self.assertEqual(lines(on, site_act_enabled=True), lines(default))
            self.assertEqual(len(current), 8 if key else 0)  # two portal-owned workflow steps
            for step in current:
                expected = step[1]["credentials"] + [k for k in step[1].get("optional_credentials", []) if k in kinds]
                self.assertEqual([c[1] for c in step[3]], expected)

        # A read-only ServiceNow mapping alone must never provision the writer.
        entries = [e for e in catalog if e["name"] == "ServiceNow - demand publish"]
        kinds = ["servicenow", "report_db"]
        missing, steps = plan(True)
        self.assertFalse(steps)
        self.assertIn("servicenow_api_writer", str(missing.results))
        kinds.append("servicenow_api_writer")
        _, (step,) = plan(True)
        self.assertEqual([c[1] for c in step[3]], ["servicenow_api_writer", "report_db"])


class ReadVariables(unittest.TestCase):
    def test_yaml_top_level_keys_only(self):
        text = ('---\ncheck_stig_update_workflow: "true"\n# check_stig_update_plan_var: stigman_update_plan\nsite_list:\n'
                '  - a\nother: 5  # a note\nquoted: \'x y\'\n')
        got = T.vars_of(text)
        self.assertEqual(got["check_stig_update_workflow"], "true")
        self.assertNotIn("check_stig_update_plan_var", got)      # a comment is not a setting
        self.assertEqual(got["other"], "5")
        self.assertEqual(got["quoted"], "x y")

    def test_a_boolean_reads_as_the_catalog_writes_it(self):
        self.assertEqual(T.vars_of("check_stig_update_workflow: true\n")["check_stig_update_workflow"], "true")
        self.assertEqual(T.vars_of('{"check_stig_update_workflow": true}')["check_stig_update_workflow"], "true")

    def test_empty_and_none(self):
        self.assertEqual(T.vars_of(""), {})
        self.assertEqual(T.vars_of(None), {})


class SetVariables(unittest.TestCase):
    def check(self, text):
        out = T.set_vars(text, FIXED)
        d = yaml.safe_load(out) or {}
        for k, v in FIXED.items():
            self.assertEqual(d.get(k), v, out)
        return out, d

    def test_a_missing_key_added_the_person_settings_and_comments_kept(self):
        out, d = self.check('---\ncheck_stig_update_workflow: "true"\n# a person\'s note\nsite_note: mine\n')
        self.assertEqual(d["site_note"], "mine")
        self.assertIn("# a person's note", out)
        self.assertEqual(out.count("check_stig_update_workflow"), 1)

    def test_a_changed_key_replaced_once_with_its_block(self):
        out, d = self.check("---\ncheck_stig_update_plan_var:\n  - x\n  - y\nz: 1\ncheck_stig_update_workflow: false\n")
        self.assertEqual(d["z"], 1)
        self.assertNotIn("- x", out)

    def test_json_stays_json(self):
        out, d = self.check('{"a": 1, "check_stig_update_workflow": "false"}')
        self.assertEqual(json.loads(out)["a"], 1)

    def test_empty(self):
        out, d = self.check("")
        self.assertTrue(out.startswith("---\n"))

    def test_read_back_is_right(self):
        out = T.set_vars("x: 1\n", FIXED)
        have = T.vars_of(out)
        self.assertEqual([k for k in sorted(FIXED) if have.get(k) != T._flat(FIXED[k])], [])



class Areas(unittest.TestCase):
    """One section per platform: the rename skip keeps Network = the Network EE only; an old catalog area's label is named, never taken off."""

    def test_the_rename_skip_is_the_network_ee_only(self):
        import site_aap_rename as R
        for f in (T.areas_of, R.areas_of):
            self.assertEqual(f({"area": "Network", "ee": "all"}), set())                     # Network map, SolarWinds, Cisco UCS: not skipped
            self.assertEqual(f({"area": "Network", "ee": "network"}), {"network"})
            self.assertEqual(f({"area": "VMware", "ee": "all"}), {"vmware"})
            self.assertEqual(f({"area": "Tickets & incidents", "ee": "network"}), {"tickets & incidents", "network"})
            # skip_areas: the area before one section per platform still counts (a site's [Reports] keeps Log analysis out)
            self.assertEqual(f({"area": "Linux", "skip_areas": ["Reports", "Linux"], "ee": "all"}), {"reports", "linux"})
            self.assertEqual(f({"area": "Network", "skip_areas": ["Reports", "Network"], "ee": "all"}), {"reports"})

    def test_the_catalog_keeps_the_old_areas(self):
        import site_aap_rename as R
        with open(os.path.join(REPO, "aap", "job_templates.yml")) as fh:
            cat = dict((e["name"], e) for e in yaml.safe_load(fh)["job_templates"])
        self.assertEqual(cat["Log analysis"]["skip_areas"], ["Reports", "Linux"])
        self.assertIn("reports", T.areas_of(cat["Log analysis"]))
        self.assertIn("reports", R.areas_of(cat["Log analysis"]))
        self.assertIn("disk & services", T.areas_of(cat["Disk - clean up one mount"]))
        self.assertIn("vmware", T.areas_of(cat["Horizon - health report"]))
        self.assertEqual(T.areas_of(cat["Network map"]), {"reports"})                           # Network: only the Network EE
        self.assertNotIn("skip_areas", cat["Health check"])                                    # the same area: none

    def test_a_stale_label_is_never_an_already_right_row(self):
        """A run stopped before a template was looked at: its stale label is said on its own, never as a row ('already right')."""
        s = T.Templates.__new__(T.Templates)
        s.results, s.left_off = [], {}
        s.stale_labels = {"Health check": ["stale portal-area label portal-area:Reports on Health check - remove it by hand"]}

        def boom():
            raise RuntimeError("AAP refused a write")
        s.run_all = boom
        with self.assertRaises(RuntimeError):
            s.run()
        self.assertEqual(s.results, [])
        src = open(os.path.join(REPO, "roles", "aap_templates", "library", "site_aap_templates.py")).read()
        self.assertIn("stale_labels=[x for _, lines in sorted(", src)

    def test_the_old_area_labels(self):
        have = {"portal", "portal-area:Reports", "portal-area:Linux", "portal-area:Custom", "portal-area:disk & services", "Reports"}
        self.assertEqual(T.stale_area_labels(have, "portal-area:", "Linux"), ["portal-area:Reports", "portal-area:disk & services"])
        self.assertEqual(T.stale_area_labels({"portal-area:Linux"}, "portal-area:", "Linux"), [])          # its area now: never named
        self.assertEqual(T.stale_area_labels({"portal-area:VMware"}, "portal-area:", "Horizon"), ["portal-area:VMware"])
        self.assertEqual(T.stale_area_labels({"portal-area:Horizon"}, "portal-area:", "VMware"), [])       # not an old catalog area
        self.assertEqual(T.stale_area_labels(have, "", "Linux"), [])
        self.assertEqual(T.stale_area_labels(have, "portal-area:", ""), [])
        src = open(os.path.join(REPO, "roles", "aap_templates", "library", "site_aap_templates.py")).read()
        self.assertIn("remove it by hand", src)
        with open(os.path.join(REPO, "roles", "aap_templates", "tasks", "main.yml")) as fh:
            self.assertIn("_at.stale_labels", fh.read())


class WindowsInventory(unittest.TestCase):
    """Run the role's planner and writer against an in-memory AAP."""
    def setUp(self):
        self.catalog = [{"name": "Restart", "playbook": "playbooks/win_restart_schedule.yml"},
                        {"name": "Report", "playbook": "playbooks/report.yml", "credentials": ["machine_windows"]},
                        {"name": "Linux", "playbook": "playbooks/health_check.yml", "optional_credentials": ["machine_windows"]}]
        self.params = dict(catalog=self.catalog, organization="Site", project="Project", inventory="Site hosts",
                           inventory_windows="Windows hosts", ee={}, credentials={"machine_windows": "Windows machine"},
                           label_portal="none", only=[], overwrite=False, create_alias=False)
        self.templates = []
        self.writes = []
        self.rows = {"organizations": [{"id": 1, "name": "Site"}, {"id": 2, "name": "Other"}],
                     "projects": [{"id": 3, "name": "Project", "organization": 1}],
                     "inventories": [{"id": 4, "name": "Site hosts", "organization": 1},
                                     {"id": 5, "name": "Windows hosts", "organization": 1},
                                     {"id": 6, "name": "Windows hosts", "organization": 2}],
                     "credentials": [{"id": 7, "name": "Windows machine", "credential_type": 1, "organization": 1}],
                     "job_templates": self.templates}

    def call(self, method, path, body=None):
        path = path.split("?")[0].strip("/")
        if method != "GET":
            self.writes.append((method, path, body))
            if path == "job_templates":
                row = dict(body, id=10 + len(self.templates))
                self.templates.append(row)
                return 201, row
            if method == "PATCH":
                next(t for t in self.templates if t["id"] == int(path.split("/")[1])).update(body)
            return 204, {}
        if path == "projects/3/playbooks":
            return 200, {"results": [e["playbook"] for e in self.catalog]}
        if path.endswith("/credentials"):
            return 200, {"results": self.rows["credentials"]}
        return 200, {"results": self.rows[path]}

    def setup_templates(self, check=False, **params):
        role = T.Templates(self, dict(self.params, **params), check)
        role.run()
        self.assertEqual(role.problems, [])
        self.warnings = role.warnings
        return role.results

    def test_create_and_organization(self):
        self.setup_templates(inventory_windows_organization="Other")
        self.assertEqual([r["inventory"] for r in self.templates], [6, 6, 4])

    def test_limit_cleanup_requires_every_play_to_run_on_the_controller(self):
        self.catalog[:] = [
            dict(name=playbook, playbook="playbooks/%s.yml" % playbook, ask_limit=False)
            for playbook in ("net_cert_renew", "aap_templates_setup", "workflow_gate", "report_web_copy")
        ]
        params = dict(variables_dir=REPO, overwrite=True)
        self.setup_templates(**params)
        for row in self.templates:
            row.update(limit="SITEA,localhost", ask_limit_on_launch=True)
        self.writes.clear()
        rows = self.setup_templates(check=True, **params)
        self.assertEqual(self.writes, [])
        self.assertEqual([r["name"] for r in rows if "limit_change" in r],
                         ["aap_templates_setup", "workflow_gate", "report_web_copy"])
        self.setup_templates(**params)
        self.assertEqual([(row["limit"], row["ask_limit_on_launch"]) for row in self.templates],
                         [("SITEA,localhost", True), ("", False), ("", False), ("", False)])

    def test_portal_access_uses_the_windows_inventory_in_its_own_organization(self):
        user = {"id": 20, "username": "svc_portal"}
        self.rows.update({"users": [user], "inventories/5/access_list": [user], "inventories/6/access_list": []})
        params = dict(portal_user="svc_portal", inventory_windows_organization="Other")
        for check in (True, False):
            self.setup_templates(check=check, **params)
            self.assertEqual(self.warnings, ["Windows templates: the portal's account svc_portal cannot read inventory "
                                             "Windows hosts - their cards stay hidden; give it Read on that inventory"])
            if check:
                self.assertEqual(self.writes, [])
        self.writes.clear()
        self.rows["inventories/6/access_list"] = [user]
        self.setup_templates(**params)
        self.assertEqual(self.writes, [])
        self.assertEqual(self.warnings, [])

    def test_unknown_account_is_reported_once_without_blocking_setup(self):
        self.rows["users"] = []
        self.setup_templates(portal_user="unknown")
        self.assertEqual(len(self.templates), 3)
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("not checked", self.warnings[0])
        self.setup_templates(portal_user="unknown", inventory_windows="")
        self.assertEqual(self.warnings, [])

    def test_check_run_and_repeat(self):
        self.setup_templates(inventory_windows="")
        self.templates[-1]["inventory"] = 6      # keep a Linux template's site-specific inventory
        self.writes.clear()
        rows = self.setup_templates(check=True)
        self.assertEqual(self.writes, [])
        self.assertEqual([r["inventory"] for r in self.templates], [4, 4, 6])
        self.assertEqual([r["inventory_change"] for r in rows if "inventory_change" in r],
                         ["would set inventory of Restart from Site hosts to Windows hosts",
                          "would set inventory of Report from Site hosts to Windows hosts"])
        self.setup_templates()
        self.assertEqual(self.writes, [("PATCH", "job_templates/10", {"inventory": 5}),
                                       ("PATCH", "job_templates/11", {"inventory": 5})])
        self.assertEqual([r["inventory"] for r in self.templates], [5, 5, 6])
        self.writes.clear()
        self.setup_templates()
        self.assertEqual(self.writes, [])

    def test_inventory_move_requires_setup_project(self):
        self.setup_templates(inventory_windows="")
        report = self.templates[1]
        report["project"] = 99
        self.writes.clear()
        rows = self.setup_templates(check=True, only=["Report"])
        self.assertFalse(any("inventory_change" in row for row in rows))
        self.setup_templates(only=["Report"])
        self.assertEqual(self.writes, [])
        self.assertEqual(report["inventory"], 4)

    def test_empty_setting_preserves_existing_inventory(self):
        self.setup_templates()
        self.writes.clear()
        self.setup_templates(inventory_windows="")
        self.assertEqual(self.writes, [])

    def test_a_linux_job_with_a_windows_catalog_name(self):
        self.setup_templates(inventory_windows="")
        self.templates[0]["playbook"] = "playbooks/health_check.yml"
        self.writes.clear()
        self.setup_templates(only=["Restart"])
        self.assertEqual(self.writes, [])

    def test_only_windows_can_be_created_without_general_inventory(self):
        self.setup_templates(only=["Restart"], inventory="")
        self.assertEqual(self.templates[0]["inventory"], 5)


class KeepAttached(unittest.TestCase):
    """1.159.2: keep_attached [aap] (Site portal - deploy / check): the portal's own AAP credential, attached by AAP - set up
    credentials, stays on an existing template - never taken off for the mapped one, even with overwrite or match;
    a new template gets the mapped one; other kinds are brought right as before."""
    def setUp(self):
        WindowsInventory.setUp(self)
        self.catalog[:] = [{"name": "Portal", "playbook": "playbooks/site_portal_deploy.yml",
                            "credentials": ["machine", "aap"], "keep_attached": ["aap"]},
                           {"name": "Plain", "playbook": "playbooks/health_check.yml", "credentials": ["machine", "aap"]}]
        self.rows["credentials"] = [{"id": 7, "name": "Linux machine", "credential_type": 1, "organization": 1},
                                    {"id": 8, "name": "AAP reader", "credential_type": 9, "organization": 1},
                                    {"id": 9, "name": "AAP - site portal", "credential_type": 9, "organization": 1},
                                    {"id": 6, "name": "Old machine", "credential_type": 1, "organization": 1}]
        self.attached = {}
        self.params.update(credentials={"machine": "Linux machine", "aap": "AAP reader"}, inventory_windows="")

    def call(self, method, path, body=None):
        p = path.split("?")[0].strip("/")
        if p.startswith("job_templates/") and p.endswith("/credentials"):
            tid = int(p.split("/")[1])
            if method == "GET":
                return 200, {"results": [c for c in self.rows["credentials"] if c["id"] in self.attached.get(tid, [])]}
            self.writes.append((method, p, body))
            have = self.attached.setdefault(tid, [])
            if body.get("disassociate"):
                have.remove(body["id"])
            else:
                have.append(body["id"])
            return 204, {}
        return WindowsInventory.call(self, method, path, body)

    setup_templates = WindowsInventory.setup_templates

    def test_portal_ask_act_optional_key(self):
        with open(os.path.join(REPO, "aap/job_templates.yml")) as fh:
            self.catalog[:] = [t for t in yaml.safe_load(fh)["job_templates"] if t["name"] == "Site portal - deploy"]
        self.assertIn("act_model_key", self.catalog[0]["optional_credentials"])
        self.params["credentials"]["act_model_key"] = "ACT model key"
        self.params["variables_dir"] = ""
        self.setup_templates(site_act_enabled=False)  # even a stale mapping must never trigger a lookup
        self.assertEqual(sorted(self.attached[10]), [7, 8])
        self.rows["credentials"].append(dict(id=11, name="ACT model key", credential_type=11, organization=1))
        self.setup_templates(site_act_enabled=True, overwrite=True)
        self.assertEqual(sorted(self.attached[10]), [7, 8, 11])
        self.setup_templates(site_act_enabled=False, overwrite=True)
        self.assertEqual(sorted(self.attached[10]), [7, 8, 11])

    def test_new_template_gets_the_mapped_one(self):
        self.setup_templates()
        self.assertEqual(sorted(self.attached[10]), [7, 8])
        self.assertEqual(sorted(self.attached[11]), [7, 8])

    def test_existing_template_keeps_its_aap_credential(self):
        self.setup_templates()
        for tid in (10, 11):
            self.attached[tid] = [6, 9]           # another Machine, and the portal's own AAP credential
        for params in (dict(overwrite=True), dict(match=["credentials"])):
            self.attached[10], self.attached[11] = [6, 9], [6, 9]
            self.writes.clear()
            rows = self.setup_templates(check=True, **params)
            self.assertEqual(self.writes, [])
            portal = next(r for r in rows if r["name"] == "Portal")
            self.assertIn("credential aap: AAP - site portal kept", portal.get("also", ""))
            self.assertNotIn("credential aap", json.dumps(portal.get("diff") or {}))
            rows = self.setup_templates(**params)
            portal_writes = [w for w in self.writes if w[1] == "job_templates/10/credentials"]
            self.assertNotIn(9, [w[2]["id"] for w in portal_writes])     # never taken off
            self.assertNotIn(8, [w[2]["id"] for w in portal_writes])     # the mapped one never put on
            if params.get("overwrite"):
                self.assertEqual(sorted(self.attached[10]), [7, 9])      # machine (another kind) brought right
                self.assertEqual(sorted(self.attached[11]), [7, 8])      # no keep_attached: replaced as before
            else:                                                         # match only adds: one of a type there stays
                self.assertEqual(sorted(self.attached[10]), [6, 9])
                self.assertEqual(sorted(self.attached[11]), [6, 9])

    def test_kept_alone_is_already_right(self):
        self.setup_templates()
        self.attached[10] = [7, 9]
        self.writes.clear()
        rows = self.setup_templates(overwrite=True, only=["Portal"])
        self.assertEqual(self.writes, [])
        portal = next(r for r in rows if r["name"] == "Portal")
        self.assertEqual(portal.get("action"), "right")
        self.assertIn("kept", portal.get("also", ""))


if __name__ == "__main__":
    unittest.main()
