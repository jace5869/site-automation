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


def cause(doc, kind, name=None):
    return next(c for c in doc["causes"] if c["kind"] == kind and (name is None or c["obj_name"] == name))


def keys(doc):
    return {c["key"] for c in doc["causes"]}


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
