#!/usr/bin/env python3
"""1.199.0 · shared Hide and Ignore, through the handler and the merged model."""
import contextlib
import datetime
import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

import test_ops_pins_1940 as pins
import ops_hide as hx
import ops_model
import portal_access
import to_fix
import wall_model

OPERATOR1, OPERATOR2 = "OPERATOR1", "OPERATOR2"
FORM = dict(mode="hide", reason="test", note="", crit="stay", until="")
RULE = dict(scope="prefix", what="vol", value="vol_")
URL = "/api/ops/hide"
VOL = "SITEA:svm_a:vol_1"
REF = dict(kind="vol", id=VOL)
NOW = datetime.datetime(2026, 12, 28, 12, tzinfo=hx.BERLIN).timestamp()


def view(now=NOW):
    vols = [dict(name="vol_%d" % i, svm="svm_a", size=100, used=pct, state="online",
                 aggr="a", aggrs=["a", "b"]) for i, pct in enumerate((88, 89), 1)]
    snap = dict(cluster="SITEA", aggrs=[dict(name=n, size=100, used=40) for n in "ab"],
                volumes=vols, luns=[], nodes=[], snapmirror=[])
    return dict(sources={"ontap:SITEA": dict(kind="ontap", name="SITEA", at=now, state="ok", snap=snap)})


def build(store, source, db=None, pinned=()):
    result = hx.Resolution(store.read(), pinned)
    result.for_write = True
    doc = ops_model.build_ops_model(source, nal_shown=db, now=NOW, hide=result, opts={"site_pattern": "(SITEA)"})
    store.observe(result)
    doc["hx"] = result.header()
    return doc, result


