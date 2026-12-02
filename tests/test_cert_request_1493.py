#!/usr/bin/env python3
"""Regression coverage for certificate routing, ZIP delivery, CSR notes and AAP surveys."""
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

import yaml

from test_aap_templates_vars import T

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins/filter"))
sys.path.insert(0, str(ROOT / "roles/servicenow/library"))
from cert_order_filters import cert_request_bundle, cert_request_csr  # noqa: E402
from site_cert_issued import read_requests  # noqa: E402
from site_cert_request_followup import followup  # noqa: E402

PEM = "-----BEGIN CERTIFICATE REQUEST-----\nZHVtbXk=\n-----END CERTIFICATE REQUEST-----\n"
NEW_PEM = PEM.replace("CERTIFICATE REQUEST", "NEW CERTIFICATE REQUEST")
KEY = "-----BEGIN ENCRYPTED PRIVATE KEY-----\nfixture-key\n-----END ENCRYPTED PRIVATE KEY-----\n"
CSR = {"host": "lnx01", "subject": "OU=PKI, CN=node.example.mil", "sans": ["DNS:node.example.mil"], "csr": PEM}


class RequestTests(unittest.TestCase):
    def test_release_note_distinguishes_vmware_failure_codes(self):
        release = (ROOT / "CHANGELOG.md").read_text().split("## 1.149.3 ", 1)[1].split("\n## ", 1)[0]
        self.assertRegex(release, r"CSR SAN and CN failures[^.]*`SA-VMCERT-23`")
        self.assertRegex(release, r"Maintenance privilege failures[^.]*`SA-VMCERT-22`")

    def test_bundle_names_manifest_and_hash(self):
        rows = [CSR, dict(CSR, host="esx01", csr="metadata\n" + NEW_PEM + "trailer\n" + PEM),
                dict(CSR, csr=PEM + "\n"), dict(CSR, host="key01", csr=PEM + KEY)]
        bundle = cert_request_bundle(rows, "linux", "20261202-0830")
        self.assertEqual(bundle["filename"], "linux-csr-bundle-20261202-0830.zip")
        self.assertEqual(cert_request_bundle(rows[:1], "linux", "20261202-0830"), {})
        self.assertEqual(cert_request_bundle([CSR, rows[-1]], "linux", "20261202-0830"), {})
        with ZipFile(io.BytesIO(base64.b64decode(bundle["b64"]))) as archive:
            self.assertEqual(archive.namelist(), ["lnx01.csr", "esx01.csr", "lnx01-2.csr", "manifest.txt"])
            self.assertEqual(archive.read("lnx01.csr"), PEM.encode())
            self.assertEqual(archive.read("esx01.csr"), (NEW_PEM + PEM).encode())
            records = list(csv.DictReader(archive.read("manifest.txt").decode().splitlines(), delimiter="\t"))
            self.assertEqual(records[0], {"Host": "lnx01", "CN": "node.example.mil", "SANs": "DNS:node.example.mil",
                                          "CSR SHA-256": hashlib.sha256(PEM.encode()).hexdigest(), "File": "lnx01.csr"})
            self.assertEqual(records[2]["CSR SHA-256"], hashlib.sha256(archive.read("lnx01-2.csr")).hexdigest())

    def test_install_reader_skips_bulk_request_zip(self):
        class ServiceNow:
            def get(self, path, params=None):
                if path.endswith("/sc_task"):
                    return []
                if path.endswith("/attachment"):
                    return [{"file_name": "vmware-123-csr-bundle-20261202-0830.zip", "sys_id": "upload-zip"}]
                raise AssertionError("Unexpected download " + path)

        result = read_requests(ServiceNow(), {"exts": ["zip"], "journal": False}, {"stem": "esx01-"},
                               {"read": [], "others": []}, [{"sys_id": "ritm", "number": "RITM01", "state": "1"}],
                               [], False, b"public key", None)
        self.assertEqual(result["status"], "waiting")

    def test_missing_group_suggests_close_name_and_leaves_note(self):
        notes = []

        def call(method, path, body=None):
            if method == "GET":
                return 200, [{"sys_id": "group", "name": "TEAM B"}] if "nameLIKE" in path else []
            notes.append(body["work_notes"])
            return 200, {}

        _, messages = followup(call, {"id": "ritm", "number": "RITM01", "team": "TEAM A", "csr": CSR}, {}, "", False)
        self.assertIn("did you mean TEAM B?", messages[0])
        self.assertEqual(notes, ["please assign to TEAM A"])

    def test_single_csr_work_note_and_opt_out(self):
        notes = []

        def call(method, path, body=None):
            self.assertEqual((method, path), ("PATCH", "table/sc_req_item/ritm"))
            notes.append(body["work_notes"])
            return 200, {}

        csr = cert_request_csr(dict(CSR, csr="metadata\n" + NEW_PEM + "trailer"))
        request = {"id": "ritm", "number": "RITM01", "team": "", "csr": csr}
        self.assertEqual(followup(call, request, {}, "", True), (True, []))
        self.assertEqual(notes, ["CSR for lnx01:\n" + NEW_PEM])
        self.assertEqual(followup(call, request, {}, "", False), (False, []))
        dirty = cert_request_csr(dict(CSR, csr=PEM + KEY))
        self.assertEqual(followup(call, dict(request, csr=dirty), {}, "", True), (False, []))
        self.assertEqual(len(notes), 1)


