#!/usr/bin/env python3
"""Tests for 1.191.0: Ask ACT context rights per kind, follow-ups, container fleet empty selection,
and admin-only Ask ACT feedback list. Placeholders only; zero real network calls.
"""
import json
import re
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
FILES = REPO / "roles" / "site_portal_stack" / "files"
for _p in (str(FILES), str(REPO / "plugins" / "filter"), str(REPO / "plugins" / "module_utils"), str(REPO / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ask_act  # noqa: E402
import ask_store  # noqa: E402
import test_page_access_1680 as fixture  # noqa: E402

sp = fixture.sp
HOST = "web01.corp.example.mil"
HOST2 = "db01.corp.example.mil"
ADMIN_CN = fixture.ADMIN
USER_CN = fixture.PERSON
OTHER_CN = "OTHER.TEST.Z.1000000099"

FAKE_ACT = """
import json, pathlib, sys
text = sys.stdin.read()
pathlib.Path(__file__).with_suffix(".stdin").write_text(text)
ans = "\\n".join([
    json.dumps({"kind": "summary", "text": "Service failed on host-01."}),
    json.dumps({"kind": "item", "level": "critical", "title": "Chrony stopped", "hosts": ["host-01"],
                "problem": "Time drift exceeded limit.", "do": "Check chronyc tracking.",
                "commands": [{"label": "Check sync", "cmd": "chronyc tracking", "os": "RHEL"}],
                "finding_kind": "service_down", "rows": [1]}),
    json.dumps({"kind": "done"}),
])
pathlib.Path(sys.argv[sys.argv.index("--result-file") + 1]).write_text(json.dumps({"status": "ok", "model": "fake-model", "summary": ans}))
"""


class AskContext1910(unittest.TestCase):
    http = fixture.PageAccess.http
    seed_pages = fixture.PageAccess.seed_pages

    def setUp(self):
        fixture.PageAccess.setUp(self)
        self.cfg.ask_act = ask_act.Config({"GENAI_KEY": "test", "GENAI_MODEL": "fake-model"})
        self.fake = self.root / "act1910.py"
        self.fake.write_text(FAKE_ACT)
        self.cfg.ask_act.act = str(self.fake)
        self.cfg.reports = str(self.root / "reports")
        (self.root / "reports").mkdir(parents=True, exist_ok=True)
        self.cfg.approvers = sp.Approvers([ADMIN_CN]) if hasattr(sp, "Approvers") else {ADMIN_CN}
        self.cfg.has_approver = lambda cn: cn == ADMIN_CN
        self.cfg.has_runner = lambda cn: cn in (ADMIN_CN, USER_CN)
        self.cfg.template_member = lambda cn, *a: cn == USER_CN
        self.cfg.wall_feedback = True
        self.cfg.wall_feedback_readers = [USER_CN]

    def _job_doc(self, jid=129, status="failed"):
        return {
            "id": jid, "type": "job", "name": "Health check", "action_title": "Health check",
            "status": status, "started_text": "2026-12-27 08:00 CET", "finished_text": "2026-12-27 08:02 CET",
            "requested_by": USER_CN, "limit": HOST,
            "values": {"target": HOST, "api_token": "SUPERSECRET123"},
            "readable": [
                {"kind": "task", "host": HOST, "name": "Check chrony", "status": "failed", "text": "chronyd inactive password=hunter2"},
                {"kind": "task", "host": HOST2, "name": "Check disk", "status": "ok", "text": "ok"},
            ],
        }

    def test_job_context_redacts_and_enforces_visibility(self):
        ctx = ask_act.job_context(self._job_doc(), {"result_line": "1 host failed", "hosts": [{"host": HOST, "state": "failed", "failed": 1}]})
        self.assertEqual(ctx[2], "rows")
        blob = ctx[0] + "\n" + "\n".join(ctx[1])
        self.assertNotIn("SUPERSECRET123", blob)
        self.assertIn("<removed>", blob)
        self.assertIn(HOST, blob)

        # Budget truncation notice works with 120 000 default and small override
        small_cfg = ask_act.Config({"GENAI_KEY": "test", "PORTAL_ASK_ACT_MAX_CHARS": "260"})
        pv = ask_act.preview(small_cfg, "Why?", ctx)
        self.assertIn("ACT sees the first", pv["notice"])

        # Visible job allowed, non-visible job refused 403
        self.portal.visible = Mock(side_effect=lambda cn, jid, via=None: {"id": jid} if (cn == USER_CN and jid == 129) else None)
        self.portal.job = Mock(return_value=(200, self._job_doc(129)))
        self.portal.job_progress = Mock(return_value={"result_line": "1 host failed", "hosts": [{"host": HOST, "state": "failed"}]})

        code, out, _ = self.http("/api/ask-act", cn=OTHER_CN, body={"kind": "job", "key": "129", "question": "Why?", "request_id": "j1"})
        self.assertEqual(code, 403, out)
        code, out, _ = self.http("/api/ask-act", cn=USER_CN, body={"kind": "job", "key": "999", "question": "Why?", "request_id": "j2"})
        self.assertEqual(code, 403, out)

        code, out, _ = self.http("/api/ask-act", cn=USER_CN, body={"kind": "job", "key": "129", "question": "Why did it fail?", "request_id": "j3"})
        self.assertEqual(code, 200, out)
        self.assertIn("event: answer", out)
        stdin = self.fake.with_suffix(".stdin").read_text()
        self.assertNotIn(HOST, stdin)
        self.assertNotIn("SUPERSECRET123", stdin)
        self.assertNotIn("hunter2", stdin)
        self.assertIn("host-01", stdin)

        # Parse emitted answer payload contains structured cards
        ans_line = [l[6:] for l in out.splitlines() if l.startswith("data: ")][-1]
        ans = json.loads(ans_line)
        self.assertEqual(ans["cards"]["format"], "cards")
        self.assertTrue(ans["read_at"])
        self.assertEqual(ans["cards"]["blocks"][1]["hosts"], [HOST])

    def test_actions_context_only_allowed_cards(self):
        secret_card = {"name": "secret_job", "title": "Secret Deploy", "area": "Admin", "wf": True, "line": "Top secret", "last": {}}
        ok_card = {"name": "health", "title": "Health check", "area": "Linux", "wf": False, "line": "Checks hosts", "last": {"status": "failed"}}
        self.portal.catalog = Mock(side_effect=lambda cn: [ok_card] if cn == USER_CN else [ok_card, secret_card])

        # Specific unauthorized action -> 403
        code, out, _ = self.http("/api/ask-act/preview", cn=USER_CN, body={"kind": "actions", "key": "action:secret_job", "question": "What?"})
        self.assertEqual(code, 403, out)

        # Catalog view for USER_CN never contains secret_card
        code, out, _ = self.http("/api/ask-act/preview", cn=USER_CN, body={"kind": "actions", "key": "catalog", "question": "Which job?"})
        self.assertEqual(code, 200, out)
        pv = json.loads(out)
        self.assertIn("Health check", pv["text"])
        self.assertNotIn("Secret Deploy", pv["text"])

        # User with empty catalog -> 403
        self.portal.catalog = Mock(return_value=[])
        code, out, _ = self.http("/api/ask-act/preview", cn=USER_CN, body={"kind": "actions", "key": "catalog", "question": "Which job?"})
        self.assertEqual(code, 403, out)

    def test_approval_context_only_decidable_or_started(self):
        ap_mine = {"id": 10, "workflow": "Disk cleanup", "workflow_job": 121, "name": "Approve", "requested_by": USER_CN,
                   "may_decide": False, "self": True, "plan": {"summary": "Clean /var/tmp on " + HOST, "counts": {"changes": 1, "hosts": 1}}}
        ap_unknown = {"id": 15, "workflow": "Unknown starter", "workflow_job": 155, "name": "Approve", "requested_by": "",
                      "may_decide": False, "self": True, "unknown_starter": True, "plan": {"summary": "UNKNOWN SECRET PLAN"}}
        ap_other = {"id": 20, "workflow": "Secret workflow", "workflow_job": 222, "name": "Approve", "requested_by": OTHER_CN,
                    "may_decide": False, "self": False, "plan": {"summary": "SECRET PLAN"}}
        ap_admin = dict(ap_other, may_decide=True)

        self.portal.approvals = Mock(side_effect=lambda cn="", fresh=False, with_placements=False: (
            200, {"approvals": [ap_mine, ap_unknown, ap_admin]} if cn == ADMIN_CN else {"approvals": [ap_mine, ap_unknown, ap_other]}
        ))

        # USER_CN cannot ask about or read history for ap_other (20) OR unknown_starter (15)
        code, out, _ = self.http("/api/ask-act/preview", cn=USER_CN, body={"kind": "approval", "key": "20", "question": "What?"})
        self.assertEqual(code, 403, out)
        code, out_u, _ = self.http("/api/ask-act/preview", cn=USER_CN, body={"kind": "approval", "key": "15", "question": "What?"})
        self.assertEqual(code, 403, out_u)
        code, out_uh, _ = self.http("/api/ask-act/history?kind=approval&key=15", cn=USER_CN)
        self.assertEqual(code, 403, out_uh)
        code, out_h, _ = self.http("/api/ask-act/history?kind=approval&key=20", cn=USER_CN)
        self.assertEqual(code, 403, out_h)

        # USER_CN CAN ask about their own started approval (10), and list excludes ap_other (20) and ap_unknown (15)
        code, out, _ = self.http("/api/ask-act/preview", cn=USER_CN, body={"kind": "approval", "key": "list", "question": "What?"})
        self.assertEqual(code, 200, out)
        pv_txt = json.loads(out)["text"]
        self.assertNotIn("SECRET PLAN", pv_txt)
        self.assertNotIn("UNKNOWN SECRET PLAN", pv_txt)
        self.assertIn("Disk cleanup", pv_txt)

        # Admin WITH may_decide=True CAN see unknown_starter approval
        ap_unknown_admin = dict(ap_unknown, may_decide=True)
        self.portal.approvals = Mock(return_value=(200, {"approvals": [ap_unknown_admin]}))
        code, out_adm, _ = self.http("/api/ask-act/preview", cn=ADMIN_CN, body={"kind": "approval", "key": "15", "question": "What?"})
        self.assertEqual(code, 200, out_adm)

        # OTHER_CN with neither may_decide nor verified self -> 403 (even when unknown_starter has self=True)
        self.portal.approvals = Mock(return_value=(200, {"approvals": [ap_other, ap_unknown]}))
        code, out, _ = self.http("/api/ask-act/preview", cn=OTHER_CN, body={"kind": "approval", "key": "list", "question": "What?"})
        self.assertEqual(code, 403, out)

        # Unknown kind default refuse
        code, out, _ = self.http("/api/ask-act/preview", cn=ADMIN_CN, body={"kind": "bogus", "key": "1", "question": "What?"})
        self.assertEqual(code, 403, out)

    def test_followup_previous_id_only_owner_key_read_at_bound(self):
        self.portal.visible = Mock(side_effect=lambda cn, jid, via=None: {"id": jid} if jid in (129, 130) else None)
        self.portal.job = Mock(side_effect=lambda jid, via=None, cn=None: (200, self._job_doc(jid)))
        self.portal.job_progress = Mock(return_value={"result_line": "1 host failed"})

        store = ask_store.Store(lambda: sqlite3.connect(self.root / "ask-act.sqlite"))
        sc_129 = store.scope(USER_CN, "job", "129")
        sc_other = store.scope(OTHER_CN, "job", "129")
        sc_130 = store.scope(USER_CN, "job", "130")
        aid_ok = store.record(sc_129, "Q1", "fake-model", "ok", 1, "Earlier on host-01 password=TOPSECRET check chrony.", read_at="failed:2026-12-27 08:02 CET")
        aid_other_owner = store.record(sc_other, "Q1", "fake-model", "ok", 1, "OTHER OWNER SECRET", read_at="failed:2026-12-27 08:02 CET")
        aid_other_key = store.record(sc_130, "Q1", "fake-model", "ok", 1, "OTHER JOB SECRET", read_at="failed:2026-12-27 08:02 CET")
        aid_stale = store.record(sc_129, "Q1", "fake-model", "ok", 1, "STALE ANSWER SECRET", read_at="running:")

        # Matching owner + kind + key + read_at via previous_id -> included & re-masked
        code, out, _ = self.http("/api/ask-act/preview", cn=USER_CN, body={
            "kind": "job", "key": "129", "question": "And next?", "previous_id": aid_ok,
        })
        self.assertEqual(code, 200, out)
        pv = json.loads(out)
        self.assertTrue(pv.get("follow_up"))
        self.assertIn("S:previous", pv["text"])
        self.assertNotIn("TOPSECRET", pv["text"])
        self.assertIn("host-01", pv["text"])

        # Caller-supplied raw previous text (without previous_id) is NEVER used
        code, out_raw, _ = self.http("/api/ask-act/preview", cn=USER_CN, body={
            "kind": "job", "key": "129", "question": "And next?",
            "previous": "FORGED PREVIOUS TEXT", "previous_key": "129", "previous_read_at": "failed:2026-12-27 08:02 CET",
        })
        self.assertEqual(code, 200, out_raw)
        pv_raw = json.loads(out_raw)
        self.assertNotIn("FORGED PREVIOUS TEXT", pv_raw["text"])
        self.assertNotIn("S:previous", pv_raw["text"])
        self.assertTrue(pv_raw.get("dropped_previous"))

        # Wrong owner / wrong key / stale read_at -> dropped with one-line notice flag
        for bad_id, secret in ((aid_other_owner, "OTHER OWNER SECRET"), (aid_other_key, "OTHER JOB SECRET"), (aid_stale, "STALE ANSWER SECRET")):
            code, out_b, _ = self.http("/api/ask-act/preview", cn=USER_CN, body={
                "kind": "job", "key": "129", "question": "And next?", "previous_id": bad_id,
            })
            self.assertEqual(code, 200, out_b)
            pvb = json.loads(out_b)
            self.assertTrue(pvb.get("dropped_previous"))
            self.assertNotIn(secret, pvb["text"])
            self.assertNotIn("S:previous", pvb["text"])

    def test_running_job_with_new_output_is_a_new_reading(self):
        doc = dict(self._job_doc(status="running"), finished_text="")
        progress = {"result_line": "1 of 5 hosts done"}
        self.portal.visible = Mock(return_value={"id": 129})
        self.portal.job = Mock(side_effect=lambda jid, via=None, cn=None: (200, dict(doc)))
        self.portal.job_progress = Mock(side_effect=lambda *a: dict(progress))

        def preview(previous=None):
            code, out, _ = self.http("/api/ask-act/preview", cn=USER_CN, body=dict(
                {"kind": "job", "key": "129", "question": "And next?"}, **({"previous_id": previous} if previous else {})))
            self.assertEqual(code, 200, out)
            return json.loads(out)
        first = preview()["read_at"]
        self.assertTrue(first.startswith("running:"), first)
        store = ask_store.Store(lambda: sqlite3.connect(self.root / "ask-act.sqlite"))
        ident = store.record(store.scope(USER_CN, "job", "129"), "Q1", "fake-model", "ok", 1, "earlier: check chrony first", read_at=first)
        self.assertIn("earlier: check chrony first", preview(ident)["text"])      # same output: still the same reading
        progress["result_line"] = "3 of 5 hosts done"
        later = preview(ident)
        self.assertNotEqual(later["read_at"], first)
        self.assertTrue(later.get("dropped_previous"))
        self.assertNotIn("earlier: check chrony first", later["text"])

    def test_p1_1_refused_routes_send_single_403_and_never_call_providers(self):
        # User with NO ops/snapmirror/snapshots/job/approval/actions rights
        self.cfg.page_enforced = lambda k: k in ("ops", "snapmirror", "snapshots", "containers")
        orig_pa = self.cfg.page_allowed
        self.cfg.page_allowed = lambda cn, key, level="View": False if cn == OTHER_CN else orig_pa(cn, key, level)
        self.cfg.has_approver = lambda cn: cn == ADMIN_CN
        self.cfg.has_runner = lambda cn: cn in (ADMIN_CN, USER_CN)
        self.cfg.template_member = lambda cn, *a: cn == USER_CN
        self.portal.visible = Mock(return_value=None)
        self.portal.job = Mock(side_effect=AssertionError("portal.job must not be called"))
        self.portal.catalog = Mock(return_value=[])
        self.portal.approvals = Mock(return_value=(200, {"approvals": []}))
        self.portal.snapshot_inventory = Mock(side_effect=AssertionError("snapshot_inventory must not be called"))
        self.wall = Mock()
        self.wall.collector = Mock()
        self.wall.collector.view = Mock(side_effect=AssertionError("collector.view must not be called"))

        # Test OPS-only user calling SnapMirror CSV (the exact P1-1 double-response bug!)
        self.cfg.page_allowed = lambda cn, key, level="View": (key == "ops") if cn == USER_CN else False
        with patch.object(sp.ops_model, "build_ops_model", side_effect=AssertionError("ops_model must not be called")), \
                patch.object(self.handler, "_vmware_records", side_effect=AssertionError("_vmware_records must not be called")):
            code, out, ctype = self.http("/api/ask-act/vmware/csv", cn=USER_CN, body={
                "query": {"object": "snapmirror", "where": []},
            })
            self.assertEqual(code, 403, out)
            # Exactly one JSON body (no appended second HTTP response/CSV)
            parsed = json.loads(out)
            self.assertTrue(parsed.get("denied"))
            self.assertNotIn("text/csv", ctype or "")

            # Suggestion, rerun, and non-streaming model ask denied for snapmirror
            for payload in (
                {"action": "suggestion", "suggestion_id": "sm-behind"},
                {"action": "rerun", "reading": {"object": "snapmirror", "where": []}},
            ):
                code, out, _ = self.http("/api/ask-act/vmware", cn=USER_CN, body=payload)
                self.assertEqual(code, 403, (payload, out))
                self.assertTrue(json.loads(out).get("denied"))

            # OTHER_CN denied on all Ask routes (ask, preview, history, save, rate, vmware ask/csv)
            for method, path, body in (
                ("POST", "/api/ask-act", {"kind": "job", "key": "129", "question": "Why?", "request_id": "r1"}),
                ("POST", "/api/ask-act/preview", {"kind": "job", "key": "129", "question": "Why?"}),
                ("GET", "/api/ask-act/history?kind=job&key=129", None),
                ("POST", "/api/ask-act/save", {"kind": "job", "key": "129", "id": "a" * 32}),
                ("POST", "/api/ask-act/rate", {"kind": "job", "key": "129", "id": "a" * 32, "rating": 1}),
                ("POST", "/api/ask-act/vmware", {"action": "suggestion", "suggestion_id": "vols-high"}),
                ("POST", "/api/ask-act/vmware/csv", {"query": {"object": "vm", "where": []}}),
            ):
                code, out, _ = self.http(path, cn=OTHER_CN, body=body)
                self.assertEqual(code, 403, (method, path, out))
                json.loads(out)  # valid single JSON object

            # /api/ask-act/vmware/meta never calls _vmware_records for a user without live access
            code, meta_out, _ = self.http("/api/ask-act/vmware/meta", cn=OTHER_CN)
            self.assertEqual(code, 200, meta_out)
            self.assertFalse(json.loads(meta_out).get("allowed"))

            # With ACT disabled, /api/ask-act/vmware/meta returns a single 403 JSON without touching _vmware_records
            self.cfg.act_enabled = False
            try:
                code, off_out, _ = self.http("/api/ask-act/vmware/meta", cn=USER_CN)
                self.assertEqual(code, 403, off_out)
                json.loads(off_out)
            finally:
                self.cfg.act_enabled = True

            self.portal.job.assert_not_called()
            self.portal.snapshot_inventory.assert_not_called()

    def test_fleet_empty_selection_plain_message(self):
        self.seed_pages({"containers": {"View": {"person": [USER_CN], "group": []}}})
        for sel in (None, []):
            code, out, _ = self.http("/api/ask-act/preview", cn=USER_CN, body={
                "kind": "container", "key": "fleet", "question": "Warnings?", "selection": sel,
            })
            self.assertEqual(code, 400, out)
            self.assertIn("Tick rows or open a container first.", out)

    def test_admin_only_ask_act_feedback_list(self):
        # Seed a masked Ask ACT entry + rating directly via Store
        store = ask_store.Store(lambda: sqlite3.connect(self.root / "ask-act.sqlite"))
        scope = store.scope(USER_CN, "job", "129")
        ident = store.record(scope, "Why did host-01 fail?", "fake-model", "ok", 4, "summary text")
        self.assertTrue(store.update(scope, ident, False, -1))
        store.record(store.scope(USER_CN, "actions", "catalog"), "Which =cmd() job?", "fake-model", "timeout", 180, "")

        # Non-admin (even though in wall_feedback_readers!) -> 403 on ALL endpoints
        for url in (
            "/ops/feedback?tab=ask-act",
            "/ops/feedback.csv?tab=ask-act",
            "/api/ops/feedback?tab=ask-act",
            "/api/admin/ask-act-feedback",
        ):
            code, _, _ = self.http(url, cn=USER_CN)
            self.assertEqual(code, 403, (url, code))

        # Admin gets HTML tab, JSON API, and formula-guarded CSV (never raw CN)
        code, html, _ = self.http("/ops/feedback?tab=ask-act", cn=ADMIN_CN)
        self.assertEqual(code, 200, html)
        self.assertIn("Ask ACT", html)
        self.assertIn("Not helpful", html)
        self.assertIn("Why did host-01 fail?", html)
        self.assertIn("masked", html.lower())
        self.assertNotIn(USER_CN, html)

        code, jtxt, _ = self.http("/api/admin/ask-act-feedback?rating=unhelpful", cn=ADMIN_CN)
        self.assertEqual(code, 200, jtxt)
        jdata = json.loads(jtxt)
        self.assertEqual(len(jdata["rows"]), 1)
        self.assertEqual(jdata["rows"][0]["page_kind"], "job")
        self.assertEqual(jdata["rows"][0]["seconds"], 4)
        self.assertEqual(jdata["counts"]["total"], 2)
        self.assertEqual(jdata["counts"]["unhelpful"], 1)
        self.assertEqual(jdata["counts"]["errors"], 1)

        code, csv_txt, _ = self.http("/ops/feedback.csv?tab=ask-act", cn=ADMIN_CN)
        self.assertEqual(code, 200)
        self.assertIn("Masked question", csv_txt)
        self.assertIn("Which =cmd() job?", csv_txt)


if __name__ == "__main__":
    unittest.main()
