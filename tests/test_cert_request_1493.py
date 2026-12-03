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
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

import yaml

from test_aap_templates_vars import T

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins/filter"))
sys.path.insert(0, str(ROOT / "roles/servicenow/library"))
from cert_order_filters import cert_request_bundle, cert_request_csr  # noqa: E402
from site_cert_catalog_order import attach_member, order_group  # noqa: E402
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

    def test_ordered_request_number_survives_unreadable_ritm(self):
        csr = dict(CSR, key="lnx01", file_name="lnx01.csr", order_name="lnx01-exp20261210.csr")

        def call(method, path, body=None):
            if path.endswith("/order_now"):
                return 200, {"request_id": "req", "request_number": "REQ01"}
            return 200, [{"sys_id": "ritm"}]

        result = order_group(call, [csr], {}, {"id": "pki", "csr_var": ""}, {}, "")
        self.assertEqual(result["rows"]["lnx01"]["status"], "failed")
        self.assertIn("ordered REQ01", result["rows"]["lnx01"]["why"])

    def test_group_upload_failure_leaves_receipt_even_with_zip(self):
        members = [dict(CSR, key=name, host=name, csr_pem=PEM, order_name=name + ".csr",
                        file_name=name + ".csr", content_type="text/plain")
                   for name in ("web01", "web02")]
        uploads = []

        def call(method, path, body=None, mime=None):
            if path.endswith("/order_now"):
                return 200, {"request_id": "req"}
            if path.startswith("now/table/sc_req_item?"):
                return 200, [{"sys_id": "original", "number": "RITM01"}]
            self.assertEqual(method, "POST")
            params = parse_qs(urlsplit(path).query)
            self.assertEqual(params["table_sys_id"], ["original"])
            name = params["file_name"][0]
            uploads.append(name)
            return (403, {}) if name == "web02.csr" and uploads.count(name) == 1 else (201, {"sys_id": name})

        bundle = cert_request_bundle(members, "linux", "run")
        result = order_group(call, members, bundle, {"id": "pki", "csr_var": ""}, {}, "")
        self.assertEqual(uploads, [bundle["filename"], "web01.csr", "web02.csr", "web02.csr.receipt.txt"])
        failed = result["rows"]["web02"]
        self.assertEqual(failed["attachment"], "missing")
        repaired = attach_member(call, members[1], failed["sys_id"], {"number": failed["number"]})
        self.assertNotIn("attachment", repaired)

    def test_configured_csr_extension_and_hostname_case(self):
        from ansible.plugins.filter.core import combine, regex_escape, regex_replace
        from ansible.plugins.test.core import match, search
        from cert_order_filters import cert_catalog_name
        from jinja2 import ChainableUndefined
        from jinja2.nativetypes import NativeEnvironment

        env = NativeEnvironment(undefined=ChainableUndefined)
        env.filters.update(combine=combine, cert_catalog_name=cert_catalog_name, cert_catalog_state=str,
                           regex_escape=regex_escape, regex_replace=regex_replace)
        env.tests.update(match=match, search=search)
        folder = ROOT / "roles/servicenow/tasks"
        order = yaml.safe_load((folder / "cert_order.yml").read_text())
        items = next(t["ansible.builtin.set_fact"]["_co_items"] for t in order if "_co_items" in t.get("ansible.builtin.set_fact", {}))
        row, = env.from_string(items).render(cert_renew_attach_ext=".pem", _csr_items=[
            dict(CSR, file_name="Web01-abcd1234.PEM", expires="2026-12-10")])
        self.assertEqual(row["order_name"], "Web01-abcd1234-exp20261210.PEM")
        name = row["order_name"].upper()
        self.assertIn(name.lower(), row["csr_files"])

        lookup = yaml.safe_load((folder / "cert_on_order.yml").read_text())
        template = next(t["vars"]["_coo_map"] for t in lookup if "_coo_map" in t.get("vars", {}))
        rec = dict(sys_id="original", number="RITM01", state="1")
        files = [dict(table_sys_id="original", file_name=n, sys_id=n) for n in (name + ".RECEIPT.TXT", name)]
        existing, = env.from_string(template).render(cert_renew_attach_ext=".pem",
            _coo_recs={"results": [{"item": rec, "json": {"result": rec}}]},
            _coo_found={"results": [{"item": {"id": "web01", "prefix": "web01-"}, "json": {"result": files}}]})
        self.assertEqual(existing["file_name"], name)
        self.assertEqual(env.from_string(lookup[-1]["loop"]).render(_coo_csr_refs=[existing]), [existing])

    def test_receipt_requires_same_instance_and_live_sys_id(self):
        from jinja2 import ChainableUndefined
        from jinja2.nativetypes import NativeEnvironment
        tasks = yaml.safe_load((ROOT / "roles/servicenow/tasks/cert_order.yml").read_text())
        plan = next(t["ansible.builtin.set_fact"]["_co_plan"] for t in tasks if "_co_plan" in t.get("ansible.builtin.set_fact", {}))
        env = NativeEnvironment(undefined=ChainableUndefined)
        env.filters.update(combine=lambda a, b: dict(a, **b), cert_catalog_state=str)
        row = dict(number="RITM01", sys_id="original", state="1")
        for url, hits, ordered in (("https://old.example.mil", [row], True), ("https://sn.example.mil", [], True),
                                   ("https://sn.example.mil", [row], False)):
            item = dict(CSR, key="member", order_name="host-1234abcd.csr", csr_files=["host-1234abcd.csr", "host-1234abcd.txt"],
                        receipt_files=["host-1234abcd.csr.receipt.txt"], pending_receipt=dict(row, url=url))
            output = env.from_string(plan).render(_sn_url="https://sn.example.mil", _co_recs={"results": []},
                     _co_found={"results": [{"item": item, "json": {"result": []}}]},
                     _co_ledger={"results": [{"item": "original", "json": {"result": hits}}]})
            self.assertEqual(output[0]["order"], ordered)
            self.assertEqual(output[0]["stale_receipt"], not hits)

        item.pop("pending_receipt")
        old = dict(row, sys_id="old", number="RITM00", state="7")
        attachments = [dict(table_sys_id="old", file_name=item["order_name"]),
                       dict(table_sys_id="original", file_name="host-1234abcd.crt"),
                       dict(table_sys_id="original", file_name=item["receipt_files"][0])]
        records = [{"item": rec, "json": {"result": rec}} for rec in (old, row)]

        def plan_with(files):
            return env.from_string(plan).render(_sn_url="https://sn.example.mil", cert_renew_catalog_reorder_states=["7"],
                      _co_recs={"results": records}, _co_found={"results": [{"item": item, "json": {"result": files}}]},
                      _co_ledger={"results": []})[0]

        self.assertTrue(plan_with(attachments[:2])["order"])
        repair = plan_with(attachments)
        self.assertEqual((repair["order"], repair["repair"], repair["keep"]["number"]), (False, True, "RITM01"))
        attachments.append(dict(table_sys_id="original", file_name="HOST-1234ABCD.TXT"))
        self.assertFalse(plan_with(attachments)["repair"])

    def test_order_refuses_ambiguous_children_of_catalog_item(self):
        csr = dict(CSR, key="lnx01", file_name="lnx01.csr", order_name="lnx01.csr")

        def call(method, path, body=None):
            if path.endswith("/order_now"):
                return 200, {"request_id": "req"}
            self.assertEqual(method, "GET")
            query = parse_qs(urlsplit(path).query)
            self.assertEqual(query["sysparm_query"], ["request=req^cat_item=pki"])
            self.assertGreaterEqual(int(query["sysparm_limit"][0]), 2)
            return 200, [{"sys_id": sid, "number": sid} for sid in ("one", "two")]

        result = order_group(call, [csr], {}, {"id": "pki", "csr_var": ""}, {}, "")
        self.assertFalse(result["ritm"])
        self.assertIn("SA-CERTREQ-09", result["rows"]["lnx01"]["why"])

    def test_ledger_lookup_hides_authenticated_response(self):
        tasks = yaml.safe_load((ROOT / "roles/servicenow/tasks/cert_order.yml").read_text())
        self.assertIs(next(t for t in tasks if t.get("register") == "_co_ledger")["no_log"], True)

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

    def test_assignment_waits_for_catalog_flow_and_handles_timeout(self):
        request = {"id": "ritm", "number": "RITM01", "team": "Team A", "csr": CSR}
        # The second poll needs two pages. A later flow task appears only at the deadline.
        initial = ["task-%03d" % i for i in range(101)]
        final = initial + ["task-late"]
        for snapshots in ([[], initial, final], [[], [], []]):
            with self.subTest(count=len(snapshots[-1])), patch("site_cert_request_followup.time") as clock:
                reads, sleeps, patches, notes = [], [], [], []
                clock.monotonic.side_effect = lambda: sum(sleeps)
                clock.sleep.side_effect = sleeps.append

                def call(method, path, body=None):
                    if path.startswith("table/sys_user_group?"):
                        return 200, [{"name": "TEAM A", "sys_id": "group"}, {"name": "Team AB", "sys_id": "wrong"}]
                    if method == "GET":
                        query = parse_qs(urlsplit(path).query)
                        if query.get("sysparm_display_value") == ["all"]:
                            self.assertEqual(sum(sleeps), 17)
                            return 200, {"assignment_group": {"display_value": "Team A", "value": "group"}}
                        self.assertEqual(patches, ["table/sc_req_item/ritm"])
                        self.assertEqual(query["sysparm_query"], ["request_item=ritm^ORDERBYsys_id"])
                        offset = int(query["sysparm_offset"][0])
                        limit = int(query["sysparm_limit"][0])
                        reads.append((sum(sleeps), offset))
                        rows = snapshots[len(sleeps)][offset:offset + limit]
                        return 200, [{"sys_id": task} for task in rows]
                    if "work_notes" in body:
                        notes.append(body["work_notes"])
                    else:
                        self.assertEqual(body["assignment_group"], "group")
                        patches.append(path.split("?")[0])
                    return 200, body

                _, messages = followup(call, request, {}, "", False, task_wait=7)
                tasks = snapshots[-1]
                self.assertEqual(patches, ["table/sc_req_item/ritm"] + ["table/sc_task/" + t for t in tasks])
                self.assertIn("RITM01 assigned to Team A (RITM + %d SCTASK)" % len(tasks), messages)
                self.assertEqual(sleeps, [5, 2, 10])
                if tasks:
                    self.assertEqual(reads, [(0, 0), (5, 0), (5, 100), (7, 0), (7, 100)])
                    self.assertEqual(notes, [])
                else:
                    self.assertEqual(reads, [(0, 0), (5, 0), (7, 0)])
                    self.assertIn("No SCTASK appeared for RITM01 within 7 seconds", notes[0])
                    self.assertIn("INFO SA-CERTREQ-07: " + notes[0], messages)
                    self.assertFalse(any("SA-CERTREQ-01" in line for line in messages))

    def test_catalog_assignment_overwritten_refused_or_ignored(self):
        request = {"id": "ritm", "number": "RITM01", "team": "Team A", "csr": CSR}
        for outcome in ("overwritten", "forbidden", "ignored", "bodyless", "unreadable"):
            with self.subTest(outcome=outcome), patch("site_cert_request_followup.time.sleep") as sleep:
                notes = []
                def call(method, path, body=None):
                    if path.startswith("table/sys_user_group?"):
                        return 200, [{"name": "Team A", "sys_id": "a"}]
                    if path.startswith("table/sc_task?"):
                        return 200, [{"sys_id": "task"}]
                    if body and "work_notes" in body:
                        notes.append(body["work_notes"])
                        return 200, {}
                    self.assertEqual(parse_qs(urlsplit(path).query)["sysparm_display_value"], ["all"])
                    task = "/sc_task/" in path
                    if method == "PATCH" and task:
                        if outcome == "forbidden":
                            return 403, "write denied"
                        if outcome == "bodyless":
                            return 204, {}
                    if method == "GET" and task and outcome == "unreadable":
                        return 503, "read unavailable"
                    other = task and (outcome == "ignored" or method == "GET" and sleep.called)
                    return 200, {"number": {"value": "SCTASK01" if task else "RITM01"},
                                 "assignment_group": {"value": "b" if other else "a",
                                                      "display_value": "Fixed Group" if other else "Team A"}}

                _, messages = followup(call, request, {}, "", False, task_wait=0, assign_recheck=3)
                sleep.assert_called_once_with(3)
                output = "\n".join(messages)
                self.assertIn("sc_req_item RITM01: PATCH HTTP 200, assignment_group Team A", output)
                self.assertIn("sc_task SCTASK01" if outcome != "unreadable" else "GET HTTP 503", output)
                self.assertEqual(notes, ["please assign to Team A"])
                self.assertEqual("SA-CERTREQ-01" in output, outcome in ("forbidden", "ignored"))
                self.assertEqual("write ACL" in output, outcome == "forbidden")
                self.assertEqual("SA-CERTREQ-06: SCTASK01 group was changed back to Fixed Group" in output,
                                 outcome in ("overwritten", "bodyless"))
                if outcome == "ignored":
                    self.assertIn("PATCH HTTP 200, assignment_group Fixed Group", output)
                if outcome == "forbidden":
                    self.assertIn("write denied", output)

    def test_grouped_work_note_contains_hosts_and_each_safe_pem(self):
        csrs = [cert_request_csr(dict(CSR, host=host, csr=pem))
                for host, pem in [("lnx01", PEM), ("lnx02", NEW_PEM), ("lnx01", PEM + KEY)]]
        notes = []

        def call(method, path, body):
            self.assertEqual((method, path), ("PATCH", "table/sc_req_item/ritm"))
            notes.append(body["work_notes"])
            return 200, {}

        request = {"id": "ritm", "number": "RITM01", "team": "", "csr": csrs[0], "csrs": csrs}
        self.assertEqual(followup(call, request, {}, "", False), (True, []))
        self.assertEqual(notes, ["Hosts: lnx01, lnx02\nCSR for lnx01:\n" + PEM + "\nCSR for lnx02:\n" + NEW_PEM])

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
            one = by_var["cert_request_one_ritm"]
            self.assertEqual(one["question_name"], "One ServiceNow request for this run?")
            self.assertEqual(one["type"], "multiplechoice")
            self.assertEqual(one["default"], "Yes")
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
                         ["custom", "cert_request_one_ritm", "cert_request_zip"])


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
        events = [json.loads(line) for line in file]
        orders = sum(url.endswith("/order_now") for _, url, _ in events)
        if method != "GET":
            file.write(json.dumps([method, url, (data or b"").decode("latin1")]) + "\n")
    status, result = 200, []
    if method == "GET":
        if path.path.endswith("/file"):
            raise AssertionError("unexpected attachment download")
        if os.getenv("SA_GROUP_TEST") and path.path.endswith("/attachment") and filt.startswith("file_nameIN"):
            names = filt.split("^")[0].removeprefix("file_nameIN").split(",")
            stem = names[0].split("-exp")[0]
            for verb, url, _ in events:
                att = parse_qs(urlsplit(url).query)
                if (verb == "POST" and att.get("table_name") == ["sc_req_item"]
                        and att["file_name"][0] in names):
                    ritm = "unreadable" if stem == os.getenv("SA_UNREADABLE_RITM") else att["table_sys_id"][0]
                    result.append({"sys_id": "att", "file_name": (stem + "-exp20261210.crt" if stem == os.getenv("SA_MISSING_CSR") else att["file_name"][0]), "table_name": "sc_req_item",
                                   "table_sys_id": ritm})
        elif query.get("sysparm_display_value") == ["all"]:
            writes = [json.loads(body) for verb, url, body in events
                      if verb == "PATCH" and urlsplit(url).path == path.path and "assignment_group" in json.loads(body)]
            group = writes[-1]["assignment_group"] if writes and "/sc_task/" not in path.path else ""
            result = {"assignment_group": {"value": group, "display_value": "TEAM " + group if group else ""}}
        elif path.path.endswith("/sc_req_item/unreadable"):
            status = 403
        elif os.getenv("SA_GROUP_TEST") and "/sc_req_item/ritm-" in path.path:
            key = path.path[-1]
            result = {"sys_id": "ritm-" + key, "number": "RITM0" + key, "state": os.getenv("SA_LEDGER_STATE", "1")}
        elif path.path.endswith("/sys_user_group"):
            team = filt.split("=", 1)[1]
            result = [{"name": team, "sys_id": team[-1]}]
        elif path.path.endswith("/sc_task"):
            result = [{"sys_id": "task-" + filt.split("^")[0][-1]}]
        elif path.path.endswith("/sc_req_item") and "sys_id" in query:
            result = [{"sys_id": query["sys_id"][0], "number": "RITM01", "state": os.getenv("SA_LEDGER_STATE", "1")}]
        elif path.path.endswith("/sc_req_item"):
            key = filt.split("^")[0][-1]
            result = [{"sys_id": "ritm-" + key, "number": "RITM0" + key}]
    elif method == "POST":
        filename = query.get("file_name", [""])[0]
        if path.path.endswith("/order_now"):
            result = {"request_id": "req-" + str(orders + 1)}
        elif os.getenv("SA_GROUP_TEST"):
            if os.getenv("SA_ZIP_REFUSED") and filename.endswith(".zip"):
                status = 415
            else:
                status, result = 201, {"sys_id": filename}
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
        raise HTTPError(url, status, "Forbidden", {}, io.BytesIO(b'{"error":{"message":"rule blocked write"}}'))
    response = io.BytesIO(result if isinstance(result, bytes) else json.dumps(result).encode())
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
        partial = dict(valid, host="esx03.example.mil", ids=["partial"], file_name="esx03.csr")
        refused = "paperclip upload refused"
        with tempfile.TemporaryDirectory() as tmp:
            role = Path(tmp, "roles/servicenow/tasks")
            role.mkdir(parents=True)
            (role / "cert_csr.yml").symlink_to(ROOT / "roles/servicenow/tasks/cert_csr.yml")
            (role / "cert_order.yml").write_text(yaml.safe_dump([
                {"ansible.builtin.assert": {"that": "_csr_items | map(attribute='host') | list == ['esx02.example.mil', 'esx03.example.mil']"}},
                {"ansible.builtin.set_fact": {"_co_requests": [{"number": "RITM02"}], "_co_done": [
                    {"status": "ordered", "host": valid["host"], "number": "RITM02"},
                    {"status": "failed", "host": partial["host"], "number": "RITM02", "why": refused}]}},
            ]))
            play = Path(tmp, "request.yml")
            play.write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "vars": {"_vcr_sn_on": True, "_vcr_ritms": {}, "_vcr_outputs_log": [], "_vcr_sn_err": "", "_vcr_dir_err": "",
                         "_vcr_email_errors": [], "servicenow_correlation_prefix": "test",
                         "_vcert": {"due": [{"id": "valid", "name": valid["host"]}]},
                         "_vcert_result": {"host": "vmware", "check": "vmware_certs", "content_type": "text/plain",
                                           "certs": [failed, valid, partial]}},
                "tasks": [catalog, {"name": "RITM available for directory and email", "ansible.builtin.assert": {
                    "that": ["_vcr_ritms == {'esx02.example.mil': 'RITM02', 'esx03.example.mil': 'RITM02'}",
                             "_vcr_outputs_log[0].target == 'RITM02'", "_vcr_outputs_log[0].status == 'failed'"],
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
        self.assertIn(refused, proc.stdout.split("fatal:", 1)[1])

    def run_catalog(self, teams, grouped, zip_refused=False):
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
            for name in ("site_cert_request_followup.py", "site_cert_catalog_order.py"):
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
            if grouped:
                hosts = hosts[:3]
                csrs = csrs[:3]
            csrs[2].update(check="vmware_certs", sans=["esx01.example.mil", "esx01", "192.0.2.10"])
            play.write_text(yaml.safe_dump([{
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "vars": {"_sn_url": "http://localhost", "_sn_user": "user", "_sn_now": "2026-12-02 08:30 UTC",
                         "_csr_items": csrs, "_cert_request_enabled": True, "_cert_request_prefix": "linux",
                         "_cert_request_bundle_location": "on the configured share",
                         "_cat": {"id": "item", "name": "PKI", "answers": {"names": "{host}"}, "csr_var": "csr",
                                  "names_var": "", "errors": []},
                         "_cat_key": "{{ [_sn_url, '', {}, '', ''] | to_json }}",
                         "cert_request_team": teams, "cert_request_task_wait": 0, "cert_request_assign_recheck": 0,
                         "cert_request_team_hosts": {"TEAM A": ["lnx*"], "TEAM B": ["esx*"]},
                         "cert_request_zip": "Yes" if not grouped else "No",
                         **({} if grouped else {"cert_request_one_ritm": "No"})},
                "tasks": [{"ansible.builtin.include_role": {"name": "servicenow", "tasks_from": "cert_order.yml"}}],
            }]))
            cmd = ["ansible-playbook", "-vv", "-i", "localhost,", str(play)]
            env = dict(os.environ, SN_PASSWORD="test-password", SA_CERTREQ_TEST_EVENTS=str(events),
                       ANSIBLE_ROLES_PATH=str(test_role.parent), ANSIBLE_MODULE_UTILS=tmp,
                       ANSIBLE_LOCAL_TEMP=tmp, ANSIBLE_REMOTE_TEMP=tmp)
            if grouped:
                env["SA_GROUP_TEST"] = "1"
                if zip_refused:
                    env["SA_ZIP_REFUSED"] = "1"
            dry = subprocess.run(cmd + ["--check"], cwd=ROOT, timeout=100, env=env,
                                 text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertEqual(dry.returncode, 0, dry.stdout)
            self.assertEqual(events.read_text(), "")
            self.assertIn("esx01 | esx01-exp20261210.csr | would order it for " + teams[-1], dry.stdout)
            proc = subprocess.run(cmd, cwd=ROOT, timeout=100, env=env, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            sent = [json.loads(line) for line in events.read_text().splitlines()]

            if grouped:
                retry_cmd = list(cmd)
                if len(teams) == 1:
                    # The PKI can remove a paperclip. VMware still has the receipt for this exact CSR.
                    csrs[2]["pending_receipt"] = {"number": "RITM01", "sys_id": "ritm-1", "url": "http://localhost"}
                    csrs[1]["pending_receipt"] = csrs[2]["pending_receipt"]
                    env["SA_MISSING_CSR"] = hosts[1]
                    env["SA_UNREADABLE_RITM"] = hosts[2]
                    retry_cmd += ["-e", json.dumps({"_csr_items": csrs})]
                retry = subprocess.run(retry_cmd, cwd=ROOT, timeout=100, env=env, text=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                self.assertEqual(retry.returncode, 0, retry.stdout)
                repairs = [json.loads(line) for line in events.read_text().splitlines()[len(sent):]]
                self.assertEqual(len(repairs), 2 if len(teams) == 1 else 0)
                for verb, url, _ in repairs:
                    self.assertEqual(verb, "POST")
                    self.assertIn("table_sys_id=ritm-1&file_name=", url)
                self.assertNotIn("fixture-session-cookie", retry.stdout)
                for i, host in enumerate(hosts):
                    number = "RITM02" if i == 2 and len(teams) == 2 else "RITM01"
                    self.assertIn("ORDERED ALREADY " + number + " (Open) | " + host, retry.stdout)
                if len(teams) == 1:
                    cancelled = subprocess.run(retry_cmd + ["--check"], cwd=ROOT, timeout=100,
                                               env=dict(env, SA_LEDGER_STATE="7"), text=True,
                                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                    self.assertEqual(cancelled.returncode, 0, cancelled.stdout)
                    self.assertIn("lnx02 | lnx02-exp20261210.csr | would order it for TEAM A again", cancelled.stdout)
        return proc, sent, hosts

    def test_per_csr_orders_with_team_assignment_and_zip_write_refusals(self):
        proc, sent, hosts = self.run_catalog(["TEAM A", "TEAM B"], False)
        self.assertIn("INFO SA-CERTREQ-01", proc.stdout)
        self.assertIn("rule blocked write", proc.stdout)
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

    def test_one_team_orders_one_ritm_for_three_hosts(self):
        proc, sent, hosts = self.run_catalog(["TEAM A"], True)
        orders = [json.loads(data)["variables"] for _, url, data in sent if url.endswith("/order_now")]
        self.assertEqual([o["csr"] for o in orders], ["lnx01-exp20261210.csr"])
        zip_body, = [data for _, url, data in sent if url.endswith(".zip")]
        with ZipFile(io.BytesIO(zip_body.encode("latin1"))) as archive:
            self.assertEqual(archive.namelist(), [host + ".csr" for host in hosts] + ["manifest.txt"])
        self.assert_group_members(sent, hosts, 1)
        self.assertNotIn("fixture-session-cookie", proc.stdout)

    def assert_group_members(self, sent, hosts, ritm):
        target = "ritm-" + str(ritm)
        notes = [json.loads(data).get("work_notes", "") for verb, url, data in sent
                 if verb == "PATCH" and url.endswith("/" + target)]
        note, = [note for note in notes if "BEGIN " in note]
        for host in hosts:
            self.assertIn(host, note)
            self.assertTrue(any("table_sys_id=" + target + "&file_name=" + host + "-exp20261210.csr" in url
                                for _, url, _ in sent))
        self.assertEqual(note.count("-----BEGIN "), len(hosts))

    def test_two_teams_and_optional_zip_refusal(self):
        proc, sent, hosts = self.run_catalog(["TEAM A", "TEAM B"], True, zip_refused=True)
        orders = [json.loads(data)["variables"] for _, url, data in sent if url.endswith("/order_now")]
        self.assertEqual([o["csr"] for o in orders], ["lnx01-exp20261210.csr", "esx01-exp20261210.csr"])
        self.assertTrue(any("table_sys_id=ritm-1&file_name=" in url and url.endswith(".zip") for _, url, _ in sent))
        self.assertIn("INFO SA-CERTREQ-02", proc.stdout)
        self.assert_group_members(sent, hosts[:2], 1)
        self.assert_group_members(sent, hosts[2:], 2)


if __name__ == "__main__":
    unittest.main()
