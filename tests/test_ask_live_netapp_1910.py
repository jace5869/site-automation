#!/usr/bin/env python3
"""Tests for 1.191.0: VI & NetApp live objects (volume, aggregate, snapmirror, snapshot, cause),
per-object page rights, unknown-stays-unknown, stored questions with no key, and table history.
Placeholders only; zero real network calls.
"""
import json
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

REPO = Path(__file__).resolve().parents[1]
FILES = REPO / "roles" / "site_portal_stack" / "files"
for _p in (str(FILES), str(REPO / "plugins" / "filter"), str(REPO / "plugins" / "module_utils"), str(REPO / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ask_act  # noqa: E402
import ask_vmware  # noqa: E402
import test_portal_act_chat as chat_fixture  # noqa: E402

sp = chat_fixture.sp
OPS_ONLY_CN = "OPSONLY.TEST.1000000010"
SM_ONLY_CN = "SMONLY.TEST.1000000011"
SNAP_ONLY_CN = "SNAPONLY.TEST.1000000012"
ALL_LIVE_CN = "ALLLIVE.TEST.1000000013"


def _sample_ops_doc():
    return {
        "netapp": {
            "configured": True,
            "volumes": [
                {"id": "v1", "name": "vol_ds03", "cluster": "sitea-ontap01", "svm": "svm_prod", "site": "SITEA",
                 "aggr": "aggr1", "proto": "NFS", "pct": 93.4, "snap_pct": 12.0, "days": 6.0,
                 "state": "online", "sev": "crit", "ds_name": "DS-SITEA-03", "vm_count": 14,
                 "ask_key": ask_vmware.ask_row_key("volume", "sitea-ontap01", "vol_ds03", "svm_prod")},
                {"id": "v2", "name": "vol_unknown", "cluster": "sitea-ontap01", "svm": "svm_prod", "site": "SITEA",
                 "aggr": "aggr1", "proto": "NFS", "pct": None, "snap_pct": None, "days": None,
                 "state": "online", "sev": "unknown", "ds_name": "", "vm_count": None,
                 "ask_key": ask_vmware.ask_row_key("volume", "sitea-ontap01", "vol_unknown", "svm_prod")},
            ],
            "aggregates": [
                {"id": "a1", "name": "aggr1", "cluster": "sitea-ontap01", "node": "n1", "site": "SITEA",
                 "pct": 91.2, "free_text": "1.2 TB", "days": 14.0, "expand_blocked": True, "sev": "crit",
                 "ask_key": ask_vmware.ask_row_key("aggregate", "sitea-ontap01", "aggr1", "")},
            ],
            "snapmirror": [
                {"id": "sm1", "src": "svm_a:vol_a", "dst": "svm_b:vol_a_dr", "src_cluster": "sitea-ontap01",
                 "dst_cluster": "siteb-ontap01", "src_site": "SITEA", "dst_site": "SITEB", "site": "SITEB",
                 "state": "snapmirrored", "health_label": "Lagging", "healthy": False, "lag_min": 3000.0,
                 "kind": "Mirror", "sev": "warn",
                 "ask_key": ask_vmware.ask_row_key("snapmirror", "siteb-ontap01", "svm_b:vol_a_dr", "")},
            ],
        },
        "glance": {
            "causes": [
                {"id": "c1" * 12, "ask_key": "ca-" + "c1" * 8, "pri": "P1", "sev": "crit", "kind": "capacity",
                 "title": "vol_ds03 at 93%", "where": "SITEA · sitea-ontap01", "site": "SITEA", "obj_name": "vol_ds03",
                 "impact": {"text": "14 VMs (3 P1)", "vms": 14}, "next": "Expand vol_ds03", "not_read": False},
            ],
        },
    }


def _sample_snap_doc():
    return {
        "run_id": 7,
        "rows": [
            {"name": "daily.2026-11-01", "cluster": "sitea-ontap01", "svm": "svm_prod", "volume": "vol_ds03",
             "created": "2026-11-01T01:00:00Z", "age_days": 56, "size_bytes": 40 * (1024 ** 3),
             "eligible": True, "protected_reason": "", "label": "daily"},
            {"name": "snapmirror.abc", "cluster": "sitea-ontap01", "svm": "svm_prod", "volume": "vol_ds03",
             "created": "2026-12-20T01:00:00Z", "age_days": 7, "size_bytes": None,
             "eligible": False, "protected_reason": "Replication snapshot", "label": ""},
        ],
    }


class AskLiveNetApp1910(unittest.TestCase):
    def test_validate_and_run_all_five_objects_unknown_stays_unknown(self):
        na = ask_vmware.netapp_records_from_ops(_sample_ops_doc(), snapshot_doc=_sample_snap_doc())
        self.assertTrue(all(na["available"].values()))

        # Volume > 85%: vol_ds03 matches, vol_unknown is NOT treated as 0% and is noted as unknown
        q_vol = ask_vmware.validate_query({"object": "volume", "where": [{"field": "used_pct", "op": "gt", "value": 85}]})
        self.assertEqual(q_vol["problems"], [])
        r_vol = ask_vmware.run_query(na["records"], q_vol["query"])
        self.assertEqual([r[0] for r in r_vol["rows"]], ["vol_ds03"])
        self.assertIn("could not be checked", r_vol["sentence"])

        # Aggregate
        q_ag = ask_vmware.validate_query({"object": "aggregate", "where": [{"field": "used_pct", "op": "gte", "value": 90}]})
        self.assertEqual(q_ag["problems"], [])
        self.assertEqual([r[0] for r in ask_vmware.run_query(na["records"], q_ag["query"])["rows"]], ["aggr1"])

        # SnapMirror
        q_sm = ask_vmware.validate_query({"object": "snapmirror", "where": [{"field": "severity", "op": "in", "value": ["critical", "warning"]}]})
        self.assertEqual(q_sm["problems"], [])
        self.assertEqual(len(ask_vmware.run_query(na["records"], q_sm["query"])["rows"]), 1)

        # NetApp snapshot
        q_sn = ask_vmware.validate_query({"object": "snapshot", "where": [{"field": "age_days", "op": "gt", "value": 30}]})
        self.assertEqual(q_sn["problems"], [])
        r_sn = ask_vmware.run_query(na["records"], q_sn["query"])
        self.assertEqual([r[0] for r in r_sn["rows"]], ["daily.2026-11-01"])

        # Cause
        q_ca = ask_vmware.validate_query({"object": "cause", "where": [{"field": "pri", "op": "eq", "value": "P1"}]})
        self.assertEqual(q_ca["problems"], [])
        r_ca = ask_vmware.run_query(na["records"], q_ca["query"])
        self.assertEqual(r_ca["rows"][0][1], "vol_ds03 at 93%")

        # Whitelist refusals
        for bad in (
            {"object": "volume", "where": [{"field": "bad_field", "op": "eq", "value": "x"}]},
            {"object": "snapmirror", "action": "resync", "where": []},
            {"object": "cause", "where": [{"field": "vms", "op": "gt", "value": "not-a-num"}]},
        ):
            self.assertTrue(ask_vmware.validate_query(bad)["problems"], bad)

        # Prompt has schema only, ZERO NetApp names
        task, prompt = ask_vmware.build_model_prompt("Which volumes are full?")
        for secret in ("vol_ds03", "sitea-ontap01", "aggr1", "svm_b:vol_a_dr", "daily.2026-11-01"):
            self.assertNotIn(secret, task + prompt)

    def test_p2_4_unread_snapmirror_and_three_valued_logic(self):
        # Unread empty SnapMirror doc must NOT report available ("0 broken")
        sm_unread = {"rows": [], "source": "none", "reads": [], "not_read": ["sitea-ontap01"], "incomplete": True}
        na_u = ask_vmware.netapp_records_from_ops({"netapp": {"configured": True, "snapmirror": []}}, snapmirror_doc=sm_unread)
        self.assertFalse(na_u["available"]["snapmirror"])

        # Failed cluster with empty rows (incomplete=True, source="live") -> also unavailable
        sm_fail = {"rows": [], "source": "live", "reads": [{"cluster": "cl1", "state": "error"}], "not_read": ["cl1"], "incomplete": True}
        na_f = ask_vmware.netapp_records_from_ops({}, snapmirror_doc=sm_fail)
        self.assertFalse(na_f["available"]["snapmirror"])

        # Healthy empty read (source="live", read ok, no not_read, not incomplete) -> available
        sm_ok_empty = {"rows": [], "source": "live", "reads": [{"cluster": "cl1", "state": "ok"}], "not_read": [], "incomplete": False}
        na_e = ask_vmware.netapp_records_from_ops({}, snapmirror_doc=sm_ok_empty)
        self.assertTrue(na_e["available"]["snapmirror"])

        # Three-valued logic: NOT + composite predicate on unknown (None) MUST NOT match!
        na = ask_vmware.netapp_records_from_ops(_sample_ops_doc())
        q_not_gt = ask_vmware.validate_query({
            "object": "volume",
            "where": [{"not": True, "any": [{"field": "used_pct", "op": "gt", "value": 85}]}],
        })
        self.assertEqual(q_not_gt["problems"], [])
        res_not = ask_vmware.run_query(na["records"], q_not_gt["query"])
        # vol_unknown has used_pct=None -> unknown, never matched!
        self.assertEqual(res_not["rows"], [])
        self.assertIn("could not be checked", res_not["sentence"])

        # Also check `ne` on None never matches
        q_ne = ask_vmware.validate_query({
            "object": "volume",
            "where": [{"field": "used_pct", "op": "ne", "value": 93.4}],
        })
        res_ne = ask_vmware.run_query(na["records"], q_ne["query"])
        self.assertEqual(res_ne["rows"], [])
        self.assertIn("could not be checked", res_ne["sentence"])

    def test_p1_2_live_history_migration_and_scope_recheck(self):
        t = chat_fixture.TestPortalActChatHTTP("test_opener_on_pages_and_scope_switch_on_reports")
        t.setUp()
        try:
            # Create a LEGACY ask-act.sqlite WITHOUT req_pages / read_at / cards_json columns
            db_path = t.root / "ask-act.sqlite"
            import ask_store
            with closing(sqlite3.connect(db_path)) as conn:
                conn.execute("""CREATE TABLE ask_act_log (
                    id CHAR(32) PRIMARY KEY, at VARCHAR(32) NOT NULL, user CHAR(64) NOT NULL,
                    page_kind VARCHAR(12) NOT NULL, page_key CHAR(64) NOT NULL,
                    question_masked TEXT NOT NULL, answer_chars INTEGER NOT NULL,
                    model VARCHAR(255) NOT NULL, status VARCHAR(32) NOT NULL, seconds INTEGER NOT NULL
                )""")
                conn.execute("""CREATE TABLE ask_act_history (
                    id CHAR(32) PRIMARY KEY, answer_masked MEDIUMTEXT NOT NULL,
                    saved INTEGER NOT NULL DEFAULT 0, rating INTEGER NOT NULL DEFAULT 0
                )""")
                sc = ask_store.Store.scope(ALL_LIVE_CN, "vmware", "live")
                legacy_id = "1" * 32
                conn.execute(
                    "INSERT INTO ask_act_log VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (legacy_id, "2026-12-01T00:00:00+00:00", sc[0], sc[1], sc[2], "Legacy secret?", 10, "m", "ok", 1),
                )
                conn.execute("INSERT INTO ask_act_history VALUES (?, ?, 0, 0)", (legacy_id, "legacy table"))
                conn.commit()

            # ALL_LIVE_CN initially has ops + snapmirror
            active_rights = {ALL_LIVE_CN: {"ops", "snapmirror"}}
            orig_pa = t.cfg.page_allowed
            t.cfg.netapp = True
            t.cfg.report_db = True
            t.cfg.page_enforced = lambda k: k in ("ops", "snapmirror", "snapshots")
            t.cfg.page_allowed = lambda cn, key, level="View": (key in active_rights[cn]) if cn in active_rights else orig_pa(cn, key, level)
            t.cfg.ask_act = ask_act.Config({})
            ops_doc = _sample_ops_doc()
            with unittest.mock.patch.object(sp.ops_model, "build_ops_model", return_value=ops_doc):
                code, out_v, _ = t.req("/api/ask-act/vmware", cn=ALL_LIVE_CN, body={"action": "suggestion", "suggestion_id": "vols-high"})
                self.assertEqual(code, 200, out_v)
                vol_id = json.loads(out_v)["id"]

                code, out_sm, _ = t.req("/api/ask-act/vmware", cn=ALL_LIVE_CN, body={"action": "suggestion", "suggestion_id": "sm-behind"})
                self.assertEqual(code, 200, out_sm)
                sm_id = json.loads(out_sm)["id"]

                # Revoke snapmirror (keep ops!)
                active_rights[ALL_LIVE_CN] = {"ops"}

                # History returns ONLY vol_id (ops); sm_id AND legacy_id are excluded!
                code, htxt, _ = t.req("/api/ask-act/history?kind=vmware&key=live", cn=ALL_LIVE_CN)
                self.assertEqual(code, 200, htxt)
                ids = {it["id"] for it in json.loads(htxt)["history"]}
                self.assertIn(vol_id, ids)
                self.assertNotIn(sm_id, ids)
                self.assertNotIn(legacy_id, ids)

                # Rating sm_id or legacy_id after losing access -> 403
                code, r_sm, _ = t.req("/api/ask-act/rate", cn=ALL_LIVE_CN, body={"kind": "vmware", "key": "live", "id": sm_id, "rating": 1})
                self.assertEqual(code, 403, r_sm)
                code, r_leg, _ = t.req("/api/ask-act/rate", cn=ALL_LIVE_CN, body={"kind": "vmware", "key": "live", "id": legacy_id, "rating": 1})
                self.assertEqual(code, 403, r_leg)
                # Rating vol_id still works
                code, r_vol, _ = t.req("/api/ask-act/rate", cn=ALL_LIVE_CN, body={"kind": "vmware", "key": "live", "id": vol_id, "rating": 1})
                self.assertEqual(code, 200, r_vol)
        finally:
            t.tearDown()

    def test_netapp_guard_and_stored_suggestions_filter_by_right(self):
        msg, tpls = ask_vmware.guard_question("expand NetApp volume vol_ds03")
        self.assertTrue(msg)
        self.assertIn("NetApp - expand a volume", tpls)
        msg2, _ = ask_vmware.guard_question("resync snapmirror copy now")
        self.assertTrue(msg2)
        self.assertIn("destination data", msg2.lower())

        ops_suggs = {s["id"] for s in ask_vmware.public_suggestions(["ops"])}
        self.assertIn("needs-attention", ops_suggs)
        self.assertIn("vols-high", ops_suggs)
        self.assertNotIn("sm-behind", ops_suggs)
        self.assertNotIn("na-snaps-old", ops_suggs)

        sm_suggs = {s["id"] for s in ask_vmware.public_suggestions(["snapmirror"])}
        self.assertEqual(sm_suggs, {"sm-behind"})

        sn_suggs = {s["id"] for s in ask_vmware.public_suggestions(["snapshots"])}
        self.assertEqual(sn_suggs, {"na-snaps-old"})

    def test_http_per_object_rights_no_key_suggestions_and_table_history(self):
        t = chat_fixture.TestPortalActChatHTTP("test_opener_on_pages_and_scope_switch_on_reports")
        t.setUp()
        try:
            # Configure per-user page rights
            orig_page_allowed = t.cfg.page_allowed
            rights = {
                OPS_ONLY_CN: {"ops"},
                SM_ONLY_CN: {"snapmirror"},
                SNAP_ONLY_CN: {"snapshots"},
                ALL_LIVE_CN: {"ops", "snapmirror", "snapshots"},
            }
            t.cfg.netapp = True
            t.cfg.report_db = True
            t.cfg.page_enforced = lambda k: k in ("ops", "snapmirror", "snapshots")
            t.cfg.page_allowed = lambda cn, key, level="View": (key in rights[cn]) if cn in rights else orig_page_allowed(cn, key, level)
            t.cfg.ask_act = ask_act.Config({})  # NO key!
            t.portal.snapshot_inventory = Mock(return_value=_sample_snap_doc())
            ops_doc = _sample_ops_doc()
            with unittest.mock.patch.object(sp.ops_model, "build_ops_model", return_value=ops_doc):
                # OPS_ONLY_CN can query volumes, denied snapmirror & snapshots
                code, out, _ = t.req("/api/ask-act/vmware", cn=OPS_ONLY_CN, body={"action": "suggestion", "suggestion_id": "vols-high"})
                self.assertEqual(code, 200, out)
                doc = json.loads(out)
                self.assertEqual(doc["model"], "stored")
                self.assertEqual([r[0] for r in doc["rows"]], ["vol_ds03"])
                # History stores JSON table payload
                with closing(sqlite3.connect(t.root / "ask-act.sqlite")) as db:
                    ans_h = db.execute("SELECT answer_masked FROM ask_act_history ORDER BY rowid DESC LIMIT 1").fetchone()[0]
                parsed_h = json.loads(ans_h)
                self.assertEqual(parsed_h["kind"], "table")
                self.assertTrue(parsed_h["columns"] and parsed_h["rows"])

                code, out_sm, _ = t.req("/api/ask-act/vmware", cn=OPS_ONLY_CN, body={"action": "suggestion", "suggestion_id": "sm-behind"})
                self.assertEqual(code, 403, out_sm)
                self.assertNotIn("vol_a_dr", out_sm)

                code, out_sn, _ = t.req("/api/ask-act/vmware", cn=OPS_ONLY_CN, body={"action": "suggestion", "suggestion_id": "na-snaps-old"})
                self.assertEqual(code, 403, out_sn)
                self.assertNotIn("daily.2026-11-01", out_sn)

                # SNAP_ONLY_CN can query NetApp snapshots, denied volumes
                code, out_sn2, _ = t.req("/api/ask-act/vmware", cn=SNAP_ONLY_CN, body={"action": "suggestion", "suggestion_id": "na-snaps-old"})
                self.assertEqual(code, 200, out_sn2)
                self.assertEqual([r[0] for r in json.loads(out_sn2)["rows"]], ["daily.2026-11-01"])
                code, _, _ = t.req("/api/ask-act/vmware", cn=SNAP_ONLY_CN, body={"action": "suggestion", "suggestion_id": "vols-high"})
                self.assertEqual(code, 403)
        finally:
            t.tearDown()


if __name__ == "__main__":
    unittest.main()