class SurveyTests(unittest.TestCase):
    def test_setup_writes_inventory_choices_to_all_three_jobs(self):
        catalog = yaml.safe_load((ROOT / "aap/job_templates.yml").read_text())["job_templates"]
        names = {"VMware - certificate request", "Certificate renewal - CSRs", "Windows certificate renewal - CSRs"}
        catalog = [entry for entry in catalog if entry["name"] in names]
        self.assertEqual({entry["name"] for entry in catalog}, names)

        class AAP:
            written = {}

            def call(self, method, path, body=None):
                if method == "POST":
                    self.written[path] = body["spec"]
                    return 200, {}
                if path.endswith("survey_spec/"):
                    return 200, {"spec": [{"variable": "custom", "type": "text"},
                                          {"variable": "cert_request_team", "type": "multiselect",
                                           "choices": "TEAM A", "default": "TEAM A"}] if "/1/" in path else []}
                if method == "GET":
                    return 200, {"survey_enabled": True}
                raise AssertionError((method, path))

        api = AAP()
        setup = T.Templates(api, {"catalog": catalog, "only": [], "overwrite": False,
                                  "cert_request_teams": ["TEAM B"]}, check=False)
        setup.tid = {entry["name"]: i for i, entry in enumerate(catalog, 1)}
        setup.project = 3
        setup.ours_row = {entry["name"]: dict(entry, project=3) for entry in catalog}
        setup.surveys([])
        self.assertEqual(setup.problems, [])
        self.assertEqual(len(api.written), 3)
        for questions in api.written.values():
            by_var = {q["variable"]: q for q in questions}
            team = by_var["cert_request_team"]
            self.assertEqual(team["type"], "multiselect")
            self.assertIn(team["choices"], ("TEAM B", ["TEAM B"]))
            self.assertEqual(team["default"], "")
            self.assertEqual(by_var["cert_request_zip"]["default"], "No")
        self.assertEqual(api.written["job_templates/1/survey_spec/"][0]["variable"], "custom")
        setup.p["cert_request_teams"] = []
        api.written.clear()
        setup.check = True
        setup.surveys([])
        first = catalog[0]["name"]
        self.assertNotIn("cert_request_team", setup.survey_adds[first])
        self.assertIn("would remove cert_request_team", setup.row_of(first)["survey"])
        self.assertEqual(api.written, {})
        setup.check = False
        setup.surveys([])
        self.assertEqual(setup.problems, [])
        self.assertEqual([q["variable"] for q in api.written["job_templates/1/survey_spec/"]],
                         ["custom", "cert_request_zip"])


