#!/usr/bin/env python3
"""1.204.0 · Needs attention actions on the real VI & NetApp projection."""
import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_ops_glance_1890 as glance
import test_ops_hide_1990 as old
import ops_hide as hx
import ops_model
import wall_live


def cause(doc, kind, name=None):
    return next(c for c in doc["causes"] if c["kind"] == kind and (name is None or c["obj_name"] == name))


def keys(doc):
    return {c["key"] for c in doc["causes"]}


def complete_reads(view, db=None):
    # The rich sample predates several ONTAP fields and report parts.
    for src in view["sources"].values():
        if src["kind"] == "ontap":
            snap = src["snap"]
            snap.update(schedules={}, snapmirror_src=[])
            snap.setdefault("version", "9.14")
            snap.setdefault("interfaces", [])
    if db is not None:
        for field in ("clusters", "snapmirror"):
            db["parts"].setdefault(field, dict(rows=[], errors=[]))


class Attention(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = old.NOW
        self.store = hx.HideStore(tmp.name, now_fn=lambda: self.now)
        self.view, self.fleet, self.db = glance.fixture.make_rich_fixture()
        self.vc, self.vc2 = [s["snap"] for s in self.view["sources"].values() if s["kind"] == "vcenter"]
        self.na = self.view["sources"]["ontap:na-sitea-01"]["snap"]
        self.hosts = self.vc["hosts"]
        self.copies = self.na["snapmirror"]

    def read(self):
        self.ctx = hx.Resolution(self.store.read())
        self.ctx.for_write = True
        doc = ops_model.build_ops_model(self.view, fleet_snap=self.fleet, nal_shown=self.db, opts=glance.OPTS,
                                        now=glance.NOW, me={"links": glance.LINKS}, hide=self.ctx)
        self.store.observe(self.ctx)
        doc["hx"] = self.ctx.header()
        self.assertFalse(doc["hx"]["error"])
        return doc

    def change(self, op, *rows, **fields):
        body = dict(old.FORM, op=op, revision=self.ctx.doc["revision"])
        if rows:
            body["keys"] = [c["key"] for c in rows]
        body.update(fields)
        return self.store.change(old.OPERATOR1, body, self.ctx.inventory, problems=self.ctx.problems, causes=self.ctx.causes)

    def test_always_shown(self):
        self.vc["svc_health"] = "critical"
        self.vc["datastores"][0]["accessible"] = False
        next(s for s in self.view["sources"].values() if s["snap"] is self.vc2)["state"] = "error"
        aggr = self.na["aggrs"][1]["name"]
        vol = dict(name="vol_sitea_logs_01", svm="svm", aggr=aggr, size=100, used=10, state="online")
        self.na["volumes"].append(vol)
        initial = self.read()
        ref = next(v["id"] for v in initial["netapp"]["volumes"] if v["name"] == vol["name"])
        targets = [dict(kind="vol", id=ref), dict(kind="ds", id=cause(initial, "ds_inaccessible")["obj_id"]),
                   dict(kind="host", id=cause(initial, "host_down")["obj_id"])]
        shapes = [("set", dict(items=targets)), ("set", dict(items=[dict(kind="aggr", id="na-sitea-01:"+aggr)]))]
        shapes.extend(("add_rule", dict(scope=scope, what="vol", value=value)) for scope, value in
                      (("prefix", "vol_sitea_logs_"), ("svm", "svm"), ("aggr", "na-sitea-01:"+aggr)))
        for op, fields in shapes:
            vol["state"] = "online"
            self.read()
            self.change(op, **fields)
            base = self.read()
            for state in ("offline", "restricted", "error"):
                vol["state"] = state
                doc = self.read()
                for kind in ("host_down", "ds_inaccessible", "disk", "node_ha", "cluster_ha", "vc_services", "not_read"):
                    with self.subTest(fields=fields, state=state, kind=kind):
                        expected = [c["key"] for c in initial["causes"] if
                                    ("not_read" if c.get("not_read") else c["kind"]) == kind]
                        self.assertTrue(expected)
                        self.assertTrue(set(expected) <= keys(doc))
                with self.subTest(fields=fields, state=state):
                    row = cause(doc, "ds_inaccessible", vol["name"])
                    self.assertEqual(row["hide_policy"]["hide"], "never")
                    self.assertIn(row["key"], doc["tv"]["keys"])
                    self.assertEqual(doc["counts"]["p1"], base["counts"]["p1"] + 1)
                    def local(page):
                        return next(c for c in page["center_health"] if c["code"] == row["site"])
                    self.assertEqual(local(doc)["p1"], local(base)["p1"] + 1)
                    self.assertEqual(local(doc)["netapp"]["state"], "crit")
            self.change("remove", ids=list(self.ctx.sources))

    def test_all_priorities_leave_active_totals(self):
        self.na["volumes"].append(dict(name="vol_sitea_logs_01", svm="svm", size=100, used=88, state="online"))
        before = self.read()
        self.assertEqual({c["pri"] for c in before["causes"]}, {"P1", "P2", "P3"})
        self.change("ack", *before["causes"])
        doc = self.read()
        self.assertTrue(all(c.get("ack") for c in doc["causes"]))
        for counts in [doc["counts"], doc["alerts"]["counts"], doc["summary"], doc["tv"]["more"],
                       *doc["center_health"]]:
            with self.subTest(counts=counts):
                self.assertEqual([counts[k] for k in ("p1", "p2", "p3")], [0, 0, 0])
        self.assertFalse(doc["tv"]["keys"])
        self.assertNotIn(doc["verdict"]["sev"], ("warn", "crit"))
        self.assertNotIn("to plan", doc["verdict"]["text"])
        for center in doc["center_health"]:
            for family in ("vmware", "netapp"):
                self.assertNotIn(center[family]["state"], ("warn", "crit"))
        self.assertEqual(doc["counts"]["alerts"], 0)
        self.assertEqual(doc["summary"]["alerts_open"], 0)
        self.assertEqual(doc["alerts"]["counts"]["open"], 0)
        self.assertEqual(doc["alerts"]["items"], before["alerts"]["items"])

    def test_ack_broken_copy_leaves_p1_and_tv_but_keeps_copy_measurements(self):
        before = self.read()
        broken = cause(before, "snapmirror")
        self.assertEqual(broken["pri"], "P1")
        self.assertIn(broken["key"], before["tv"]["keys"])
        self.change("ack", broken)
        after = self.read()
        self.assertEqual(after["counts"]["p1"], before["counts"]["p1"] - 1)
        self.assertNotIn(broken["key"], after["tv"]["keys"])
        for doc in (before, after):
            net = next(c["netapp"] for c in doc["center_health"] if c["code"] == broken["site"])
            self.assertEqual((net["sm_broken"], net["sm_ok"], net["sm_total"]), (1, 0, 2))

    def test_quiet_copies_and_hosts(self):
        before = self.read()
        copies = [c for c in before["causes"] if c["kind"] == "snapmirror"]
        host = cause(before, "host_load")
        until = datetime.date.fromisoformat(before["hx"]["today"]) + datetime.timedelta(days=7)
        for mode in ("ignore", "hide"):
            with self.subTest(mode=mode):
                self.change("set", items=[r["hide_target"] for r in copies + [host]], until=until.isoformat(), mode=mode)
                doc = self.read()
                for page in (doc, ops_model.build_glance(doc)):
                    with self.subTest(projection=page is doc):
                        self.check_copy_totals(page, host)
                self.check_quiet_rows(doc, copies, host, mode)

    def check_copy_totals(self, page, host):
        net = next(c["netapp"] for c in page["center_health"] if c["code"] == host["site"])
        self.assertEqual([net["sm_total"], net["sm_ok"], net["sm_broken"], net["sm_lag"]], [0]*4)
        self.assertFalse(any(c["kind"] == "snapmirror" for c in page["causes"]))

    def check_quiet_rows(self, doc, copies, host, mode):
        table = doc["netapp"]["snapmirror"]
        self.assertEqual(sum(not s.get("hx", {}).get("quiet") for s in table), 1)
        for c in copies:
            oid = c["obj_id"]
            self.assertEqual(self.ctx.objects["copy", oid]["hx"], self.ctx.states["copy", oid])
            matches = [s for s in table if s["id"] == oid]
            self.assertEqual(len(matches), int(mode == "ignore"))
            if matches:
                self.assertEqual(matches[0]["hx"], self.ctx.states["copy", oid])
        hosts = [h for vc in doc["vcenters"] for cl in vc["clusters"] for h in cl["hosts"]]
        self.assertEqual(next(h for h in hosts if h["id"] == host["obj_id"])["hx"],
                         self.ctx.states["host", host["obj_id"]])

    def test_independent_volume_checks(self):
        vol = dict(name="vol_sitea_logs_01", svm="svm", state="online", size=100, used=10, snap_reserve=10, snap_used=12)
        self.na["volumes"].append(vol)
        snap = cause(self.read(), "capacity", vol["name"])
        self.change("ack", snap)
        vol["used"] = 97
        doc = self.read()
        rows = [c for c in doc["causes"] if c["obj_id"] == snap["obj_id"]]
        self.assertEqual(len(rows), 2)
        reserve, capacity = sorted(rows, key=lambda c: c["hide_target"]["kind"])
        self.assertEqual(reserve["key"], snap["key"])
        self.assertIn("ack", reserve)
        self.assertNotIn("ack", capacity)
        self.assertEqual(capacity["hide_target"]["kind"], "vol")
        self.assertEqual([self.ctx.causes[r["key"]]["baseline"]["pct"] for r in (reserve, capacity)], [120, 97])
        self.change("ack", capacity)
        vol["used"] = 99
        rows = {r["key"]: r for r in self.read()["causes"]}
        self.assertIn("ack", rows[snap["key"]])
        self.assertIn("ack_ended", rows[capacity["key"]])
        self.change("set", reserve)
        self.assertEqual(keys(self.read()), set(rows) - {snap["key"]})

    def test_two_warnings_on_one_volume(self):
        self.view = old.view(glance.NOW)
        self.fleet = self.db = None
        volumes = self.view["sources"]["ontap:SITEA"]["snap"]["volumes"]
        volumes[0].update(snap_reserve=100, snap_used=85)
        doc = self.read()
        rows = [c for c in doc["causes"] if c["obj_name"] == volumes[0]["name"]]
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["hide_target"]["kind"] for r in rows}, {"snap", "vol"})
        self.assertEqual(doc["counts"]["p2"], 2)  # one capacity rollup and one reserve
        self.assertEqual(sum(c["p2"] for c in doc["center_health"]), 2)
        self.change("ack", next(r for r in rows if r["hide_target"]["kind"] == "snap"))
        self.assertEqual(self.read()["counts"]["p2"], 1)
        volumes[0]["snap_used"] = 120
        raised = self.read()
        self.assertEqual(raised["counts"]["p1"], 1)
        self.assertEqual(raised["counts"]["p2"], 1)
        self.change("ack", next(r for r in raised["causes"] if r["pri"] == "P1"))
        self.assertEqual(self.read()["counts"]["p2"], 1)

    def test_snapshot_identity(self):
        def vm(n, count=1):
            return dict(name="app%d" % n, id="vm-%d" % n, host=self.hosts[0]["name"],
                        snapshots=dict(count=count, oldest_days=20 if count else 99))

        first, second = vm(1), vm(2, 0)
        self.vc["vms"].extend([first, second])
        a = cause(self.read(), "vm_snapshot")
        with self.subTest(zero=True):
            self.assertTrue(a["hide_target"]["id"].endswith(":vm-1"))
            self.assertIn("20 days", a["title"])
        self.change("ack", a)
        first.update(vm(1, 0))
        second.update(vm(2))
        b = cause(self.read(), "vm_snapshot")
        with self.subTest(replaced=True):
            self.assertNotEqual(a["key"], b["key"])
            self.assertNotIn("ack", b)
        first.update(vm(1))
        pair = cause(self.read(), "vm_snapshot")
        self.change("ack", pair)
        self.vc["vms"].reverse()
        self.assertIn("ack", cause(self.read(), "vm_snapshot"))
        second.update(vm(3))
        changed = cause(self.read(), "vm_snapshot")
        self.assertNotEqual(pair["key"], changed["key"])
        self.assertNotIn("ack", changed)

    def test_group_priority_and_read_state(self):
        doc = self.read()
        row = next(c for c in doc["causes"] if c.get("hide_target", {}).get("kind") == "snap")
        self.change("ack", row)
        for n in (1, 2):
            self.na["volumes"].append(dict(name="vol_sitea_logs_%d" % n, svm="svm", size=100, used=10,
                                           state="online", snap_used=85, snap_reserve=100))
        self.view["sources"]["ontap:na-sitea-02"] = dict(
            kind="ontap", name="na-sitea-02", state="ok", at=glance.NOW - 3600,
            snap=dict(cluster="na-sitea-02", volumes=self.na["volumes"][-2:]))
        after = self.read()
        groups = {}
        for c in after["causes"]:
            if c.get("group", {}).get("key", "").startswith("snap|"):
                groups.setdefault(c["group"]["key"], []).append(c)
        with self.subTest(ack=True):
            self.assertIn("ack", next(c for c in after["causes"] if c["key"] == row["key"]))
        self.assertEqual(len(groups), 3)
        for rows in groups.values():
            self.assertEqual(len({(c["pri"], bool(c.get("not_read"))) for c in rows}), 1)
            self.assertEqual(len(rows[0]["group"]["members"]), len(rows))
        self.assertEqual(after["counts"]["p1"], doc["counts"]["p1"] - 1)
        self.assertEqual(after["counts"]["p2"], doc["counts"]["p2"] + 4)

    def test_missing_reads_keep_acknowledgements(self):
        for fault in ("restart", "failed", "partial", "empty", "late", "missing field", "db outage", "db partial"):
            with self.subTest(fault=fault):
                self.view, self.fleet, self.db = glance.fixture.make_rich_fixture()
                complete_reads(self.view, self.db)
                doc = self.read()
                self.change("ack", *doc["causes"])
                saved = self.store.read()["acks"]
                if fault == "restart":
                    self.store = hx.HideStore(Path(self.store.path).parent, now_fn=lambda: self.now)
                    self.view = self.fleet = self.db = None
                elif fault == "db outage":
                    self.db = None
                elif fault == "db partial":
                    for part in self.db["parts"].values():
                        part.update(rows=[], errors=["SITEA"])
                else:
                    for src in self.view["sources"].values():
                        if fault == "failed":
                            src.update(state="error", snap={})
                        elif fault == "partial":
                            src["snap"].update(hosts=[], volumes=[], snapmirror=[], failed={"volumes": True, "hosts": True})
                        elif fault == "empty":
                            src.update(snap={})
                        elif fault == "late":
                            src["at"] -= 3600
                            src["snap"].update(hosts=[], snapmirror=[])
                        else:
                            src["snap"].pop("hosts", None)
                            src["snap"].pop("snapmirror", None)
                self.read()
                self.assertEqual(self.store.read()["acks"], saved)
            Path(self.store.path).unlink(missing_ok=True)

    def check_absent(self, row, gone=False):
        self.assertNotIn(row["key"], keys(self.read()))
        doc = self.store.read()
        self.assertEqual([a["id"] for a in doc["acks"]], [] if gone else [row["key"]])
        self.assertEqual([e["op"] for e in doc["history"]], ["gone", "ack"] if gone else ["ack"])

    def test_drift_needs_the_other_clusters(self):
        complete_reads(self.view, self.db)
        row = cause(self.read(), "drift", "na-siteb-01")
        self.change("ack", row)
        sources = self.view["sources"]
        others = [sources["ontap:na-sitea-01"], sources["ontap:na-sitec-01"]]
        saved = [s["snap"] for s in others]
        for src in others:
            src.update(state="error", snap={})
        self.check_absent(row)
        for src, snap in zip(others, saved):
            src.update(state="ok", snap=snap)
        sources["ontap:na-siteb-01"]["snap"]["version"] = self.na["version"]
        self.check_absent(row, gone=True)

    def test_live_node_needs_report_takeover(self):
        complete_reads(self.view, self.db)
        self.view["sources"]["ontap:na-siteb-01"]["snap"]["nodes"][1]["takeover"] = None
        row = cause(self.read(), "node_ha", "na-siteb-01b")
        self.change("ack", row)
        self.assertIn("db:netapp", self.store.read()["acks"][0]["sources"])
        db, self.db = self.db, None
        self.check_absent(row)
        self.db = db
        db["parts"]["nodes"]["rows"][3].update(takeover="Possible", st="ok")
        self.check_absent(row, gone=True)

    def test_live_only_volume_needs_all_clusters(self):
        self.db = None
        complete_reads(self.view)
        vol = dict(name="vol_sitea_logs_01", svm="svm", state="online", size=100, used=98)
        self.na["volumes"].append(vol)
        row = cause(self.read(), "capacity", vol["name"])
        self.change("ack", row)
        vol["used"] = 10
        other = self.view["sources"]["ontap:na-sitec-01"]
        other["state"] = "error"
        self.check_absent(row)
        other["state"] = "ok"
        self.check_absent(row, gone=True)

    def test_optional_snapmirror_source_failure(self):
        complete_reads(self.view, self.db)
        self.na.update(snapmirror_src=None, failed={"snapmirror_src": "unsupported"})
        row = cause(self.read(), "snapmirror")
        self.change("ack", row)
        self.copies.pop(0)
        self.na["failed"]["volumes"] = "read failed"
        self.check_absent(row)
        del self.na["failed"]["volumes"]
        self.check_absent(row, gone=True)

    def test_report_volume_needs_all_report_clusters(self):
        complete_reads(self.view, self.db)
        self.view, self.fleet = {}, None
        row = cause(self.read(), "capacity", "vol_arch_lun01")
        self.change("ack", row)
        self.assertEqual(self.store.read()["acks"][0]["sources"], ["db:netapp"])
        for field in ("aggrs", "volumes"):
            self.db[field] = [r for r in self.db[field] if r["c"] != "na-siteb-01"]
        self.db["run"]["not_read"] = ["na-siteb-01"]
        self.check_absent(row)
        self.db["run"]["not_read"] = []
        self.check_absent(row, gone=True)

    def test_report_without_perf_or_health_parts(self):
        health = tuple(k for k in ops_model.NETAPP_PARTS if k != "perf")
        for missing in [(k,) for k in ops_model.NETAPP_PARTS] + [health]:
            with self.subTest(missing=missing):
                self.view, self.fleet, self.db = glance.fixture.make_rich_fixture()
                complete_reads(self.view, self.db)
                parts = self.db["parts"]
                for field in missing:
                    del parts[field]
                row = cause(self.read(), "snapmirror")
                self.change("ack", row)
                self.assertIn("db:netapp", self.store.read()["acks"][0]["sources"])
                self.view["sources"]["ontap:na-sitea-01"]["snap"]["snapmirror"].pop(0)
                part = next(iter(parts.values()))
                part["errors"] = ["SITEA"]
                self.check_absent(row)
                part["errors"] = []
                self.check_absent(row, gone=True)
            Path(self.store.path).unlink(missing_ok=True)

    def test_stale_report_rows_require_a_complete_report_even_if_empty(self):
        complete_reads(self.view, self.db)
        self.db.update(aggrs=[], volumes=[])
        self.db["run"]["old"] = True
        row = cause(self.read(), "snapmirror")
        self.change("ack", row)
        self.assertIn("db:netapp", self.store.read()["acks"][0]["sources"])
        self.copies.pop(0)
        db, self.db = self.db, None
        self.check_absent(row)
        self.db = db
        for part in db["parts"].values():
            part["rows"] = []
        self.check_absent(row)
        db["run"]["old"] = False
        self.check_absent(row, gone=True)

    def test_empty_report_at_ack_does_not_require_db(self):
        complete_reads(self.view, self.db)
        self.db.update(aggrs=[], volumes=[])
        for part in self.db["parts"].values():
            part["rows"] = []
        row = cause(self.read(), "snapmirror")
        self.change("ack", row)
        self.copies.pop(0)
        self.db = None
        self.check_absent(row, gone=True)

    def test_later_stale_report_does_not_block_live_only_ack(self):
        complete_reads(self.view, self.db)
        db, self.db = self.db, None
        row = cause(self.read(), "snapmirror")
        self.change("ack", row)
        self.copies.pop(0)
        self.db = db
        db["run"]["old"] = True
        self.check_absent(row, gone=True)

    def test_host_down_recovers_with_shape_alone(self):
        a, b = [s for s in self.view["sources"].values() if s["kind"] == "vcenter"]
        host = {"name": "esx01.sitea.corp.example.mil"}
        objs = [("HostSystem", "host-1", host)]
        for state in ("ok", "error"):
            with self.subTest(other=state):
                host["runtime.connectionState"] = "notResponding"
                a["snap"] = wall_live.shape(objs)
                row = cause(self.read(), "host_down", "esx01")
                self.change("ack", row)
                host["runtime.connectionState"] = "connected"
                a["snap"] = wall_live.shape(objs)
                b["state"] = state
                self.check_absent(row, gone=True)
            Path(self.store.path).unlink(missing_ok=True)

    def test_service_recovery_needs_a_positive_total(self):
        self.vc["svc_health"] = dict(total=2, healthy=0)
        row = cause(self.read(), "vc_services")
        self.change("ack", row)
        for health in ({}, {"total": 0}, "healthy", {"total": "unknown"}):
            with self.subTest(health=health):
                self.vc["svc_health"] = health
                self.check_absent(row)
        self.vc["svc_health"] = dict(total=2, healthy=2)
        self.check_absent(row, gone=True)

    def test_vcenter_cert_and_alarm_need_only_their_own_health_field(self):
        self.vc.update(cert_days=0, vc_alarms=[dict(name="SITEA alarm", color="red")])
        doc = self.read()
        cert = cause(doc, "cert")
        alarm = next(c for c in doc["causes"] if "SITEA alarm" in c["title"])
        self.change("ack", cert, alarm)
        del self.vc["cert_days"], self.vc["vc_alarms"]
        self.read()
        self.assertEqual({a["id"] for a in self.store.read()["acks"]}, {cert["key"], alarm["key"]})
        self.vc["cert_days"] = 365
        self.read()
        self.assertEqual([a["id"] for a in self.store.read()["acks"]], [alarm["key"]])
        self.vc["vc_alarms"] = []
        self.read()
        self.assertFalse(self.store.read()["acks"])

    def test_host_cert_does_not_need_vcenter_cert(self):
        self.hosts[1]["cert_not_after"] = glance.NOW + 86400
        row = cause(self.read(), "cert", "esx02")
        self.change("ack", row)
        self.hosts[1]["cert_not_after"] = glance.NOW + 365 * 86400
        self.check_absent(row, gone=True)

    def test_unmanaged_needs_both_local_vcenter_and_fleet(self):
        row = cause(self.read(), "unmanaged")
        self.change("ack", row)
        fleet, self.fleet = self.fleet, None
        self.check_absent(row)
        self.fleet = fleet
        fleet["nodes"] = []
        vms = self.vc.pop("vms")
        self.check_absent(row)
        self.vc["vms"] = vms
        self.check_absent(row, gone=True)

    def test_host_needs_all_local_lists_but_no_other_vcenter(self):
        row = cause(self.read(), "host_load")
        self.change("ack", row)
        self.hosts[0].update(cpu_pct=10, mem_pct=10, triggered=[])
        next(s for s in self.view["sources"].values() if s["snap"] is self.vc2).update(state="error", snap={})
        for field in ("hosts", "datastores", "clusters", "vms"):
            with self.subTest(field=field):
                saved = self.vc.pop(field)
                self.check_absent(row)
                self.vc[field] = saved
        self.check_absent(row, gone=True)

    def test_copy_needs_all_clusters_and_report_parts(self):
        complete_reads(self.view, self.db)
        row = cause(self.read(), "snapmirror")
        self.change("ack", row)
        self.copies.pop(0)
        other = self.view["sources"]["ontap:na-sitec-01"]
        snap = other["snap"]
        other.update(state="error", snap={})
        self.check_absent(row)
        other.update(state="ok", snap=snap)
        other["at"] -= 300
        self.check_absent(row)
        other["at"] += 300
        del snap["snapmirror_src"]  # Optional even when the field is absent.
        for field in list(snap):
            with self.subTest(field=field):
                saved = snap.pop(field)
                self.check_absent(row)
                snap[field] = saved
        for field, part in self.db["parts"].items():
            with self.subTest(field=field):
                saved = part.pop("rows")
                self.check_absent(row)
                part["rows"] = saved
        self.check_absent(row, gone=True)

    def test_only_owner_can_confirm_clear(self):
        complete_reads(self.view, self.db)
        doc = self.read()
        host, disk = cause(doc, "host_load"), cause(doc, "disk")
        self.change("ack", host, disk)
        self.hosts[0].update(cpu_pct=10, mem_pct=10, triggered=[])
        db, self.db = self.db, None
        self.read()
        self.assertEqual([a["id"] for a in self.store.read()["acks"]], [disk["key"]])
        self.db = db
        self.db["parts"]["ems"]["rows"] = []
        for row in self.db["parts"]["disks"]["rows"]:
            row.update(st="ok", failed=0, spares=5)
        self.read()
        self.assertFalse(self.store.read()["acks"])
        self.assertEqual([e["op"] for e in self.store.read()["history"][:2]], ["gone", "gone"])

    def test_live_volume_db_lun_outage(self):
        self.view = old.view(glance.NOW)
        self.view["sources"]["ontap:SITEA"]["snap"]["volumes"][0]["used"] = 10
        lun = dict(c="SITEA", svm="svm_a", v="vol_1", lun="disk1", state="online", st="critical")
        db = self.db = dict(run=self.db["run"], volumes=[lun], aggrs=[], parts=self.db["parts"])
        complete_reads(self.view, db)
        row = cause(self.read(), "capacity", "vol_1")
        self.change("ack", row)
        self.db = None
        self.read()
        self.assertEqual([a["id"] for a in self.store.read()["acks"]], [row["key"]])
        self.db = db
        lun["st"] = "ok"
        self.read()
        self.assertFalse(self.store.read()["acks"])

    def test_group_retry_skips_held_members(self):
        self.hosts[1]["cpu_pct"] = 93
        a, b = [c for c in self.read()["causes"] if c["kind"] == "host_load"]
        self.assertEqual(a["group"]["key"], b["group"]["key"])
        request = dict(op="ack", keys=[a["key"], b["key"]], note="SITEA second", revision=self.ctx.doc["revision"])
        self.change("ack", a, note="SITEA first")
        first = self.store.read()["acks"][0]
        self.now += 10

        def retry():
            return self.store.change(old.OPERATOR2, request, self.ctx.inventory, causes=self.ctx.causes)

        with self.assertRaises(hx.HideError) as conflict:
            retry()
        self.assertEqual(conflict.exception.status, 409)
        request["revision"] = self.read()["hx"]["revision"]
        reply = retry()
        saved = self.store.read()
        self.assertEqual(saved["acks"][0], first)
        self.assertEqual((reply["changed"], reply["skipped"], reply["skipped_by"]), (1, 1, [old.OPERATOR1]))
        self.assertEqual([e["id"] for e in saved["history"]], [b["key"], a["key"]])
        self.assertEqual(saved["acks"][1]["note"], request["note"])
        request["revision"] = reply["revision"]
        again = retry()
        self.assertEqual((again["changed"], again["skipped"], again["undo_id"]), (0, 2, ""))
        self.assertEqual(again["skipped_by"], sorted([old.OPERATOR1, old.OPERATOR2]))
        self.assertEqual(self.store.read(), saved)
        self.store.change(old.OPERATOR2, dict(op="restore", revision=reply["revision"], undo_id=reply["undo_id"]),
                          self.ctx.inventory)
        self.assertEqual(self.store.read()["acks"], [first])

    def test_group_member_ack_and_undo(self):
        self.hosts[1]["cpu_pct"] = 93
        doc = self.read()
        a, b = [c for c in doc["causes"] if c["kind"] == "host_load"]
        self.change("ack", a, note="SITEA first")
        self.read()
        self.now += 60
        self.store.change(old.OPERATOR2, dict(op="ack", keys=[b["key"]], note="SITEA second",
                                              revision=self.ctx.doc["revision"]),
                          self.ctx.inventory, causes=self.ctx.causes)
        doc = self.read()
        members = cause(doc, "host_load")["group"]["members"]
        for row, who, note in ((a, old.OPERATOR1, "SITEA first"), (b, old.OPERATOR2, "SITEA second")):
            with self.subTest(who=who):
                ack = next(m for m in members if m["key"] == row["key"])["ack"]
                self.assertEqual((ack["who"], ack["note"]), (who, note))
                self.assertEqual(ack, cause(doc, "host_load", row["obj_name"])["ack"])
        self.change("unack", a)
        after = self.read()
        self.assertNotIn("ack", cause(after, "host_load", a["obj_name"]))
        self.assertEqual(cause(after, "host_load", b["obj_name"])["ack"]["who"], old.OPERATOR2)
        self.assertEqual([x["id"] for x in self.store.read()["acks"]], [b["key"]])

    def test_hide_again_after_back(self):
        ag = self.na["aggrs"][0]
        for op in ("set", "items", "edit"):
            with self.subTest(op=op):
                ag.update(size=100, used=97)
                row = cause(self.read(), "capacity", ag["name"])
                self.change("set", row, crit="back")
                ag["used"] = 99
                current = cause(self.read(), "capacity", ag["name"])
                state = self.ctx.states["aggr", current["obj_id"]]
                self.assertTrue(state["back"])
                if op == "items":
                    self.change("set", items=[current["hide_target"]], crit="back")
                elif op == "edit":
                    self.change("edit", current, id=state["src"], crit="back")
                else:
                    self.change("set", current, crit="back")
                after = self.read()
                self.assertNotIn(row["key"], keys(after))
                self.assertEqual(self.ctx.direct["aggr", row["obj_id"]]["baseline"]["pct"], 99)
                self.assertFalse(self.ctx.states["aggr", row["obj_id"]]["back"])
            self.change("remove", ids=[state["src"]])

    def test_report_volume_outage(self):
        vol = dict(c="SITEA", svm="svm", v="vol_sitea_logs_01", pct=10, state="online")
        self.view, self.fleet = {}, None
        self.db = dict(run=self.db["run"], volumes=[vol])
        self.read()
        self.change("add_rule", scope="svm", what="vol", value="svm")
        for state in ("offline", "restricted", "error"):
            with self.subTest(state=state):
                vol["state"] = state
                doc = self.read()
                self.assertEqual(doc["counts"]["p1"], 1)
                self.assertIn(cause(doc, "ds_inaccessible", vol["v"])["key"], doc["tv"]["keys"])

    def test_snapshot_identity_with_host_total(self):
        self.hosts[0]["snapshots"] = dict(count=1, oldest_days=20)
        vm = dict(name="app1", id="vm-1", host=self.hosts[0]["name"], snapshots=dict(count=1, oldest_days=20))
        self.vc["vms"].append(vm)
        row = cause(self.read(), "vm_snapshot")
        self.change("ack", row)
        vm.update(name="app2", id="vm-2")
        after = cause(self.read(), "vm_snapshot")
        self.assertNotEqual(row["key"], after["key"])
        self.assertNotIn("ack", after)

    def test_unmodified_rows(self):
        plain, doc = glance.rich(), self.read()
        for field in ("causes", "counts", "summary", "verdict", "alerts", "tiles"):
            self.assertEqual(plain[field], doc[field])
        for center, expected in zip(doc["center_health"], plain["center_health"], strict=True):
            self.assertEqual({k: center[k] for k in expected}, expected)
        for row in doc["causes"]:
            self.assertIn(row["hide_policy"]["hide"], ("yes", "never", "dated"))
            if row["hide_policy"]["hide"] == "never":
                self.assertNotIn("hide_target", row)

    def test_copy_and_broken_dates(self):
        doc = self.read()
        broken, late = [c for c in doc["causes"] if c["kind"] == "snapmirror"]
        self.assertEqual(broken["hide_policy"]["hide"], "dated")
        self.assertNotIn("like_this", broken)
        self.assertEqual(late["hide_target"], dict(kind="copy", id=late["obj_id"]))
        today = datetime.date.fromisoformat(doc["hx"]["today"])
        for until in ("", (today + datetime.timedelta(days=31)).isoformat()):
            with self.assertRaisesRegex(hx.HideError, "SA-HIDE-11"):
                self.change("set", broken, until=until)
        self.change("set", broken, until=(today + datetime.timedelta(days=30)).isoformat())
        after = self.read()
        self.assertEqual(keys(after), keys(doc) - {broken["key"]})
        with self.assertRaisesRegex(hx.HideError, "SA-HIDE-11"):
            self.change("edit", id=self.ctx.doc["entries"][0]["id"])
        self.change("set", late)
        self.assertEqual(keys(self.read()), keys(after) - {late["key"]})
        self.copies[1]["state"] = "broken_off"
        self.assertIn(late["key"], keys(self.read()))

    def test_snapshot_only_and_capacity_on_the_same_volume(self):
        v = dict(name="vol_sitea_logs_01", svm="svm", state="online", size=100, used=10, snap_reserve=10, snap_used=12)
        self.na["volumes"].append(v)
        doc = self.read()
        row = cause(doc, "capacity", v["name"])
        self.assertEqual(row["hide_target"], dict(kind="snap", id=row["obj_id"]))
        self.change("set", row)
        after = self.read()
        self.assertEqual(keys(after), keys(doc) - {row["key"]})
        self.assertIn(row["obj_id"], after["counted"]["vol"])
        self.assertEqual(after["summary"]["volumes"], doc["summary"]["volumes"])
        v["used"] = 99
        full = cause(self.read(), "capacity", v["name"])
        self.assertIn("99%", full["title"])
        self.assertEqual(full["hide_target"]["kind"], "vol")

    def test_host_load_alarms_certificate_and_unmanaged_only(self):
        self.hosts[1].update(cpu_pct=95, cert_not_after=glance.NOW + 86400, triggered=[["Host CPU usage", "red"],
                                                                                   ["Host temperature", "red"]])
        doc = self.read()
        row = cause(doc, "host_load", "esx02")
        matching = [c for c in doc["causes"] if c["obj_id"] == row["obj_id"] and c["kind"] != "other"]
        self.assertEqual({c["kind"] for c in matching}, {"cert", "unmanaged", "host_load"})
        self.change("set", row)
        after = self.read()
        self.assertEqual(keys(after), keys(doc) - {c["key"] for c in matching})
        hidden = next(h for vc in after["vcenters"] for cl in vc["clusters"] for h in cl["hosts"]
                      if h["id"] == row["obj_id"])
        self.assertTrue(hidden.pop("hx")["hidden"])
        self.assertEqual(doc["vcenters"], after["vcenters"])
        self.hosts[1]["state"] = "notResponding"
        self.assertEqual(cause(self.read(), "host_down", "esx02")["obj_id"], row["obj_id"])

    def test_vm_local_reference_and_host_snapshot(self):
        for vc in (self.vc, self.vc2):
            vc["vms"].append(dict(id="vm-42", name="app42", host=vc["hosts"][0]["name"], power="poweredOn",
                                  heartbeat="red", snapshots=dict(count=1, oldest_days=20)))
        doc = self.read()
        rows = [c for c in doc["causes"] if c.get("hide_target", {}).get("kind") == "vm"]
        self.assertEqual(len(rows), 4)
        one = rows[0]
        self.assertTrue(one["hide_target"]["id"].endswith(":vm-42"))
        self.change("set", one)
        self.assertEqual(keys(self.read()), keys(doc) - {c["key"] for c in rows if c["site"] == one["site"]})

    def test_vm_snapshot_total_keeps_other_members(self):
        for i in (1, 2):
            self.vc["vms"].append(dict(id="vm-%d" % i, name="app%d" % i, host=self.hosts[0]["name"],
                                       power="poweredOn", heartbeat="red", snapshots=dict(count=1, oldest_days=20*i)))
        doc = self.read()
        row = next(c for c in doc["causes"] if c.get("hide_target", {}).get("id", "").endswith(":vm-2"))
        self.change("set", row)
        after = self.read()
        self.assertIn("20 days", cause(after, "vm_snapshot")["title"])
        self.assertTrue(cause(after, "vm_snapshot")["hide_target"]["id"].endswith(":vm-1"))

    def test_red_row_comes_back_on_worsening(self):
        ag = self.na["aggrs"][0]
        ag.update(size=100, used=97)
        row = cause(self.read(), "capacity", ag["name"])
        self.change("set", row, crit="back")
        self.assertNotIn(row["key"], keys(self.read()))
        ag.update(used=99)
        self.assertIn(row["key"], keys(self.read()))
        self.assertEqual(self.ctx.doc["history"][0]["op"], "back")

    def test_never_rows_and_datastore_object_choice(self):
        self.vc["svc_health"] = "critical"
        self.vc["datastores"][0]["accessible"] = False
        next(s for s in self.view["sources"].values() if s["snap"] == self.vc2)["state"] = "error"
        doc = self.read()
        rows = [cause(doc, k) for k in ("host_down", "ds_inaccessible", "disk", "node_ha", "cluster_ha")]
        rows.extend([next(c for c in doc["causes"] if c["kind"] == "vc_services" and not c.get("not_read")),
                     next(c for c in doc["causes"] if c.get("not_read"))])
        for row in rows:
            self.assertEqual(row["hide_policy"]["hide"], "never")
            self.assertTrue(row["hide_policy"]["why"])
            self.assertNotIn("like_this", row)
            with self.assertRaisesRegex(hx.HideError, "SA-HIDE-10"):
                self.change("set", row)
            self.change("ack", row)
            self.assertIn("ack", next(c for c in self.read()["causes"] if c["key"] == row["key"]))
        self.change("set", items=[dict(kind="ds", id=rows[1]["obj_id"])])
        self.assertIn(rows[1]["key"], keys(self.read()))

    def test_stale_host_read_resists_existing_rule(self):
        self.hosts[1]["cpu_pct"] = 95
        row = cause(self.read(), "host_load")
        self.change("add_rule", **row["like_this"])
        self.assertNotIn(row["key"], keys(self.read()))
        next(s for s in self.view["sources"].values() if s["snap"] is self.vc)["at"] -= 3600
        stale = cause(self.read(), "host_load")
        self.assertTrue(stale["not_read"])
        self.assertEqual(stale["hide_policy"]["hide"], "never")
        self.assertNotIn("like_this", stale)

    def test_broken_copy_rule_and_prior_choice(self):
        self.copies[0]["src_cluster"] = "na-siteb-01"
        self.read()
        rule = next(r for r in self.ctx.choices() if r["scope"] == "route")
        with self.assertRaisesRegex(hx.HideError, "SA-HIDE-11"):
            self.change("add_rule", **rule)
        self.copies[0].update(state="snapmirrored", healthy=True)
        self.read()
        self.change("add_rule", **rule)
        self.assertFalse(any(c["kind"] == "snapmirror" and c["pri"] == "P1" for c in self.read()["causes"]))
        self.copies[0]["state"] = "broken_off"
        self.assertEqual(cause(self.read(), "snapmirror")["hide_policy"]["hide"], "dated")

    def test_groups_and_rule_scopes(self):
        self.assertNotIn("like_this", cause(self.read(), "host_load"))
        self.hosts[1]["cpu_pct"] = 93
        self.copies[1].update(src_cluster="na-siteb-01")
        self.copies.extend([dict(self.copies[1], dst="svm:copy2"),
                            *[dict(self.copies[1], src="svm:root", dst="svm:ls%d" % n, type="LS") for n in (1, 2)]])
        for n in (1, 2):
            self.na["volumes"].append(dict(name="vol_sitea_logs_%d" % n, svm="svm", size=100, used=97, state="online"))
            self.na["volumes"].append(dict(name="snap%d" % n, svm="svm", size=100, used=10, state="online",
                                           snap_used=11, snap_reserve=10))
            self.vc["vms"].append(dict(name="app%d" % n, id="vm-%d" % n, host=self.hosts[0]["name"],
                                       power="poweredOn", heartbeat="red"))
        doc = self.read()
        group = cause(doc, "host_load")["group"]
        self.assertEqual(set(group["names"]), {"esx01", "esx02"})
        self.assertEqual([m["name"] for m in group["members"]], group["names"])
        self.assertTrue(all(m["since"] and m["detail"] for m in group["members"]))
        likes = {c["like_this"]["what"] + "/" + c["like_this"]["scope"]: c["like_this"]
                 for c in doc["causes"] if "like_this" in c}
        self.assertEqual(set(likes), {"host/hostcl", "snap/snapsvm", "copy/ls", "copy/route", "vm/prefix", "vol/prefix"})
        self.assertEqual(likes["vol/prefix"]["value"], "vol_sitea_logs_")
        for rule in likes.values():
            self.assertEqual(rule["count"], 2)
            self.assertTrue(rule["label"])
            self.assertGreaterEqual(self.ctx.preview(rule)["n"], 2)
            self.change("add_rule", **rule)
            self.read()
        self.assertFalse(any(c.get("like_this") for c in self.read()["causes"]))

    def test_critical_counts_verdict_and_tv(self):
        before = self.read()
        critical = [c for c in before["causes"] if c["pri"] == "P1"]
        self.change("ack", *critical, note="SITEA")
        self.now += 120 * 86400
        doc = self.read()
        self.assertEqual(keys(before), keys(doc))
        self.assertEqual(doc["counts"]["p1"], 0)
        self.assertEqual(doc["summary"]["p1"], 0)
        self.assertFalse(set(doc["tv"]["keys"]) & {c["key"] for c in critical})
        self.assertEqual(doc["tv"]["more"]["p1"], 0)
        self.assertEqual(doc["alerts"]["counts"]["p1"], 0)
        self.assertEqual(doc["tiles"]["split"][0]["faces"][0]["big"], "0 P1")
        self.assertFalse(doc["tiles"]["split"][0]["pulse"])
        self.assertNotIn("need action", doc["verdict"]["text"])
        self.assertIn("%d being worked" % len(critical), doc["verdict"]["sub"])
        for center in doc["center_health"]:
            self.assertEqual(center["p1"], 0)
            for family in ("vmware", "netapp"):
                self.assertNotEqual(center[family]["state"], "crit")
        ack = cause(doc, "host_down")["ack"]
        self.assertEqual(ack, dict(who=old.OPERATOR1, when="2026-12-28T12:00:00+01:00", note="SITEA"))
        self.change("unack", *critical)
        self.assertEqual(self.read()["counts"], before["counts"])

    def test_gone(self):
        complete_reads(self.view, self.db)
        row = cause(self.read(), "host_load")
        self.change("ack", row)
        self.hosts[0].update(cpu_pct=10, mem_pct=10, triggered=[])
        self.assertNotIn(row["key"], keys(self.read()))
        self.assertFalse(self.store.read()["acks"])
        self.assertEqual(self.store.read()["history"][0]["op"], "gone")

    def ended(self, row, why):
        doc = self.read()
        after = next(c for c in doc["causes"] if c["key"] == row["key"])
        self.assertEqual(after["ack_ended"], "Acknowledgement by OPERATOR1 ended: " + why)
        self.assertNotIn("ack", after)
        self.assertFalse(self.store.read()["acks"])
        self.assertEqual(self.store.read()["history"][0]["op"], "worse")
        self.read()
        self.assertEqual(len(self.store.read()["history"]), 2)

    def test_higher_level(self):
        late = next(c for c in self.read()["causes"] if c["kind"] == "snapmirror" and c["pri"] == "P2")
        self.change("ack", late)
        self.copies[1]["state"] = "broken_off"
        self.ended(late, "higher level (P2 -> P1)")

    def test_two_points_fuller(self):
        ag = self.na["aggrs"][0]
        ag.update(size=1000, used=970)
        row = cause(self.read(), "capacity", ag["name"])
        self.change("ack", row)
        ag["used"] = 989
        self.assertIn("ack", cause(self.read(), "capacity", ag["name"]))
        ag["used"] = 990
        self.ended(row, "it got fuller (97% -> 99%)")

    def test_more_sisters(self):
        self.hosts[1]["cpu_pct"] = 93
        row = cause(self.read(), "host_load")
        self.change("ack", row)
        self.hosts.append(dict(self.hosts[1], name="esx07.corp.example.mil"))
        self.ended(row, "more members (2 -> 3)")

    def test_limits_old_store_and_conflict(self):
        path = Path(self.store.path)
        saved = hx._empty()
        del saved["acks"]
        path.write_text(json.dumps(saved))
        row = cause(self.read(), "host_down")
        with self.assertRaisesRegex(hx.HideError, "SA-HIDE-12"):
            self.change("ack", row, note="a"*61)
        with self.assertRaisesRegex(hx.HideError, "SA-HIDE-13"):
            self.change("ack", keys=["missing"])
        with patch.object(hx, "MAX_ITEMS", 0), self.assertRaisesRegex(hx.HideError, "SA-HIDE-06"):
            self.change("ack", row)
        self.change("ack", row, note="a"*60)
        with self.assertRaisesRegex(hx.HideError, "SA-HIDE-04") as stale:
            self.store.change(old.OPERATOR2, dict(op="unack", revision=0, keys=[row["key"]]),
                              self.ctx.inventory, causes=self.ctx.causes)
        self.assertEqual(stale.exception.answer["revision"], 1)
        self.assertEqual(stale.exception.status, 409)
        self.assertEqual(len(json.loads(path.read_text())["acks"]), 1)
        self.assertEqual(hx.HideStore(path.parent, now_fn=lambda: self.now).read()["acks"], self.store.read()["acks"])


