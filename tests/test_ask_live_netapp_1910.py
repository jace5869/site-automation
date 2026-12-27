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
