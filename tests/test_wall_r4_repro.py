#!/usr/bin/env python3
"""Round-4 counterexamples. Run with python3 tests/test_wall_r4_repro.py -v."""

# DROPPED / REWRITTEN
# Journal (P1.1, P1.2, P2.1 x5): the per-account back-off journal is gone (1.130.0 stop on refusal); each case is rewritten
# to the new rules in tests/test_wall_stop_on_refusal.py (Lifecycle, Refusals, Ambiguous, Journal, Shutdown).
# P1.4 (both report caps): a capped report by itself must never mark a wall check run.
# P2.2 (URL and addressless rows): even unmatchable DB rows must leave live lights alone.
# P2.2 (path before the first poll): DB numbers are allowed as neutral path information.
# P2.3 (DB row labelled Healthy): the wall must ignore that classification altogether.
# P2.4 (cached DB after failed refresh): test the resulting Storage lamp, regardless of cache policy.
# P2.5/8 (failed/empty DB checks, absent datastore measurement): only live evidence can light a card.
# P3.12 (fresh tracker per fuzz case): render open -> last_known -> cleared from one tracker.
# P3.12 (animation frames): the review identified a browser timing coverage gap, with no
# failing frame to reproduce. The scanner test below provides deterministic CSS positive controls.
# The grow guards, grey cluster average and already-rejected partial replies were passing checks in the review.
# P3.12 scanner (pseudo-elements, gradients, tooltip, right/bottom borders): SKIPPED - stage 2 by the coordinator's bar
# for round 5 (fuzz polish is not a blocker); kept so stage 2 starts from a failing test.

import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
FILES = ROOT / "roles/site_portal_stack/files"
sys.path[:0] = [str(p) for p in (TESTS, FILES, ROOT / "plugins/module_utils", ROOT / "plugins/filter")]

import test_netapp_live as db_fixture
from test_ontap_expand import volume_module
from test_wall import NOW, demo
from test_wall_live import Clock
import netapp_live
import ontap_expand_filters as survey
import ontap_live_filters as report
import site_ontap_expand as expand
import site_portal
import wall_live as live
import wall_model as wall

ARRAY = "array.corp.example.mil"
OTHER = "array2.corp.example.mil"
VC = "vc.corp.example.mil"
HOST = "host.corp.example.mil"
WINDOW = 900


def ontap_snap(**rows):
    return dict({"cluster": "SITEA", "nodes": [], "aggrs": [], "volumes": [],
                 "luns": [], "snapmirror": []}, **rows)


def source(kind, name, snap, now=NOW):
    return {kind + ":" + name: {"kind": kind, "name": name, "snap": snap,
                                "at": now if snap is not None else None,
                                "state": "ok" if snap is not None else "never"}}


def model(sources=None, db=None, tracker=None, now=NOW):
    return wall.build({"sources": sources or {}}, db, now if db else None, {}, tracker, now)


def area(answer, name):
    return next(a for a in answer["areas"] if a["id"] == name)


def db_run(address=ARRAY):
    return {"run": {"clusters": [{"address": address, "name": "SITEA"}]},
            "parts": {"snapmirror": {"rows": []}, "nodes": {"rows": []}}}


def relationship(**changes):
    return dict({"src": "SITEA:vol1", "dst": "SITEA:vol2", "healthy": False,
                 "state": "snapmirrored", "lag_s": 60}, **changes)


def host(state):
    return demo.host(HOST, "SITEA", 20, 30, [], [], state=state)


def reader(address=ARRAY, user="reader"):
    # All transport is replaced before polling, including unexpected GETs.
    s = live.OntapSource(address, user, "example", verify=False)
    s._get = Mock(side_effect=AssertionError("unexpected GET in fixture"))
    s._read = Mock(return_value=({"name": "SITEA"}, [], {k: [] for k, *_ in live.ONTAP_GETS}, {}))
    return s




