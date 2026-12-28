#!/usr/bin/env python3
"""1.130.0: the portal's ops-center wall (/portal/wall): the rules and the model (roles/site_portal_stack/files/wall_model.py:
sustained-high windows, LATE / STALE, never green when stale, the thresholds, the tracker), the answer (/api/wall: its shape,
the ETag), the page frame and its CSP (no inline script or style), the Feedback button and list (who may use and read them),
the role's settings, and the page itself in headless Chrome (each style drawn, a detail card opened, no sideways scroll).
Made-up data: tests/wall/demo.py. Placeholders only.
  python3 tests/test_wall.py"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
ROLE = os.path.join(ROOT, "roles", "site_portal_stack")
sys.path[:0] = [os.path.join(HERE, "wall"), FILES, os.path.join(ROOT, "plugins", "module_utils"), os.path.join(ROOT, "plugins", "filter"), HERE,
                os.path.join(HERE, "netapp"), os.path.join(HERE, "site_portal")]
import demo  # noqa: E402
import wall_model as M  # noqa: E402
import site_portal as sp  # noqa: E402

NOW = 1_800_000_000.0
O = M.opts_of({})


def flat(level, minutes=60, now=NOW, step=60):
    return [(now - m * step, level) for m in range(minutes, -1, -1)]


class Rules(unittest.TestCase):
    """the conditions' rules: one place (wall_model), every style draws them"""

    def test_sustained_window(self):
        s = demo.series(NOW, 14, 95.0, 50.0)                   # 14 min at 95: building, not on the wall
        v, start = M.run_of(s, 90, 60)
        self.assertEqual(v, 95.0)
        self.assertLess(M.held(start, s[-1][0], 60), 15 * 60)
        s = demo.series(NOW, 15, 95.0, 50.0)                   # 15 samples a minute apart + the poll the newest stands for = 15 min
        v, start = M.run_of(s, 90, 60)
        self.assertGreaterEqual(M.held(start, s[-1][0], 60), 15 * 60)
        self.assertEqual(M.run_of(demo.series(NOW, 30, 89.9, 50.0), 90, 60), (89.9, None))   # under the line: never
        self.assertEqual(M.run_of([], 90, 60), (None, None))

    def test_a_gap_breaks_a_run(self):
        s = [(NOW - 40 * 60 + i * 60, 95.0) for i in range(20)] + [(NOW - 5 * 60 + i * 60, 95.0) for i in range(6)]   # 15 min of no sample
        _v, start = M.run_of(s, 90, 60)
        self.assertEqual(start, NOW - 5 * 60)                  # the run starts again after the gap
        self.assertLess(M.held(start, s[-1][0], 60), 15 * 60)

    def test_late_and_stale(self):
        self.assertEqual([M.fstate(a) for a in (0, 180, 181, 600, 601, None)], ["ok", "ok", "late", "late", "stale", "stale"])

    def test_thresholds_from_the_settings(self):
        o = M.opts_of({"ds_warn": 80, "ds_crit": 90, "high_pct": 85, "high_minutes": 30, "seconds": 10})
        self.assertEqual((o["ds_warn"], o["ds_crit"], o["high_pct"], o["high_minutes"], o["seconds"]), (80.0, 90.0, 85.0, 30, 30))
        self.assertEqual(M.opts_of({"ds_warn": 96, "ds_crit": 95})["ds_warn"], 85.0)       # warning over critical: the defaults
        self.assertEqual(M.opts_of({"aggr_warn": "x"})["aggr_warn"], 85.0)
        k = M.kinds(o)
        self.assertIn("85 % or more for 30 min", k["cpu"]["label"])
        self.assertEqual(k["dsfull"]["label"], "Datastore 90 % used or more")
        self.assertEqual((M.level(89.9, 85, 95), M.level(85, 85, 95), M.level(95, 85, 95)), ("warn", "warn", "crit"))

    def test_tracker_keeps_the_start_and_the_cleared(self):
        t = M.Tracker()
        c = {"id": "host:a", "kind": "host"}
        out = t.update([dict(c)], NOW)
        self.assertEqual(out[0]["start"], NOW)
        out = t.update([dict(c)], NOW + 300)
        self.assertEqual(out[0]["start"], NOW)                 # still open: the first start
        out = t.update([], NOW + 450)
        self.assertEqual((out[0].get("end"), out[0]["last_known"]), (None, True))      # gone from the read, not seen OK: last known
        out = t.update([], NOW + 600, ok={"host:a"})
        self.assertEqual(out[0]["end"], NOW + 600)             # seen OK: cleared, on the timeline
        self.assertEqual(t.update([], NOW + 600 + 4 * 3600 + 1), [])   # after 4 hours: gone


def model(view=None, **kw):
    return M.build(view if view is not None else demo.view(NOW), kw.pop("nm", None), kw.pop("asof", None), kw.pop("opts", demo.OPTS), M.Tracker(), NOW, **kw)


class WallSummary(unittest.TestCase):
    def test_hide_1990_tracker_sees_real_faults_and_full_ids(self):
        stores = [dict(name="DS", datacenter=dc, shared=True, capacity=100, free=1, accessible=False)
                  for dc in ("one", "two")]
        snap = dict(cluster="SITEA", nodes=[], aggrs=[dict(name="a", size=100, used=99)], snapmirror=[],
                    volumes=[dict(name="v", svm="s", state="offline", size=100, used=99)],
                    luns=[dict(path="/vol/v/q/l", svm="s", volume="v", state="offline")])
        view = dict(sources={"ontap:SITEA": dict(kind="ontap", name="SITEA", at=NOW, state="ok", snap=snap),
                             "vcenter:VC": dict(kind="vcenter", name="VC", at=NOW, state="ok", snap=dict(datastores=stores))})
        nm = dict(volumes=[dict(c="SITEA", svm="s", v="v", lun="q/l", ds="DS")])
        tracker = M.Tracker()
        quiet = {("vol", "SITEA:s:v"), ("aggr", "SITEA:a"), ("lun", "SITEA:s:v:q%2Fl"), ("ds", "vc:one:DS")}
        before = M.build(view, nm, NOW, {}, tracker, NOW)
        self.assertEqual(len(before["conds"]), 5)
        self.assertEqual(before["storage"]["volOffline"], 2)
        self.assertEqual(before["cards"]["capacity"]["counts"]["total"], 3)
        after = M.build(view, nm, NOW, {}, tracker, NOW + 1, quiet=quiet)
        self.assertEqual([c["ds_id"] for c in after["conds"]], ["vc:two:DS"])
        self.assertEqual((len(tracker.open), len(tracker.cleared)), (5, 0))
        self.assertEqual(after["cards"]["capacity"]["counts"]["total"], 1)
        self.assertEqual(after["storage"]["volOffline"], 0)
        self.assertFalse(after["storage"]["paths"])
        self.assertFalse(after["storage"]["aggr"])
        lights = {a["id"]: a["crit"] for a in M.summary(after, NOW + 1)["areas"]}
        self.assertEqual((lights["storage"], lights["vmware"]), (0, 1))
        again = M.build(view, nm, NOW, {}, tracker, NOW + 2)
        self.assertEqual([c["start"] for c in again["conds"]], [NOW]*5)

    def test_summary_text(self):
        import site_portal_filters as F
        base = {"wall": True, "vc_on": False, "vc_mode": "auto", "vc_host": "", "vcenters": [], "vc_user": "", "vc_pass": False,
                "ontap_on": False, "ontap_mode": "auto", "clusters": [], "ontap_user": "", "ontap_pass": False}
        self.assertEqual(F.site_portal_wall_summary(base),
                         "Wall: VMware off (no vCenter credential attached (VMWARE_HOST empty)), Storage off (ontap_clusters empty)")
        self.assertEqual(F.site_portal_wall_summary(dict(base, clusters=["cl01"])).split(", ")[-1],
                         "Storage off (no NetApp credential (ONTAP_USERNAME empty))")
        self.assertEqual(F.site_portal_wall_summary(dict(base, vc_on=True, ontap_on=True)),
                         "Wall: VMware on, Storage on")
        self.assertIn("VMware off (portal_wall_vcenter: false)", F.site_portal_wall_summary(dict(base, vc_mode="False")))
        self.assertEqual(F.site_portal_wall_summary(dict(base, wall=False)), "Wall: off (portal_wall: false)")