class Store(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = NOW
        self.store = hx.HideStore(tmp.name, log=Mock(), now_fn=lambda: self.now)
        self.path = Path(self.store.path)
        self.view = view()
        self.snap = self.view["sources"]["ontap:SITEA"]["snap"]

    def change(self, op="set", actor=OPERATOR1, db=None, **values):
        _, ctx = build(self.store, self.view, db)
        body = dict(FORM, op=op, revision=ctx.doc["revision"])
        if op == "set":
            body.update(items=[REF])
        body.update(values)
        return self.store.change(actor, body, ctx.inventory, problems=ctx.problems)

    def test_strict_reload_failure_and_restart(self):
        self.change(by=OPERATOR2, name="spoof", site="spoof", reason="other", note="  SITEA  ")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.log.add.call_args.args[0]["event"], "ops_hide_changed")
        fresh = hx.HideStore(self.path.parent, now_fn=lambda: self.now)
        row = fresh.read()["entries"][0]
        self.assertEqual((row["by"], row["name"], row["note"]), (OPERATOR1, "vol_1", "SITEA"))
        raw = self.path.read_text()
        for bad in ("{", '{"schema":2,' + raw[1:], raw.replace('"schema":1', '"schema":true'),
                    raw.replace('"mode":"hide"', '"mode":"bad"'), "x" * (hx.MAX_BYTES + 1)):
            self.path.write_text(bad)
            self.assertIn("SA-HIDE-07", fresh.read()["error"])
            self.assertEqual(build(fresh, self.view)[0]["summary"]["volumes"], 2)
            with self.assertRaisesRegex(hx.HideError, "SA-HIDE-07"):
                fresh.change(OPERATOR1, {}, {})
            self.assertEqual(self.path.read_text(), bad)
        self.path.unlink()
        self.path.symlink_to(self.path.parent / "missing")
        self.assertIn("SA-HIDE-07", fresh.read()["error"])
        self.assertTrue(self.path.is_symlink())

    def test_concurrent_save_undo_and_write_error(self):
        _, ctx = build(self.store, self.view)
        body = dict(FORM, op="set", revision=0, items=[REF])
        barrier = threading.Barrier(2)

        def save():
            barrier.wait()
            try:
                return self.store.change(OPERATOR1, body, ctx.inventory)
            except hx.HideError as err:
                return err.status

        with ThreadPoolExecutor(2) as pool:
            result = [pool.submit(save) for _ in range(2)]
        answers = [r.result() for r in result]
        self.assertEqual(answers.count(409), 1)
        token = next(r["undo_id"] for r in answers if isinstance(r, dict))
        with self.assertRaisesRegex(hx.HideError, "SA-HIDE-09"):
            self.change("restore", actor=OPERATOR2, undo_id=token)
        raw = self.path.read_bytes()
        with patch.object(hx.os, "replace", side_effect=OSError()):
            with self.assertRaisesRegex(hx.HideError, "SA-HIDE-08"):
                self.change(mode="ignore")
        self.assertEqual(self.path.read_bytes(), raw)
        self.now += 60
        with self.assertRaisesRegex(hx.HideError, "SA-HIDE-09"):
            self.change("restore", undo_id=token)
        token = self.change(mode="ignore")["undo_id"]
        self.change(actor=OPERATOR2)
        with self.assertRaisesRegex(hx.HideError, "SA-HIDE-09"):
            self.change("restore", undo_id=token)

    def test_end_of_included_day_across_clock_changes(self):
        for day in ("2027-03-28", "2027-10-31"):
            midnight = datetime.datetime.fromisoformat(day).replace(tzinfo=hx.BERLIN)
            self.now = midnight.timestamp()
            self.change(until=day)
            self.now = (midnight + datetime.timedelta(days=1)).timestamp() - 1
            self.assertEqual(len(self.store.read()["entries"]), 1)
            self.now += 1
            saved = self.store.read()
            self.assertEqual(saved, self.store.read())
            self.assertFalse(saved["entries"])
            event = saved["history"][0]
            self.assertEqual((event["op"], event["by"], event["until"]), ("expire", "automatic", day))
            self.assertEqual(len(saved["history"]), 2)

    def test_invalid_choices_and_caps(self):
        for invalid in [dict(mode="show"), dict(reason="other"), dict(reason="other", note="x"*61),
                        dict(note="no"), dict(until="2026-03-40"), dict(until="2026-12-27"), dict(crit=1),
                        dict(revision=True), dict(items=[]), dict(items=[None]), dict(op="add_rule", scope="dsc")]:
            with self.subTest(invalid=invalid), self.assertRaisesRegex(hx.HideError, "SA-HIDE-02"):
                self.change(**invalid)
        with self.assertRaisesRegex(hx.HideError, "SA-HIDE-06"):
            self.change(items=[REF]*101)
        with patch.object(hx, "MAX_BYTES", 20), self.assertRaisesRegex(hx.HideError, "SA-HIDE-06"):
            self.change()
        self.assertFalse(self.path.exists())
        with patch.object(hx, "MAX_ITEMS", 1):
            self.change()
            with self.assertRaisesRegex(hx.HideError, "SA-HIDE-06"):
                self.change(items=[dict(kind="vol", id="SITEA:svm_a:vol_2")])
        with patch.object(hx, "MAX_RULES", 1):
            self.change("add_rule", **RULE)
            with self.assertRaisesRegex(hx.HideError, "SA-HIDE-06"):
                self.change("add_rule", **RULE)
        with patch.object(hx, "MAX_HISTORY", 2):
            self.change(mode="ignore")
            self.assertEqual([r["revision"] for r in self.store.read()["history"]], [3, 2])

    def test_warning_rollup_centers_tiles_and_all_hidden(self):
        for remaining, dropped in ((2, 0), (1, 1), (0, 2)):
            doc, ctx = build(self.store, self.view)
            live = int(bool(remaining))
            self.assertEqual(doc["counts"], dict(p1=0, p2=live, p3=0, alerts=remaining))
            self.assertEqual((doc["summary"]["volumes"], doc["alerts"]["counts"]["p2"]), (remaining, remaining))
            center = doc["center_health"][0]
            self.assertEqual((center["p2"], center["netapp"]["vol_total"]), (live, remaining))
            self.assertEqual(center["counted"], doc["counted"])
            self.assertEqual(doc["fullest"]["vol"], ("SITEA:svm_a:vol_%d" % remaining) if remaining else None)
            self.assertEqual(doc["hx"]["n"]["notCounted"], dropped)
            self.assertEqual(len(list(to_fix.ops(doc, "/", {}))), remaining)
            self.assertEqual(doc["tiles"]["split"][0]["color"], "t-amber" if remaining else "t-teal")
            if remaining:
                self.change(items=[dict(kind="vol", id=doc["fullest"]["vol"])])
        self.assertIn(" - 2 not counted (ignored or hidden)", doc["verdict"]["text"])
        self.assertFalse(doc["netapp"]["volumes"])
        self.assertEqual(len(ctx.sheet()["rows"]), 2)
        self.assertFalse(build(self.store, {})[0]["causes"])

    def test_flexgroup_overlap_exception_new_match_and_pins(self):
        ag = dict(kind="aggr", id="SITEA:b")
        self.change(items=[ag], mode="ignore")
        self.assertEqual(build(self.store, self.view)[0]["summary"]["volumes"], 2)
        self.change(items=[ag])
        doc, ctx = build(self.store, self.view, pinned=[REF])
        self.assertEqual(doc["netapp"]["volumes"][0]["id"], VOL)
        self.assertEqual(doc["hx"]["n"]["pinKept"], 1)
        self.change("except", item=REF, src=ctx.direct["aggr", "SITEA:b"]["id"])
        self.change("add_rule", mode="ignore", **RULE)
        self.change("remove", ids=[ctx.direct["aggr", "SITEA:b"]["id"]])
        self.assertFalse(self.store.read()["entries"])
        self.change("add_rule", scope="svm", what="vol", value="svm_a")
        self.snap["volumes"].append(dict(self.snap["volumes"][0], name="vol_3"))
        doc, ctx = build(self.store, self.view)
        self.assertEqual(doc["hx"]["n"]["ignored"], 3)
        self.assertEqual(ctx.preview(RULE)["overlaps"], 3)
        self.change(mode="ignore")
        doc, ctx = build(self.store, self.view, pinned=[REF])
        self.assertFalse(ctx.states["vol", VOL]["pinKept"])
        self.assertTrue(ctx.states["vol", VOL]["quiet"])

    def test_critical_transitions_and_unread_rename(self):
        self.change(crit="back")
        self.snap["volumes"][0]["used"] = 99
        doc, ctx = build(self.store, self.view)
        self.assertEqual((doc["counts"]["p1"], doc["hx"]["n"]["back"]), (1, 1))
        self.snap["volumes"][0]["used"] = 10
        src = self.view["sources"]["ontap:SITEA"]
        src["state"] = "error"
        doc, ctx = build(self.store, self.view)
        self.assertTrue(doc["verdict"]["incomplete"])
        self.assertEqual(doc["hx"]["n"]["back"], 1)
        src["state"] = "ok"
        for _ in range(2):
            doc, ctx = build(self.store, self.view)
            self.assertEqual(doc["hx"]["n"]["hidden"], 1)
        self.assertEqual([r["op"] for r in ctx.doc["history"]], ["renew", "back", "set"])
        self.snap["volumes"][0]["name"] = "vol_new"
        for state, expected in (("ok", "Not found"), ("error", "Not read")):
            src["state"] = state
            doc, ctx = build(self.store, self.view)
            self.assertEqual(doc["summary"]["volumes"], 2)
            self.assertEqual(ctx.sheet()["rows"][0]["availability"], expected)

    def test_bad_volume_state_brings_it_back_without_regrading_page(self):
        vol = self.snap["volumes"][0]
        vol.update(used=10, state="mixed")
        before, _ = build(self.store, self.view)
        plain = ops_model.build_ops_model(self.view, now=NOW, opts={"site_pattern": "(SITEA)"})
        for field in ("netapp", "counts", "alerts", "summary", "causes", "tiles", "verdict"):
            self.assertEqual(before[field], plain[field], field)
        self.assertEqual(next(v["sev"] for v in before["netapp"]["volumes"] if v["id"] == VOL), "ok")
        self.assertEqual(before["counts"]["p1"], 0)
        self.change(crit="back")
        for state in wall_model.STATE_BAD:
            vol["state"] = state
            doc, ctx = build(self.store, self.view)
            self.assertEqual((doc["hx"]["n"]["hidden"], doc["hx"]["n"]["back"]), (0, 1), state)
            wall = wall_model.build(self.view, None, None, {}, wall_model.Tracker(), NOW, quiet=ctx.quiet)
            self.assertEqual(wall["storage"]["volOffline"], 1)
            if state == "mixed":
                self.assertEqual(doc["counts"], before["counts"])
                self.assertEqual(ctx.objects["vol", VOL]["sev"], "ok")

    def test_bad_lun_state_or_container_brings_it_back(self):
        lun = dict(volume="vol_1", svm="svm_a", path="/vol/vol_1/disk", state="online")
        self.snap["luns"] = [lun]
        self.change(items=[dict(kind="lun", id=VOL+":disk")], crit="back")
        for field in ("state", "container_state"):
            for state in wall_model.STATE_BAD:
                lun.update(state="online", container_state="online")
                lun[field] = state
                doc, ctx = build(self.store, self.view)
                self.assertEqual(ctx.inventory["lun", VOL+":disk"]["sev"], "crit")
                self.assertEqual(doc["hx"]["n"]["back"], 1)

    def test_live_volume_must_be_known_before_renew(self):
        self.change(crit="back")
        vol = self.snap["volumes"][0]
        vol.update(used=10, state="offline")
        self.assertEqual(build(self.store, self.view)[0]["hx"]["n"]["back"], 1)
        del vol["state"]
        for state in (None, "unexpected"):
            if state:
                vol["state"] = state
            doc, ctx = build(self.store, self.view)
            self.assertEqual((doc["hx"]["n"]["back"], doc["hx"]["n"]["hidden"]), (1, 0))
            self.assertEqual(self.store.read()["history"][0]["op"], "back")
            if not state:
                wall = wall_model.build(self.view, None, None, {}, wall_model.Tracker(), NOW, quiet=ctx.quiet)
                self.assertIn("volume vol_1: state not read", wall["storage"]["incomplete"])
        vol["state"] = "online"
        self.assertEqual(build(self.store, self.view)[0]["hx"]["n"]["hidden"], 1)
        self.assertEqual(self.store.read()["history"][0]["op"], "renew")

    def test_db_only_volume_does_not_need_state_to_renew(self):
        self.change(crit="back")
        self.snap["volumes"][0].update(state="offline")
        self.assertEqual(build(self.store, self.view)[0]["hx"]["n"]["back"], 1)
        db = dict(run=dict(read_at="2026-12-28T12:00:00+01:00"),
                  volumes=[dict(c="SITEA", svm="svm_a", v="vol_1", pct=10)])
        self.assertEqual(build(self.store, {}, db)[0]["hx"]["n"]["hidden"], 1)

    def test_luns_mixed_sources_qtrees_and_parent_independent_faults(self):
        vol = self.snap["volumes"][0]
        vol.update(used=10)
        self.snap["luns"] = [dict(volume="vol_1", svm="svm_a", path="/vol/vol_1/q1/l", state="offline", size=2**30)]
        db = dict(run=dict(read_at="2026-12-28T12:00:00+01:00"), volumes=[
            dict(c="SITEA", svm="svm_a", v="vol_1", lun=q+"/l", state="offline", size=2**30) for q in ("q1", "q2")])
        doc, ctx = build(self.store, self.view, db)
        rows = [v for v in doc["netapp"]["volumes"] if v["id"] == VOL][0]["lun_rows"]
        self.assertEqual([l["id"] for l in rows], [VOL+":q1%2Fl", VOL+":q2%2Fl"])
        for index, row in enumerate(rows):
            self.store.change(OPERATOR1, dict(FORM, op="set", revision=index, items=[dict(kind="lun", id=row["id"])]), ctx.inventory)
            doc, ctx = build(self.store, self.view, db)
            self.assertEqual(len([a for a in doc["alerts"]["items"] if a["condition"] == "lun_state"]), 1-index)
        v = next(v for v in doc["netapp"]["volumes"] if v["id"] == VOL)
        self.assertEqual((v["hidden_luns"], v["sev"], v["lun_count"]), (2, "ok", 0))
        for fault in (dict(used=99), dict(used=10, state="offline")):
            vol.update(fault)
            doc, _ = build(self.store, self.view, db)
            self.assertEqual(doc["counts"]["p1"], 1)

    def test_lun_exception_counts_even_with_hidden_parent(self):
        self.snap["luns"] = [dict(volume="vol_1", svm="svm_a", path="/vol/vol_1/q/l", state="offline")]
        self.change()
        doc, ctx = build(self.store, self.view)
        self.assertEqual(doc["counted"]["lun"], [])
        lun_id = VOL + ":q%2Fl"
        self.change("except", item=dict(kind="lun", id=lun_id), src=ctx.states["lun", lun_id]["src"])
        doc, _ = build(self.store, self.view)
        self.assertEqual(doc["counts"]["p1"], 1)
        self.assertNotIn(VOL, doc["counted"]["vol"])
        self.assertEqual(doc["counted"]["lun"], [lun_id])
        self.assertEqual(doc["center_health"][0]["counted"]["lun"], [lun_id])

    def test_counted_lun_capacity_on_hidden_volume(self):
        self.snap["volumes"][0].update(used=10)
        lun = dict(c="SITEA", svm="svm_a", v="vol_1", lun="disk1", state="online", st="critical")
        db = dict(run=dict(read_at="2026-12-28T12:00:00+01:00"), volumes=[lun])
        before, _ = build(self.store, self.view, db)
        expected = next(a["id"] for a in before["alerts"]["items"] if a["object_id"] == VOL)
        self.change()
        doc, ctx = build(self.store, self.view, db)
        self.assertEqual(doc["counts"]["p1"], 0)
        ref = dict(kind="lun", id=VOL+":disk1")
        self.change(db=db, items=[ref], crit="back")
        doc, ctx = build(self.store, self.view, db)
        self.assertTrue(ctx.states["lun", ref["id"]]["back"])
        self.assertEqual(doc["counted"]["lun"], [ref["id"]])
        self.assertNotIn(VOL, [v["id"] for v in doc["netapp"]["volumes"]])
        self.assertEqual(doc["counts"]["p1"], 1)
        alert, = [a for a in doc["alerts"]["items"] if a["object_id"] == VOL]
        self.assertEqual((alert["id"], alert["pri"]), (expected, "P1"))
        for field in ("title", "desc"):
            self.assertIn("disk1", alert[field])
        self.assertEqual(doc["hx"]["n"]["notCounted"], 0)
        db["run"]["old"] = True
        stale, _ = build(self.store, self.view, db)
        self.assertEqual([a["condition"] for a in stale["alerts"]["items"] if a["pri"] == "P1"], ["lun_state"])
        db["run"]["old"] = False
        lun["st"] = "warning"
        self.assertEqual(build(self.store, self.view, db)[0]["counted"]["lun"], [])
        self.change("remove", db=db, ids=[ctx.direct["lun", ref["id"]]["id"]])
        self.change("except", db=db, item=ref, src=ctx.states["vol", VOL]["src"])
        self.snap["volumes"][0].update(used=99, state="offline")
        db["volumes"].append(dict(lun, lun="disk2", st="critical"))
        doc, _ = build(self.store, self.view, db)
        alert, = [a for a in doc["alerts"]["items"] if a["object_id"] == VOL]
        self.assertEqual((alert["id"], alert["pri"]), (expected, "P2"))
        self.assertIn("disk1", alert["title"])
        self.assertNotIn("disk2", alert["title"])
        self.assertNotIn("Offline", alert["title"])
        self.assertNotIn("99%", alert["title"])
        self.assertEqual(doc["hx"]["n"]["notCounted"], 0)

    def test_literal_names_multiple_clusters_and_datacenters(self):
        self.view["sources"]["ontap:2"] = dict(self.view["sources"]["ontap:SITEA"], snap=dict(self.snap, cluster="SITEA2"))
        stores = [dict(name="DS-1", datacenter=dc, accessible=False, capacity=100, free=80) for dc in ("one", "two")]
        self.view["sources"]["vcenter:1"] = dict(kind="vcenter", name="VC", at=NOW, state="ok", snap=dict(datastores=stores))
        self.change(items=[REF, dict(kind="ds", id="vc:one:DS-1")])
        doc, ctx = build(self.store, self.view)
        self.assertEqual([d["id"] for d in doc["datastores"]], ["vc:two:DS-1"])
        self.assertEqual(doc["summary"]["volumes"], 3)
        self.assertEqual(doc["hx"]["n"]["critKept"], 1)
        self.assertEqual(ctx.preview(dict(scope="svm", value="svm_a", what="vol"))["n"], 4)
        for value in ("VOL_", "vol.*", "vol_*"):
            with self.assertRaisesRegex(hx.HideError, "SA-HIDE-03"):
                ctx.preview(dict(RULE, value=value))

    def test_mixed_cause_and_expand_guard(self):
        self.snap["aggrs"][0]["used"] = 99
        doc, _ = build(self.store, self.view)
        self.assertEqual(len(doc["causes"]), 1)
        self.assertEqual(len(doc["causes"][0]["alerts"]), 3)
        self.change(items=[dict(kind="aggr", id="SITEA:a")], mode="ignore")
        doc, ctx = build(self.store, self.view)
        self.assertEqual((doc["counts"]["p1"], doc["counts"]["p2"], doc["hx"]["n"]["notCounted"]), (0, 1, 0))
        self.assertTrue(all(v["expand_blocked"] for v in doc["netapp"]["volumes"]))
        self.assertEqual(len(list(to_fix.ops(doc, "/", {}))), 2)
        self.change("add_rule", **RULE)
        doc, ctx = build(self.store, self.view)
        self.assertFalse(doc["causes"])
        self.assertEqual(doc["hx"]["n"]["notCounted"], 1)
        self.assertEqual(doc["hx"]["n"]["critKept"], 1)

    def test_lun_performance_uses_real_owner(self):
        self.snap["luns"] = [dict(volume="vol_1", svm="svm_a", path="/vol/vol_1/q/l", state="online")]
        db = dict(run=dict(read_at="2026-12-28T12:00:00+01:00"), parts=dict(perf=dict(rows=[
            dict(cluster="SITEA", svm="svm_a", vol="vol_1", lun="q/l", lat=50),
            dict(cluster="SITEA", svm="svm_a", vol="vol_1", lat=20)])))
        doc, ctx = build(self.store, self.view, db)
        lun = dict(kind="lun", id=VOL+":q%2Fl")
        self.store.change(OPERATOR1, dict(FORM, op="set", revision=0, items=[lun]), ctx.inventory)
        doc, ctx = build(self.store, self.view, db)
        self.assertEqual([r["lat"] for r in doc["netapp"]["perf"]["rows"]], [20])
        self.assertEqual([r["pri"] for r in doc["alerts"]["items"] if r["condition"] == "perf_latency"], ["P2"])
        self.assertEqual(doc["hx"]["n"]["critKept"], 1)

    def test_preview_sample_names_the_cluster_only_for_shared_names(self):
        self.assertEqual(build(self.store, self.view)[1].preview(RULE)["sample"], ["vol_1", "vol_2"])
        other = view()["sources"]["ontap:SITEA"]
        other["snap"]["cluster"] = other["name"] = "SITEB"
        other["snap"]["volumes"].pop()
        self.view["sources"]["ontap:SITEB"] = other
        sample = build(self.store, self.view)[1].preview(RULE)["sample"]
        self.assertEqual(sorted(sample), ["vol_1 (SITEA)", "vol_1 (SITEB)", "vol_2"])

    def test_pinned_hidden_aggregate_keeps_its_volumes_when_aggregates_are_not_read(self):
        snap = self.view["sources"]["ontap:SITEA"]["snap"]
        for vol in snap["volumes"]:
            vol.update(aggrs=["a"], used=10)
        snap["volumes"][0]["state"] = "offline"
        aggr = dict(kind="aggr", id="SITEA:a")
        ctx = build(self.store, self.view)[1]
        self.store.change(OPERATOR1, dict(FORM, op="set", revision=ctx.doc["revision"], items=[aggr]), ctx.inventory)
        snap["aggrs"] = None
        doc, ctx = build(self.store, self.view, pinned=[aggr])
        self.assertEqual(doc["counts"]["p1"], 1)
        self.assertFalse(ctx.states.get(("vol", VOL), {}).get("quiet"))
        doc, ctx = build(self.store, self.view)
        self.assertEqual((doc["counts"]["p1"], ctx.states["vol", VOL]["via"]), (0, "aggr"))

    def test_preview_does_not_count_a_stale_lun_as_critical(self):
        snap = self.view["sources"]["ontap:SITEA"]["snap"]
        snap["luns"] = [dict(volume="vol_1", svm="svm_a", path="/vol/vol_1/q/l", state="offline", size=2**30)]
        ctx = build(self.store, self.view)[1]
        rule = dict(scope="prefix", what="vol", value="vol_1")
        self.assertEqual((ctx.preview(rule)["luns"], ctx.preview(rule)["luns_critical"]), (1, 1))
        lun = next(obj for key, obj in ctx.inventory.items() if key[0] == "lun")
        lun["stale"] = True
        self.assertEqual((ctx.preview(rule)["luns"], ctx.preview(rule)["luns_critical"]), (1, 0))

    def test_aggregate_rule_and_pin_suspension(self):
        self.change("add_rule", scope="aggr", what="vol", value="SITEA:b", mode="ignore")
        doc, ctx = build(self.store, self.view, pinned=[REF])
        self.assertEqual((doc["hx"]["n"]["ignored"], doc["hx"]["n"]["pinKept"]), (2, 1))
        self.assertEqual(doc["counted"]["vol"], [VOL])
        doc, ctx = build(self.store, self.view)
        self.assertEqual(doc["hx"]["n"]["ignored"], 3)
        self.assertTrue(all(v["hx"]["quiet"] for v in doc["netapp"]["volumes"]))

    def test_pin_volume_suspends_rule_for_lun_until_unpin(self):
        self.snap["luns"] = [dict(volume="vol_1", svm="svm_a", path="/vol/vol_1/disk", state="offline")]
        self.change("add_rule", **RULE)
        for pinned in (False, True, False):
            doc, ctx = build(self.store, self.view, pinned=[REF] if pinned else [])
            self.assertEqual(ctx.states["vol", VOL]["pinKept"], pinned)
            self.assertEqual(doc["counts"]["p1"], int(pinned))
            self.assertEqual(("lun", VOL+":disk") in ctx.quiet, not pinned)

    def test_pin_aggregate_suspends_hide_for_volume_until_unpin(self):
        ag = dict(kind="aggr", id="SITEA:b")
        self.snap["volumes"][0]["state"] = "offline"
        self.change(items=[ag])
        for pinned in (False, True, False):
            doc, ctx = build(self.store, self.view, pinned=[ag] if pinned else [])
            self.assertEqual(ctx.states["aggr", ag["id"]]["pinKept"], pinned)
            self.assertEqual(doc["counts"]["p1"], int(pinned))
            self.assertEqual(("vol", VOL) in ctx.quiet, not pinned)
        self.change("add_rule", **RULE)
        _, ctx = build(self.store, self.view, pinned=[ag])
        self.assertEqual(ctx.states["vol", VOL]["via"], "rule")

    def test_preview_counts_only_luns_following_matching_volumes(self):
        self.snap["luns"] = [dict(volume="vol_1", svm="svm_a", path="/vol/vol_1/"+name, state=state)
                             for name, state in (("disk1", "offline"), ("disk2", "online"), ("disk3", "online"))]
        self.change(items=[dict(kind="lun", id=VOL+":disk3")])
        _, ctx = build(self.store, self.view)
        rule = dict(RULE, value="vol_1")
        preview = ctx.preview(rule)
        self.assertEqual((preview["n"], preview["luns"], preview["luns_critical"]), (1, 2, 1))
        aggr = ctx.preview(dict(scope="aggr", what="vol", value="SITEA:b"))
        self.assertEqual((aggr["n"], aggr["luns"]), (3, 2))
        self.change("add_rule", **rule)
        _, ctx = build(self.store, self.view)
        self.change("except", item=dict(kind="lun", id=VOL+":disk1"), src=ctx.states["vol", VOL]["src"])
        _, ctx = build(self.store, self.view)
        preview = ctx.preview(rule)
        self.assertEqual((preview["luns"], preview["luns_critical"]), (1, 0))
        _, ctx = build(self.store, self.view, pinned=[REF])
        self.assertEqual(ctx.preview(rule)["luns"], 0)

    def test_unlimited_rule_and_compact_sheet(self):
        self.snap["volumes"] = [dict(self.snap["volumes"][0], name="vol_%04d" % n, used=1) for n in range(5000)]
        self.change("add_rule", **RULE)
        doc, ctx = build(self.store, self.view)
        self.assertEqual(doc["hx"]["n"]["hidden"], 5000)
        sheet = ctx.sheet()
        self.assertEqual(len(sheet["rows"]), 5000)
        self.assertEqual(set(sheet["rows"][0]), {"kind", "id", "name", "site", "where", "sev", "availability", "state"})
        self.assertEqual(len(ctx.preview(RULE)["sample"]), 6)