class Storage(unittest.TestCase):
    def check_cap(self, part, limit, make_row, filter_rows, ran):
        clusters = []
        for addr, count in ((ARRAY, limit), (OTHER, 1)):
            records = [make_row(i) for i in range(count)]
            clusters.append({"address": addr, "_name": addr, "data": {part: {"records": records}}})
        db = db_run()
        db["run"]["clusters"].append({"address": OTHER, "name": OTHER})
        body = filter_rows(clusters, {})
        # Preserve the historical report shape even if a future writer lifts its row cap.
        db["parts"][part] = dict(body, rows=body["rows"][:limit])
        answer = model(db=db)
        self.assertFalse(answer["storage"]["ran"][ran], "a report is never a live check")
        self.assertFalse(area(answer, "storage")["on"])
        self.assertFalse(answer["conds"])

    def test_p1_4_capped_snapmirror_report(self):
        self.check_cap("snapmirror", 50, lambda i: {"healthy": False, "destination": {"path": f"SITEA:v{i}"}},
                       report._snapmirror, "sm")

    def test_p1_4_capped_node_report(self):
        self.check_cap("nodes", 200, lambda i: {"name": f"SITEA-{i}", "state": "down"},
                       report._nodes, "nodes")

    def test_p2_2_url_alias_cannot_add_db_aggregate(self):
        url = f"https://{ARRAY}:443"
        db = db_run(url)
        db["aggrs"] = [{"addr": url, "c": "SITEA", "a": "aggr1", "size": 100, "pct": 99}]
        live_source, = live.sources_from_config({"ontap": {"clusters": [url], "user": "reader", "password": "example"}})
        sources = source("ontap", live_source.name, ontap_snap())
        before, after = model(sources), model(sources, db)
        self.assertEqual(after["storage"]["aggr"], before["storage"]["aggr"])
        self.assertEqual(area(after, "storage")["feeds"], area(before, "storage")["feeds"])
        self.assertEqual(after["conds"], before["conds"])

    def test_p2_2_addressless_db_health_is_neutral(self):
        db = db_run()
        db["run"]["clusters"].append({"address": OTHER, "name": "SITEA"})
        db["parts"]["nodes"]["rows"] = [{"cluster": "SITEA", "node": "SITEA-01", "state": "down"}]
        sources = source("ontap", ARRAY, ontap_snap())
        before, after = model(sources), model(sources, db)
        self.assertEqual((after["storage"]["nodes"], after["conds"], area(after, "storage")["complete"]),
                         (before["storage"]["nodes"], before["conds"], area(before, "storage")["complete"]))

    def test_p2_3_unknown_db_snapmirror_is_no_wall_check(self):
        db = db_run()
        db["parts"]["snapmirror"] = report._snapmirror(
            [{"address": ARRAY, "_name": "SITEA", "data": {"snapmirror": {"records": [{}]}}}], {})
        storage = model(db=db)["storage"]
        self.assertEqual((storage["ran"]["sm"], storage["smRel"]), (False, 0))

    def test_p2_4_failed_db_refresh_cannot_enable_storage(self):
        db = db_run()
        db["run"]["read_at"] = datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc).isoformat()
        cache = SimpleNamespace(model=db, stale="DB refresh failed", lock=threading.Lock())
        portal = SimpleNamespace(nal=cache, collector=None, lock=threading.Lock(), tracker=wall.Tracker(),
                                 cfg=SimpleNamespace(report_db=True, wall_opts={}, wall_enclave="", wall_title=""))
        portal.netapp = lambda: site_portal.WallLive.netapp(portal)
        answer = site_portal.WallLive.model(portal, now=NOW)
        self.assertFalse(area(answer, "storage")["on"])

    def test_p2_5_failed_report_health_cannot_enable_storage(self):
        db = db_run()
        db["parts"]["snapmirror"]["errors"] = [ARRAY + ": not read"]
        answer = model(db=db)
        self.assertFalse(area(answer, "storage")["on"])
        self.assertFalse(any(answer["storage"]["ran"].values()))

    def test_p2_5_no_live_cluster_with_healthy_vcenter(self):
        answer = model(source("vcenter", VC, {"hosts": [host("connected")]}), db_run())
        self.assertTrue(area(answer, "vmware")["on"])
        self.assertFalse(area(answer, "storage")["on"])

    def test_p2_5_empty_report_parts_are_not_checks(self):
        db = db_run()
        db["parts"] = {"nodes": {}, "snapmirror": {}}
        self.assertEqual(model(db=db)["storage"]["ran"], {"sm": False, "nodes": False})

    def test_p2_5_db_datastore_never_adds_storage_conditions(self):
        db = db_run()
        db["volumes"] = [{"ds": "DS-SITEA", "src": "datastore used", "pct": 99, "free": 1, "size": 100}]
        answer = model(db=db)
        self.assertFalse(answer["conds"])
        self.assertFalse(answer["storage"]["ds"])

    def test_p1_3_db_run_cannot_clear_live_alert(self):
        t = wall.Tracker()
        sources = source("ontap", ARRAY, ontap_snap(snapmirror=[relationship()]))
        first, = model(sources, tracker=t)["conds"]
        # Keep the source present and fresh. Only the DB claims to have read this relationship.
        sources = source("ontap", ARRAY, ontap_snap(), NOW + 60)
        db = db_run(OTHER)
        db["parts"]["snapmirror"]["rows"].append({"dst": "SITEA:vol2", "addr": OTHER, "st": "ok"})
        second, = model(sources, db, t, NOW + 60)["conds"]
        self.assertEqual((second["id"], second["end"], second.get("last_known")), (first["id"], None, True))