class Route(unittest.TestCase):
    setUp = old.API.setUp
    http = old.API.http
    call = old.API.call

    def test_hundred_key_limit(self):
        snap = self.source["sources"]["ontap:SITEA"]["snap"]
        snap["volumes"] = [dict(snap["volumes"][0], name="vol_sitea_logs_%03d" % n) for n in range(101)]
        selected = sorted(keys(self.call(path="/api/ops")))
        self.assertEqual(len(selected), 101)
        for op in ("ack", "unack", "set"):
            with self.subTest(op=op):
                error = self.call(dict(old.FORM, op=op, revision=0, keys=selected), 400)
                self.assertEqual(error["code"], "SA-HIDE-06")
                self.assertEqual(error["error"].splitlines(), [error["error"]])
                self.assertRegex(error["error"], r"^SA-HIDE-06: .+ See docs/SITE_PORTAL.md#sa-hide-06$")
                self.assertLess(len(error["error"]), 160)
        self.call(dict(op="ack", revision=0, keys=selected[:100]))
        self.assertEqual(len(self.portal.ops_hide.read()["acks"]), 100)

    def test_empty_poll_does_not_save_gone(self):
        doc = self.call(path="/api/ops")
        row = cause(doc, "capacity", "vol_1")
        self.call(dict(op="ack", keys=[row["key"]], revision=0))
        src = self.source["sources"]["ontap:SITEA"]
        snap, src["snap"] = src["snap"], {}
        self.assertEqual(self.call(path="/api/ops")["hx"]["revision"], 1)
        src["snap"] = snap
        self.assertIn("ack", cause(self.call(path="/api/ops"), "capacity", "vol_1"))
        snap["volumes"][0]["used"] = 10
        complete_reads(self.source)
        self.assertEqual(self.call(path="/api/ops")["hx"]["revision"], 2)
        self.assertEqual([e["op"] for e in self.call()["history"]], ["gone", "ack"])

    def test_page_read_records_an_automatic_end_once(self):
        doc = self.call(path="/api/ops")
        row = cause(doc, "capacity", "vol_1")
        self.call(dict(op="ack", keys=[row["key"]], revision=0))
        self.source["sources"]["ontap:SITEA"]["snap"]["volumes"][0]["used"] = 99
        doc = self.call(path="/api/ops")
        self.assertIn("ack_ended", cause(doc, "capacity", "vol_1"))
        self.assertEqual(doc["hx"]["revision"], 2)
        self.assertEqual([e["op"] for e in self.call()["history"]], ["worse", "ack"])

    def test_ack_and_unack_share_hide_and_csrf_checks(self):
        doc = self.call(path="/api/ops")
        key = doc["causes"][0]["key"]
        for revision, op in enumerate(("ack", "unack")):
            body = dict(op=op, keys=[key], revision=revision)
            self.call(body, 403, csrf=False)
            self.assertEqual(self.call(body, 403, old.pins.VIEWER)["code"], "SA-HIDE-01")
            self.call(body)
            doc = self.call(path="/api/ops", actor=old.pins.VIEWER)
            self.assertFalse(doc["me"]["can_hide"])
            row = next(c for c in doc["causes"] if c["key"] == key)
            self.assertEqual("ack" in row, op == "ack")
            if op == "ack":
                self.assertEqual(row["ack"]["who"], old.pins.ADMIN)


if __name__ == "__main__":
    unittest.main()