class NoSources131(unittest.TestCase):
    """1.131.0 (field): logins in the container but no source from them - logged, and the wall says why, not: no login"""

    def run_with(self, logins):
        from unittest import mock
        recs = []
        log = mock.Mock()
        log.add.side_effect = recs.append
        cfg = mock.Mock(wall_opts=M.opts_of({}), wall_auth_retry=900, data=tempfile.mkdtemp(dir=os.environ.get("TMPDIR")), wall_logins=logins,
                        wall_enclave="", wall_title="NOC")
        self.addCleanup(shutil.rmtree, cfg.data, True)
        w = sp.WallLive(cfg, log, None)
        self.assertIsNotNone(w.collector)
        self.addCleanup(w.collector.stop)
        return w, recs

    def test_login_without_addresses(self):
        secret = "fictional-wall-canary-131"                  # long enough never to show up in a temp folder name
        w, recs = self.run_with({"vcenter": {"user": "svc", "password": secret, "hosts": []},
                                 "ontap": {"user": "svc", "password": secret, "clusters": ["https://"]}})
        no = [r for r in recs if r.get("collector") == "no sources"]
        self.assertEqual(len(no), 1, recs)
        self.assertIn("VMware: vCenter login present but no vCenter address", no[0]["why"])
        self.assertTrue(any(r.get("state") == "left out" and r.get("source") == "ontap" for r in recs), recs)
        areas = {a["id"]: a for a in w.model()["areas"]}
        self.assertEqual(areas["vmware"]["why"], "vCenter login present but no vCenter address: set portal_wall_vcenters")
        self.assertTrue(areas["storage"]["why"].startswith("ONTAP login present but the cluster list is empty or not usable: "),
                        areas["storage"]["why"])
        self.assertNotIn(secret, json.dumps(recs))

    def test_logins_error_is_logged(self):
        from unittest import mock
        import wall_live
        with mock.patch.object(wall_live, "sources_from_config", side_effect=RuntimeError("boom")):
            w, recs = self.run_with({"vcenter": {"user": "svc", "password": "pw", "hosts": ["vc01.corp.example.mil"]}})
        self.assertTrue(any(r.get("collector") == "no sources" and "boom" in json.dumps(r) for r in recs), recs)

    def test_codex_new1_an_address_with_a_password_never_shows_it(self):
        w, recs = self.run_with({"ontap": {"user": "svc", "password": "pw", "clusters": ["https://admin:S3cretPw@cluster1.example.mil"]}})
        self.assertNotIn("S3cretPw", json.dumps(recs))
        self.assertNotIn("S3cretPw", json.dumps(w.model()))
        self.assertTrue(any("user or password" in json.dumps(r) for r in recs), recs)

    def test_codex_new5_a_source_error_is_said_as_that_error(self):
        from unittest import mock
        import wall_live
        with mock.patch.object(wall_live, "sources_from_config", side_effect=RuntimeError("boom")):
            w, recs = self.run_with({"vcenter": {"user": "svc", "password": "pw", "hosts": ["vc01.corp.example.mil"]}})
        no = [r for r in recs if r.get("collector") == "no sources"]
        self.assertEqual(len(no), 1, recs)
        self.assertIn("boom", no[0]["why"])
        why = {a["id"]: a for a in w.model()["areas"]}["vmware"]["why"]
        self.assertIn("boom", why)
        self.assertNotIn("no vCenter address", why)

    def test_no_password_logged_once(self):
        w, recs = self.run_with({"ontap": {"user": "svc", "password": "", "clusters": ["cl01.corp.example.mil"]}})
        self.assertEqual(len([r for r in recs if r.get("collector") == "no sources"]), 1, recs)
        self.assertEqual({a["id"]: a for a in w.model()["areas"]}["storage"]["why"], M.STORAGE_OFF)


