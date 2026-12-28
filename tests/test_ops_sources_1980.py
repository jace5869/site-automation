#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.198.0 Piece 1: Sources module, rights, API, Actions block, canary password, and empty WallLive tests."""
import copy
import datetime
import io
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(REPO, "roles", "site_portal_stack", "files")
FILTERS = os.path.join(REPO, "plugins", "filter")
UTILS = os.path.join(REPO, "plugins", "module_utils")
for _p in (FILES, FILTERS, UTILS, os.path.join(REPO, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ops_glance  # noqa: E402
import ops_model  # noqa: E402
import ops_sources  # noqa: E402
import portal_access  # noqa: E402
import site_portal as sp  # noqa: E402
import test_portal_template_grants_1590 as tgrant  # noqa: E402

ADMIN = tgrant.ADMIN
VIEWER = "CAROL.READER.C.1234567899"
ALICE = tgrant.ALICE
ALICE_GUID = tgrant.ALICE_GUID
CANARY = "CANARY-SRC-PW-9f8e7d6c5b4a"


class FakeAap(object):
    def __init__(self, handler=None):
        self.ready = ""
        self.calls = []
        self.handler = handler or self._default

    def _default(self, method, path, body):
        if method == "GET" and path.startswith("job_templates/?name="):
            return 200, {"results": [{
                "id": 77,
                "name": "Site portal - sources",
                "playbook": "playbooks/site_portal_sources.yml",
                "survey_enabled": True,
            }]}
        if method == "GET" and path == "job_templates/77/survey_spec/":
            return 200, {"spec": [
                {"variable": "src_op", "type": "multiplechoice", "choices": ["test", "add", "again", "remove", "logins"]},
                {"variable": "src_kind", "type": "multiplechoice", "choices": ["vcenter", "ontap"]},
                {"variable": "src_name", "type": "text"},
                {"variable": "src_cred_id", "type": "integer"},
                {"variable": "src_new_user", "type": "text"},
                {"variable": "src_new_password", "type": "password"},
                {"variable": "src_by", "type": "text"},
            ]}
        if method == "POST" and path == "job_templates/77/launch/":
            extra = body["extra_vars"]
            for q in self._default("GET", "job_templates/77/survey_spec/", None)[1]["spec"]:
                key = q["variable"]
                if q["type"] == "multiplechoice" and key in extra and extra[key] not in q["choices"]:
                    return 400, {"detail": "Invalid choice"}
            return 201, {"job": 901, "status": "pending"}
        if method == "GET" and path == "jobs/901/":
            return 200, {"status": "successful", "artifacts": {"portal_sources": {
                "op": "test",
                "ok": True,
                "code": "",
                "text": "All checks passed",
                "kind": "vcenter",
                "name": "vc02.sitea.corp.example.mil",
                "cred_id": 41,
                "cred_name": "Site portal source - vcenter vc02.sitea.corp.example.mil - 901",
                "user": "svc-read",
                "version": "8.0.3",
                "uuid": "uuid-vc02",
                "checks": [
                    {"id": "dns", "ok": True, "code": "", "text": "Resolved"},
                    {"id": "port", "ok": True, "code": "", "text": "443 open"},
                    {"id": "cert", "ok": True, "code": "", "text": "Trusted"},
                    {"id": "login", "ok": True, "code": "", "text": "OK"},
                    {"id": "version", "ok": True, "code": "", "text": "8.0.3"},
                ],
            }}}
        return 404, {"detail": "not found"}

    def call(self, method, path, body=None):
        self.calls.append((method, path, copy.deepcopy(body)))
        return self.handler(method, path, body)


class FakeCollector(object):
    def __init__(self, sources=None, stopped="", instances=None):
        self._sources = sources or {}
        self.stopped = stopped
        self.instances = instances or {}

    def view(self):
        return {"sources": dict(self._sources), "history": {}, "cap_history": {}}


class OpsSourcesUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_domain_and_hostname_validation_7_1(self):
        doms = ops_sources.parse_domains("SITEA.corp.example.mil., corp.example.mil")
        self.assertEqual(doms, ["sitea.corp.example.mil", "corp.example.mil"])
        # Valid subdomains + normalization
        h, err = ops_sources.validate_source_name("VC02.SiteA.Corp.Example.MIL.", doms)
        self.assertIsNone(err)
        self.assertEqual(h, "vc02.sitea.corp.example.mil")
        h2, err2 = ops_sources.validate_source_name("corp.example.mil", doms)
        self.assertIsNone(err2)
        self.assertEqual(h2, "corp.example.mil")
        # Rejected: IPv4, bare name, port, scheme, outside domain, empty allowlist
        for bad in ("192.0.2.10", "vc02", "vc02.sitea.corp.example.mil:443",
                    "https://vc02.sitea.corp.example.mil", "vc02.other.example.net",
                    "bad_host.corp.example.mil", "", "a.123"):
            _, err = ops_sources.validate_source_name(bad, doms)
            self.assertIsNotNone(err, bad)
            self.assertEqual(err["code"], "SA-SRC-13", bad)
        _, err_empty = ops_sources.validate_source_name("vc02.sitea.corp.example.mil", [])
        self.assertEqual(err_empty["code"], "SA-SRC-13")

    def test_default_domains_from_settings_and_fqdn(self):
        logins = {
            "vcenter": {"hosts": ["vc01.sitea.corp.example.mil", "192.0.2.5"]},
            "ontap": {"clusters": ["https://na01.siteb.corp.example.mil:443"]},
        }
        doms = ops_sources.default_domains(logins, fqdn="portal.sitea.corp.example.mil")
        self.assertEqual(doms, ["sitea.corp.example.mil", "siteb.corp.example.mil"])

    def test_store_reads_and_damaged_file(self):
        store = ops_sources.SourcesStore(self.tmp)
        self.assertEqual(store.read_sources(), ([], False, ""))
        self.assertEqual(store.read_logins(), ({"at": None, "items": []}, ""))

        with open(store.sources_path, "w", encoding="utf-8") as fh:
            json.dump({"schema": 1, "sources": [{
                "id": "vcenter:vc02.sitea.corp.example.mil",
                "kind": "vcenter",
                "name": "vc02.sitea.corp.example.mil",
                "cred_id": 41,
                "cred_name": "SITEA vCenter read",
                "user": "svc-read",
                "version": "8.0.3",
                "uuid": "u-1",
                "by": "Alex Rivera",
                "at": 1798000000,
                "job": 1234,
            }]}, fh)
        items, damaged, err = store.read_sources()
        self.assertFalse(damaged)
        self.assertEqual(err, "")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["cred_id"], 41)

        with open(store.sources_path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        items, damaged, err = store.read_sources()
        self.assertTrue(damaged)
        self.assertEqual(items, [])
        self.assertIn("read-only", err)

    def test_sanitize_result_strips_secrets_and_extra_keys(self):
        raw = {
            "op": "test",
            "ok": True,
            "kind": "vcenter",
            "name": "vc02.sitea.corp.example.mil",
            "cred_id": 41,
            "password": CANARY,
            "extra_dump": CANARY,
            "checks": [{"id": "login", "ok": True, "code": "", "text": "OK", "secret": CANARY}],
        }
        cleaned = ops_sources.sanitize_result(raw)
        self.assertNotIn(CANARY, json.dumps(cleaned))
        self.assertNotIn("password", cleaned)
        self.assertNotIn("extra_dump", cleaned)
        self.assertNotIn("secret", cleaned["checks"][0])

    def test_duplicate_uuid_is_info_check_not_blocking(self):
        other = types.SimpleNamespace(key="vcenter:vc01.sitea.corp.example.mil", name="vc01.sitea.corp.example.mil")
        col = FakeCollector(instances={"uuid-dup": other})
        res = {"op": "test", "ok": True, "kind": "vcenter", "name": "vc02.sitea.corp.example.mil", "uuid": "uuid-dup", "checks": []}
        out = ops_sources.annotate_duplicate_uuid(res, col)
        self.assertTrue(out["ok"])
        self.assertEqual(out["checks"][0]["id"], "uuid")
        self.assertIsNone(out["checks"][0]["ok"])
        self.assertIn("vc01.sitea.corp.example.mil", out["checks"][0]["text"])

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_checks_render_reason_and_not_run(self):
        with open(os.path.join(FILES, "static", "vi-sources.js"), encoding="utf-8") as fh:
            js = fh.read()
        render = js[js.index("function renderChecks("):js.index("function field(")]
        script = """
const CHECK_LABELS = {}, CODE_FIX = {};
function el(tag, cls, kids) {
  return {kids, appendChild(c) { (this.children ||= []).push(c); }};
}
""" + render + """
console.log(JSON.stringify(renderChecks({code:'SA-SRC-03', text:'Login refused', checks:[
  {id:'login', ok:false, code:'SA-SRC-03'}, {id:'version', ok:null},
  {id:'uuid', ok:null, text:'Same instance id as SITEA'}]}, 12)));
"""
        output = subprocess.check_output(["node", "-e", script], text=True)
        for label in ("SA-SRC-03", "Login refused", "Not run", "Same instance id as SITEA"):
            self.assertIn(label, output)

    def test_empty_wall_live_starts_collector_and_valid_model(self):
        recs = []
        log = mock.Mock()
        log.add.side_effect = recs.append
        cfg = mock.Mock(
            wall=True,
            portal_sources=True,
            wall_opts=sp.wall_model.opts_of({}),
            wall_auth_retry=900,
            data=self.tmp,
            wall_logins={},
            wall_enclave="",
            wall_title="VI & NetApp",
        )
        w = sp.WallLive(cfg, log, None)
        self.assertIsNotNone(w.collector)
        self.addCleanup(w.collector.stop)
        doc = ops_model.build_ops_model(None, now=time.time(), me={"can_sources": True, "sources_enabled": True})
        self.assertEqual(doc["model_version"], 1)
        self.assertEqual(doc["read"]["total"], 0)
        self.assertEqual(doc["verdict"]["sev"], "notread")
        self.assertIn("No vCenter or NetApp sources configured yet.", doc["verdict"]["text"])
        gl = ops_glance.build_glance(doc)
        self.assertEqual(gl["verdict"]["sev"], "notread")
        self.assertIn("No vCenter or NetApp sources configured yet.", gl["verdict"]["text"])
        cfg.portal_sources = False
        with mock.patch.object(sp.wall_live, "Collector") as collector:
            self.assertIsNone(sp.WallLive(cfg, log, None).collector)
            collector.assert_not_called()


class OpsSourcesRightsAndApiTests(unittest.TestCase):
    setUp = tgrant.TemplateGrantTests.setUp
    http = tgrant.TemplateGrantTests.http

    def _save_access(self, changes, **fields):
        form = dict(
            op="access-save", changes=json.dumps(changes), object_guid=ALICE_GUID,
            target_type="person", subject=ALICE, reason="SITEA sources test", expiry="8h",
            revision=self.cfg.access.revision(*self.cfg.access.read()),
            revision_grants=self.cfg.grant_store.revision(),
        )
        form.update(fields)
        return self.http("/admin", form=form)

    def _make_portal_and_mgr(self, aap=None, sources_on=True, domains="sitea.corp.example.mil"):
        data_dir = self.cfg.data
        env = {
            "PORTAL_DATA": data_dir,
            "PORTAL_REPORTS": data_dir,
            "PORTAL_ACTIONS": os.path.join(data_dir, "actions.json"),
            "PORTAL_AAP_URL": "http://127.0.0.1:9",
            "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/",
            "PORTAL_WALL": "1",
            "PORTAL_OPERATIONS": "1",
            "PORTAL_SOURCES": "1" if sources_on else "0",
            "PORTAL_SOURCES_DOMAINS": domains,
            "PORTAL_ADMINS": json.dumps([ADMIN]),
            "PORTAL_READERS": json.dumps([ADMIN, VIEWER]),
        }
        with open(env["PORTAL_ACTIONS"], "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        cfg = sp.Config(env)
        cfg.access = self.cfg.access
        cfg.grant_store = self.cfg.grant_store
        cfg.ad_groups = self.cfg.ad_groups
        log = sp.Log(os.path.join(data_dir, "src-log.jsonl"))
        portal = sp.Portal(cfg, aap=aap or FakeAap(), log=log, cache_catalog=False, start_ad=False)
        mgr = ops_sources.SourcesManager(data_dir, now_fn=lambda: self.now)
        return cfg, portal, mgr, log

    def test_sources_right_semantics_and_export_import(self):
        self.assertEqual(portal_access.page_role("ops", "Sources"), "page_ops_sources")
        self.assertEqual(portal_access.page_routes("/api/ops/sources", "POST"), [("ops", "Sources")])
        self.assertEqual(portal_access.page_routes("/api/ops/sources", "GET"), [("ops", "View")])
        self.assertEqual(portal_access.page_routes("/api/ops/sources/run", "GET"), [("ops", "View")])
        # Legacy Sources entry must NOT auto-lock VI & NetApp
        self.assertEqual(portal_access.page_mode(self.cfg, "ops", {"ops": {"Sources": {"person": [ALICE], "group": []}}}), "open")
        # Export/import round-trip keeps Sources section
        doc = dict(portal_access.empty(), portal_page_access={"ops": {"Sources": {"person": [ALICE], "group": []}}})
        ytxt = portal_access.yaml_text(doc)
        self.assertEqual(portal_access.parse_import(ytxt, {})["portal_page_access"]["ops"]["Sources"]["person"], [ALICE])

        # Sources WITHOUT View gives neither View nor Sources
        self.cfg.readers = [VIEWER]
        self.cfg.my_access = True
        self.assertEqual(self._save_access([dict(key="page_ops", role="sources", value=True)])[0], 303)
        self.cfg.grant_store.reload()
        self.assertFalse(self.cfg.page_allowed(ALICE, "ops", "View"))
        self.assertFalse(self.cfg.page_allowed(ALICE, "ops", "Sources"))
        self.assertEqual(self.http("/api/ops/sources", ALICE)[0], 403)

        # Grant View + Sources -> Alice may manage sources; viewer without Sources cannot POST
        self.assertEqual(self._save_access([dict(key="page_ops", role="view", value=True)])[0], 303)
        self.cfg.grant_store.reload()
        self.assertTrue(self.cfg.page_allowed(ALICE, "ops", "Sources"))
        self.assertTrue(self.cfg.page_allowed(ADMIN, "ops", "Sources"))
        self.assertFalse(self.cfg.page_allowed(VIEWER, "ops", "Sources"))

        # Reader GET /api/ops/sources hides user/cred_name/cred_id/logins (section 7.1)
        code_v, body_v, _ = self.http("/api/ops/sources", VIEWER)
        self.assertEqual(code_v, 200, body_v)
        dv = json.loads(body_v)
        self.assertNotIn("logins", dv)
        # Admin/Sources holder sees logins
        code_a, body_a, _ = self.http("/api/ops/sources", ADMIN)
        self.assertEqual(code_a, 200, body_a)
        self.assertIn("logins", json.loads(body_a))

        # Reader POST /api/ops/sources refused with 403
        code_p, body_p, _ = self.http("/api/ops/sources", VIEWER, body={"op": "logins"})
        self.assertEqual(code_p, 403, body_p)
        self.assertIn("Sources access", body_p)

        # Blocking Alice revokes both View and Sources
        self.assertEqual(self._save_access([dict(key="page_ops", role="block", value=True)])[0], 303)
        self.assertFalse(self.cfg.page_allowed(ALICE, "ops", "Sources"))
        self._save_access([dict(key="page_ops", role="block", value=False)])

        # Expiry removes Sources right
        self.now += 8 * 3600 + 10
        self.cfg.grant_store.reload()
        self.assertFalse(self.cfg.page_allowed(ALICE, "ops", "Sources"))

    def test_visibility_redacts_login_fields_for_view_only(self):
        cfg, portal, mgr, _ = self._make_portal_and_mgr()
        with open(mgr.store.sources_path, "w", encoding="utf-8") as fh:
            json.dump({"schema": 1, "sources": [{
                "id": "vcenter:vc02.sitea.corp.example.mil",
                "kind": "vcenter",
                "name": "vc02.sitea.corp.example.mil",
                "cred_id": 41,
                "cred_name": "SITEA vCenter read",
                "user": "svc-secret-name",
                "version": "8.0.3",
                "uuid": "u-2",
                "by": "Alex Rivera",
                "at": 1798000000,
                "job": 100,
            }]}, fh)
        with open(mgr.store.logins_path, "w", encoding="utf-8") as fh:
            json.dump({"schema": 1, "at": 1798000000, "items": [
                {"id": 41, "name": "SITEA vCenter read", "kind": "vcenter", "user": "svc-secret-name"}
            ]}, fh)
        col = FakeCollector(sources={"vcenter:vc02.sitea.corp.example.mil": {
            "kind": "vcenter", "name": "vc02.sitea.corp.example.mil", "state": "ok", "at": self.now,
        }})
        reader_doc = ops_sources.build_sources_doc(cfg, mgr.store, col, can_sources=False, now=self.now)
        self.assertNotIn("logins", reader_doc)
        self.assertNotIn("user", reader_doc["sources"][0])
        self.assertNotIn("cred_name", reader_doc["sources"][0])
        self.assertNotIn("cred_id", reader_doc["sources"][0])
        self.assertNotIn("svc-secret-name", json.dumps(reader_doc))
        admin_doc = ops_sources.build_sources_doc(cfg, mgr.store, col, can_sources=True, now=self.now)
        self.assertIn("logins", admin_doc)
        self.assertEqual(admin_doc["sources"][0]["cred_id"], 41)
        self.assertEqual(admin_doc["sources"][0]["user"], "svc-secret-name")

    def test_time_zone_in_doc_and_texts(self):
        winter = int(datetime.datetime(2025, 12, 28, 19, 44, tzinfo=datetime.timezone.utc).timestamp())
        summer = int(datetime.datetime(2026, 7, 15, 19, 44, tzinfo=datetime.timezone.utc).timestamp())
        store = ops_sources.SourcesStore(self.cfg.data)
        with open(store.sources_path, "w", encoding="utf-8") as fh:
            json.dump({"schema": 1, "sources": [{
                "id": "vcenter:vc02.sitea.corp.example.mil",
                "kind": "vcenter",
                "name": "vc02.sitea.corp.example.mil",
                "cred_id": 41,
                "cred_name": "SITEA vCenter read",
                "user": "svc-read",
                "version": "8.0.3",
                "uuid": "u-tz",
                "by": "Alex Rivera",
                "at": winter,
                "job": 100,
            }]}, fh)
        with open(store.logins_path, "w", encoding="utf-8") as fh:
            json.dump({"schema": 1, "at": winter, "items": [
                {"id": 41, "name": "SITEA vCenter read", "kind": "vcenter", "user": "svc-read"}
            ]}, fh)
        col = FakeCollector(sources={
            "vcenter:vc02.sitea.corp.example.mil": {
                "kind": "vcenter", "name": "vc02.sitea.corp.example.mil", "state": "error", "at": winter, "why": "HTTP 503",
            },
            "ontap:na02.sitea.corp.example.mil": {
                "kind": "ontap", "name": "na02.sitea.corp.example.mil", "state": "ok", "at": summer,
            },
        })

        def make_cfg(tz_name):
            act_path = os.path.join(self.cfg.data, "actions.json")
            if not os.path.exists(act_path):
                with open(act_path, "w", encoding="utf-8") as fh:
                    json.dump({"actions": {}}, fh)
            return sp.Config({
                "PORTAL_DATA": self.cfg.data,
                "PORTAL_REPORTS": self.cfg.data,
                "PORTAL_ACTIONS": act_path,
                "PORTAL_AAP_URL": "http://127.0.0.1:9",
                "PORTAL_AAP_TOKEN": "tok",
                "PORTAL_PATH": "/portal/",
                "PORTAL_WALL": "1",
                "PORTAL_OPERATIONS": "1",
                "PORTAL_SOURCES": "1",
                "PORTAL_SOURCES_DOMAINS": "sitea.corp.example.mil",
                "PORTAL_TIME_ZONE": tz_name,
                "PORTAL_ADMINS": json.dumps([ADMIN]),
                "PORTAL_READERS": json.dumps([ADMIN, VIEWER]),
            })

        cfg_berlin = make_cfg("Europe/Berlin")
        doc_berlin = ops_sources.build_sources_doc(cfg_berlin, store, col, can_sources=True, now=summer + 60)
        self.assertEqual(doc_berlin["zone"], "Europe/Berlin")
        by_id_berlin = {s["id"]: s for s in doc_berlin["sources"]}
        self.assertEqual(by_id_berlin["vcenter:vc02.sitea.corp.example.mil"]["last"], "20:44 CET")
        self.assertEqual(by_id_berlin["vcenter:vc02.sitea.corp.example.mil"]["at_text"], "2025-12-28 20:44 CET")
        self.assertEqual(by_id_berlin["ontap:na02.sitea.corp.example.mil"]["last"], "21:44 CEST")
        self.assertEqual(doc_berlin["logins"]["at_text"], "20:44 CET")
        self.assertNotIn("UTC", json.dumps(doc_berlin))

        for utc_val in ("UTC", ""):
            cfg_utc = make_cfg(utc_val)
            doc_utc = ops_sources.build_sources_doc(cfg_utc, store, col, can_sources=True, now=summer + 60)
            self.assertEqual(doc_utc["zone"], "UTC")
            by_id_utc = {s["id"]: s for s in doc_utc["sources"]}
            self.assertEqual(by_id_utc["vcenter:vc02.sitea.corp.example.mil"]["last"], "19:44 UTC")
            self.assertEqual(by_id_utc["vcenter:vc02.sitea.corp.example.mil"]["at_text"], "2025-12-28 19:44 UTC")
            self.assertEqual(by_id_utc["ontap:na02.sitea.corp.example.mil"]["last"], "19:44 UTC")
            self.assertEqual(doc_utc["logins"]["at_text"], "19:44 UTC")

    def test_launch_validations_disabled_stopped_dup_add_mismatch_rate_limit(self):
        # 1. PORTAL_SOURCES=0 -> 403
        cfg_off, p_off, mgr_off, _ = self._make_portal_and_mgr(sources_on=False)
        st, out = p_off.launch_ops_source(ADMIN, "192.0.2.9", {"op": "logins"}, mgr=mgr_off)
        self.assertEqual(st, 403, out)

        # 2. Normal config
        aap = FakeAap()
        cfg, portal, mgr, log = self._make_portal_and_mgr(aap=aap)
        # Stopped blocks test/add, allows again/remove/logins
        with open(mgr.store.sources_path, "w", encoding="utf-8") as fh:
            json.dump({"schema": 1, "sources": [{
                "id": "vcenter:vc01.sitea.corp.example.mil",
                "kind": "vcenter",
                "name": "vc01.sitea.corp.example.mil",
                "cred_id": 41,
                "cred_name": "cred",
                "user": "svc",
                "version": "8.0.3",
                "uuid": "u-1",
                "by": ADMIN,
                "at": self.now,
                "job": 1,
            }]}, fh)
        stopped_wall = types.SimpleNamespace(collector=FakeCollector(stopped="Logins stopped at 14:53"))
        st, out = portal.launch_ops_source(ADMIN, "192.0.2.9", {"op": "test", "kind": "vcenter", "name": "vc02.sitea.corp.example.mil", "cred_id": 41}, wall=stopped_wall, mgr=mgr)
        self.assertEqual(st, 409)
        self.assertEqual(out["code"], "SA-SRC-07")
        st_again, _ = portal.launch_ops_source(ADMIN, "192.0.2.9", {"op": "again", "id": "vcenter:vc01.sitea.corp.example.mil"}, wall=stopped_wall, mgr=mgr)
        self.assertEqual(st_again, 200)

        # Duplicate id -> SA-SRC-06
        live_wall = types.SimpleNamespace(collector=FakeCollector())
        st_dup, out_dup = portal.launch_ops_source(ADMIN, "192.0.2.9", {"op": "test", "kind": "vcenter", "name": "vc01.sitea.corp.example.mil", "cred_id": 41}, wall=live_wall, mgr=mgr)
        self.assertEqual(st_dup, 409)
        self.assertEqual(out_dup["code"], "SA-SRC-06")

        # Add without test -> SA-SRC-12
        st_add0, out_add0 = portal.launch_ops_source(ADMIN, "192.0.2.9", {"op": "add", "run": "nonexistent"}, wall=live_wall, mgr=mgr)
        self.assertEqual(st_add0, 409)
        self.assertEqual(out_add0["code"], "SA-SRC-12")

        # Valid test -> poll -> other user cannot poll -> add succeeds without password
        st_t, out_t = portal.launch_ops_source(ADMIN, "192.0.2.9", {"op": "test", "kind": "vcenter", "name": "vc02.sitea.corp.example.mil", "cred_id": 41}, wall=live_wall, mgr=mgr)
        self.assertEqual(st_t, 200, out_t)
        run_id = out_t["run"]
        st_other, _ = portal.poll_ops_source(VIEWER, run_id, wall=live_wall, mgr=mgr)
        self.assertEqual(st_other, 403)
        with mock.patch.object(cfg, "page_allowed", return_value=True):
            self.assertEqual(portal.poll_ops_source(VIEWER, run_id, mgr=mgr)[0], 404)
        st_poll, out_poll = portal.poll_ops_source(ADMIN, run_id, wall=live_wall, mgr=mgr)
        self.assertEqual(st_poll, 200)
        self.assertEqual(out_poll["state"], "ok")
        # Mismatched name on add -> SA-SRC-12
        st_bad_add, out_bad_add = portal.launch_ops_source(ADMIN, "192.0.2.9", {"op": "add", "run": run_id, "name": "vc03.sitea.corp.example.mil"}, wall=live_wall, mgr=mgr)
        self.assertEqual(st_bad_add, 409)
        self.assertEqual(out_bad_add["code"], "SA-SRC-12")
        # Matching add succeeds
        st_ok_add, _ = portal.launch_ops_source(ADMIN, "192.0.2.9", {"op": "add", "run": run_id}, wall=live_wall, mgr=mgr)
        self.assertEqual(st_ok_add, 200)
        # Old test (>15m) -> SA-SRC-12
        self.now += 16 * 60
        st_old, out_old = portal.launch_ops_source(ADMIN, "192.0.2.9", {"op": "add", "run": run_id}, wall=live_wall, mgr=mgr)
        self.assertEqual(st_old, 409)
        self.assertEqual(out_old["code"], "SA-SRC-12")

        # Settings source refused on remove & again
        cfg.wall_logins = {"vcenter": {"user": "svc", "password": "pw", "hosts": ["vc99.sitea.corp.example.mil"]}}
        st_set, _ = portal.launch_ops_source(ADMIN, "192.0.2.9", {"op": "remove", "id": "vcenter:vc99.sitea.corp.example.mil"}, wall=live_wall, mgr=mgr)
        self.assertEqual(st_set, 400)

        # Rate limit 12/hr -> 13th returns 429
        cfg.wall_logins = {}
        mgr_rl = ops_sources.SourcesManager(self.cfg.data, now_fn=lambda: self.now)
        for i in range(12):
            st_i, _ = portal.launch_ops_source(ADMIN, "192.0.2.9", {"op": "logins"}, wall=live_wall, mgr=mgr_rl)
            self.assertEqual(st_i, 200, "call %d" % i)
        st_13, _ = portal.launch_ops_source(ADMIN, "192.0.2.9", {"op": "logins"}, wall=live_wall, mgr=mgr_rl)
        self.assertEqual(st_13, 429)

    def test_no_template_markers_sent(self):
        aap = FakeAap()
        cfg, portal, mgr, log = self._make_portal_and_mgr(aap=aap)
        for marker in ("{{", "{%", "{#"):
            for field in ("user", "password", "by", "kind", "name", "op"):
                with self.subTest(field=field, marker=marker), mock.patch.object(cfg, "page_allowed", return_value=True):
                    login = dict(user="svc-read", password=CANARY)
                    body = dict(op="test", kind="vcenter", name="vc.sitea.corp.example.mil", new=login)
                    if field in login:
                        login[field] += marker
                    elif field in body:
                        body[field] += marker
                    status, out = portal.launch_ops_source(ADMIN + marker if field == "by" else ADMIN, "192.0.2.9", body, mgr=mgr)
                    self.assertEqual(status, 400)
                    self.assertEqual(out["code"], "SA-SRC-14")
                    self.assertNotIn(CANARY, json.dumps([out, log.read(limit=100)]))
        self.assertFalse(any(m == "POST" for m, _, _ in aap.calls))

    def test_read_logins_omits_kind(self):
        aap = FakeAap()
        _, portal, mgr, _ = self._make_portal_and_mgr(aap=aap)
        self.assertEqual(portal.launch_ops_source(ADMIN, "192.0.2.9", {"op": "logins"}, mgr=mgr)[0], 200)
        self.assertNotIn("src_kind", aap.calls[-1][2]["extra_vars"])

    def test_poll_right_and_deadline(self):
        aap = FakeAap()
        cfg, portal, mgr, _ = self._make_portal_and_mgr(aap=aap)
        for code in (401, 403, 404, 503, 200):
            with self.subTest(code=code):
                aap.handler = lambda *args: (code, {"status": "running"})
                rid = mgr.record_run(ADMIN, "logins", "", "", 0, 901)
                if code in (503, 200):
                    self.now += 1199
                    self.assertEqual(portal.poll_ops_source(ADMIN, rid, mgr=mgr)[1]["state"], "running")
                    self.now += 1
                result = portal.poll_ops_source(ADMIN, rid, mgr=mgr)[1]
                self.assertEqual(result["state"], "failed")
                self.assertEqual(result["result"]["code"], "SA-SRC-09")
                self.assertEqual(mgr.get_run(ADMIN, rid)["state"], "failed")
        with mock.patch.object(cfg, "page_allowed", return_value=False):
            self.assertEqual(portal.poll_ops_source(ADMIN, rid, mgr=mgr)[0], 403)

    def test_delayed_first_poll_uses_job_finish(self):
        aap = FakeAap()
        _, portal, mgr, _ = self._make_portal_and_mgr(aap=aap)
        rid = mgr.record_run(ADMIN, "test", "vcenter", "vc02.sitea.corp.example.mil", 41, 901)
        row = aap._default("GET", "jobs/901/", None)[1]
        row["finished"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now + 30))
        aap.handler = lambda *args: (200, row)
        self.now += 930
        self.assertEqual(portal.poll_ops_source(ADMIN, rid, mgr=mgr)[1]["state"], "ok")
        self.assertIsNone(mgr.validate_add_run(ADMIN, rid)[1])
        self.now += 1
        self.assertEqual(mgr.validate_add_run(ADMIN, rid)[1]["code"], "SA-SRC-12")

    def test_prelaunch_survey_check_7_3(self):
        cases = [
            ("suffix", {"id": 77, "name": "Site portal - sources", "playbook": "playbooks/other_site_portal_sources.yml", "survey_enabled": True},
             [{"variable": "src_new_password", "type": "password"}]),
            ("wrong_playbook", {"id": 77, "name": "Site portal - sources", "playbook": "playbooks/other.yml", "survey_enabled": True},
             [{"variable": "src_new_password", "type": "password"}]),
            ("survey_off", {"id": 77, "name": "Site portal - sources", "playbook": "playbooks/site_portal_sources.yml", "survey_enabled": False},
             [{"variable": "src_new_password", "type": "password"}]),
            ("pw_not_password_type", {"id": 77, "name": "Site portal - sources", "playbook": "playbooks/site_portal_sources.yml", "survey_enabled": True},
             [{"variable": "src_new_password", "type": "text"}]),
        ]
        for label, tpl, spec in cases:
            posts = []

            def make_h(t, sp_list, p_list):
                def h(method, path, body):
                    if method == "POST":
                        p_list.append((path, body))
                        return 201, {"job": 999}
                    if path.startswith("job_templates/?name="):
                        return 200, {"results": [t]}
                    if path.endswith("/survey_spec/"):
                        return 200, {"spec": sp_list}
                    return 404, {}
                return h

            aap = FakeAap(handler=make_h(tpl, spec, posts))
            _, portal, mgr, _ = self._make_portal_and_mgr(aap=aap)
            st, out = portal.launch_ops_source(ADMIN, "192.0.2.9", {
                "op": "test", "kind": "vcenter", "name": "vc02.sitea.corp.example.mil",
                "new": {"user": "svc", "password": CANARY},
            }, mgr=mgr)
            self.assertEqual(st, 502, label)
            self.assertEqual(out["code"], "SA-SRC-08", label)
            self.assertEqual(posts, [], "must not POST to AAP for " + label)

    def test_canary_password_never_leaks(self):
        # AAP echoes the request body (including CANARY) on failed launch!
        def echoing_handler(method, path, body):
            if method == "GET" and path.startswith("job_templates/?name="):
                return 200, {"results": [{
                    "id": 77, "name": "Site portal - sources",
                    "playbook": "playbooks/site_portal_sources.yml", "survey_enabled": True,
                }]}
            if method == "GET" and path == "job_templates/77/survey_spec/":
                return 200, {"spec": [{"variable": "src_new_password", "type": "password"}]}
            if method == "POST" and path == "job_templates/77/launch/":
                return 400, {"error": "echoed " + json.dumps(body)}
            return 404, {}

        aap_fail = FakeAap(handler=echoing_handler)
        log_buf = io.StringIO()
        handler = logging.StreamHandler(log_buf)
        root_log = logging.getLogger()
        root_log.addHandler(handler)
        self.addCleanup(root_log.removeHandler, handler)
        cfg, portal, mgr, log = self._make_portal_and_mgr(aap=aap_fail)

        st, out = portal.launch_ops_source(ADMIN, "192.0.2.9", {
            "op": "test", "kind": "vcenter", "name": "vc02.sitea.corp.example.mil",
            "new": {"user": "svc-canary", "password": CANARY},
        }, mgr=mgr)
        self.assertEqual(st, 502)
        self.assertEqual(out["code"], "SA-SRC-08")
        self.assertNotIn(CANARY, json.dumps(out))
        self.assertNotIn(CANARY, log_buf.getvalue())
        self.assertNotIn(CANARY, json.dumps(log.read(limit=100)))
        self.assertNotIn(CANARY, json.dumps(mgr._runs))

        # Passing test -> CANARY only in extra_vars.src_new_password; Add sends NO password
        aap_ok = FakeAap()
        _, portal_ok, mgr_ok, log_ok = self._make_portal_and_mgr(aap=aap_ok)
        st2, out2 = portal_ok.launch_ops_source(ADMIN, "192.0.2.9", {
            "op": "test", "kind": "vcenter", "name": "vc02.sitea.corp.example.mil",
            "new": {"user": "svc-canary", "password": CANARY},
        }, mgr=mgr_ok)
        self.assertEqual(st2, 200, out2)
        test_post = [b for m, p, b in aap_ok.calls if m == "POST"][-1]
        self.assertEqual(test_post["extra_vars"]["src_new_password"], CANARY)
        self.assertNotIn(CANARY, json.dumps({k: v for k, v in test_post["extra_vars"].items() if k != "src_new_password"}))
        self.assertEqual(portal_ok.poll_ops_source(ADMIN, out2["run"], mgr=mgr_ok)[0], 200)
        self.assertEqual(portal_ok.launch_ops_source(ADMIN, "192.0.2.9", {"op": "add", "run": out2["run"]}, mgr=mgr_ok)[0], 200)
        add_post = [b for m, p, b in aap_ok.calls if m == "POST"][-1]
        self.assertNotIn("src_new_password", add_post["extra_vars"])
        self.assertNotIn(CANARY, json.dumps(add_post))
        self.assertNotIn(CANARY, json.dumps(out2))
        self.assertNotIn(CANARY, json.dumps(mgr_ok._runs))
        self.assertNotIn(CANARY, json.dumps(log_ok.read(limit=100)))

        # Scan every file under cfg.data
        for root, _, files in os.walk(self.cfg.data):
            for fn in files:
                p = os.path.join(root, fn)
                with open(p, "rb") as fh:
                    self.assertNotIn(CANARY.encode(), fh.read(), p)

    def test_not_in_actions_discovery_and_direct_launch_7_4(self):
        # Discovery skips both playbooks even with portal label
        aap = FakeAap(handler=lambda m, p, b: (
            (200, {"id": 50, "name": "Renamed sources", "playbook": "playbooks/site_portal_sources.yml", "labels": {"results": []}})
            if p.startswith("job_templates/50/") else (404, {})
        ))
        cfg, portal, _, _ = self._make_portal_and_mgr(aap=aap)
        real_aap = sp.Aap(cfg)
        for pb in ("playbooks/site_portal_sources.yml", "playbooks/site_portal_source_login.yml"):
            res = real_aap._read_labelled("job", "job_templates", {"id": 50, "playbook": pb}, {}, "Custom name", [cfg.label])
            self.assertEqual(res.skipped, "Manage sources on VI & NetApp.")
        # Direct launch refused by action name/playbook AND when renamed in AAP
        st1, out1 = portal.launch_guard(ADMIN, "192.0.2.9", {"aap": {"type": "job", "name": "Site portal - sources"}}, "jt_50", {}, None)
        self.assertEqual(st1, 403)
        self.assertIn("VI & NetApp", out1["error"])
        st2, out2 = portal.launch_guard(ADMIN, "192.0.2.9", {"aap": {"type": "job", "name": "Renamed sources"}}, "jt_50", {}, None)
        self.assertEqual(st2, 403)
        self.assertIn("VI & NetApp", out2["error"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