class API(unittest.TestCase):
    http = pins.PinRightsTests.http
    _save_access = pins.PinRightsTests._save_access

    def setUp(self):
        pins.PinRightsTests.setUp(self)
        self.cfg.wall = self.cfg.operations = self.cfg.my_access = True
        self.cfg.readers = [pins.VIEWER, pins.ADMIN]
        self.cfg.wall_opts["site_pattern"] = "(SITEA)"
        self.source = view(time.time())
        self.collector = Mock()
        self.collector.view.return_value = self.source
        self.wall = SimpleNamespace(collector=self.collector, lock=threading.Lock(), viewed=lambda: None, fleet=None)
        self.portal.refresh_soon = lambda: None
        self.handler = pins.sp.make_handler(self.cfg, self.portal, Path(pins.FILES) / "static", wall=self.wall)

    def call(self, body=None, code=200, actor=pins.ADMIN, path=URL, **kw):
        status, raw, headers = self.http(path, actor, body=body, **kw)
        self.assertEqual(status, code, raw[:200])
        self.assertIn("no-store", headers)
        return json.loads(raw)

    def test_rights_view_block_expiry_and_requests(self):
        self.assertEqual(portal_access.page_role("ops", "Hide"), "page_ops_hide")
        self.assertEqual(portal_access.page_routes(URL, "POST"), [("ops", "Hide")])
        self.assertEqual(portal_access.page_routes(URL, "GET"), [("ops", "View")])
        pages = {"ops": {"Hide": {"person": [pins.ALICE], "group": []}}}
        self.assertEqual(portal_access.page_mode(self.cfg, "ops", pages), "open")
        exported = portal_access.yaml_text(dict(portal_access.empty(), portal_page_access=pages))
        self.assertEqual(portal_access.parse_import(exported, {})["portal_page_access"]["ops"]["Hide"], pages["ops"]["Hide"])
        self.assertTrue(self.cfg.page_allowed(pins.ADMIN, "ops", "Hide"))
        self.assertFalse(self.call(actor=pins.VIEWER, path="/api/ops")["me"]["can_hide"])
        self.assertEqual(self.call({}, 403, pins.VIEWER)["code"], "SA-HIDE-01")
        self.call(actor=pins.VIEWER)
        for role in ("hide", "view"):
            status, text, _ = self._save_access([dict(key="page_ops", role=role, value=True)])
            self.assertEqual(status, 303, text[:200])
            self.assertEqual(self.cfg.page_allowed(pins.ALICE, "ops", "Hide"), role == "view")
            if role == "hide":
                self.call({}, 403, pins.ALICE)
        self.assertFalse(self.cfg.page_allowed(pins.ALICE, "ops", "Pin"))
        self.call(dict(FORM, op="set", revision=0, items=[REF]), actor=pins.ALICE)
        self.call(dict(op="remove", items=[REF]), 403, pins.ALICE, "/api/ops/pins")
        pages = self.call(actor=pins.ALICE, path="/api/access")["pages"]
        self.assertEqual(next(p["levels"] for p in pages if p["label"] == "VI & NetApp"), ["View", "Hide"])
        status = self.http("/api/access-requests", pins.VIEWER, body=dict(item_kind="page", item_key="page_ops:hide",
                                                                         reason="SITEA"))[0]
        self.assertIn(status, (201, 503))
        for value in (True, False):
            self.assertEqual(self._save_access([dict(key="page_ops", role="block", value=value)])[0], 303)
            self.assertEqual(self.cfg.page_allowed(pins.ALICE, "ops", "Hide"), not value)
        self.now += 8*3600 + 1
        self.cfg.grant_store.reload()
        self.assertFalse(self.cfg.page_allowed(pins.ALICE, "ops", "Hide"))

    def test_netapp_only_ignores_saved_entries_and_rules(self):
        self.call(dict(FORM, op="set", revision=0, items=[REF]))
        self.call(dict(FORM, **RULE, op="add_rule", revision=1, mode="ignore"))
        saved = Path(self.portal.ops_hide.path).read_bytes()
        self.cfg.operations, self.cfg.netapp = False, True
        db = dict(run=dict(read_at=datetime.datetime.now(hx.BERLIN).isoformat()),
                  volumes=[dict(c="SITEA", svm="svm_a", v=name, pct=99) for name in ("vol_1", "vol_2")])
        nal = Mock(lock=threading.Condition(), model=db, reading=False, stale="", read_at=time.time())
        nal.shown_model.return_value = db
        self.handler = pins.sp.make_handler(self.cfg, self.portal, Path(pins.FILES) / "static", nal=nal)
        self.portal.ops_hide.now_fn = lambda: time.time() + 91 * 86400  # a normal read would prune history
        doc = self.call(path="/api/ops?scope=netapp")
        self.assertFalse(doc["me"]["can_hide"])
        self.assertEqual(doc["hx"]["n"]["items"], 0)
        self.assertEqual(doc["hx"]["n"]["rules"], 0)
        self.assertEqual(len(doc["counted"]["vol"]), 2)
        self.assertEqual(Path(self.portal.ops_hide.path).read_bytes(), saved)

    def test_rule_preview_edit_exception_remove_and_undo(self):
        self.assertIn("data-hide-src=", self.http("/ops")[1])
        self.assertFalse(self.call(path="/api/ops?scope=netapp")["me"]["can_hide"])
        preview = self.call(dict(RULE, op="preview", revision=0, mode="ignore", crit="back"))
        self.assertEqual((preview["n"], preview["warning"], preview["sample"]), (2, 2, ["vol_1", "vol_2"]))
        self.assertFalse(Path(self.portal.ops_hide.path).exists())
        self.assertEqual(self.collector.view.call_count, 1)
        added = self.call(dict(FORM, **RULE, op="add_rule", revision=0, by=OPERATOR2))
        self.assertEqual(added["n"]["notCounted"], 2)
        sheet = self.call()
        self.assertEqual(added["n"], sheet["n"])
        rule = sheet["rules"][0]
        self.assertEqual(rule["by"], pins.ADMIN)
        self.assertIn("SITEA", json.dumps(sheet["choices"]))
        detail = self.call(path=URL+"?"+urlencode(REF))
        self.assertEqual(detail["object"]["id"], VOL)
        self.assertTrue(detail["state"]["hidden"])
        self.call(dict(op="except", revision=1, item=REF, src=rule["id"]))
        self.assertEqual(self.call()["n"]["hidden"], 1)
        self.call(dict(FORM, op="edit", revision=2, id=rule["id"], mode="ignore"))
        event = self.call()["history"][0]
        self.assertEqual((event["previous"]["mode"], event["new"]["mode"]), ("hide", "ignore"))
        removed = self.call(dict(op="remove", revision=3, ids=[rule["id"]]))
        self.assertEqual(removed["changed"], 2)
        self.assertFalse(self.call()["entries"])
        undo = dict(op="restore", revision=4, undo_id=removed["undo_id"])
        self.call(undo)
        self.assertEqual(self.call(undo, 409)["code"], "SA-HIDE-09")
        sheet = self.call()
        self.assertEqual(sheet["n"]["ignored"], 1)
        self.assertEqual(sheet["history"][0]["op"], "restore")

    def test_http_validation_and_unpin_then_failure(self):
        body = dict(FORM, op="set", revision=0, items=[REF])
        self.call(body, 403, csrf=False)
        self.call(body, 403, origin="https://192.0.2.1")
        self.assertEqual(self.call(dict(body, note="x"*65536), 413)["code"], "SA-HIDE-06")
        self.assertEqual(self.call(dict(body, items=[dict(kind="vol", id="missing")]), 404)["code"], "SA-HIDE-03")
        self.assertEqual(self.call(dict(body, revision=False), 400)["code"], "SA-HIDE-02")
        self.assertEqual(self.call(dict(body, revision=3), 409)["revision"], 0)
        pin = dict(op="add", items=[REF])
        self.call(pin, path="/api/ops/pins")
        self.assertEqual(self.call(body, 409)["code"], "SA-HIDE-05")
        self.call(dict(pin, op="remove"), path="/api/ops/pins")
        with patch.object(self.portal.ops_hide, "_write", side_effect=OSError()):
            self.assertEqual(self.call(body, 503)["code"], "SA-HIDE-08")
        doc = self.call(path="/api/ops")
        self.assertFalse(doc["pins"])
        self.assertEqual(doc["summary"]["volumes"], 2)
        self.call(body)
        self.call(pin, path="/api/ops/pins")
        self.assertEqual(self.call()["n"]["pinKept"], 1)
        self.call(dict(pin, op="remove"), path="/api/ops/pins")
        self.assertEqual(self.call()["n"]["hidden"], 1)
        Path(self.portal.ops_hide.path).write_text("{")
        self.assertEqual(self.call(body, 503)["code"], "SA-HIDE-07")
        self.assertIn("SA-HIDE-07", self.call()["error"])

    def test_concurrent_http_saves(self):
        barrier = threading.Barrier(2)

        def save():
            barrier.wait(timeout=5)
            return self.http(URL, body=dict(FORM, op="set", revision=0, items=[REF]))

        # The request fixture also redirects stdout on each request.
        with contextlib.redirect_stdout(io.StringIO()), ThreadPoolExecutor(2) as pool:
            requests = [pool.submit(save) for _ in range(2)]
        replies = sorted(r.result() for r in requests)
        self.assertEqual([r[0] for r in replies], [200, 409])
        conflict = json.loads(replies[1][1])
        self.assertEqual((conflict["code"], conflict["revision"]), ("SA-HIDE-04", 1))
        self.assertEqual(len(self.call()["history"]), 1)

    def test_handler_created_wall_uses_the_same_store(self):
        self.snap = self.source["sources"]["ontap:SITEA"]["snap"]
        self.snap["volumes"][0]["state"] = "offline"
        wall = pins.sp.WallLive(self.cfg, self.portal.log, collector=self.collector)
        with patch.object(pins.sp, "WallLive", return_value=wall):
            self.handler = pins.sp.make_handler(self.cfg, self.portal, Path(pins.FILES) / "static")
        self.assertIs(wall.ops_hide, self.portal.ops_hide)
        self.assertEqual(wall.model()["storage"]["volOffline"], 1)
        self.call(dict(FORM, op="set", revision=0, items=[REF]))
        self.collector.view.reset_mock()
        self.assertEqual(wall.model()["storage"]["volOffline"], 0)
        self.collector.view.assert_called_once_with()

    def test_revision_invalidates_badge_and_to_fix(self):
        def count():
            return self.call(path="/api/tofix")["by"].get("ops", 0)

        self.assertEqual(count(), 2)
        self.call(dict(FORM, op="set", revision=0, items=[REF]))
        self.assertIsNone(self.portal.summary(pins.ADMIN)["tofix"])
        self.assertEqual(count(), 1)
        self.call(dict(op="add", items=[REF]), path="/api/ops/pins")
        self.assertEqual(count(), 2)


if __name__ == "__main__":
    unittest.main()
