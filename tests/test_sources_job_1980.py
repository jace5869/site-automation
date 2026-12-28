#!/usr/bin/env python3
"""The two Sources jobs with a stand-in AAP and a stdin-only podman stub."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLES = ROOT / "roles"
STACK = ROLES / "site_portal_stack"
sys.path[:0] = [str(ROLES / r / "library") for r in ("portal_sources", "aap_portal_setup")]
import test_aap_templates_vars as fixture
import site_aap_portal_setup as setup
import site_aap_sources as job

CANARY = "fictional-canary-for-job-1980"
HOST = "vc01.corp.example.mil"
MACHINE = dict(id=30, credential_type=1)
PICK = dict(id=41, credential_type=2, name="SITEA read", organization=9, inputs=dict(username="svc-read"))
ONTAP = dict(id=42, credential_type=3, name="SITEA ONTAP", organization=8, inputs=dict(username="svc-storage"))


class Aap:
    def __init__(self):
        self.attached = [MACHINE, PICK]
        self.writes = []
        self.status = "successful"
        self.refuse = self.echo = False

    def call(self, method, path, body=None):
        path, _, query = path.partition("?")
        if method != "GET":
            self.writes.append((method, path))
            if path == "credentials/":
                if self.echo:
                    return 400, {"detail": body}
                self.created = body
                return 201, {"id": 51}
            if path == "job_templates/2/launch/":
                self.launch = body
                return 201, {"job": 25}
            return 204, {}
        if path == "jobs/12/":
            return 200, dict(organization=5, project=3)
        if path == "job_templates/":
            items = [dict(id=2, name="Site portal - source login", organization=5, project=3,
                          playbook="playbooks/site_portal_source_login.yml", ask_variables_on_launch=True,
                          ask_credential_on_launch=True)]
        elif path == "credential_types/":
            items = [dict(id=i, name=n) for i, n in enumerate(("Machine", "VMware vCenter", "NetApp ONTAP"), 1)]
        elif path == "credentials/":
            kind = int(parse_qs(query)["credential_type"][0])
            items = [c for c in (PICK, ONTAP) if c["credential_type"] == kind]
        elif path == "job_templates/2/credentials/":
            items = [MACHINE]
        elif path == "jobs/25/credentials/":
            items = self.attached
        elif path == "jobs/25/":
            e = self.launch["extra_vars"]
            answer = dict(op=e["src_op"], ok=not self.refuse, name=e["src_name"], kind=e["src_kind"],
                          cred_id=e["src_cred_id"], code="SA-SRC-03" if self.refuse else "", text="Checked",
                          password=CANARY, checks=[dict(id="login", ok=True, code="", unexpected=CANARY)])
            return 200, dict(status=self.status, artifacts=dict(portal_sources=answer, private=CANARY))
        else:
            raise AssertionError(path)
        return 200, dict(results=items)


class Jobs(unittest.TestCase):
    def setUp(self):
        self.api = Aap()
        self.params = dict(op="test", kind="vcenter", name=HOST, job=12, by="SITEA", cred_id=41,
                           new_user="", src_new_password="")

    def request(self, **kw):
        answer = job.run(self.api, dict(self.params, **kw))
        self.assertTrue(CANARY not in json.dumps([answer, getattr(self.api, "launch", {})]))
        return answer

    def new(self):
        self.api.attached = [dict(id=51, credential_type=2), MACHINE]
        return self.request(cred_id=0, new_user="svc-new", src_new_password=CANARY)

    def test_job_refuses_templates_before_writing(self):
        for field in ("new_user", "src_new_password", "by", "kind", "name", "op"):
            for marker in ("{{ 7*6 }}", "{% if true %}", "{# note #}"):
                with self.subTest(field=field, marker=marker):
                    params = dict(cred_id=0, new_user="svc-read", src_new_password=CANARY)
                    params[field] = marker
                    self.assertEqual(self.request(**params)["code"], "SA-SRC-14")
                    self.assertFalse(self.api.writes)

    def test_omit_template_credential(self):
        for marker in ("{{", "{%", "{#"):
            with patch.dict(ONTAP, name="SITEA " + marker):
                self.assertTrue(self.request()["ok"])
                self.assertEqual([c["id"] for c in self.api.launch["extra_vars"]["src_logins"]], [41])
                self.assertFalse(self.request(kind="ontap", cred_id=42)["ok"])
                self.assertNotIn(marker, json.dumps(self.api.launch))

    def test_job_defaults(self):
        guard, task = yaml.safe_load((ROLES / "portal_sources/tasks/main.yml").read_text())[:2]
        # the marker guard runs first, hidden, with the same lookup as the login job
        self.assertEqual("lookup('site_sources_literal') | bool", guard["ansible.builtin.assert"]["that"])
        self.assertIs(guard["no_log"], True)
        self.assertEqual((ROLES / "portal_sources/lookup_plugins/site_sources_literal.py").read_text(),
                         (ROLES / "site_portal_stack/lookup_plugins/site_sources_literal.py").read_text())
        self.assertNotIn("vars.get(", str(task))
        for name in ("src_kind", "src_name", "src_cred_id", "src_new_user", "src_new_password"):
            self.assertIn(name + " | default(", str(task))

    def test_login_guard_before_templating(self):
        from ansible.parsing.dataloader import DataLoader
        from ansible.plugins.loader import init_plugin_loader, lookup_loader
        from ansible.template import Templar
        try:
            from ansible.template import trust_as_template
        except ImportError:
            trust_as_template = str
        init_plugin_loader()
        lookup_loader.add_directory(str(STACK / "lookup_plugins"))
        first = yaml.safe_load((STACK / "tasks/sources_login.yml").read_text())[0]
        self.assertIs(first.get("no_log"), True)
        expr = trust_as_template("{{ " + first["ansible.builtin.assert"]["that"] + " }}")
        for values, expected in [({"src_by": "SITEA", "src_logins": [{"user": "svc-read"}]}, True),
                                 ({"src_by": trust_as_template("{{ 7*6 }}")}, False),
                                 ({"src_logins": [{"name": trust_as_template("{# note #}")}]}, False),
                                 ({"src_other": trust_as_template("{% if true %}SITEA{% endif %}")}, False)]:
            self.assertIs(Templar(loader=DataLoader(), variables=values).template(expr), expected)

    def test_existing_cross_org_and_allowlisted_artifact(self):
        self.assertTrue(self.request()["ok"])
        self.assertEqual(self.api.launch["credentials"], [30, 41])
        extra = self.api.launch["extra_vars"]
        self.assertEqual(set(extra), {"src_" + k for k in ("op", "name", "kind", "by", "cred_id", "cred_name", "logins")})
        self.assertEqual([x["id"] for x in extra["src_logins"]], [41, 42])
        self.assertEqual(self.request(cred_id=42)["code"], "SA-SRC-10")
        self.api.attached = [MACHINE]
        self.assertTrue(self.request(op="logins", kind="", name="", cred_id=0)["ok"])

    def test_create_only_and_error_echo(self):
        self.assertTrue(self.new()["ok"])
        c = self.api.created
        self.assertEqual(c["organization"], 5)
        self.assertEqual(c["name"], "Site portal source - vcenter %s - 12" % HOST)
        self.assertEqual(c["description"], "Made by Site portal - sources (job 12) for SITEA")
        self.assertTrue(c["inputs"]["password"] == CANARY)
        self.assertNotIn("DELETE", [m for m, _ in self.api.writes])
        self.api = Aap()
        self.api.echo = True
        self.assertEqual(self.new()["code"], "SA-SRC-11")
        self.assertEqual(self.api.writes, [("POST", "credentials/")])

    def test_cleanup_only_own_failed_test(self):
        self.api.refuse = True
        self.assertFalse(self.request()["ok"])
        self.assertFalse(any(m == "DELETE" for m, _ in self.api.writes))
        self.assertFalse(self.new()["ok"])
        self.assertEqual([p for m, p in self.api.writes if m == "DELETE"], ["credentials/51/"])

    def test_cancel_wrong_credential_or_type(self):
        for attached in ([MACHINE], [MACHINE, dict(PICK, credential_type=3)], [MACHINE, PICK, ONTAP]):
            self.api.attached = attached
            self.assertEqual(self.request()["code"], "SA-SRC-11")
            self.assertEqual(self.api.writes[-1], ("POST", "jobs/25/cancel/"))

    def test_capacity_deadline_and_late_success(self):
        for status in ("waiting", "successful"):
            self.api.status = status
            deadline = Mock()
            deadline.run.side_effect = lambda fn, *args: fn(*args)
            deadline.remaining.side_effect = TimeoutError()
            with patch.object(job, "ReadDeadline", return_value=deadline) as budget:
                answer = self.request(op="add")
            budget.assert_called_once_with(300)
            self.assertEqual(answer["code"], "SA-SRC-09")
            self.assertEqual(self.api.writes[-1], ("POST", "jobs/25/cancel/"))

    def test_execute_only_and_wildcard(self):
        params = dict(scorecard={}, spec={}, schedules=[], actions={}, publish=["*"], publish_max=100,
                      portal_user="SITEA", organization="SITEA", project="SITEA", execution_environment="",
                      inventories={"default": "SITEA"})
        s = setup.Setup(None, params, True)
        rows = [dict(id=1, name="Site portal - sources", playbook="playbooks/site_portal_sources.yml", organization=1, project=3),
                dict(id=2, name="renamed", playbook="playbooks/site_portal_source_login.yml", organization=1)]
        s.one_id = lambda *a: 1
        s.by_name = lambda k, n: [dict(id=3, organization=1)] if k == "projects" else [r for r in rows if r["name"] == n]
        s.all = lambda path: rows if path == "job_templates/" else []
        s.grant = Mock()
        self.assertFalse(s.publish_plan()["publish"])
        s.run()
        s.grant.assert_called_once_with("job_templates", 1, "Site portal - sources", ["Execute"], 1)

    def test_execute_only_portal_polls_parent_artifact(self):
        sys.path[:0] = [str(STACK / "files"), str(ROOT / "plugins/filter")]
        import site_portal
        self.api.attached = [MACHINE]
        result = self.request(op="logins", kind="", name="", cred_id=0)
        api = Mock(base="api/controller/v2/")
        api.call.side_effect = [(201, {"job": 12}), (200, {"status": "running"}),
                                (200, {"status": "successful", "artifacts": {"portal_sources": result}})]
        client = site_portal.Aap(Mock(aap_url="https://aap.corp.example.mil"), api=api)
        _, parent = client.call("POST", "job_templates/1/launch/", {"extra_vars": {"src_op": "logins"}})
        path = "jobs/%d/" % parent["job"]
        self.assertEqual(client.call("GET", path)[1]["status"], "running")
        self.assertEqual(client.call("GET", path)[1]["artifacts"]["portal_sources"], result)
        self.assertEqual([x.args[1] for x in api.call.call_args_list], ["job_templates/1/launch/", "jobs/12/", "jobs/12/"])

    def test_catalog_and_real_prompt_fields(self):
        entries = [e for e in yaml.safe_load((ROOT / "aap/job_templates.yml").read_text())["job_templates"]
                   if e["name"] in ("Site portal - sources", "Site portal - source login")]
        first, second = entries
        self.assertEqual(first["credentials"], ["aap"])
        self.assertEqual(second["credentials"], ["machine"])
        self.assertEqual({q["variable"]: q["type"] for q in first["survey"]}["src_new_password"], "password")
        for entry in entries:
            self.assertFalse(entry.get("portal") or entry["allow_simultaneous"])
            self.assertIn(entry["playbook"], fixture.T.NEVER_ALONE)
        params = dict(catalog=entries, credentials={"machine": "machine", "aap": "aap"}, only=[], label_portal="none",
                      variables_dir="", overwrite=False, match=[], project="SITEA", inventory="SITEA",
                      organization="SITEA", ee={}, create_alias=False)
        api = Mock()
        api.call.side_effect = lambda method, path, body=None: (200, {"results":
            [e["playbook"] for e in entries] if path.endswith("/playbooks/") else
            [] if path.startswith("job_templates/") else [dict(id=1, name="SITEA", organization=1)]})
        templates = fixture.T.Templates(api, params, True)
        templates.cred = lambda n, w: dict(id=1, name=n, credential_type=1)
        fields = {e["name"]: f for _, e, f, _, _, _ in templates.plan()}
        self.assertFalse(templates.problems)
        for key in ("ask_variables_on_launch", "ask_credential_on_launch"):
            self.assertTrue(fields[second["name"]][key])

    def test_no_log_and_no_diff(self):
        for path in (ROLES / "portal_sources/tasks/main.yml", STACK / "tasks/sources_login.yml"):
            for task in yaml.safe_load(path.read_text()):
                for t in task.get("block", [task]):
                    if any(x in str(t).lower() for x in ("password", "stdin", "_sources_cli")):
                        self.assertIs(t["no_log"], True)
                        self.assertIs(t["diff"], False)
        self.assertIn("src_new_password=dict(default=\"\", no_log=True)", Path(job.__file__).read_text())

    def test_verbose_job_with_stdin_stub(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            stub = d / "podman"
            stub.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
doc = json.load(sys.stdin)
assert sys.argv[1:] == ['exec','-i','site-portal-app','/bin/sh','/app/start.sh','--sources']
assert doc['password'] == os.environ['VMWARE_PASSWORD'] and doc['user'] == 'svc-read'
Path(__file__).with_name('called').touch()
print(json.dumps(dict(op='test',ok=True,checks=[dict(id='login',ok=True,code='',extra='omit')],password='omit')))
""")
            stub.chmod(0o700)
            play = [dict(name="Sources", hosts="localhost", gather_facts=False, connection="local",
                         vars=dict(src_kind="vcenter", src_op="test", src_name=HOST, src_cred_id=41,
                                   src_cred_name="SITEA", src_by="SITEA", src_logins=[]),
                         tasks=[{"ansible.builtin.include_role": dict(name="site_portal_stack", tasks_from="sources_login.yml")},
                                {"ansible.builtin.assert": dict(that=["_sources_answer.ok", "'password' not in _sources_answer",
                                                                       "'extra' not in _sources_answer.checks[0]"])}])]
            (d / "job.yml").write_text(yaml.safe_dump(play))
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], VMWARE_USER="svc-read", VMWARE_PASSWORD=CANARY,
                       ANSIBLE_ROLES_PATH=str(ROLES), ANSIBLE_LOCAL_TEMP=tmp + "/local", ANSIBLE_REMOTE_TEMP=tmp + "/remote",
                       ANSIBLE_NOCOLOR="1", ANSIBLE_DISPLAY_STATS="true")
            argv = ["ansible-playbook", "-i", "localhost,", "-vvv", str(d / "job.yml")]
            proc = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, cwd=ROOT)
            self.assertTrue(CANARY not in proc.stdout + proc.stderr + str(argv))
            self.assertEqual(proc.returncode, 0, "job 2 did not finish")
            self.assertTrue((d / "called").exists())


if __name__ == "__main__":
    unittest.main()
