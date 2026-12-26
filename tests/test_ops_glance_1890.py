#!/usr/bin/env python3
"""1.189.0: the VI & NetApp overview is a projection of the viewer's model."""
from collections import Counter
import copy
import json
import random
import time
import unittest
from unittest.mock import patch

import test_portal_vinetapp_153 as fixture
from page_access_fixture import grant_pages
import ops_model

NOW = fixture.NOW
OPTS = {"site_pattern": "(?i)(SITE[ABC])"}
LINKS = ["snapshots", "snapmirror", "expand", "ask_act", "act_host"]
FIELDS = ("causes", "center_health", "counts", "verdict", "read")


def rich():
    view, fleet, nal = fixture.make_rich_fixture()
    return ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, opts=OPTS, now=NOW, me={"links": LINKS})


def growth(doc):
    before = {k: v for k, v in doc.items() if k not in FIELDS}
    return len(json.dumps(doc)) / len(json.dumps(before)) - 1


class Glance(unittest.TestCase):
    def assert_partition(self, doc):
        alerts = {a["id"]: a for a in doc["alerts"]["items"]}
        causes = doc["causes"]
        self.assertEqual(len({c["id"] for c in causes}), len(causes))
        self.assertEqual(Counter(a for c in causes for a in c["alerts"]), Counter(alerts.keys()))
        self.assertEqual(doc["counts"]["alerts"], len(alerts))
        for c in causes:
            self.assertEqual(c["pri"], min(alerts[i]["pri"] for i in c["alerts"]))
            self.assertEqual(c["sev"], ops_model.ALERT_SEV_CSS[c["pri"]])
            self.assertTrue(c["short"] and c["impact"]["text"] and c["next"].startswith("Check first"))
            self.assertIsInstance(c["chain"], dict)
            self.assertLessEqual(set(c["links"]), set(LINKS))

    def test_generated_coverage_and_stability(self):
        rng = random.Random(1890)
        base = rich()
        for iteration in range(250):
            doc = copy.deepcopy(base)
            alerts = doc["alerts"]["items"]
            rng.shuffle(alerts)
            del alerts[rng.randrange(len(alerts) + 1):]
            for a in alerts:
                a["pri"] = rng.choice(("P1", "P2", "P3"))
                if rng.randrange(3) == 0:
                    a.pop(rng.choice(("title", "since", "object_id", "site", "condition")), None)
            for field in ("vcenters", "datastores", "netapp", "feeds"):
                if rng.randrange(5) == 0:
                    doc.pop(field, None)
            alerts.append(dict(id="new-%d" % iteration, pri="P3", condition="new"))
            doc.update(ops_model.build_glance(doc))
            self.assert_partition(doc)
            for a in alerts:
                a.update(age="later", title="changed", since=None)
            rng.shuffle(alerts)
            refreshed = ops_model.build_glance(doc)
            self.assertEqual({c["id"]: c["alerts"] for c in doc["causes"]},
                             {c["id"]: c["alerts"] for c in refreshed["causes"]})

    def test_rich_fixture(self):
        doc = rich()
        before = copy.deepcopy(doc)
        self.assertEqual(ops_model.build_glance(doc), {k: doc[k] for k in FIELDS})
        self.assertEqual(before, doc)
        self.assert_partition(doc)
        alerts = {a["id"]: a["condition"] for a in doc["alerts"]["items"]}
        rows = {c["kind"]: c for c in doc["causes"]}
        self.assertEqual({alerts[a] for a in rows["disk"]["alerts"]}, {"ems", "disk_health"})
        root = next(c for c in doc["causes"] if c["obj_name"] == "aggr1_ssd_a01")
        self.assertTrue({"ds_capacity", "vol_health", "aggr_capacity", "perf_latency"} <= {alerts[a] for a in root["alerts"]})
        self.assertNotIn("expand", root["links"])
        broken, late = [c for c in doc["causes"] if c["kind"] == "snapmirror"]
        self.assertTrue(broken["title"].endswith("is broken off"))
        self.assertIn("storage owner", broken["next"])
        self.assertIn("lost", broken["next"])
        self.assertIn("behind (limit 24h)", late["title"])
        self.assertNotIn("resync", late["next"])
        self.assertEqual({alerts[a].partition(":")[0] for a in rows["host_down"]["alerts"]}, {"host_down", "host_alarm"})
        self.assertNotIn("(CRIT)", " ".join(c["title"] + c["short"] for c in doc["causes"]))
        self.assertIn("Snapshot overflow", root["members"][0]["title"])
        self.assertNotIn("restarted", rows["host_down"]["impact"]["text"])
        self.assertIn("unmanaged", rows)
        self.assertEqual(doc["center_health"][0]["vmware"]["hosts_maint"], 1)
        self.assertLess(growth(doc), .30)

    def test_full_ids_and_unknown_center(self):
        view = fixture.center_view(3, unassigned=True)
        for src in view["sources"].values():
            if src["kind"] == "vcenter":
                src["snap"]["hosts"] = [{"name": "esx01.corp.example.mil", "state": "notResponding"}]
            else:
                src["snap"]["aggrs"][0]["used"] = fixture.TB
        doc = ops_model.build_ops_model(view, now=NOW, opts={"site_pattern": fixture.CENTER_PATTERN})
        self.assert_partition(doc)
        for typ in ("host", "aggr"):
            rows = [c for c in doc["causes"] if c["obj_kind"] == typ]
            self.assertEqual(len(rows), 4)
            self.assertEqual({c["site"] for c in rows}, {"SITEA", "SITEB", "SITEC", ""})
        self.assertEqual(len(doc["center_health"]), 4)

    def test_visible_stores_only_and_vm_identity(self):
        doc = rich()
        root = next(c for c in doc["causes"] if c["obj_name"] == "aggr1_ssd_a01")
        ds = next(d for d in doc["datastores"] if d["aggr_id"] == root["obj_id"])
        vm = dict(id="vm-1", name="app01", svc="Directory", pri="P1", ad_dc=True,
                  memberships=[dict(name="Directory", pri="P2")])
        ds.update(vms=[vm], vm_count=1)
        doc["datastores"] = [ds, dict(ds, id="second", name="store2"), dict(ds, id="third", vc="vc3", name="store3")]
        row = next(c for c in ops_model.build_glance(doc)["causes"] if c["id"] == root["id"])
        self.assertEqual(len(row["chain"]["dss"]), 3)
        self.assertEqual(row["impact"]["vms"], 2)
        self.assertEqual(row["impact"]["p1_vms"], 2)
        self.assertEqual(row["impact"]["services"], [dict(name="Directory", pri="P1", vms=2)])
        for d in doc["datastores"]:
            d.update(unread_vm_ids=["vm-2"], vm_count=2)
        row = next(c for c in ops_model.build_glance(doc)["causes"] if c["id"] == root["id"])
        self.assertEqual(row["impact"]["vms"], 4)
        self.assertIsNone(row["impact"]["p1_vms"])
        doc["datastores"] = []
        doc["alerts"]["items"] = [a for a in doc["alerts"]["items"] if a["condition"] == "aggr_capacity"]
        out = ops_model.build_glance(doc)
        for hidden in ("ds_sitea_prod01", "Directory", "store2", "esx03", "vol_dr_sql01"):
            self.assertNotIn(hidden, json.dumps(out))
        self.assertIsNone(out["causes"][0]["impact"]["vms"])

    def test_mirror_endpoints_and_counts(self):
        vols = [dict(id="cl1:s:v", name="v", site="SITEA"), dict(id="cl2:s:v_dr", name="v_dr", site="SITEB")]
        alerts = [dict(id=v["id"], object_id=v["id"], title=v["name"], condition="vol_health", pri="P2") for v in vols]
        doc = dict(alerts=dict(items=alerts), netapp=dict(volumes=vols), centers=[dict(code="SITEA"), dict(code="SITEB")],
                   feeds=[dict(kind="ontap_db", state="ok", fresh="ok", age_s=1)])
        self.assertEqual(len(ops_model.build_glance(doc)["causes"]), 2)
        sm = dict(id="sm", src="s:v", dst="s:v_dr", src_cluster="cl1", dst_cluster="cl2",
                  src_site="SITEA", dst_site="SITEB", sev="warn")
        doc["netapp"]["snapmirror"] = [sm]
        alerts.append(dict(id="copy", object_id="cl2|s:v_dr", condition="snapmirror", pri="P2"))
        out = ops_model.build_glance(doc)
        self.assertEqual(out["counts"]["p2"], 2)
        self.assertEqual(out["causes"][0]["related"][0]["name"], "v_dr")
        self.assertEqual([x["netapp"]["sm_total"] for x in out["center_health"]], [1, 1])

    def test_missing_numbers_stale_and_off(self):
        self.assertEqual(ops_model.build_glance({})["verdict"]["sev"], "notread")
        src = dict(kind="vcenter", name="SITEA-vc", at=NOW, state="ok",
                   snap=dict(hosts=[], cert_days=None, datastores=[dict(name="store", free=None, capacity=None)]))
        for age in (0, 240, 700, None):
            src["at"] = NOW - age if age is not None else None
            doc = ops_model.build_ops_model({"sources": {"v": src}}, opts=OPTS, now=NOW)
            center = doc["center_health"][0]
            # A datastore without a size is not read, also when its vCenter answered a second ago.
            self.assertEqual(doc["verdict"]["sev"], "notread")
            self.assertEqual("1 datastore not read" in doc["verdict"]["text"], age == 0)
            self.assertIsNone(center["vmware"]["ds_worst"])
            self.assertIsNone(center["vmware"]["cert_days"])
            self.assertIsNone(center["netapp"]["vol_total"])
            if age != 0:
                self.assertIsNone(center["vmware"]["hosts_down"])
                self.assertEqual(doc["read"]["ok"], 0)
        src["at"] = NOW
        doc = ops_model.build_ops_model({"sources": {"v": src}}, opts=OPTS, now=NOW, nal_msg="DB unavailable")
        self.assertEqual(doc["verdict"]["sev"], "notread")
        self.assertEqual(doc["read"]["not_read"][0]["why"], "DB unavailable")
        doc = rich()
        for a in doc["netapp"]["aggregates"]:
            a.update(pct=None, days=None, days_text="0 days")
        self.assertIsNone(ops_model.build_glance(doc)["center_health"][0]["netapp"]["aggr_worst"])

    def healthy(self, **cluster):
        """Two hosts with room for one failure; change one thing in a test."""
        host = dict(state="connected", maint=False, cluster="CL", cpu_capacity=10000, cpu_used_mhz=2000,
                    mem_capacity=100 << 30, mem_used_mb=20480, cpu_pct=20, mem_pct=20)
        hosts = [dict(host, name="esx0%d.corp.example.mil" % i) for i in (1, 2)]
        meta = dict(dict(name="CL", ha=True, drs=True, hosts=[h["name"] for h in hosts]), **cluster)
        src = dict(kind="vcenter", name="SITEA-vc", at=NOW, state="ok",
                   snap=dict(hosts=hosts, clusters=[meta], datastores=[], cert_days=300))
        return src, hosts, meta

    def model(self, *sources):
        return ops_model.build_ops_model({"sources": {str(i): s for i, s in enumerate(sources)}}, opts=OPTS, now=NOW)

    def test_all_good_needs_every_state(self):
        src, hosts, meta = self.healthy()
        doc = self.model(src)
        self.assertEqual((doc["verdict"]["sev"], doc["causes"]), ("ok", []))
        self.assertEqual([doc["vmware"]["clusters"][0][k] for k in ("sev", "cpu_unread", "mem_unread")], ["ok", 0, 0])

        meta["ha"] = False
        doc = self.model(src)
        self.assertEqual((doc["verdict"]["sev"], doc["vmware"]["clusters"][0]["sev"]), ("warn", "warn"))
        self.assertEqual([(c["kind"], c["pri"], c["title"], c["site"]) for c in doc["causes"]],
                         [("cluster_ha", "P2", "CL: HA is off", "SITEA")])
        self.assertIn("CL: HA is off", doc["verdict"]["text"])
        for h in hosts:
            h["mem_used_mb"] = 95 * 1024
        doc = self.model(src)
        self.assertEqual([c["title"] for c in doc["causes"]], ["CL: HA is off and no spare host"])
        self.assertEqual(len(doc["causes"][0]["alerts"]), 2)
        self.assert_partition_titles(doc)

        src, hosts, meta = self.healthy(ha=None)
        self.assertIn("HA or spare room of 1 cluster not read", self.model(src)["verdict"]["text"])
        src, hosts, meta = self.healthy()
        hosts[0].update(cpu_pct=None)
        doc = self.model(src)
        self.assertEqual((doc["verdict"]["sev"], doc["vmware"]["clusters"][0]["cpu_unread"]), ("notread", 1))

        # vCenter names two members and sends one: not a one-host cluster.
        src, hosts, meta = self.healthy(ha=False)
        del hosts[1]
        doc = self.model(src)
        row = doc["vmware"]["clusters"][0]
        self.assertEqual([row[k] for k in ("hosts_total", "hosts_online", "hosts_unknown", "cpu_unread", "n_plus_one")], [2, 1, 1, 1, None])
        self.assertEqual((doc["verdict"]["sev"], [c["title"] for c in doc["causes"]]), ("notread", ["CL: HA is off"]))
        self.assertIn("CL: HA is off", doc["verdict"]["text"])
        self.assertNotIn("Nothing is down", doc["causes"][0]["impact"]["text"])     # one host is not read
        meta["ha"] = True
        self.assertEqual(self.model(src)["verdict"]["sev"], "notread")

        src, hosts, meta = self.healthy(ha=False)
        hosts[0]["state"] = "notResponding"
        doc = self.model(src)
        text = {c["kind"]: c["impact"]["text"] for c in doc["causes"]}
        self.assertEqual(set(text), {"host_down", "cluster_ha"})
        self.assertTrue(text["cluster_ha"].startswith("A host is down"), text)

        # HA has nothing to restart on in a one-host cluster.
        src, hosts, meta = self.healthy(ha=False)
        del hosts[1], meta["hosts"][1]
        doc = self.model(src)
        self.assertEqual((doc["verdict"]["sev"], doc["vmware"]["clusters"][0]["sev"], doc["causes"]), ("ok", "ok", []))

    def assert_partition_titles(self, doc):
        self.assertEqual(Counter(a for c in doc["causes"] for a in c["alerts"]),
                         Counter(a["id"] for a in doc["alerts"]["items"]))
        self.assertTrue(all(c["short"] and c["next"].startswith("Check first") and c["impact"]["text"] for c in doc["causes"]))

    def test_unread_copy_is_named(self):
        src = dict(kind="ontap", name="SITEA-na", at=NOW, state="ok", snap=dict(
            cluster="SITEA-na", aggrs=[dict(name="aggr1", size=100, used=50)],
            snapmirror=[dict(src="svm:v", dst="svm:v_dr", state="snapmirrored", healthy=True, lag=60)]))
        doc = self.model(src)
        self.assertEqual((doc["netapp"]["snapmirror"][0]["sev"], doc["verdict"]["sev"]), ("ok", "ok"))
        src["snap"]["snapmirror"][0].update(healthy=None, lag=None)
        doc = self.model(src)
        self.assertEqual((doc["netapp"]["snapmirror"][0]["sev"], doc["verdict"]["sev"]), ("unknown", "notread"))
        self.assertIn("1 SnapMirror copy not read: unknown, not OK", doc["verdict"]["text"])

    def test_independent_faults_stay_apart(self):
        doc = rich()
        disk = next(c for c in doc["causes"] if c["kind"] == "disk")
        down = next(c for c in doc["causes"] if c["kind"] == "host_down")
        node, host = disk["obj_id"], down["obj_id"]
        extra = [dict(id="nvram", pri="P1", condition="ems", source="ontap", object_id=node + ":nvram.battery.low", title="EMS nvram"),
                 dict(id="spares", pri="P1", condition="ems", source="ontap", object_id=node + ":callhome.spares.low", title="EMS spares"),
                 dict(id="heat", pri="P1", condition="host_alarm:Host hardware temperature status", source="vcenter", object_id=host, title="Too hot"),
                 dict(id="lost", pri="P1", condition="host_alarm:Host connection and power state", source="vcenter", object_id=host, title="Lost")]
        doc["alerts"]["items"] += extra
        doc.update(ops_model.build_glance(doc))
        self.assert_partition(doc)
        of = {a: c for c in doc["causes"] for a in c["alerts"]}
        self.assertEqual((of["spares"]["id"], of["lost"]["id"]), (disk["id"], down["id"]))
        self.assertEqual([of[a]["alerts"] for a in ("nvram", "heat")], [["nvram"], ["heat"]])
        self.assertEqual((of["nvram"]["title"], of["heat"]["title"]), ("EMS nvram", "Too hot"))

    def test_partial_and_stale_feeds_retain_causes(self):
        view, fleet, nal = fixture.make_rich_fixture()
        for src in view["sources"].values():
            src.update(at=NOW - 1800)
        fleet["feed"]["state"] = "error"
        nal["run"]["old"] = True
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW, opts=OPTS)
        self.assert_partition(doc)
        self.assertEqual(doc["verdict"]["sev"], "crit")         # open criticals stay red, the gap is added
        self.assertIn("unknown, not OK", doc["verdict"]["text"])
        self.assertEqual(doc["read"]["ok"], 0)
        self.assertTrue(doc["counts"]["p1"])
        for c in doc["center_health"]:
            for block in (c["vmware"], c["netapp"]):             # red for an open critical, else never "OK"
                red = any(x["pri"] == "P1" for x in doc["causes"] if x["id"] in block["problems"])
                self.assertEqual((block["read"], block["state"]), (False, "crit" if red else "notread"))
            self.assertIsNone(c["netapp"]["sm_total"])
        for kind in ("ontap", "vcenter"):
            src = dict(kind=kind, name="SITEA-source", state="ok", at=NOW, snap={})
            doc = ops_model.build_ops_model({"sources": {"feed": src}}, opts=OPTS, now=NOW)
            self.assertEqual(doc["read"]["ok"], 0)
            self.assertEqual(doc["verdict"]["sev"], "crit" if kind == "vcenter" else "notread")
            self.assertEqual(doc["verdict"]["text"].count("SITEA-source"), 1)

    def test_a_center_without_storage_says_none_only_when_everything_was_read(self):
        src = dict(kind="vcenter", name="SITEA-vc", at=NOW, state="ok", snap=dict(hosts=[], datastores=[]))
        other = dict(kind="ontap", name="SITEB-na", at=NOW, state="ok", snap=dict(snapmirror=[], aggregates=[], volumes=[], cluster="cl-b"))

        def netapp():
            doc = ops_model.build_ops_model({"sources": {"v": src, "n": other}}, opts=OPTS, now=NOW)
            return {c["code"]: c["netapp"] for c in doc["center_health"]}["SITEA"]
        self.assertEqual((netapp()["state"], netapp()["present"]), ("none", False))
        other["at"] = NOW - 7200                                 # the unread source could be the one serving SITEA
        self.assertEqual(netapp()["state"], "notread")

    def test_a_milder_parent_never_hides_a_worse_problem(self):
        aggr = dict(id="cl1:a1", name="a1", cluster="cl1", site="SITEA", pct=78, warn=85)
        vol = dict(id="cl1:s:v", name="v", cluster="cl1", site="SITEA", pct=96, warn=85, state="online", aggr_ids=["cl1:a1"])
        store = dict(id="vc:ds", name="ds", site="SITEA", vol_id="cl1:s:v", used_pct=97)
        alerts = [dict(id="a", object_id="cl1:a1", condition="aggr_capacity", pri="P3"),
                  dict(id="v", object_id="cl1:s:v", condition="vol_health", pri="P2"),
                  dict(id="d", object_id="vc:ds", condition="ds_capacity", pri="P1")]
        doc = dict(alerts=dict(items=alerts), datastores=[store], netapp=dict(volumes=[vol], aggregates=[aggr]))

        def groups():
            return {c["obj_name"]: sorted(c["alerts"]) for c in ops_model.build_glance(doc)["causes"]}
        self.assertEqual(groups(), {"v": ["d", "v"], "a1": ["a"]})
        alerts[0]["pri"] = "P2"                                  # the chain is P1: volume and store stay together
        self.assertEqual(groups(), {"v": ["d", "v"], "a1": ["a"]})
        alerts[0]["pri"] = "P1"
        self.assertEqual(groups(), {"a1": ["a", "d", "v"]})
        vol["state"] = "offline"
        rows = ops_model.build_glance(doc)["causes"]
        self.assertEqual([(c["kind"], c["title"]) for c in rows if "v" in c["alerts"]], [("ds_inaccessible", "v is offline")])

    def test_unreachable_sources_say_unknown(self):
        view = {"sources": {"v": dict(kind="vcenter", name="SITEA-vc.corp.example.mil", state="error", at=NOW - 9000, snap={}),
                            "n": dict(kind="ontap", name="SITEA-na", addr="sitea-na", state="error", at=NOW - 9000, snap={})}}
        doc = ops_model.build_ops_model(view, opts=OPTS, now=NOW)
        rows = [c for c in doc["causes"] if c["title"].endswith("cannot be read")]
        self.assertEqual(len(rows), 2)
        for c in rows:
            self.assertTrue(c["not_read"])
            self.assertIn("not OK", c["impact"]["text"])

    def test_viewer_scope_and_actions(self):
        case = fixture.ViNetAppModelAndRoutesTests()
        case.setUp()
        self.addCleanup(case.tearDown)
        case.portal.refresh_soon = lambda: None
        case.wall.viewed = lambda: None
        case.wall.fleet = None
        case.cfg.act_enabled = False
        case.cfg.wall_opts["site_pattern"] = OPTS["site_pattern"]
        case.portal.actions = {"expand": {"name": "expand", "who": [fixture.ADMIN_CN],
                                         "aap": {"type": "job", "name": "NetApp - expand a volume"}}}

        def get(suffix=""):
            with patch.object(fixture.sp.time, "time", return_value=NOW):
                status, _, body = case._req("GET", "/api/ops" + suffix)
            self.assertEqual(status, 200)
            return json.loads(body)

        def links(doc):
            return {key for c in doc["causes"] for key in c["links"]}

        self.assertEqual(links(get()), {"snapmirror"})
        grant_pages(case.cfg, ["snapmirror"], [fixture.ADMIN_CN])
        self.assertEqual(links(get()), set())
        case.cfg.act_enabled = True
        grant_pages(case.cfg, ["snapshots"], [fixture.VIEWER_CN])
        self.assertEqual(links(get()), {"ask_act", "act_host", "snapshots"})
        scoped = get("?scope=netapp")
        self.assertFalse(links(scoped))
        self.assertFalse(scoped["vcenters"] or scoped["datastores"])
        self.assertTrue(scoped["causes"])
        visible = json.dumps({k: scoped[k] for k in FIELDS})
        for hidden in ("esx03", "vc01.sitea", "ds_sitea_prod01", "sitea-dc01", "SolarWinds"):
            self.assertNotIn(hidden, visible)
        self.assertTrue(all(c["vmware"]["hosts_up"] is None for c in scoped["center_health"]))
        case.portal.actions["expand"]["who"].append(fixture.VIEWER_CN)
        self.assertIn("expand", links(get()))
        case.nal.model["expand"]["on"] = False
        self.assertNotIn("expand", links(get()))

    def test_large_model(self):
        hosts = [dict(name="esx%d" % i, state="connected", cpu_pct=94, cluster="cl") for i in range(300)]
        vms = [dict(id="vm-%d" % i, name="app%d" % i, host=hosts[i // 20]["name"], svc="Service %d" % (i % 5),
                    power="poweredOn", pri="P1") for i in range(6000)]
        stores = [dict(name="store%d" % i, capacity=100, free=1, accessible=True,
                       vm_ids=[v["id"] for v in vms[i * 30:i * 30 + 30]]) for i in range(200)]
        src = dict(kind="vcenter", name="SITEA-vc", state="ok", at=NOW, snap=dict(hosts=hosts, vms=vms, datastores=stores))
        start = time.perf_counter()
        doc = ops_model.build_ops_model({"sources": {"vc": src}}, now=NOW, opts=OPTS)
        elapsed = time.perf_counter() - start
        self.assertEqual(doc["counts"]["alerts"], 500)
        self.assert_partition(doc)
        ratio = growth(doc)
        print("300 hosts, 6000 VMs, 200 datastores: %.3fs, %.2f%% JSON growth" % (elapsed, ratio * 100))
        self.assertLess(elapsed, .5)
        self.assertLess(ratio, .25)


if __name__ == "__main__":
    unittest.main()