# Controller-side Ansible regression test with a file-backed ServiceNow stand-in.
# Both the built-in URI calls and the custom module's transport use this recorder.
MOCK_HTTP = r"""
import io
import json
import os
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit


def request(url, method, data=None):
    path = urlsplit(url)
    query = parse_qs(path.query)
    filt = query.get("sysparm_query", [""])[0]
    with open(os.environ["SA_CERTREQ_TEST_EVENTS"], "a+", encoding="utf-8") as file:
        file.seek(0)
        orders = sum("/order_now" in line for line in file)
        if method != "GET":
            file.write(json.dumps([method, url, (data or b"").decode("latin1")]) + "\n")
    status, result = 200, []
    if method == "GET":
        if path.path.endswith("/sys_user_group"):
            team = filt.split("=", 1)[1]
            result = [{"name": team, "sys_id": team[-1]}]
        elif path.path.endswith("/sc_task"):
            result = [{"sys_id": "task-" + filt.split("^")[0][-1]}]
        elif path.path.endswith("/sc_req_item"):
            key = filt[-1]
            result = [{"sys_id": "ritm-" + key, "number": "RITM0" + key}]
    elif method == "POST":
        filename = query.get("file_name", [""])[0]
        if path.path.endswith("/order_now"):
            result = {"request_id": "req-" + str(orders + 1)}
        elif ((filename.endswith(".zip") and query.get("table_sys_id") == ["ritm-1"])
              or (filename.startswith("lnx02-") and filename.endswith(".csr"))):
            status = 403
        else:
            status, result = 201, {"sys_id": "attachment-id"}
    elif method == "PATCH":
        result = json.loads(data)
        if ("assignment_group" in result and "/sc_task/" in path.path
                or result.get("work_notes") == "please assign to TEAM B"):
            status = 403
    return status, {"result": result}


def open_url(url, method, data=None, **kwargs):
    status, result = request(url, method, data)
    if status >= 400:
        raise HTTPError(url, status, "", {}, None)
    response = io.BytesIO(json.dumps(result).encode())
    response.status = status
    return response
"""

MOCK_URI = """
import json
from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.sa_certreq_test_http import request

module = AnsibleModule(argument_spec={"http": {"type": "dict"}}, supports_check_mode=True)
params = module.params["http"]
data = params.get("body")
if data is not None:
    data = (json.dumps(data) if params.get("body_format") == "json" else data).encode()
status, result = request(params["url"], params["method"], data)
cookies = {"session": "fixture-session-cookie"} if "/sc_req_item?" in params["url"] or params["url"].endswith("/order_now") else {}
module.exit_json(status=status, json=result, cookies=cookies)
"""