class Model(unittest.TestCase):
    def ids(self, m, kind):
        return [c["id"] for c in m["conds"] if c["kind"] == kind and c["end"] is None]

    def test_the_demo(self):
        m = model(enclave="SITEA", title="NOC")
        self.assertEqual((m["title"], m["enclave"]), ("NOC", "SITEA"))
        self.assertEqual(self.ids(m, "host"), ["host:%s:sita01-esx03.corp.example.mil" % demo.VC1])
        host = [h for h in m["vmware"]["hosts"] if h["n"] == "sita01-esx03.corp.example.mil"][0]
        self.assertEqual((host["st"], host["nvms"], host["ds"][0]), ("crit", 14, "DS-SITEA-01"))       # the VMs and datastores on a down host
        self.assertEqual(self.ids(m, "vc"), ["vc:" + demo.VC2])
        vc = [c for c in m["conds"] if c["kind"] == "vc"][0]
        self.assertEqual((vc["sev"], vc["obj"]), ("crit", "login failed - check the credential"))
        self.assertEqual(sorted(x["n"] for x in m["vmware"]["hot"]), ["sita01-esx02.corp.example.mil", "sita01-esx10.corp.example.mil", "sitb02-app07"])
        self.assertEqual([x["n"] for x in m["vmware"]["building"]], ["sita01-db02"])                    # 4 min: a blip, off the wall
        app = [c for c in m["conds"] if c.get("obj_name") == "sitb02-app07"][0]
        self.assertEqual(app["start"], NOW - 41 * 60)                                                   # since: the first sample at the line
        self.assertEqual(len([x for x in m["vmware"]["hot"] if x["n"] == "sitb02-app07"][0]["spark"]), 60)
        self.assertEqual([c["sev"] for c in m["conds"] if c["kind"].startswith("ds")], ["warn"])        # DS-SITEA-07 92.9 %
        self.assertEqual(m["feeds"]["vc:" + demo.VC2]["fresh"], "stale")                                # never read: stale, never green
        self.assertEqual(m["feeds"]["vc:" + demo.VC1]["fresh"], "ok")
        self.assertEqual([a["id"] for a in m["areas"] if a["on"]], ["storage", "vmware"])              # storage: the vCenter's datastores
        self.assertEqual(m["sites"], [{"id": "SITA01", "place": "DE"}, {"id": "SITB02", "place": "US"}])

    def test_the_answer_shape(self):
        m = model()
        for k in ("now", "title", "enclave", "late", "stale", "seconds", "areas", "feeds", "kinds", "conds", "vmware", "storage", "thresholds", "sites"):
            self.assertIn(k, m)
        for c in m["conds"]:
            self.assertTrue({"id", "kind", "area", "sev", "t", "obj", "start", "end"} <= set(c), c)
        self.assertEqual(len(set(c["id"] for c in m["conds"])), len(m["conds"]))
        json.dumps(m)                                                                                   # plain JSON

    def test_maintenance_expected_and_heartbeat(self):
        v = demo.view(NOW)
        snap = v["sources"]["vcenter:" + demo.VC1]["snap"]
        snap["hosts"][0]["maint"] = True
        snap["vms"][0]["heartbeat"] = "red"
        m = model(v)
        self.assertEqual(len(self.ids(m, "maint")), 1)
        self.assertEqual(len(self.ids(m, "vmhung")), 1)
        m = model(v, opts=dict(demo.OPTS, maintenance_expected=["sita01-esx0*"], vm_heartbeat=False))
        self.assertEqual((self.ids(m, "maint"), self.ids(m, "vmhung")), ([], []))

    def test_datastore_thresholds(self):
        m = model(opts=dict(demo.OPTS, ds_warn=70, ds_crit=90))
        sev = dict((c["ds"], c["sev"]) for c in m["conds"] if c.get("ds") and c["kind"] in ("dsfull", "dswarn"))
        self.assertEqual(sev["DS-SITEA-07"], "crit")
        self.assertEqual(sev["DS-SITEA-01"], "warn")
        inacc = demo.view(NOW)
        inacc["sources"]["vcenter:" + demo.VC1]["snap"]["datastores"][1]["accessible"] = False
        self.assertEqual(len(self.ids(model(inacc), "dsi")), 1)

    def test_a_stale_vcenter_keeps_its_last_conditions(self):
        v = demo.view(NOW)
        v["sources"]["vcenter:" + demo.VC1].update(state="error", why="timed out", at=NOW - 900, fail_since=NOW - 840)
        m = model(v)
        self.assertEqual(m["feeds"]["vc:" + demo.VC1]["fresh"], "stale")
        self.assertTrue(self.ids(m, "host"))                     # the last known stays (grey on the page), never "all clear"
        self.assertIn("vc:" + demo.VC1, self.ids(m, "vc"))

    def test_netapp_from_the_report_database(self):
        """Codex verify 4: the report database is never a light - with no live ONTAP, Storage is not on the wall; the run's rows
        only fill the storage path card, as information"""
        db = demo.netapp_db(11)
        import netapp_live as nl
        nm = nl.Database(lambda: db, mark="?").read()
        at = sp.ad_when(nm["run"]["read_at"])
        m = model(demo.view(NOW, ontap=False), nm=nm, asof=at)
        st = [a for a in m["areas"] if a["id"] == "storage"][0]
        self.assertEqual((st["on"], st["feeds"], st["why"]), (False, [], M.STORAGE_OFF))
        self.assertFalse([c for c in m["conds"] if c["area"] == "storage"])
        self.assertEqual((m["storage"]["aggr"], m["storage"]["ran"]), ([], {"sm": False, "nodes": False}))
        self.assertIn("DS-SITEA-07", m["storage"]["paths"])
        self.assertTrue(all(r["info"] and r["feed"] == "netapp-run" for p in m["storage"]["paths"].values() for r in p["rows"]))
        m = model(nm=nm, asof=at)                                                       # with the live clusters (the demo's two)
        st = [a for a in m["areas"] if a["id"] == "storage"][0]
        self.assertTrue(st["on"])
        self.assertNotIn("netapp-run", st["feeds"])
        self.assertEqual(set(a["feed"] for a in m["storage"]["aggr"]), {"ontap:" + demo.NA1, "ontap:" + demo.NA2})
        self.assertEqual(m["storage"]["aggr"][0]["v"], max(a["v"] for a in m["storage"]["aggr"]))

    def test_live_ontap_takes_the_place_of_the_run(self):
        v = demo.view(NOW, ontap=False)
        TB = 1024 ** 4
        v["sources"]["ontap:cluster9.example.mil"] = {"kind": "ontap", "name": "cluster9.example.mil", "state": "ok", "why": "", "at": NOW - 20,
                                                      "snap": {"cluster": "cluster9", "nodes": [{"name": "n1", "state": "up"}, {"name": "n2", "state": "down", "takeover": False}],
                                                               "aggrs": [{"name": "aggr_x", "node": "n1", "size": 10 * TB, "used": int(9.8 * TB)}],
                                                               "volumes": [{"name": "v1", "svm": "s1", "state": "offline"}], "luns": [],
                                                               "snapmirror": [{"src": "a:b", "dst": "c:d", "state": "broken_off", "healthy": False}]}}
        m = model(v)
        kinds = sorted(c["kind"] for c in m["conds"] if c.get("cluster") == "cluster9")
        self.assertEqual(kinds, ["aggrfull", "node", "sm", "voloff"])
        self.assertEqual(m["storage"]["nodes"], [1, 2])
        self.assertEqual(m["storage"]["source"], "live")
        self.assertIn("ontap:cluster9.example.mil", [a for x in m["areas"] if x["id"] == "storage" for a in x["feeds"]])


