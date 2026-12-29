#!/usr/bin/env python3
"""1.200.0: Ask ACT reads the "Needs attention" list from the page data the portal really builds.

Field report: every "What should I check first for ...?" question was answered with
"SA-ASK-14: Nothing was checked - no cause read is available yet." The reader looked for a
"glance" wrapper that ops_model.build_ops_model() never writes. These tests use the real
builder, never a hand-made doc shape. Placeholders only.
"""
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
for _p in (str(REPO / "roles" / "site_portal_stack" / "files"), str(REPO / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ask_vmware  # noqa: E402
import ops_model  # noqa: E402
import test_ops_glance_1890 as glance_fixture  # noqa: E402


def cause_query(where=()):
    chk = ask_vmware.validate_query({
        "object": "cause", "where": list(where),
        "columns": ["pri", "title", "center", "hits", "next_step"],
        "sort": [{"field": "pri", "desc": False}],
    })
    assert not chk["problems"], chk["problems"]
    return chk["query"]


class CauseListFromRealPageData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = glance_fixture.rich()
        cls.info = ask_vmware.netapp_records_from_ops(cls.doc)

    def test_real_doc_has_problems_and_ask_sees_all_of_them(self):
        self.assertGreater(len(self.doc["causes"]), 3)
        self.assertTrue(self.info["available"]["cause"])
        self.assertEqual(len(self.info["records"]["cause"]), len(self.doc["causes"]))

    def test_rows_carry_the_page_text(self):
        by_title = {r["title"]: r for r in self.info["records"]["cause"]}
        for c in self.doc["causes"]:
            row = by_title[c["title"]]
            self.assertEqual(row["pri"], c["pri"])
            self.assertEqual(row["object"], c["obj_name"])
            self.assertEqual(row["next_step"], c["next"])
            self.assertEqual(row["_ask_key"], c["ask_key"])
            self.assertTrue(row["center"])

    def test_needs_attention_question_returns_rows(self):
        res = ask_vmware.run_query(self.info["records"], cause_query())
        self.assertEqual(res["total"], len(self.doc["causes"]))

    def test_check_first_for_one_object_then_another(self):
        names = [c["obj_name"] for c in self.doc["causes"] if c.get("obj_name")]
        first, second = names[0], next(n for n in names if n != names[0])
        for name in (first, second, first):
            res = ask_vmware.run_query(self.info["records"], cause_query(
                [{"field": "object", "op": "contains", "value": name}]))
            self.assertGreaterEqual(res["total"], 1, name)
            hits = [r for r in self.info["records"]["cause"] if name.lower() in r["object"].lower()]
            self.assertEqual(res["total"], len(hits), name)
            self.assertEqual(len(res["rows"]), len(hits), name)

    def test_page_with_no_problems_is_read_not_missing(self):
        doc = ops_model.build_ops_model({"sources": {}}, opts=glance_fixture.OPTS, now=glance_fixture.NOW)
        info = ask_vmware.netapp_records_from_ops(doc)
        self.assertIsInstance(doc["causes"], list)
        self.assertTrue(info["available"]["cause"])

    def test_no_page_data_stays_not_read(self):
        for doc in (None, {}, {"netapp": {}}):
            self.assertFalse(ask_vmware.netapp_records_from_ops(doc)["available"]["cause"])

    def test_without_the_operations_right_nothing_is_read(self):
        info = ask_vmware.netapp_records_from_ops(self.doc, allowed_pages={"snapmirror"})
        self.assertFalse(info["available"]["cause"])
        self.assertEqual(info["records"]["cause"], [])

    def test_causes_that_are_not_a_list_are_no_read(self):
        for bad in (True, 1, "bad", {"a": 1}, None):
            with self.subTest(bad=bad):
                info = ask_vmware.netapp_records_from_ops({"causes": bad})
                self.assertFalse(info["available"]["cause"])
                self.assertEqual(info["records"]["cause"], [])
        self.assertTrue(ask_vmware.netapp_records_from_ops({"causes": []})["available"]["cause"])

    def test_a_list_of_broken_rows_is_not_read(self):
        for bad in ([None], ["bad"], [None, 7]):
            with self.subTest(bad=bad):
                info = ask_vmware.netapp_records_from_ops({"causes": bad})
                self.assertFalse(info["available"]["cause"])
                self.assertEqual(info["records"]["cause"], [])
        info = ask_vmware.netapp_records_from_ops({"causes": [None, self.doc["causes"][0]]})
        self.assertTrue(info["available"]["cause"])
        self.assertEqual(len(info["records"]["cause"]), 1)

    def test_wrapped_shape_still_read(self):
        info = ask_vmware.netapp_records_from_ops({"glance": {"causes": self.doc["causes"][:2]}})
        self.assertTrue(info["available"]["cause"])
        self.assertEqual(len(info["records"]["cause"]), 2)


class NeedsAttentionThroughThePortal(unittest.TestCase):
    """The stored question, asked over HTTP, with the doc the real builder returns."""

    def test_stored_question_answers_with_rows_not_sa_ask_14(self):
        import json
        from unittest import mock
        import ask_act
        import test_portal_act_chat as chat_fixture
        sp = chat_fixture.sp
        cn = "OPSONLY.TEST.1000000010"
        real_doc = glance_fixture.rich()
        t = chat_fixture.TestPortalActChatHTTP("test_opener_on_pages_and_scope_switch_on_reports")
        t.setUp()
        try:
            orig = t.cfg.page_allowed
            t.cfg.netapp = True
            t.cfg.report_db = True
            t.cfg.page_enforced = lambda k: k in ("ops", "snapmirror", "snapshots")
            t.cfg.page_allowed = lambda who, key, level="View": key == "ops" if who == cn else orig(who, key, level)
            t.cfg.ask_act = ask_act.Config({})
            with mock.patch.object(sp.ops_model, "build_ops_model", return_value=real_doc):
                code, out, _ = t.req("/api/ask-act/vmware", cn=cn,
                                     body={"action": "suggestion", "suggestion_id": "needs-attention"})
            self.assertEqual(code, 200, out)
            doc = json.loads(out)
            self.assertNotIn("SA-ASK-14", out)
            self.assertEqual(doc["total"], len(real_doc["causes"]))
            self.assertTrue(doc["rows"])
        finally:
            t.tearDown()


if __name__ == "__main__":
    unittest.main()
