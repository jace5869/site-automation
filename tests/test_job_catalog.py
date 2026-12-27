"""aap/job_templates.yml - the catalog "AAP - set up job templates" makes the job templates from - is the same as
docs/JOB_TEMPLATES.md (names and playbooks) and up to date with its generator, so the two cannot drift; and the credential
kinds read right from the wordings the Variables files use."""
import os
import re
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import gen_job_catalog as g  # noqa: E402


class Catalog(unittest.TestCase):
    def catalog(self):
        import yaml
        with open(os.path.join(ROOT, "aap", "job_templates.yml")) as f:
            return yaml.safe_load(f)["job_templates"]

    def test_refresh_ldap_login(self):
        e = next(e for e in self.catalog() if e["name"] == "Site portal - refresh LDAP login")
        self.assertEqual(e["credentials"], ["machine", "ldap_bind"])
        self.assertEqual(e["area"], "Admin")
        self.assertTrue(e["ask_job_type"])
        self.assertFalse(e["allow_simultaneous"])

    def test_refresh_act_key(self):
        e = next(e for e in self.catalog() if e["name"] == "Site portal - refresh ACT key")
        self.assertEqual(e["credentials"], ["machine", "act_model_key"])
        self.assertEqual(e["optional_credentials"], [])
        self.assertEqual(e["area"], "Admin")
        self.assertTrue(e["ask_job_type"])
        self.assertFalse(e["allow_simultaneous"])

    def test_up_to_date(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "gen_job_catalog.py"), "--check"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(r.returncode, 0, r.stdout.decode())

    def test_certificate_target_surveys(self):
        import yaml
        with open(os.path.join(ROOT, "aap", "job_templates.yml")) as f:
            doc = yaml.safe_load(f)
        entries = {entry["name"]: entry for entry in doc["job_templates"] + doc["workflows"]}
        for name, variable, required in (
            ("VMware - certificate request", "vmware_cert_request_for", False),
            ("VMware - certificate install - check", "vmware_cert_install_for", False),
            ("vCenter and ESXi certificate install, with an approval", "vmware_cert_install_for", False),
        ):
            question = next(q for q in entries[name]["survey"] if q["variable"] == variable)
            self.assertEqual((question["type"], question["required"], question["choices"]),
                             ("multiselect", required, [g.CERT_PICK_EMPTY]))
            self.assertFalse(question.get("default"))
        approved = entries["VMware - certificate install - approved"]
        self.assertFalse(approved.get("survey"))

    def test_the_same_templates_as_the_docs(self):
        docs = [(n, "playbooks/" + p) for n, p, _, _ in g.doc_rows()]
        cat = [(e["name"], e["playbook"]) for e in self.catalog()]
        self.assertEqual(cat, docs)
        self.assertGreater(len(cat), 100)
        self.assertEqual(len(set(n for n, _ in cat)), len(cat))                    # each name once
        for _, pb in cat:
            self.assertTrue(os.path.isfile(os.path.join(ROOT, pb)), pb)

    def test_each_entry_is_whole(self):
        kinds = set(k for _, k in g.KINDS)
        for e in self.catalog():
            self.assertIn(e["ee"], ("all", "windows", "network"), e["name"])
            self.assertIn(e["area"], g.AREAS, e["name"])
            self.assertTrue(set(e["credentials"] + e["optional_credentials"]) <= kinds, e["name"])
            self.assertFalse(set(e["credentials"]) & set(e["optional_credentials"]), e["name"])
            if e["variables_file"]:
                self.assertTrue(os.path.isfile(os.path.join(ROOT, e["variables_file"])), e["name"])
        names = [e["name"] for e in self.catalog()]
        self.assertIn("AAP - set up job templates", names)                       # it makes its own template too

    def test_one_section_per_platform(self):
        """Every job template and workflow of the catalog is in one of the twelve areas, by the portal's name rules (first match wins)."""
        import yaml
        with open(os.path.join(ROOT, "aap", "job_templates.yml")) as f:
            doc = yaml.safe_load(f)
        self.assertEqual(g.AREAS, ("Linux", "Windows", "Active Directory", "VMware", "Horizon", "NetApp", "Network", "STIG", "Certificates",
                                   "Tickets & incidents", "ACT", "Admin"))
        seen = set()
        for kind in ("job_templates", "workflows"):
            self.assertTrue(doc[kind])
            for e in doc[kind]:
                self.assertIn(e.get("area"), g.AREAS, "%s %s" % (kind, e["name"]))
                self.assertEqual(e["area"], g.area_of(e["name"]), e["name"])
                seen.add(e["area"])
        self.assertEqual(seen, set(g.AREAS))                                         # none empty
        area = dict((e["name"], e["area"]) for k in ("job_templates", "workflows") for e in doc[k])
        for name, want in (("Active Directory health report", "Active Directory"), ("ACT - triage finding", "ACT"), ("NetApp - expand a volume", "NetApp"),
                           ("VM - deploy from ServiceNow ticket", "VMware"), ("Horizon - user help", "Horizon"), ("AAP - set up job templates", "Admin"),
                           ("fapolicyd denials", "Linux"), ("Service - restart", "Linux"), ("Windows certificate report", "Certificates"),
                           ("Weekly compliance", "STIG"), ("Daily health", "Linux"), ("ServiceNow tickets", "Tickets & incidents"),
                           ("Windows health check", "Windows")):
            self.assertEqual(area[name], want, name)

    def test_the_credential_wordings(self):
        cases = {"Machine, MariaDB monitor (optional)": (["machine"], ["mariadb"]),
                 "STIG Manager API (optional)": ([], ["stigman_api"]),
                 "Red Hat Ansible Automation Platform (optional); STIG Manager API (only for Keycloak's address)": ([], ["aap", "stigman_api"]),
                 "Machine, STIG Manager API, ACT model key (with answer_keys_act)": (["machine", "stigman_api"], ["act_model_key"]),
                 "Machine (Machine (Windows) for Windows hosts), ACT model key (not with log_analysis_act: false)":
                     (["machine", "act_model_key"], ["machine_windows"]),
                 "Machine, ServiceNow API (for the work notes)": (["machine", "servicenow"], []),
                 "Machine (ACT model key with use_act)": (["machine"], ["act_model_key"]),
                 "Machine, STIG Manager API; Windows file share with check_stig_evaluate_answers": (["machine", "stigman_api"], ["windows_share"]),
                 "Machine for the Cisco devices (network_cli), Palo Alto PAN-OS API, Network config git repository (ServiceNow API: only "
                 "with net_config_tickets)": (["machine", "panos", "net_git"], ["servicenow"]),
                 "none (ACT model key for the ACT options)": ([], ["act_model_key"]),
                 "VMware vCenter (read-only + Global > Diagnostics), ACT model key": (["vmware", "act_model_key"], []),
                 "Machine (Keystore password, SQL Server (certificate inventory): optional)": (["machine"], ["keystore", "sqlserver"]),
                 "Machine (Windows) (SQL Server (certificate inventory): optional)": (["machine_windows"], ["sqlserver"]),
                 "ServiceNow API, Red Hat Ansible Automation Platform (optional)": (["servicenow"], ["aap"]),
                 "Machine and VMware vCenter (read-only), both": (["machine", "vmware"], []),
                 "Machine (and VMware vCenter with patch_snapshot)": (["machine"], ["vmware"]),
                 "STIG Manager API (read-only is enough; with stigman_ckl_import_auto the client that writes), Windows file share":
                     (["stigman_api", "windows_share"], []),
                 # 1.107.0 (review): how it logs in, not a condition - the Machine credential is needed
                 "Machine (with sudo)": (["machine"], []),
                 "Machine (with sudo); ACT model key with fapolicyd_act": (["machine"], ["act_model_key"])}
        for text, (req, opt) in cases.items():
            got = g.kinds_of(text)
            self.assertEqual((sorted(got[0]), sorted(got[1])), (sorted(req), sorted(opt)), text)
        self.assertEqual(g.kinds_of("Machine, Red Hat Ansible Automation Platform", windows=True), (["machine_windows", "aap"], []))

    def test_hourly_insights(self):
        by = {e["name"]: e for e in self.catalog()}
        full = by["ServiceNow - ticket insights"]
        hourly = by["ServiceNow - ticket insights (about to breach)"]
        for key in ("playbook", "credentials", "optional_credentials", "variables_file"):
            self.assertEqual(hourly[key], full[key])
        self.assertEqual(hourly["copy_of"], full["name"])
        self.assertEqual(hourly["extra_vars"], {"servicenow_insights_mode": "breach"})
        self.assertFalse(hourly["allow_simultaneous"])
        self.assertFalse(hourly["ask_variables"])
        self.assertFalse(hourly.get("survey"))
        self.assertNotEqual(hourly["description"], full["description"])

    def test_the_launch_contract(self):
        # docs/SETUP_AAP.md's own section over what the credentials suggest (Codex)
        by = dict((e["name"], e) for e in self.catalog())
        self.assertFalse(by["ServiceNow health"]["ask_limit"])                 # "no Prompt on launch": it runs on the controller
        self.assertEqual(by["ServiceNow health"]["optional_credentials"], ["machine_windows", "mariadb"])     # one Machine
        self.assertEqual(by["ServiceNow health - nodes"]["optional_credentials"], ["mariadb", "machine"])
        for n in ("Patch hosts", "Apply approved ACT fix", "Database health - MariaDB / MySQL", "ServiceNow - test ticket"):
            self.assertTrue(by[n].get("ask_job_type"), n)
        self.assertFalse(by["Troubleshoot"].get("ask_job_type"))
        for n in g.LAUNCH_DOCS:
            self.assertIn(n, by)                                       # each name still a template of the docs
        self.assertTrue(by["ServiceNow - ticket insights"]["ask_variables"])
        self.assertFalse(by["Network device certificate renewal"]["ask_limit"])
        self.assertTrue(by["AAP - move templates to another inventory"].get("ask_job_type"))   # "Check first"
        demand = by["ServiceNow - demand sync"]
        self.assertEqual(demand["credentials"], ["servicenow", "report_db"])
        self.assertFalse(demand["ask_variables"])
        self.assertFalse(demand.get("survey"))
        self.assertFalse(demand["allow_simultaneous"])
        publish = by["ServiceNow - demand publish"]
        self.assertEqual(publish["credentials"], ["servicenow_api_writer", "report_db"])
        self.assertFalse(publish["ask_variables"])
        question, = publish["survey"]
        self.assertEqual((question["variable"], question["type"], question["required"], question["max"]),
                         ("demands_publish_id", "text", False, 19))
        self.assertEqual([e["name"] for e in self.catalog() if e.get("portal_actions")],
                         ["Disk - space request", "Site portal - open ticket", "Certificate renewal - CSRs",
                          "Windows certificate renewal - CSRs", "Podman - container action",
                          "NetApp - delete snapshots", "NetApp - snapshot reclaim estimate", "ServiceNow - demand publish"])
        for template, action, credential in (("NetApp - delete snapshots", "delete", "ontap_write"),
                                             ("NetApp - snapshot reclaim estimate", "estimate", "ontap")):
            entry = by[template]
            self.assertEqual(entry["credentials"], [credential])
            self.assertEqual(entry["portal_actions"], ["netapp_snapshot_" + action])
            self.assertFalse(entry["ask_variables"])
            survey = entry["survey"][0]
            self.assertEqual((survey["variable"], survey["type"]), ("netapp_snapshot_picks", "multiselect"))

            if action == "delete":
                confirm = entry["survey"][1]
                self.assertEqual((confirm["variable"], confirm["required"], confirm["min"], confirm["max"]),
                                 ("netapp_snapshot_confirm", False, 64, 64))
            else:
                self.assertEqual(len(entry["survey"]), 1)

    def test_areas_and_portal(self):
        by = dict((e["name"], e) for e in self.catalog())
        self.assertEqual(by["STIG drift report"]["area"], "STIG")
        self.assertEqual(by["Active Directory health report"]["area"], "Active Directory")   # not ACT
        self.assertEqual(by["VM - restart"]["area"], "VMware")
        self.assertEqual(by["ACT - triage finding"].get("made_by"), "AAP - set up portal actions")
        self.assertTrue(by["STIG recheck"].get("portal"))
        self.assertEqual(by["ServiceNow health - nodes"].get("extra_vars"), {"servicenow_health_part": "nodes"})

    # ---- 1.79.11: the descriptions aap_templates_describe writes
    LABELS = (("does", "Does"), ("targets", "Targets"), ("produces", "Produces"), ("supports", "Supports"))
    WRITES = re.compile(r"\b(writes?|changes?|Reads only|Read-only)\b", re.I)

    def lines(self, d):
        return ["** %s: %s" % (label, d.get(k) or "") for k, label in self.LABELS]

    def test_every_template_has_a_description(self):
        """Every entry: Does, Targets, Produces, Supports - each line (with its label) at most 160 characters, one line,
        plain text; Supports says the run constraint and what it writes (a missing one fails here)."""
        import yaml
        with open(os.path.join(ROOT, "aap", "job_descriptions.yml")) as f:
            source = yaml.safe_load(f)
        cat = self.catalog()
        self.assertEqual(sorted(source["templates"]), sorted(e["name"] for e in cat))         # none missing, none left over
        for e in cat:
            d = e.get("description") or {}
            for k, _ in self.LABELS:
                self.assertTrue(str(d.get(k) or "").strip(), "%s: no %s" % (e["name"], k))
            for line in self.lines(d):
                self.assertLessEqual(len(line), 160, "%s: %s" % (e["name"], line))
                self.assertNotIn("\n", line)
                self.assertFalse(re.search(r"\b(purchase|buy|cost)\b", line, re.I), line)
            self.assertTrue(d["supports"].startswith("Run constraint="), e["name"])
            self.assertTrue(self.WRITES.search(d["supports"]), e["name"])

    def test_workflows(self):
        """The catalog's workflows: a name each, once; their steps' playbooks there; the four lines as the templates'."""
        import yaml
        with open(os.path.join(ROOT, "aap", "job_templates.yml")) as f:
            wfs = yaml.safe_load(f).get("workflows") or []
        self.assertGreater(len(wfs), 10)
        self.assertEqual(len(set(w["name"] for w in wfs)), len(wfs))
        sw = [w for w in wfs if w["name"].startswith("Service watch")]
        self.assertTrue(sw and "playbooks/service_watch.yml" in sw[0]["playbooks"])          # the user's: found by its steps too
        for w in wfs:
            self.assertTrue(w["playbooks"], w["name"])
            for pb in w["playbooks"]:
                self.assertTrue(os.path.isfile(os.path.join(ROOT, pb)), "%s: %s" % (w["name"], pb))
            for line in self.lines(w["description"]):
                self.assertLessEqual(len(line), 160, "%s: %s" % (w["name"], line))
            self.assertTrue(w["description"]["supports"].startswith("Run constraint="), w["name"])

    def test_vendored(self):
        """1.79.11d: ACT's own playbooks - every one in vendor/act/ansible/playbooks has an entry, its file there, the four
        lines as the templates'; never in job_templates (never made)."""
        import glob
        import yaml
        with open(os.path.join(ROOT, "aap", "job_templates.yml")) as f:
            doc = yaml.safe_load(f)
        ven = doc.get("vendored") or []
        have = sorted(os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(ROOT, "vendor", "act", "ansible", "playbooks", "*.yml")))
        self.assertEqual(sorted(v["playbook"] for v in ven), have)
        made = set(e["playbook"] for e in doc["job_templates"])
        for v in ven:
            self.assertNotIn(v["playbook"], made)
            self.assertNotIn(v["name"], set(e["name"] for e in doc["job_templates"]))
            for line in self.lines(v["description"]):
                self.assertLessEqual(len(line), 160, "%s: %s" % (v["name"], line))
                self.assertFalse(re.search(r"\b(purchase|buy|cost)\b", line, re.I), line)
            self.assertTrue(v["description"]["supports"].startswith("Run constraint="), v["name"])
            self.assertTrue(self.WRITES.search(v["description"]["supports"]), v["name"])

    def test_the_text_written(self):
        """The module's five lines: the labels, the cap, the Contact line only from the settings."""
        import importlib.util
        for name in ("site_aap",):
            spec = importlib.util.spec_from_file_location("ansible.module_utils." + name, os.path.join(ROOT, "plugins", "module_utils", name + ".py"))
            mod = importlib.util.module_from_spec(spec)
            sys.modules["ansible.module_utils." + name] = mod
            spec.loader.exec_module(mod)
        spec = importlib.util.spec_from_file_location("site_aap_describe", os.path.join(ROOT, "roles", "aap_templates", "library", "site_aap_describe.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        d = {"does": "Checks.", "targets": "Linux hosts", "produces": "a report", "supports": "Run constraint=Read-only; writes nothing " + "x" * 300}
        t = m.text_of(d, "", "")
        self.assertEqual(t.splitlines()[0], "** Does: Checks.")
        self.assertEqual(len(t.splitlines()), 4)                                    # no Contact line without the settings
        self.assertEqual(len(t.splitlines()[3]), 160)                               # the cap
        self.assertTrue(m.text_of(d, "OPS", "").endswith("** Contact: Owner=OPS"))
        self.assertTrue(m.text_of(d, "OPS", "DEV").endswith("** Contact: Owner=OPS, Developer=DEV"))
        self.assertEqual(m.text_of({"does": ""}, "OPS", "DEV"), "")
        sa = sys.modules["ansible.module_utils.site_aap"]               # 1.79.19: the matcher, shared with the renames
        self.assertTrue(sa.vars_have("---\nservicenow_health_part: nodes\n", {"servicenow_health_part": "nodes"}))
        self.assertTrue(sa.vars_have('{"servicenow_health_part": "nodes"}', {"servicenow_health_part": "nodes"}))
        self.assertFalse(sa.vars_have("servicenow_health_part: all\n", {"servicenow_health_part": "nodes"}))
        # (Codex) parsed, not searched: a comment after the value is fine, a commented-out line is not set
        self.assertTrue(sa.vars_have("servicenow_health_part: nodes   # the Linux nodes\n", {"servicenow_health_part": "nodes"}))
        self.assertFalse(sa.vars_have("# servicenow_health_part: nodes\n", {"servicenow_health_part": "nodes"}))
        self.assertFalse(sa.vars_have("{not yaml: [", {"servicenow_health_part": "nodes"}))


if __name__ == "__main__":
    unittest.main()