class Review(unittest.TestCase):
    """1.130.0 pre-release review: the model's part"""

    def live_and_db(self):
        import netapp_live as nl
        db = demo.netapp_db(25)
        nm = nl.Database(lambda: db, mark="?").read()
        v = demo.view(NOW)
        v["sources"]["ontap:cluster1.example.mil"] = {"kind": "ontap", "name": "cluster1.example.mil", "state": "ok", "why": "", "at": NOW - 20,
                                                      "snap": {"cluster": "cluster1", "nodes": [{"name": "n1", "state": "up"}, {"name": "n2", "state": ""}],
                                                               "aggrs": [], "volumes": [],
                                                               "luns": [{"path": "/vol/v/l", "svm": "s1", "volume": "v", "state": "offline"},
                                                                        {"path": "/vol/v/l", "svm": "s2", "volume": "v", "state": "offline"}],
                                                               "snapmirror": [{"src": "a:b", "dst": "c:d", "state": "snapmirrored", "healthy": True}]}}
        return M.build(v, nm, sp.ad_when(nm["run"]["read_at"]), demo.OPTS, M.Tracker(), NOW)

    def test_one_source_per_cluster(self):
        """Codex verify 4: Storage from the live reads only - the run adds no feed, no aggregate, no condition; an empty node
        state is unknown (never up, never a condition: the area is not whole)"""
        m = self.live_and_db()
        st = [a for a in m["areas"] if a["id"] == "storage"][0]
        self.assertIn("ontap:cluster1.example.mil", st["feeds"])
        self.assertFalse([k for k in st["feeds"] if not k.startswith(("ontap:", "vc:"))])
        self.assertTrue(all(a["feed"].startswith("ontap:") for a in m["storage"]["aggr"]))
        self.assertTrue(all(c.get("feed", "").startswith(("ontap:", "vc:")) or c.get("feed") == "" for c in m["conds"]))
        self.assertFalse(any(c["id"].startswith("node:cluster1.example.mil:") for c in m["conds"]))
        self.assertIn("node n2: state '' not known", m["storage"]["incomplete"])
        lun = sorted(c["id"] for c in m["conds"] if c["kind"] == "voloff")
        self.assertEqual(lun, ["voloff:cluster1.example.mil:s1:/vol/v/l", "voloff:cluster1.example.mil:s2:/vol/v/l"])   # the SVM in the id
        self.assertTrue(all("age" not in f for f in m["feeds"].values()))   # no per-second age in the answer (the ETag)

class CodexModel(unittest.TestCase):
    """Codex 1.130.0 pre-release review: the model's part"""

    def test_a_host_state_not_read_is_never_up(self):
        v = demo.view(NOW)
        v["sources"]["vcenter:" + demo.VC1]["snap"]["hosts"][0]["state"] = ""
        m = model(v)
        h = m["vmware"]["hosts"][0]
        self.assertEqual(h["st"], "stale")
        cl = [c for c in m["vmware"]["clusters"] if c["n"] == h["cluster"]][0]
        self.assertIn(h["n"], cl["unknown"])
        self.assertEqual(cl["up"], cl["of"] - 1 - len(cl["down"]))

    def test_a_live_ontap_read_clears_the_runs_conditions_of_its_cluster(self):
        """the run says a node is down, the live read says up: only the live read counts (the run is never a condition)"""
        import netapp_live as nl
        db = demo.netapp_db(25)
        nm = nl.Database(lambda: db, mark="?").read()
        nm["parts"].setdefault("nodes", {"rows": []})["rows"] = [{"cluster": "cluster1", "node": "cluster1-01", "state": "down"}]
        v = demo.view(NOW, ontap=False)
        v["sources"]["ontap:cluster1.example.mil"] = {"kind": "ontap", "name": "cluster1.example.mil", "state": "ok", "why": "", "at": NOW - 20,
                                                      "snap": {"cluster": "cluster1", "nodes": [{"name": "cluster1-01", "state": "up"}], "aggrs": [],
                                                               "volumes": [], "luns": [], "snapmirror": []}}
        m = M.build(v, nm, sp.ad_when(nm["run"]["read_at"]), demo.OPTS, M.Tracker(), NOW)
        self.assertEqual([c["id"] for c in m["conds"] if c["kind"] == "node"], [])
        self.assertEqual(m["storage"]["nodes"], [1, 1])

    def test_nothing_read_nothing_on(self):
        m = M.build({"sources": {}, "history": {}}, None, None, {}, M.Tracker(), NOW)
        self.assertEqual([a["id"] for a in m["areas"] if a["on"]], [])


class CodexVerifyModel(unittest.TestCase):
    def test_a_name_never_clears_another_addresss_alert(self):
        """Codex verify 4: the run's "cluster not read" is never an alert on the wall (live only); a live cluster's own alert
        carries its own address"""
        import netapp_live as nl
        db = demo.netapp_db(25)
        nm = nl.Database(lambda: db, mark="?").read()
        nm["parts"]["clusters"] = {"rows": [{"name": "cluster1.example.mil", "why": "not read: timed out"}]}
        m0 = M.build(demo.view(NOW), nm, sp.ad_when(nm["run"]["read_at"]), demo.OPTS, M.Tracker(), NOW)
        self.assertFalse([c for c in m0["conds"] if c["kind"] == "node"])
        v = demo.view(NOW)
        v["sources"]["ontap:192.0.2.10"] = {"kind": "ontap", "name": "192.0.2.10", "state": "error", "why": "timed out", "at": None, "snap": None}
        m = M.build(v, nm, sp.ad_when(nm["run"]["read_at"]), demo.OPTS, M.Tracker(), NOW)
        self.assertEqual([c["id"] for c in m["conds"] if c["kind"] == "node"], ["node:192.0.2.10"])

    def test_checks_not_run(self):
        """the run's health parts never run a wall check; a live cluster's SnapMirror / nodes not read: not run"""
        import netapp_live as nl
        db = demo.netapp_db(5)
        nm = nl.Database(lambda: db, mark="?").read()
        self.assertEqual(model(demo.view(NOW, ontap=False), nm=nm, asof=NOW - 60)["storage"]["ran"], {"sm": False, "nodes": False})
        self.assertEqual(model(nm=nm, asof=NOW - 60)["storage"]["ran"], {"sm": True, "nodes": True})
        v = demo.view(NOW)
        v["sources"]["ontap:" + demo.NA1]["snap"].update(snapmirror=None, nodes=None)
        self.assertEqual(model(v)["storage"]["ran"], {"sm": False, "nodes": False})