@unittest.skipUnless(shutil.which("ansible-playbook"), "requires ansible-playbook")
class CatalogRun(unittest.TestCase):
    def test_vmware_mixed_batch_records_ritm_before_terminal_failure(self):
        tasks = yaml.safe_load((ROOT / "roles/vmware_vm/tasks/cert_request.yml").read_text())
        delivery = next(t["block"] for t in tasks if "reserve pending requests and deliver" in t["name"])
        catalog = next(t for t in delivery if "output 1" in t["name"])
        terminal = next(t for t in tasks if "verification or delivery failed" in t["name"])
        error = "SA-VMCERT-23: esx01.example.mil CSR lacks its management IP"
        failed = dict(CSR, status="failed", host="esx01.example.mil", wheres=[], reason=error, code="SA-VMCERT-23")
        valid = dict(CSR, status="made", host="esx02.example.mil", ids=["valid"], file_name="esx02.csr")
        with tempfile.TemporaryDirectory() as tmp:
            role = Path(tmp, "roles/servicenow/tasks")
            role.mkdir(parents=True)
            (role / "cert_csr.yml").symlink_to(ROOT / "roles/servicenow/tasks/cert_csr.yml")
            (role / "cert_order.yml").write_text(yaml.safe_dump([
                {"ansible.builtin.assert": {"that": "_csr_items | map(attribute='host') | list == ['esx02.example.mil']"}},
                {"ansible.builtin.set_fact": {"_co_done": [{"host": valid["host"], "number": "RITM02"}]}},
            ]))
            play = Path(tmp, "request.yml")
            play.write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "vars": {"_vcr_sn_on": True, "_vcr_ritms": {}, "_vcr_outputs_log": [], "_vcr_sn_err": "", "_vcr_dir_err": "",
                         "_vcr_email_errors": [], "servicenow_correlation_prefix": "test",
                         "_vcert": {"due": [{"id": "valid", "name": valid["host"]}]},
                         "_vcert_result": {"host": "vmware", "check": "vmware_certs", "content_type": "text/plain",
                                           "certs": [failed, valid]}},
                "tasks": [catalog, {"name": "RITM available for directory and email", "ansible.builtin.assert": {
                    "that": ["_vcr_ritms == {'esx02.example.mil': 'RITM02'}", "not _vcr_sn_err"],
                    "success_msg": "Valid CSR has its RITM",
                }}, terminal],
            }]))
            env = dict(os.environ, SN_HOST="localhost", ANSIBLE_ROLES_PATH=str(role.parent.parent),
                       ANSIBLE_LOCAL_TEMP=tmp, ANSIBLE_REMOTE_TEMP=tmp)
            proc = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play)], cwd=ROOT, timeout=100, env=env,
                                  text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("Valid CSR has its RITM", proc.stdout)
        self.assertIn("fatal:", proc.stdout)
        self.assertIn(error, proc.stdout.split("fatal:", 1)[1])

    def test_per_csr_orders_with_team_assignment_and_zip_write_refusals(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_role = ROOT / "roles/servicenow"
            test_role = Path(tmp, "roles/servicenow")
            (test_role / "library").mkdir(parents=True)
            (test_role / "tasks").mkdir()
            (test_role / "defaults").symlink_to(source_role / "defaults", target_is_directory=True)
            (test_role / "tasks/cert_request_followup.yml").symlink_to(source_role / "tasks/cert_request_followup.yml")
            tasks = yaml.safe_load((source_role / "tasks/cert_order.yml").read_text())
            for task in next(task["block"] for task in tasks if "block" in task) + tasks:
                if "ansible.builtin.uri" in task:
                    task["test_cert_uri"] = {"http": task.pop("ansible.builtin.uri")}
            (test_role / "tasks/cert_order.yml").write_text(yaml.safe_dump(tasks))
            name = "site_cert_request_followup.py"
            module = (source_role / "library" / name).read_text()
            (test_role / "library" / name).write_text(
                module.replace("from ansible.module_utils.urls import open_url",
                               "from ansible.module_utils.sa_certreq_test_http import open_url"))
            (test_role / "library/test_cert_uri.py").write_text(MOCK_URI)
            (Path(tmp) / "sa_certreq_test_http.py").write_text(MOCK_HTTP)
            events = Path(tmp, "events.jsonl")

            play = Path(tmp, "request.yml")
            hosts = ["lnx01", "lnx02", "esx01", "win01"]
            csrs = [dict(CSR, host=host, file_name=host + ".csr", expires="2026-12-10", retry_txt=True,
                         content_type="text/plain", csr=pem)
                    for host, pem in zip(hosts, [PEM, "metadata\n" + NEW_PEM, PEM, PEM + KEY])]
            csrs[2].update(check="vmware_certs", sans=["esx01.example.mil", "esx01", "192.0.2.10"])
            play.write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "vars": {"_sn_url": "http://localhost", "_sn_user": "user", "_sn_now": "2026-12-02 08:30 UTC",
                         "_csr_items": csrs, "_cert_request_enabled": True, "_cert_request_prefix": "linux",
                         "_cert_request_bundle_location": "on the configured share",
                         "_cat": {"id": "item", "name": "PKI", "answers": {"names": "{host}"}, "csr_var": "csr",
                                  "names_var": "", "errors": []},
                         "_cat_key": "{{ [_sn_url, '', {}, '', ''] | to_json }}",
                         "cert_request_team": ["TEAM A", "TEAM B"],
                         "cert_request_team_hosts": {"TEAM A": ["lnx*"], "TEAM B": ["esx*"]},
                         "cert_request_zip": "Yes"},
                "tasks": [{"ansible.builtin.include_role": {"name": "servicenow", "tasks_from": "cert_order.yml"}}],
            }]))
            cmd = ["ansible-playbook", "-vv", "-i", "localhost,", str(play)]
            env = dict(os.environ, SN_PASSWORD="test-password", SA_CERTREQ_TEST_EVENTS=str(events),
                       ANSIBLE_ROLES_PATH=str(test_role.parent), ANSIBLE_MODULE_UTILS=tmp,
                       ANSIBLE_LOCAL_TEMP=tmp, ANSIBLE_REMOTE_TEMP=tmp)
            dry = subprocess.run(cmd + ["--check"], cwd=ROOT, timeout=100, env=env,
                                 text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertEqual(dry.returncode, 0, dry.stdout)
            self.assertEqual(events.read_text(), "")
            self.assertIn("esx01 | esx01-exp20261210.csr | would order it for TEAM B", dry.stdout)
            proc = subprocess.run(cmd, cwd=ROOT, timeout=100, env=env, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            sent = [json.loads(line) for line in events.read_text().splitlines()]

        self.assertIn("INFO SA-CERTREQ-01", proc.stdout)
        self.assertIn("INFO SA-CERTREQ-02", proc.stdout)
        self.assertIn("INFO SA-CERTREQ-03", proc.stdout)
        self.assertIn("INFO SA-CERTREQ-05: win01 CSR file also holds a private key - not copied", proc.stdout)
        self.assertNotIn("fixture-session-cookie", proc.stdout)
        self.assertNotIn("fixture-key", proc.stdout)
        self.assertNotIn("fixture-key", json.dumps(sent))
        orders = [json.loads(body)["variables"] for method, url, body in sent if url.endswith("/order_now")]
        self.assertEqual([o["names"] for o in orders], hosts)
        notes = [(url.rsplit("/", 1)[-1], json.loads(body)["work_notes"])
                 for method, url, body in sent if method == "PATCH" and "work_notes" in json.loads(body)]
        assignments = [(url.split("/table/")[1].split("?")[0], json.loads(body)["assignment_group"])
                       for method, url, body in sent if method == "PATCH" and "assignment_group" in json.loads(body)]
        self.assertEqual(assignments, [("sc_req_item/ritm-1", "A"), ("sc_task/task-1", "A"),
                                       ("sc_req_item/ritm-2", "A"), ("sc_task/task-2", "A"),
                                       ("sc_req_item/ritm-3", "B"), ("sc_task/task-3", "B"),
                                       ("sc_req_item/ritm-4", "A"), ("sc_task/task-4", "A")])
        self.assertEqual([(ritm, note) for ritm, note in notes if note.startswith("CSR for ")],
                         [("ritm-1", "CSR for lnx01:\n" + PEM), ("ritm-2", "CSR for lnx02:\n" + NEW_PEM)])
        self.assertIn(("ritm-3", "CSR SANs for esx01: esx01.example.mil, esx01, 192.0.2.10\nCSR for esx01:\n" + PEM), notes)
        bundle_name = "linux-csr-bundle-20261202-0830.zip"
        self.assertIn(("ritm-1", "CSR bundle %s: on the configured share." % bundle_name), notes)
        for ritm in ("ritm-2", "ritm-4"):
            self.assertIn((ritm, "CSR bundle %s was sent to RITM01 (its work notes say where it is if ServiceNow refused it)" % bundle_name), notes)
        zips = [(url, body.encode("latin1")) for method, url, body in sent if method == "POST" and url.endswith(".zip")]
        self.assertEqual([url.split("table_sys_id=")[1].split("&")[0] for url, _ in zips], ["ritm-1", "ritm-3"])
        self.assertEqual(zips[0][1], zips[1][1])
        with ZipFile(io.BytesIO(zips[0][1])) as archive:
            self.assertEqual(archive.namelist(), ["lnx01.csr", "lnx02.csr", "esx01.csr", "manifest.txt"])
        attachments = [url for method, url, _ in sent if method == "POST" and "table_name=sc_req_item" in url]
        self.assertTrue(any("table_sys_id=ritm-2&file_name=lnx02-exp20261210.txt" in url for url in attachments))
        for ritm, host in enumerate(hosts, 1):
            self.assertTrue(any("table_sys_id=ritm-%d&file_name=%s-" % (ritm, host) in url for url in attachments))


if __name__ == "__main__":
    unittest.main()