class Impossible(unittest.TestCase):
    def test_r5_14_impossible_values_are_unknown_and_never_clear(self):
        t = wall.Tracker()
        snap = lambda used: ontap_snap(aggrs=[{"name": "aggr1", "node": "n", "size": 100, "used": used}])   # noqa: E731
        first = model(source("ontap", ARRAY, snap(99)), tracker=t)
        cid = [c["id"] for c in first["conds"] if c["kind"].startswith("aggr")][0]
        for bad in (-1, 101):
            m = model(source("ontap", ARRAY, snap(bad), NOW + 60), tracker=t, now=NOW + 60)
            self.assertIsNone(m["storage"]["aggr"][0]["v"])
            self.assertEqual([c.get("end") for c in m["conds"] if c["id"] == cid], [None])
        ds = live.shape([("Datastore", "ds-1", {"name": "DS", "summary.capacity": "100", "summary.freeSpace": "150", "summary.accessible": "true"})])
        d = model(source("vcenter", VC, ds))["vmware"]["datastores"][0]
        self.assertIsNone(d["v"])
        self.assertIsNone(live._pct(-5, 100))


class Observations(unittest.TestCase):
    def test_p1_3_missing_host_stays_open_until_seen_connected(self):
        t = wall.Tracker()
        def read(hosts, now):
            return model(source("vcenter", VC, {"hosts": hosts}, now), tracker=t, now=now)
        first, = read([host("disconnected")], NOW)["conds"]
        absent, = read([dict(host("connected"), name="other.corp.example.mil")], NOW + 30)["conds"]
        recovered, = read([host("connected")], NOW + 60)["conds"]
        self.assertEqual((absent["id"], absent["start"], absent["end"], absent.get("last_known")),
                         (first["id"], first["start"], None, True))
        self.assertEqual((recovered["id"], recovered["end"]), (first["id"], NOW + 60))

    def test_p2_3_error_key_invalidates_collection(self):
        for key, value in (("error", {"message": "partial"}), ("error", None), ("errors", []),
                           ("errors", [{"message": "partial"}])):
            with self.subTest(key=key, value=value):
                s = reader()
                s._get = Mock(return_value={"records": [], key: value})
                with self.assertRaises((live.CollectionFailed, RuntimeError)):   # 1.130.0: an odd answer stops the poll
                    s.records("/api/snapmirror/relationships", "state")

    def test_p2_3_next_without_href_at_page_limit(self):
        s = reader()
        with patch.object(live, "ONTAP_MAX_PAGES", 2):
            s._get = Mock(side_effect=[{"records": [], "_links": {"next": {"href": "/page2"}}},
                                       {"records": [], "_links": {"next": {}}}])
            with self.assertRaises(live.CollectionFailed):
                s.records("/api/cluster/nodes", "state")

    def test_p2_3_partial_snapmirror_never_clears(self):
        for changes in ({"healthy": None}, {"state": None, "healthy": True},
                        {"state": "unexpected", "healthy": True}):
            with self.subTest(changes=changes):
                t = wall.Tracker()
                def read(row, now):
                    src = source("ontap", ARRAY, ontap_snap(snapmirror=[row]), now)
                    return model(src, tracker=t, now=now)
                first, = read(relationship(), NOW)["conds"]
                second = read(relationship(**changes), NOW + 30)
                alert, = second["conds"]
                self.assertEqual((alert["id"], alert["end"], alert.get("last_known"),
                                  area(second, "storage")["complete"]),
                                 (first["id"], None, True, False))
                recovered, = read(relationship(healthy=True), NOW + 60)["conds"]
                self.assertEqual(recovered["end"], NOW + 60)

    def test_p2_3_offline_lun_without_container_state(self):
        s = reader()
        s._read.return_value[2]["luns"] = [{"name": "/vol/vol1/lun1", "status": {"state": "offline"}}]
        snap = s.poll()
        self.assertEqual(snap["luns"][0]["state"], "offline")
        self.assertIn("voloff", [c["kind"] for c in model(source("ontap", ARRAY, snap))["conds"]])

    def test_p2_3_unrecognized_volume_or_lun_state_is_unknown(self):
        for key, row in (("volumes", {"name": "vol1"}), ("luns", {"path": "/vol/vol1/lun1"})):
            with self.subTest(collection=key):
                snap = ontap_snap(**{key: [dict(row, state="unrecognized", svm="SITEA")]})
                answer = model(source("ontap", ARRAY, snap))
                self.assertFalse(area(answer, "storage")["complete"])
                self.assertFalse(answer["conds"])

    def test_p2_7_unknown_maintenance_is_not_connected_and_ok(self):
        for value in (None, "unreadable"):
            with self.subTest(maintenance=value):
                props = {"runtime.connectionState": "connected", "summary.hardware.cpuMhz": 1000,
                         "summary.hardware.numCpuCores": 2, "summary.hardware.memorySize": 1024**3,
                         "summary.quickStats.overallCpuUsage": 400, "summary.quickStats.overallMemoryUsage": 200}
                if value is not None:
                    props["runtime.inMaintenanceMode"] = value
                answer = model(source("vcenter", VC, live.shape([("HostSystem", HOST, props)])))
                row, = answer["vmware"]["hosts"]
                self.assertEqual((row["st"], area(answer, "vmware")["complete"]), ("stale", False))

    def test_p2_7_missing_vm_power_is_unknown(self):
        for power in (None, "unrecognized"):
            with self.subTest(power=power):
                vm = {"name": "SITEA-vm", "heartbeat": "green", "cpu_pct": 5, "mem_pct": 10}
                if power is not None:
                    vm["power"] = power
                self.assertFalse(area(model(source("vcenter", VC, {"vms": [vm]})), "vmware")["complete"])

    def test_p2_7_gray_heartbeat_is_not_recovery(self):
        t = wall.Tracker()
        vm = {"name": "SITEA-vm", "template": False, "tools_seen": True, "power": "poweredOn", "cpu_pct": 20, "mem_pct": 30}
        def read(color, now):
            return model(source("vcenter", VC, {"vms": [dict(vm, heartbeat=color)]}, now), tracker=t, now=now)
        first, = read("red", NOW)["conds"]
        second = read("gray", NOW + 30)
        alert, = second["conds"]
        self.assertEqual((alert["id"], alert["end"], alert.get("last_known"), area(second, "vmware")["complete"]),
                         (first["id"], None, True, False))
        recovered, = read("green", NOW + 60)["conds"]
        self.assertEqual(recovered["end"], NOW + 60)

    def test_p2_7_missing_soap_accessibility_is_unknown(self):
        snap = live.shape([("Datastore", "DS-SITEA", {"summary.capacity": 100, "summary.freeSpace": 80})])
        answer = model(source("vcenter", VC, snap))
        row, = answer["vmware"]["datastores"]
        self.assertEqual((snap["datastores"][0]["accessible"], row["accessible"],
                          area(answer, "vmware")["complete"], answer["conds"]), (None, None, False, []))