class CodexVerify2Model(unittest.TestCase):
    def live(self, name, cl, state="up"):
        return {"kind": "ontap", "name": name, "state": "ok", "why": "", "at": NOW - 20,
                "snap": {"cluster": cl, "nodes": [{"name": cl + "-01", "state": state}], "aggrs": [], "volumes": [], "luns": [], "snapmirror": []}}

    def test_two_clusters_of_one_short_name_never_collide(self):
        v = demo.view(NOW, ontap=False)
        v["sources"]["ontap:array.west.example.mil"] = self.live("array.west.example.mil", "array", state="down")
        v["sources"]["ontap:array.east.example.mil"] = self.live("array.east.example.mil", "array")
        m = M.build(v, None, None, demo.OPTS, M.Tracker(), NOW)
        ids = [c["id"] for c in m["conds"] if c["kind"] == "node"]
        self.assertEqual(ids, ["node:array.west.example.mil:array-01"])        # each alert by its own address

    def test_unknown_numbers(self):
        v = demo.view(NOW)
        v["sources"]["ontap:c9"] = self.live("c9", "c9")
        v["sources"]["ontap:c9"]["snap"]["aggrs"] = [{"name": "a1", "node": "n", "size": None, "used": 5}, {"name": "a2", "node": "n", "size": 0, "used": None}]
        v["sources"]["vcenter:" + demo.VC1]["snap"]["datastores"][0]["free"] = None
        m = model(v)
        self.assertEqual([a["v"] for a in m["storage"]["aggr"] if a["c"] == "c9"], [None, None])          # never 0 %
        d = [x for x in m["vmware"]["datastores"] if x["n"] == "DS-SITEA-07"][0]
        self.assertIsNone(d["v"])                                                                       # never 100 %
        st = dict((a["id"], a) for a in m["areas"])
        self.assertFalse(st["storage"]["complete"])
        self.assertFalse(st["vmware"]["complete"])
        self.assertTrue(any("DS-SITEA-07" in x for x in st["vmware"]["incomplete"]))

    def test_a_failed_health_collection_is_not_run(self):
        v = demo.view(NOW)
        v["sources"]["ontap:" + demo.NA2]["snap"].update(snapmirror=None, failed={"snapmirror": "an error in the answer"})
        m = model(v)
        self.assertEqual(m["storage"]["ran"]["sm"], False)
        self.assertTrue(any("snapmirror not read whole" in x for x in m["storage"]["incomplete"]))

    def test_unread_lun_usage_is_never_zero_upstream(self):
        import site_ontap_expand as X
        import test_ontap_expand as TE
        V = TE.volume_module()                                  # the module with its module_utils as Ansible gives them
        GB = 1024 ** 3
        e = {"lun": "/vol/v/l", "lun_size": 100 * GB, "lun_used": None, "size": 1000 * GB, "used": 100 * GB, "svm": "s", "volume": "v",
             "address": "cluster1.example.mil", "luns": 1, "cluster": "c1"}           # Codex verify 3: 100 GB LUN, use unknown, 1000 GB volume
        self.assertEqual(X.lun_fullness(e), (100 * GB, None, "LUN"))                   # the LUN, its use unknown - never the volume's numbers
        self.assertEqual(X.fullness_text(e), "LUN 100.0 GB, use unknown")
        text = X.choice_text(e)
        self.assertIn("LUN 100.0 GB, use unknown", text)                               # not "LUN 1000.0 GB, 90% free"
        self.assertNotIn("free", X.choice_shown(text))
        sys.path.insert(0, os.path.join(ROOT, "plugins", "filter"))
        import ontap_expand_filters as EF
        full = dict(e, volume="v2", lun_used=95 * GB, lun_uuid="b")                   # a LUN 95 % written
        got = EF.ontap_expand_choices([full, e], [{}, {}])["choices"]
        self.assertIn("use unknown", X.choice_shown(got[0]))                           # use unknown: first, as the least free
        self.assertIsNone(V.opt_of({"space": {"size": 1}}, "space", "used"))
        self.assertEqual(V.opt_of({"space": {"used": 0}}, "space", "used"), 0)


class CodexVerify3Model(unittest.TestCase):
    TB = 1024 ** 4

    def nm(self, minutes=1):
        import netapp_live as nl
        db = demo.netapp_db(minutes)
        return nl.Database(lambda: db, mark="?").read()

    def live(self, v, name, at=NOW - 20, **snap):
        base = {"cluster": "cluster1", "nodes": [{"name": "cluster1-01", "state": "up"}], "aggrs": [], "volumes": [], "luns": [], "snapmirror": [],
                "failed": {}}
        base.update(snap)
        v["sources"]["ontap:" + name] = {"kind": "ontap", "name": name, "state": "ok", "why": "", "at": at, "snap": base}
        return v

    def test_an_old_live_read_never_hides_or_greens(self):
        """cluster1 read live 15 min ago, healthy; the run (newer) says its aggregate is 99 % full: the run is never used - and the
        live read is stale (never OK)"""
        nm = self.nm()
        for a in nm["aggrs"]:
            a["pct"] = 99.0
        v = self.live(demo.view(NOW, ontap=False), "cluster1.example.mil", at=NOW - 900)
        m = M.build(v, nm, NOW - 1, demo.OPTS, M.Tracker(), NOW)
        self.assertEqual(m["feeds"]["ontap:cluster1.example.mil"]["fresh"], "stale")
        self.assertEqual(m["storage"]["aggr"], [])
        self.assertFalse([c for c in m["conds"] if c["kind"].startswith("aggr")])

    def test_failed_or_unknown_live_checks(self):
        v = self.live(demo.view(NOW), "cluster1.example.mil", nodes=None, snapmirror=[{"src": "a:b", "dst": "c:d", "state": None, "healthy": None}],
                      volumes=[{"name": "v1", "svm": "s", "state": None}], failed={"nodes": "errors in the answer"})
        m = M.build(v, None, None, demo.OPTS, M.Tracker(), NOW)
        self.assertEqual(m["storage"]["ran"], {"sm": False, "nodes": False})
        inc = " ".join(m["storage"]["incomplete"])
        for word in ("nodes not read whole", "SnapMirror c:d", "volume v1: state not read"):
            self.assertIn(word, inc)
        self.assertFalse([c for c in m["conds"] if c["kind"] == "voloff"])                # unknown is not "offline" - and not "online"
        st = dict((a["id"], a) for a in m["areas"])["storage"]
        self.assertFalse(st["complete"])

    def test_storage_completeness_covers_its_sources(self):
        v = demo.view(NOW)
        v["sources"]["vcenter:" + demo.VC1]["snap"]["datastores"][0]["capacity"] = None   # a datastore of Storage not read
        v["sources"]["vcenter:" + demo.VC1]["snap"]["datastores"][1]["accessible"] = None  # one whose accessibility was not read
        v["sources"]["ontap:" + demo.NA1]["snap"]["aggrs"] = None                          # a live collection not read
        m = M.build(v, self.nm(), NOW - 60, demo.OPTS, M.Tracker(), NOW)
        st = dict((a["id"], a) for a in m["areas"])["storage"]
        inc = " ".join(m["storage"]["incomplete"])
        self.assertIn("datastore DS-SITEA-07", inc)
        self.assertIn("accessibility not read", inc)
        self.assertIn("aggregates not read", inc)
        self.assertFalse(st["complete"])
        self.assertEqual(sorted(k.split(":")[0] for k in st["feeds"]), ["ontap", "ontap", "vc", "vc"])   # never the run

    def test_vmware_unknowns(self):
        v = demo.view(NOW)
        snap = v["sources"]["vcenter:" + demo.VC1]["snap"]
        snap["vms"][0].update(cpu_pct=None, heartbeat=None)
        snap["hosts"][0].pop("maint")
        m = model(v)
        inc = " ".join(m["vmware"]["incomplete"])
        self.assertIn("CPU or memory not read", inc)
        self.assertIn("heartbeat not read", inc)
        self.assertIn("maintenance mode not read", inc)
        import wall_live as W
        sh = W.shape([("Datastore", "ds-1", {"name": "DS-1", "summary.capacity": "100", "summary.accessible": "true"}),
                      ("HostSystem", "host-1", {"name": "esx1", "runtime.connectionState": "connected"})])
        self.assertIsNone(sh["datastores"][0]["free"])                                     # not read: never 0 (a false 100 % full)
        self.assertIsNone(sh["hosts"][0]["maint"])
        d = [x for x in model({"sources": {"vcenter:x": {"kind": "vcenter", "name": "x", "state": "ok", "at": NOW, "snap": sh}}, "history": {}})["vmware"]["datastores"]][0]
        self.assertIsNone(d["v"])

    def test_loss_of_data_is_not_a_recovery(self):
        t = M.Tracker()
        v = demo.view(NOW, vc2_state="ok")
        m1 = M.build(v, None, None, demo.OPTS, t, NOW)
        down = [c["id"] for c in m1["conds"] if c["kind"] == "host"][0]
        v2 = demo.view(NOW + 60, vc2_state="ok")
        v2["sources"]["vcenter:" + demo.VC1].update(state="error", why="timed out")
        for h in v2["sources"]["vcenter:" + demo.VC1]["snap"]["hosts"]:
            h["state"] = ""                                                                # this read could not see the host
        m2 = M.build(v2, None, None, demo.OPTS, t, NOW + 60)
        c = [x for x in m2["conds"] if x["id"] == down][0]
        self.assertIsNone(c["end"])                                                        # still open, as last known
        self.assertTrue(c.get("last_known"))
        v3 = demo.view(NOW + 120, vc2_state="ok")
        for h in v3["sources"]["vcenter:" + demo.VC1]["snap"]["hosts"]:
            h.update(state="connected", cpu_pct=10.0, mem_pct=10.0)
        m3 = M.build(v3, None, None, demo.OPTS, t, NOW + 120)
        self.assertEqual([x["end"] for x in m3["conds"] if x["id"] == down], [NOW + 120])  # an observed OK clears it


class DbPathUnknown(unittest.TestCase):
    """Codex verify 3: the NetApp run's path - an aggregate use not read is never 0 % (payload, writer, reader)"""

    def test_aggregate_use_not_read(self):
        import test_netapp_live as T
        import ontap_live_filters as lf
        p, _t = T.payload(0)
        p["aggrs"][0]["used"] = None
        db = T.Lite()
        import datetime
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
        T.ldb.write(db, now, 9100, 58, p, "NetApp - expand a volume", "ontap_expand_volume", T.fx.OPTS)
        import netapp_live as nl
        m = nl.Database(lambda: db, mark="?").read()
        a = [x for x in m["aggrs"] if x["a"] == p["aggrs"][0]["name"] and x["addr"].lower() == p["aggrs"][0]["address"].lower()][0]
        self.assertEqual((a["pct"], a["free"], a["st"]), (None, None, "unknown"))
        lst = {"aggregates": [{"address": "c1", "cluster": "c", "name": "a1", "node": "n", "size": 100, "used": None}], "choices": [], "clusters": []}
        out = lf.ontap_live_payload({"list": lst, "choices": [], "found": [], "collected": {}, "health": False, "perf": False, "opts": {}})
        self.assertIsNone(out["aggrs"][0]["used"])


# ---- the portal: the page, the answer, the Feedback ------------------------------------------------------------------------
JDOE, JDOE_CN = demo.DN, demo.CN
OTHER = "CN=ROE.RICHARD.A.2234567890,OU=USA,OU=PKI,OU=DoD,O=U.S. Government,C=US"


class FakeGroups(object):
    """site_ad_groups.Groups as the portal asks it: has(role, cn)"""

    def __init__(self, members):
        self.members = members

    def has(self, role, cn):
        return cn in self.members.get(role, ())

    def configured(self, role=None):
        return True