def choice(**fields):
    return dict({"address": ARRAY, "cluster": "SITEA", "volume": "vol1", "svm": "svm1",
                 "size": 100 * expand.GB, "used": 0, "lun": "", "aggr": "aggr1"}, **fields)


class Capacity(unittest.TestCase):
    def assert_unknown_first(self, item):
        known = choice(volume="known", used=80 * expand.GB)
        choices = survey.ontap_expand_choices([known, item])["choices"]
        shown = [expand.choice_shown(text) for text in choices]
        self.assertIn("use unknown", shown[0], shown)
        self.assertIn(item["volume"], shown[0])
        self.assertNotIn("% free", shown[0])
        if item.get("lun") and not item.get("lun_size"):
            self.assertNotIn(expand.human(item["size"]), shown[0], "the volume size is not the LUN size")

    def test_p2_6_lun_missing_size_sorts_as_least_free(self):
        for fields in ({"lun_used": 0}, {"lun_size": 0}, {"lun_size": 10 * expand.GB}):
            with self.subTest(fields=fields):
                self.assert_unknown_first(choice(lun="/vol/vol1/lun1", **fields))

    def test_p2_6_volume_missing_use_sorts_as_least_free(self):
        self.assert_unknown_first(choice(used=None))

    def test_r5_23_volume_size_missing_use_known(self):
        """Codex r5 #23: used 10, no size - "size unknown, use unknown", never "100% free"; sorted as the least free"""
        self.assert_unknown_first(choice(used=10, size=0))
        shown = expand.choice_shown(expand.choice_text(choice(used=10, size=0)))
        self.assertIn("size unknown, use unknown", shown)

    def test_p2_6_volume_list_preserves_missing_use(self):
        v = volume_module().vol_in({"name": "vol1", "space": {"size": 100 * expand.GB}})
        self.assertIsNone(v["used"])

    def test_p2_6_unknown_volume_use_survives_db_round_trip(self):
        db = db_fixture.Lite()
        self.addCleanup(db.db.close)
        payload = report.ontap_live_payload({"list": {"choices": [choice(used=None)], "aggregates": [],
                                                       "clusters": [{"address": ARRAY, "name": "SITEA"}]}})
        stamp = datetime.datetime(2026, 11, 25)
        rid = db_fixture.ldb.write(db, stamp, 1, 1, payload)[0]
        db_fixture.ldb.rate_all(db, stamp, rid)
        row, = netapp_live.Database(lambda: db, mark="?").read()["volumes"]
        self.assertEqual((row["used"], row["free"], row["pct"], row["st"]), (None, None, None, "unknown"))

    def test_p2_6_list_never_reports_unmeasured_aggregate_free(self):
        volume = {"name": "vol1", "svm": {"name": "svm1"}, "state": "online",
                  "aggregates": [{"name": "aggr1"}], "space": {"size": 100, "used": 10}}
        reads = {"/api/storage/volumes": [volume, dict(volume, name="vol2", type="dp")],
                 "/api/storage/aggregates": [{"name": "aggr1", "space": {"block_storage": {"size": 1000}}}],
                 "/api/storage/luns": [], "/api/network/ip/interfaces": []}
        client = Mock(address=ARRAY)
        client.call.return_value = {"name": "SITEA"}
        client.records.side_effect = lambda path, *args, **kw: reads[path]
        _, offered, excluded, _ = volume_module().list_cluster(client, {"exclude": []})
        self.assertEqual([r["aggr_free"] for r in offered + excluded], [None, None])



if __name__ == "__main__":
    unittest.main()