def serve(test, view=None, grant=True, **env):
    tmp = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, tmp, True)
    import test_netapp_live as T
    from page_access_fixture import grant_pages
    e = {"PORTAL_WALL_OPTS": json.dumps(demo.OPTS), "PORTAL_WALL_TITLE": "NOC"}
    e.update(env)
    cfg = T.cfg_for(tmp, **e)
    p = sp.Portal(cfg)
    if grant:
        grant_pages(cfg, ["ops", "wall", "sitemap"], [JDOE_CN, "ROE.RICHARD.A.2234567890"])
    p.aap.ready = ""
    sp.sys.stdout = open(os.devnull, "w")
    test.addCleanup(setattr, sp.sys, "stdout", sys.__stdout__)
    wall = sp.WallLive(cfg, p.log, None, collector=demo.FakeCollector(view or (lambda: demo.view())))
    srv = sp.PortalServer(("127.0.0.1", 0), sp.make_handler(cfg, p, os.path.join(FILES, "static"), wall=wall))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    test.addCleanup(srv.server_close)
    test.addCleanup(srv.shutdown)
    base = "http://127.0.0.1:%d" % srv.server_address[1]

    def call(u, h=None, dn=JDOE, data=None, method=None):
        hh = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": dn}
        hh.update(h or {})
        req = urllib.request.Request(base + u, headers=hh, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as f:
                return f.status, f.read().decode(), dict(f.headers)
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode(), dict(err.headers)
    return cfg, p, call, base


def post_feedback(call, base, dn=JDOE, body=None, token=True, cn=JDOE_CN, portal=None):
    host = base.split("://", 1)[1]
    h = {"Content-Type": "application/json", "Host": host, "Origin": "https://" + host}
    if token:
        h["X-Portal-Token"] = portal.token(cn)
    return call("/api/wall/feedback", h, dn=dn, data=json.dumps(body or {"area": "vmware", "text": "The gauges are clear."}).encode(), method="POST")


class Portal(unittest.TestCase):
    def test_preview_banner_setting_default(self):
        """1.153.0: wall views retired into /portal/ops; old /wall redirects 302 and default setting stays kept for compat."""
        d = open(os.path.join(ROOT, "roles", "site_portal_stack", "defaults", "main.yml"), encoding="utf-8").read()
        self.assertIn("portal_wall_preview: true", d)

    def test_page_answer_and_csp(self):
        from page_access_fixture import grant_pages
        cfg, p, call, _b = serve(self, grant=False)
        cfg.page_access_enforce = True
        self.assertEqual(call("/ops")[0], 403)
        self.assertEqual(call("/api/wall")[0], 403)
        grant_pages(cfg, ["ops", "wall", "sitemap"], [JDOE_CN])
        code, page, h = call("/ops")
        self.assertEqual(code, 200)
        self.assertIn("script-src 'self';", h["Content-Security-Policy"])
        self.assertIn("style-src 'self';", h["Content-Security-Policy"])
        self.assertNotIn("<script>", page)
        self.assertNotIn(" style=", page)
        self.assertRegex(page, r'<script src="/portal/static/vi-netapp.js\?v=[0-9a-f]{10}" defer></script>')
        self.assertIn('href="/portal/ops" role="menuitem" data-ops-view="ops" aria-current="page">VI &amp; NetApp</a>', page)
        for n in ("vi-netapp.js", "vi-netapp.css", "wall-land.js"):
            self.assertEqual(call("/static/" + n)[0], 200, n)
        code, body, h = call("/api/wall")
        a = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(a["title"], "NOC")
        self.assertEqual(a["me"]["feedback"], True)
        self.assertEqual(a["me"]["reader"], False)                                    # not an approver
        self.assertNotIn("password", body.lower())
        self.assertEqual(call("/api/wall", {"If-None-Match": h["ETag"]})[0] in (200, 304), True)
        self.assertIn('href="/portal/ops"', call("/")[1])

    def test_etag_holds_between_seconds(self):
        fixed = demo.view()                                   # a collector's read: the same until the next one
        _cfg, _p, call, _b = serve(self, view=lambda: fixed)
        _c, _body, h = call("/api/wall")
        time.sleep(1.2)
        self.assertEqual(call("/api/wall", {"If-None-Match": h["ETag"]})[0], 304)

    def test_csv_cells_are_never_formulas(self):
        cfg, p, call, base = serve(self, PORTAL_APPROVERS=json.dumps([JDOE_CN]))
        for t in ("=HYPERLINK(\"http://x\")", "+1", "@SUM(A1)", "-2", "plain"):
            self.assertEqual(post_feedback(call, base, body={"area": "vmware", "text": t, "ref": "=ref"}, portal=p)[0], 201)
        rows = call("/wall/feedback.csv")[1].splitlines()[1:]
        import csv
        cells = [r[3:] for r in csv.reader(rows)]
        self.assertEqual(sorted(c[1] for c in cells), sorted(["'=HYPERLINK(\"http://x\")", "'+1", "'@SUM(A1)", "'-2", "plain"]))
        self.assertTrue(all(c[0] == "'=ref" for c in cells))

    def test_blank_group_lists_close_the_feedback(self):
        cfg, p, call, base = serve(self, PORTAL_WALL_FEEDBACK_GROUPS='[" "]', PORTAL_WALL_FEEDBACK_READERS='["  "]', PORTAL_APPROVERS=json.dumps([JDOE_CN]))
        self.assertEqual(post_feedback(call, base, portal=p)[0], 403)                 # set, but no name: nobody - never everyone
        self.assertEqual(call("/wall/feedback")[0], 403)                               # ... and never "the approvers"
        self.assertEqual(json.loads(call("/api/wall")[1])["me"], dict(json.loads(call("/api/wall")[1])["me"], feedback=False, reader=False))
        t = open(os.path.join(ROLE, "tasks", "main.yml")).read()
        self.assertIn("portal_wall_feedback_groups | map('string') | map('trim') | select('equalto', '') | list | length == 0", t)

    def test_a_blank_settings_string_closes_the_feedback(self):
        cfg, p, call, base = serve(self, PORTAL_WALL_FEEDBACK_GROUPS="   ")
        self.assertFalse(sp.wall_may_feedback(cfg, JDOE_CN))
        self.assertEqual(post_feedback(call, base, portal=p)[0], 403)

    def test_off(self):
        _cfg, _p, call, _b = serve(self, PORTAL_WALL="0")
        self.assertEqual(call("/api/wall")[0], 404)
        self.assertNotIn('href="/portal/wall"', call("/")[1])

    def test_static_rules(self):
        js = open(os.path.join(FILES, "static", "vi-netapp.js")).read()
        for bad in (".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "DOMParser", 'setAttribute("style"', "cssText"):
            self.assertNotIn(bad, js, bad)
        css = open(os.path.join(FILES, "static", "vi-netapp.css")).read()
        for bad in ("http://", "https://", "@import", "url("):
            self.assertNotIn(bad, css, bad)


class Feedback(unittest.TestCase):
    def test_everyone_may_send_only_approvers_read(self):
        cfg, p, call, base = serve(self, PORTAL_APPROVERS=json.dumps([JDOE_CN]))
        self.assertEqual(post_feedback(call, base, portal=p)[0], 201)
        other = "ROE.RICHARD.A.2234567890"
        self.assertEqual(post_feedback(call, base, dn=OTHER, cn=other, portal=p)[0], 201)     # no groups set: everyone who opens the wall
        code, page, _h = call("/wall/feedback")
        self.assertEqual(code, 200)
        self.assertIn("The gauges are clear.", page)
        self.assertIn("2 entries", page)
        self.assertEqual(call("/wall/feedback", dn=OTHER)[0], 403)                   # not an approver: no list
        self.assertEqual(call("/wall/feedback.csv", dn=OTHER)[0], 403)
        code, csv_, h = call("/wall/feedback.csv?area=vmware")
        self.assertEqual(code, 200)
        self.assertIn("text/csv", h["Content-Type"])
        self.assertEqual(len(csv_.strip().splitlines()), 3)
        self.assertEqual(json.loads(call("/api/wall")[1])["me"]["reader"], True)
        self.assertEqual(json.loads(call("/api/wall", dn=OTHER)[1])["me"]["reader"], False)
        rows = [json.loads(x) for x in open(os.path.join(cfg.data, "wall-feedback.jsonl"))]
        self.assertEqual([r["user"] for r in rows], [JDOE_CN, other])
        self.assertEqual(oct(os.stat(os.path.join(cfg.data, "wall-feedback.jsonl")).st_mode & 0o777), "0o600")

    def test_groups(self):
        cfg, p, call, base = serve(self, PORTAL_WALL_FEEDBACK_GROUPS='["Wall-Feedback"]', PORTAL_WALL_FEEDBACK_READERS='["Wall-Readers"]')
        cfg.ad_groups = FakeGroups({"wall_feedback": {JDOE_CN}, "wall_readers": set()})
        other = "ROE.RICHARD.A.2234567890"
        self.assertEqual(post_feedback(call, base, portal=p)[0], 201)
        self.assertEqual(post_feedback(call, base, dn=OTHER, cn=other, portal=p)[0], 403)  # not in the group: the POST refused
        self.assertEqual(json.loads(call("/api/wall", dn=OTHER)[1])["me"]["feedback"], False)   # and no button
        self.assertEqual(call("/wall/feedback")[0], 403)                                    # a sender, not a reader
        cfg.ad_groups = FakeGroups({"wall_feedback": set(), "wall_readers": {other}})
        self.assertEqual(call("/wall/feedback", dn=OTHER)[0], 200)
        cfg.ad_groups = None                                                                # AD not read: fail closed
        self.assertEqual(post_feedback(call, base, portal=p)[0], 403)
        self.assertEqual(call("/wall/feedback", dn=OTHER)[0], 403)

    def test_refusals(self):
        _cfg, p, call, base = serve(self)
        self.assertEqual(post_feedback(call, base, token=False, portal=p)[0], 403)       # no token: not from the page
        self.assertEqual(post_feedback(call, base, body={"area": "vmware", "text": ""}, portal=p)[0], 400)
        self.assertEqual(post_feedback(call, base, body={"area": "nowhere", "text": "x"}, portal=p)[0], 400)
        self.assertEqual(post_feedback(call, base, body={"area": "vmware", "text": "x" * 1001}, portal=p)[0], 400)
        _cfg, p, call, base = serve(self, PORTAL_WALL_FEEDBACK="0")
        self.assertEqual(post_feedback(call, base, portal=p)[0], 403)
        self.assertEqual(call("/wall/feedback")[0], 404)
        self.assertEqual(json.loads(call("/api/wall")[1])["me"]["feedback"], False)


class Role(unittest.TestCase):
    def test_wall_vcenters_fallback(self):
        import yaml
        from jinja2.nativetypes import NativeEnvironment
        with open(os.path.join(ROLE, "defaults/main.yml")) as fh:
            defaults = yaml.safe_load(fh)
        with open(os.path.join(ROLE, "tasks/main.yml")) as fh:
            task = next(t for t in yaml.safe_load(fh) if t.get("name") == "Settings | the wall's vCenter list")
        shared = ["vc01", "vc02:443"]
        for source in (defaults, task["ansible.builtin.set_fact"]):
            template = NativeEnvironment().from_string(source["_portal_wall_vc_list"])
            for wall, vmware, expected in (("", shared, shared), ([], shared, shared),
                                           ("", "vc01, vc02:443", shared), (["vc03"], shared, ["vc03"]),
                                           ("vc03, vc04", shared, ["vc03", "vc04"])):
                with self.subTest(defaults=source is defaults, wall=wall, vmware=vmware):
                    self.assertEqual(template.render(portal_wall_vcenters=wall, vmware_vcenters=vmware), expected)
            self.assertEqual(template.render(portal_wall_vcenters=""), [])

    def test_settings_and_secrets(self):
        d = open(os.path.join(ROLE, "defaults", "main.yml")).read()
        for k in ("portal_wall:", "portal_wall_title:", "portal_wall_datastore_warn: 85", "portal_wall_datastore_crit: 95", "portal_wall_aggr_crit: 97",
                  "portal_wall_high_pct: 90", "portal_wall_high_minutes: 15", "portal_wall_auth_retry_minutes: 15", "portal_wall_feedback: true",
                  "portal_wall_feedback_groups: []", "portal_wall_feedback_readers:"):
            self.assertIn(k, d)
        self.assertIn("outage_ops_center | default('Ops center', true)", d)
        t = open(os.path.join(ROLE, "tasks", "main.yml")).read()
        for k in ("PORTAL_WALL_OPTS:", "site-portal-vcenter", "site-portal-ontap", "PORTAL_WALL_FEEDBACK_GROUPS"):
            self.assertIn(k, t)
        # a login turned off is removed only after the service restarted without it; a changed login restarts the service
        i_restart = t.index("- name: Units | stop the service for restart (what it runs changed)")
        token = t.index("--wall-token")
        start = t.index("- name: Units | started")
        self.assertIn("state: stopped", t[i_restart:token])
        self.assertLess(token, start)
        self.assertGreater(t.index("- name: Secret | the wall's logins no longer used - removed"), start)
        self.assertIn("or _portal_wall_set is changed", t[i_restart:i_restart + 1500])
        self.assertLess(t.index("the service stopped before a login is replaced (podman before 4.7)"),
                        t.index("- name: Secret | the wall's logins - the old value removed first (podman before 4.7)"))
        u = open(os.path.join(ROLE, "templates", "site-portal-app.container.j2")).read()
        self.assertIn("Secret=site-portal-vcenter,type=env,target=PORTAL_WALL_VCENTER_LOGIN", u)
        self.assertIn("Secret=site-portal-ontap,type=env,target=PORTAL_WALL_ONTAP_LOGIN", u)


class DeployCopiesEverything(unittest.TestCase):
    """Codex 1.130.0: the deploy copied site_portal.py but not wall_model.py - the portal could not start. Every module the service
    imports (and theirs, all the way down) and every static file its pages name must be in the role's copy loop."""

    def copied(self):
        import yaml
        t = yaml.safe_load(open(os.path.join(ROLE, "tasks", "main.yml")))
        task = [x for x in t if x.get("name") == "Files | the service, its pages, the actions' rules, AAP's client"][0]
        return dict((i["dest"], i["src"]) for i in task["vars"]["_base_files"] + task["vars"]["_monitor_files"])

    def local_modules(self):
        """every .py the service could import from this repo: the role's files and plugins/{module_utils,filter}"""
        out = {}
        for d in (FILES, os.path.join(ROOT, "plugins", "module_utils"), os.path.join(ROOT, "plugins", "filter")):
            for n in os.listdir(d):
                if n.endswith(".py"):
                    out.setdefault(n[:-3], os.path.join(d, n))
        return out

    def test_modules(self):
        import ast
        cp, local = self.copied(), self.local_modules()
        todo, seen = ["site_portal"], set()
        while todo:
            m = todo.pop()
            if m in seen:
                continue
            seen.add(m)
            tree = ast.parse(open(local[m]).read())

            def top(body):
                """the module's own statements (and its try / if blocks) - an import inside a function runs only when that is called"""
                for st in body:
                    yield st
                    for sub in ("body", "orelse", "finalbody"):
                        if isinstance(st, (ast.Try, ast.If)) and getattr(st, sub, None):
                            yield from top(getattr(st, sub))
                    if isinstance(st, ast.Try):
                        for hd in st.handlers:
                            yield from top(hd.body)
            for node in top(tree.body):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module] if isinstance(node, ast.ImportFrom) and node.module else []
                for n in names:
                    n = n.split(".")[-1] if n.startswith("ansible.module_utils.") else n.split(".")[0]
                    if n in local and n not in seen:
                        todo.append(n)
        missing = sorted(m + ".py" for m in seen if m + ".py" not in cp)
        self.assertEqual(missing, [], "imported by the service but not copied by the deploy")

    def test_static_files(self):
        cp = self.copied()
        src = open(os.path.join(FILES, "site_portal.py")).read()
        named = set(re.findall(r'static/([A-Za-z0-9_.-]+\.(?:js|css|html))', src))
        for tup in re.findall(r'^[A-Z_]+_STATIC = \(([^)]*)\)', src, re.M):
            named |= set(re.findall(r'"([^"]+)"', tup))
        named -= {"festive.css", "festive.js", "banner.css"}           # made by the service itself (site_festive, the banner)
        missing = sorted(n for n in named if "static/" + n not in cp)
        self.assertEqual(missing, [], "named by the pages but not copied by the deploy")
        for dest, srcf in cp.items():                                   # and every source is there
            path = srcf.replace("{{ role_path }}", ROLE) if "{{" in srcf else os.path.join(FILES, srcf)
            self.assertTrue(os.path.isfile(os.path.normpath(path)), (dest, srcf))


if __name__ == "__main__":
    unittest.main()
