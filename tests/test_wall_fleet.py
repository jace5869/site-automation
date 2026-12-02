#!/usr/bin/env python3
"""1.136.0: the wall's Ops monitor area (roles/site_portal_stack/files/wall_fleet.py, static/wall-fleet.js): the grouping (SolarWinds groups, a custom property, the configured list), the informational vCenter inventory
(unique identities, dated notes and unmatched VMs), stale never green, the since-tracker, 3,000 nodes, the payload,
the reader (SWQL SELECTs only, a refused login, a column Orion has not) against the fake SWIS, the share text and HTML (escaped),
and the page in each style (headless Chrome). Test data only (tests/wall/fleet_demo.py)."""
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
for p in (FILES, os.path.join(ROOT, "plugins", "module_utils"), os.path.join(ROOT, "plugins", "filter"), HERE, os.path.join(HERE, "wall"),
          os.path.join(HERE, "netapp"), os.path.join(HERE, "site_portal")):
    if p not in sys.path:
        sys.path.insert(0, p)

import wall_fleet as wf  # noqa: E402
import wall_model as wm  # noqa: E402
import fleet_demo as fd  # noqa: E402
import site_swis  # noqa: E402

OPTS = wf.opts_of({})[0]


def sw_row(nid, name, status=1, dns=None, ip="192.0.2.10", vendor="VMware Inc.", model="VMware Virtual Platform", loss=0, rt=3, unmanaged=False, cp=None):
    r = {"NodeID": nid, "Caption": name, "DNS": dns if dns is not None else name.lower() + ".corp.example.mil", "IPAddress": ip, "Status": status,
         "StatusDescription": "Node status is %s." % {1: "Up", 2: "Down", 3: "Warning"}.get(status, "Unknown"), "Vendor": vendor, "MachineType": model,
         "ResponseTime": -1 if status == 2 else rt, "PercentLoss": 100 if status == 2 else loss, "UnManaged": unmanaged,
         "LastSync": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 40))}
    if cp is not None:
        r["cp_group"] = cp
    return r


def vm(name, power="poweredOn", hb="green", ip="", guest="", host="esx01.corp.example.mil", tools="guestToolsRunning", template=False, vcls=False, mid=None):
    return {"id": mid or "vm-" + name, "name": name, "power": power, "heartbeat": hb, "tools": tools, "tools_version": "guestToolsCurrent", "tools_seen": True,
            "template": template, "vcls": vcls, "ip": ip, "guest": guest, "host": host}


def view(vms, now, age=20, state="ok", name="vc01.corp.example.mil"):
    return {"sources": {"vcenter:" + name: {"kind": "vcenter", "name": name, "state": state, "at": now - age if age is not None else None,
                                            "snap": {"hosts": [], "clusters": [], "datastores": [], "vms": vms}}}, "history": {}}


NOGROUPS = {"list": [], "members": {}, "cut": False}       # an Orion with no groups set up: read, whole, empty


def snap(rows, groups=NOGROUPS, now=None, age=30, state="ok", cut=False):
    at = (now or time.time()) - age
    return {"state": state, "why": "", "at": at, "tried": at, "fail_since": None, "next_try": at + 60, "nodes": rows, "cut": cut, "notes": [],
            "groups": groups, "groups_at": at, "groups_why": "", "reads": 1}


def by_name(fm):
    """SolarWinds' rows by name (a vCenter-only VM of the same name is not one of them)"""
    return dict((r[1], r) for r in fm["nodes"] if "v" not in r[12])


class Settings(unittest.TestCase):
    def test_defaults_and_refusals(self):
        o, bad = wf.opts_of({})
        self.assertEqual((o["seconds"], o["group_by"], o["groups"], o["vm_match"]), (60, "groups", [], ["*VMware*"]))
        o, bad = wf.opts_of({"seconds": 5, "group_by": "custom:ServiceGroup", "groups": ["AD", 3, ""]})
        self.assertEqual((o["seconds"], o["group_by"], o["groups"]), (60, "custom:ServiceGroup", []))
        for gb in ("custom:Service Group", "custom:x;DROP", "custom:", "custom:1abc", "Location"):   # SWQL text: letters, digits, _ only
            o, bad = wf.opts_of({"group_by": gb})
            self.assertEqual(o["group_by"], "groups", gb)
            self.assertTrue(bad, gb)
        self.assertEqual(wf.opts_of({"seconds": 99999})[0]["seconds"], 3600)

    def test_late_and_stale_stretch_with_the_interval(self):
        self.assertEqual(wf.limits(60), (180, 600))
        self.assertEqual(wf.limits(600), (1230, 2400))


class Grouping(unittest.TestCase):
    def setUp(self):
        self.now = time.time()

    def test_solarwinds_groups_direct_members_and_two_groups(self):
        rows = [sw_row(1, "SITEADIRDCV01"), sw_row(2, "SITEACERTV01"), sw_row(3, "SITEAAPPV001"), sw_row(4, "SITEADIRDCV02", status=2)]
        groups = {"list": [[10, "Certificate Services", 1], [11, "Active Directory", 2], [12, "Empty", 0], [13, "Tier 0", 1]],
                  "members": {"1": [11, 13], "2": [10], "4": [11]}, "cut": False}
        fm = wf.model(snap(rows, groups, self.now), None, OPTS, self.now)
        names = [g[0] for g in fm["groups"]]
        self.assertEqual(names, ["Active Directory", "Certificate Services", "Tier 0", wf.NO_GROUP])     # A to Z, empty left out, no vCenter: no vCenter-only group
        n = by_name(fm)
        self.assertEqual(n["SITEADIRDCV01"][0], 0)                     # the first group in order: where its square is
        self.assertEqual(n["SITEADIRDCV01"][14], [2])                  # also in Tier 0 (the card says so)
        self.assertEqual(n["SITEAAPPV001"][0], 3)                      # in no group: Workloads (no group)
        self.assertEqual(fm["groups"][0][2], "d")                      # SolarWinds' own rollup, as a code
        cs, ok = wf.conds(fm, self.now)
        ids = sorted(c["id"] for c in cs)
        self.assertEqual(ids, ["fleet:down:Active Directory"])
        self.assertIn("fleet:down:Tier 0", ok)                        # Tier 0's member is up: its condition may clear
        self.assertEqual(sum(fm["counts"].values()), 4)               # a node in two groups counted once

    def test_the_configured_list_limits_and_orders(self):
        rows = [sw_row(1, "A1"), sw_row(2, "B1"), sw_row(3, "C1")]
        groups = {"list": [[1, "Alpha", 1], [2, "Beta", 1], [3, "Gamma", 1]], "members": {"1": [1], "2": [2], "3": [3]}, "cut": False}
        o = wf.opts_of({"groups": ["gamma", "ALPHA", "Nope"]})[0]
        fm = wf.model(snap(rows, groups, self.now), None, o, self.now)
        self.assertEqual([g[0] for g in fm["groups"]], ["Gamma", "Alpha", wf.NO_GROUP])
        self.assertEqual(by_name(fm)["B1"][0], 2)                       # Beta not listed: under Workloads (no group)

    def test_a_custom_property(self):
        rows = [sw_row(1, "A1", cp="Active Directory"), sw_row(2, "A2", cp="active directory"), sw_row(3, "B1", cp=""), sw_row(4, "C1", cp=None)]
        o = wf.opts_of({"group_by": "custom:ServiceGroup"})[0]
        fm = wf.model(snap(rows, now=self.now), None, o, self.now)
        self.assertEqual([g[0] for g in fm["groups"]], ["Active Directory", wf.NO_GROUP])     # any case: one group, its first spelling
        self.assertEqual(fm["groups"][0][1], "c")
        self.assertEqual([r[0] for r in fm["nodes"]], [0, 0, 1, 1])


class Compare(unittest.TestCase):
    def setUp(self):
        self.now = time.time()

    def fm(self, rows, vms, age=20, state="ok", o=OPTS):
        return wf.model(snap(rows, now=self.now), view(vms, self.now, age, state), o, self.now)

    def test_vcenter_only_and_not_found(self):
        rows = [sw_row(1, "SITEAOLDV01"), sw_row(2, "SITEASWACC001", vendor="Cisco", model="Catalyst 9300"), sw_row(3, "SITEAAPPV001")]
        vms = [vm("SITEAAPPV001.corp.example.mil"), vm("SITEAVMX01"), vm("SITEAVMX02", hb="red"), vm("SITEAVMX03", power="poweredOff", hb=None),
               vm("SITEAVMX04", hb=None, tools="guestToolsNotRunning"), vm("TEMPLATE01", template=True), vm("vCLS-1", vcls=True)]
        fm = self.fm(rows, vms)
        n = by_name(fm)
        self.assertEqual(fm["cmp"]["not_in_vc"], 1)                    # a VM by Vendor / MachineType; the switch is no VM
        self.assertIn("n", n["SITEAOLDV01"][12])
        self.assertNotIn("n", n["SITEASWACC001"][12])
        self.assertEqual(fm["groups"][-1][0], wf.VC_ONLY)
        vco = dict((r[1], r[18]) for r in fm["nodes"] if "v" in r[12])
        self.assertEqual(vco, dict.fromkeys(("SITEAVMX01", "SITEAVMX02", "SITEAVMX03", "SITEAVMX04"), "info"))
        self.assertNotIn("TEMPLATE01", vco)
        self.assertEqual(fm["cmp"]["vc_only"], 4)
        self.assertEqual([c for c in wf.conds(fm, self.now)[0] if "vCenter only" in c["id"]], [])   # the VMware area's, not here

    def test_not_found_is_not_counted_before_every_vcenter_was_read(self):
        rows = [sw_row(1, "SITEAOLDV01")]
        fm = wf.model(snap(rows, now=self.now), {"sources": {"vcenter:a": {"kind": "vcenter", "name": "a", "state": "ok", "at": self.now - 10, "snap": {"vms": []}},
                                                                "vcenter:b": {"kind": "vcenter", "name": "b", "state": "auth", "at": None, "snap": None}}}, OPTS, self.now)
        self.assertEqual(fm["cmp"]["not_in_vc"], 0)
        self.assertFalse(fm["cmp"]["vc_read"])

    def test_exact_names_any_case_and_two_of_a_name(self):
        rows = [sw_row(1, "SITEADB01", ip="192.0.2.21"), sw_row(2, "siteadb02.corp.example.mil", dns="", ip="192.0.2.22"),
                sw_row(3, "SITEADB03", ip="192.0.2.23"), sw_row(4, "192.0.2.40", dns="", ip="192.0.2.40")]
        vms = [vm("siteadb01.corp.example.mil", ip="192.0.2.21"), vm("SITEADB02"),
               vm("SITEADB03.corp.example.mil", mid="vm-a"), vm("siteadb03.corp.example.mil.", mid="vm-b"),
               vm("SITEAAPP77", guest="192.0.2.40")]
        fm = self.fm(rows, vms)
        n = by_name(fm)
        self.assertEqual(n["SITEADB01"][9], "1")                        # matched: powered on, heartbeat OK
        self.assertEqual(n["siteadb02.corp.example.mil"][9], "")
        self.assertEqual(n["SITEADB03"][9], "")                         # two VMs, the IP settles nothing: not compared, said
        self.assertIn("a", n["SITEADB03"][12])
        self.assertEqual(fm["cmp"]["ambiguous"], 1)
        self.assertFalse([r for r in fm["nodes"] if "v" in r[12] and r[1].lower().startswith("siteadb03")])    # neither is "vCenter only"
        self.assertEqual(n["192.0.2.40"][9], "")                         # an IP caption is no name
        rows[2]["IPAddress"] = "192.0.2.98"
        vms[2]["ip"] = "192.0.2.97"
        vms[3]["ip"] = "192.0.2.98"
        n = by_name(self.fm(rows, vms))
        self.assertEqual((n["SITEADB03"][9], n["SITEADB03"][12]), ("", "a"))     # both VMs still share its FQDN


class Review1(unittest.TestCase):
    """review round 1 (Codex): recovery needs known members, another domain or IP is another machine, an old Orion poll,
    the groups' completeness, every membership, absence only from a whole read, the since clock, the back-off clock"""

    def setUp(self):
        self.now = time.time()

    def test_unknown_never_clears_a_down_group(self):
        groups = {"list": [[1, "AD", 1]], "members": {"1": [1], "2": [1]}, "cut": False}
        fm = wf.model(snap([sw_row(1, "DC1", status=2), sw_row(2, "DC2")], groups, self.now), None, OPTS, self.now)
        self.assertEqual([c["id"] for c in wf.conds(fm, self.now)[0]], ["fleet:down:AD"])
        for st, um in ((0, False), (9, True), (1, True)):
            fm = wf.model(snap([sw_row(1, "DC1", status=st, unmanaged=um), sw_row(2, "DC2")], groups, self.now), None, OPTS, self.now)
            cs, ok = wf.conds(fm, self.now)
            self.assertEqual((cs, "fleet:down:AD" in ok), ([], False), (st, um))
        fm = wf.model(snap([sw_row(1, "DC1"), sw_row(2, "DC2")], groups, self.now), None, OPTS, self.now)
        self.assertIn("fleet:down:AD", wf.conds(fm, self.now)[1])         # both known up: it clears

    def test_another_domain_or_ip_is_another_machine(self):
        rows = [sw_row(1, "APP", dns="app.prod.example.mil", ip="192.0.2.10", status=2)]
        for v in (vm("app.test.example.mil", power="poweredOff", hb=None), vm("APP", power="poweredOff", hb=None, ip="192.0.2.99")):
            fm = wf.model(snap(rows, now=self.now), view([v], self.now), OPTS, self.now)
            n = by_name(fm)["APP"]
            self.assertEqual(n[3], "d", v["name"])                       # never greyed by another machine's power state
            self.assertIn("n", n[12])
            self.assertEqual([r[1] for r in fm["nodes"] if "v" in r[12]], [v["name"]])     # that VM stays "vCenter only"
        fm = wf.model(snap(rows, now=self.now), view([vm("app.prod.example.mil", power="poweredOff", hb=None)], self.now), OPTS, self.now)
        self.assertEqual(by_name(fm)["APP"][9], "o")

    def test_an_old_orion_poll_is_not_current(self):
        r = sw_row(1, "A1")
        r["LastSync"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 3600))
        groups = {"list": [[1, "G", 1]], "members": {"1": [1]}, "cut": False}
        fm = wf.model(snap([r], groups, self.now, age=0), None, OPTS, self.now)
        row = fm["nodes"][0]
        self.assertIn("o", row[12])
        self.assertIn("last polled it 60 min", row[8])
        self.assertNotIn("fleet:down:G", wf.conds(fm, self.now)[1])

    def test_groups_not_whole_are_not_whole(self):
        rows = [sw_row(1, "A1")]
        fm = wf.model(dict(snap(rows, None, now=self.now), groups_why="the groups were not read: HTTP 400"), None, OPTS, self.now)
        self.assertFalse(fm["complete"])
        self.assertIn("groups were not read", " ".join(fm["incomplete"]))
        fm = wf.model(snap(rows, {"list": [[1, "G", 1]], "members": {"1": [1]}, "cut": True}, self.now), None, OPTS, self.now)
        self.assertFalse(fm["complete"])
        s2 = snap([sw_row(1, "A1", cp="AD")], now=self.now)
        s2["notes"] = ["custom property ServiceGroup: not read (HTTP 400)"]
        self.assertFalse(wf.model(s2, None, wf.opts_of({"group_by": "custom:ServiceGroup"})[0], self.now)["complete"])

    def test_every_membership_counts(self):
        groups = {"list": [[1, "Alpha", 1], [2, "Beta", 1]], "members": {"1": [1, 2], "2": [2]}, "cut": False}
        fm = wf.model(snap([sw_row(1, "SHARED", status=2), sw_row(2, "B1")], groups, self.now), None, OPTS, self.now)
        self.assertEqual(sorted(c["id"] for c in wf.conds(fm, self.now)[0]), ["fleet:down:Alpha", "fleet:down:Beta"])
        self.assertEqual(sorted(w[0] for w in wf.summary(fm)["worst"]), ["Alpha", "Beta"])

    def test_absence_only_from_a_whole_current_read(self):
        vms = [vm("SITEAVMX01")]
        for sn in (snap([sw_row(1, "A1")], now=self.now, cut=True), dict(snap([], now=self.now), nodes=None, state="auth", at=None),
                   snap([sw_row(1, "A1")], now=self.now, age=3600)):
            fm = wf.model(sn, view(vms, self.now), wf.opts_of({"group_by": "custom:X"})[0], self.now)
            self.assertIsNone(fm["cmp"]["vc_only"])
            self.assertFalse([r for r in fm["nodes"] if "v" in r[12]])
        two = view([vm("x")], self.now)
        two["sources"]["vcenter:b"] = {"kind": "vcenter", "name": "b", "state": "ok", "at": self.now - 900, "snap": {"vms": []}}
        fm = wf.model(snap([sw_row(1, "OLDV")], now=self.now), two, OPTS, self.now)
        self.assertFalse(fm["cmp"]["vc_read"])                              # one vCenter old: "not found" not counted
        self.assertEqual(fm["cmp"]["not_in_vc"], 0)

    def test_since_by_each_sources_own_read(self):
        s = wf.Since()
        out = s.update({"sw:1": ("d", 1900.0), "vc:a:1": ("u", 1950.0)}, 1900.0)
        out = s.update({"sw:1": ("d", 2000.0), "vc:a:1": ("d", 2100.0)}, 2000.0)
        self.assertEqual(out["vc:a:1"], (2100.0, True))
        s.update({"sw:1": ("d", 2060.0)}, 2060.0, whole=False)             # a cut read forgets nothing
        self.assertIn("vc:a:1", s.d)

    def test_backoff_counts_from_the_failure(self):
        t = [1000.0]

        class Slow(FakeClient):
            def query(self2, *a, **k):
                t[0] += 600                                                 # the refusal after 10 min
                raise site_swis.SwisError("refused", "auth")
        r = wf.Reader(lambda: Slow([]), wf.opts_of({"group_by": "custom:X"})[0], clock=lambda: t[0], auth_retry=900)
        try:
            r.read_once()
        except site_swis.SwisError as e:
            r._failed(e, r.clock())
        self.assertEqual(r.snapshot()["next_try"], 1600.0 + 900)

    def test_groups_tried_every_15_minutes_even_when_never_read(self):
        c = FakeClient([sw_row(1, "A1")], None, refuse=("Orion.Container",))
        c.groups = {"list": [], "members": []}
        t = [1000.0]
        r = wf.Reader(lambda: c, OPTS, clock=lambda: t[0])
        r.read_once()
        t[0] += 60
        r.read_once()
        self.assertEqual(sum(1 for q, p in c.q if "Metadata.Entity" in q), 1)


class Review1Neon(unittest.TestCase):
    """review round 1 (Neon): two nodes for one VM, generic guest names, an empty read, the since gap after a restart, a
    refused column asked once, counts of SolarWinds' nodes only, unread template flags"""

    def setUp(self):
        self.now = time.time()

    def test_two_nodes_one_vm(self):
        rows = [sw_row(1, "APP1", dns="", ip="192.0.2.5", status=2), sw_row(2, "app1", dns="", ip="192.0.2.6", status=2)]
        fm = wf.model(snap(rows, now=self.now), view([vm("APP1", power="poweredOff", hb=None)], self.now), OPTS, self.now)
        self.assertEqual([r[3] for r in fm["nodes"] if "v" not in r[12]], ["d", "d"])      # neither greyed by a VM that is one of them
        fm = wf.model(snap(rows, now=self.now), view([vm("APP1", power="poweredOff", hb=None, ip="192.0.2.6")], self.now), OPTS, self.now)
        self.assertEqual([r[9] for r in fm["nodes"] if "v" not in r[12]], ["", "o"])

    def test_generic_guest_names_never_match(self):
        rows = [sw_row(1, "localhost", dns="", ip="")]
        fm = wf.model(snap(rows, now=self.now), view([vm("SITEAVMX09", guest="localhost.localdomain")], self.now), OPTS, self.now)
        self.assertEqual(fm["cmp"]["matched"], 0)

    def test_an_empty_read_is_not_whole(self):
        fm = wf.model(snap([], now=self.now), None, OPTS, self.now)
        self.assertFalse(fm["complete"])

    def test_since_after_a_long_gap_is_not_exact(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        s = wf.Since(os.path.join(d, "s.json"))
        s.update({"sw:1": "u"}, 1000.0)
        s2 = wf.Since(os.path.join(d, "s.json"))                            # the portal was off for an hour
        self.assertEqual(s2.update({"sw:1": "d"}, 4600.0)["sw:1"], (4600.0, False))

    def test_a_refused_column_is_asked_once(self):
        c = FakeClient([sw_row(1, "A1")], NOGROUPS_Q, refuse=("LastSync",))
        r = wf.Reader(lambda: c, OPTS)
        r.read_once()
        n1 = sum(1 for q, p in c.q if "LastSync" in q)
        r.read_once()
        self.assertEqual(sum(1 for q, p in c.q if "LastSync" in q), n1)

    def test_counts_are_solarwinds_nodes(self):
        fm = wf.model(snap([sw_row(1, "A1")], now=self.now), view([vm("SITEAVMX01", hb="red")], self.now), OPTS, self.now)
        self.assertEqual((fm["counts"]["u"], fm["counts"]["d"]), (1, 0))
        self.assertEqual(fm["cmp"]["vc_only"], 1)

    def test_unread_template_flag(self):
        fm = wf.model(snap([sw_row(1, "A1")], now=self.now), view([vm("T1", power="poweredOff", hb=None, template=None)], self.now), OPTS, self.now)
        self.assertEqual(fm["cmp"]["vc_only"], 0)


NOGROUPS_Q = {"list": [], "members": []}


class Review2(unittest.TestCase):
    """review round 2 (Codex): one pair of names for an identity, the IP before the tiers, unknown and odd rows not whole, a
    missing poll time, cached members after a failed refresh, each source's history kept, a group attempt kept, many VMs of a name"""

    def setUp(self):
        self.now = time.time()

    def test_identity_from_one_pair_of_names(self):
        rows = [sw_row(1, "app.prod.example.mil", dns="alias.shared.example.mil", ip="", status=2)]
        v = vm("app.test.example.mil", guest="other.shared.example.mil", power="poweredOff", hb=None)
        fm = wf.model(snap(rows, now=self.now), view([v], self.now), OPTS, self.now)
        self.assertEqual(by_name(fm)["app.prod.example.mil"][3], "d")       # "app" from one alias, "shared" from another: no match

    def test_ip_conflict_never_hides_a_short_name_vm(self):
        rows = [sw_row(1, "db1.corp.example.mil", dns="", ip="192.0.2.7", status=2)]
        vms = [vm("db1.corp.example.mil", ip="192.0.2.99", power="poweredOff", hb=None), vm("DB1", ip="192.0.2.7", power="poweredOff", hb=None)]
        fm = wf.model(snap(rows, now=self.now), view(vms, self.now), OPTS, self.now)
        self.assertEqual(by_name(fm)["db1.corp.example.mil"][9], "")  # name and IP identify different VMs

    def test_unknown_and_odd_rows_are_not_whole(self):
        fm = wf.model(snap([sw_row(1, "A1", status=0)], now=self.now), None, OPTS, self.now)
        self.assertFalse(fm["complete"])
        fm = wf.model(snap([sw_row(1, "A1"), {"Caption": "no id"}], now=self.now), None, OPTS, self.now)
        self.assertFalse(fm["complete"])

    def test_a_missing_poll_time_is_not_current(self):
        r = sw_row(1, "A1")
        r["LastSync"] = None
        fm = wf.model(snap([r], now=self.now), None, OPTS, self.now)
        self.assertIn("o", fm["nodes"][0][12])
        self.assertEqual(fm["counts"]["u"], 0)
        s2 = snap([dict(r)], now=self.now)
        s2["notes"] = ["the last poll time (LastSync): not read (HTTP 400)"]
        self.assertIn("o", wf.model(s2, None, OPTS, self.now)["nodes"][0][12])

    def test_cached_members_after_a_failed_refresh(self):
        g = {"list": [[1, "G", 1]], "members": {"1": [1]}, "cut": False}
        fm = wf.model(dict(snap([sw_row(1, "A1")], g, self.now), groups_why="the groups were not read: HTTP 400 - the last read's groups are shown"), None, OPTS, self.now)
        self.assertFalse(fm["complete"])
        self.assertNotIn("fleet:down:G", wf.conds(fm, self.now)[1])

    def test_each_sources_history_kept(self):
        s = wf.Since()
        s.update({"sw:1": ("d", 100.0), "vc:a:1": ("d", 100.0)}, 100.0)
        s.update({"sw:1": ("d", 160.0)}, 160.0, whole=("sw:",))             # a whole SolarWinds read, vCenter not read
        self.assertIn("vc:a:1", s.d)
        s.update({"sw:2": ("u", 220.0)}, 220.0, whole=("sw:",))
        self.assertNotIn("sw:1", s.d)

    def test_a_group_attempt_is_kept_when_the_node_read_fails(self):
        class Fails(FakeClient):
            def query(self2, swql, *a, **k):
                if "FROM Orion.Nodes" in swql:
                    raise site_swis.SwisError("no answer in time", "timeout")
                return FakeClient.query(self2, swql, *a, **k)
        c = Fails([], {"list": [], "members": []})
        r = wf.Reader(lambda: c, OPTS, clock=lambda: 1000.0)
        with self.assertRaises(site_swis.SwisError):
            r.read_once()
        self.assertEqual(r.snapshot()["groups_tried"], 1000.0)

    def test_many_vms_of_one_name_are_fast(self):
        rows = [sw_row(i, "app.corp.example.mil", dns="", ip="") for i in range(1, 3001)]
        vms = [vm("app.corp.example.mil", mid="vm-%d" % i) for i in range(3000)]
        t = time.time()
        fm = wf.model(snap(rows, now=self.now), view(vms, self.now), OPTS, self.now)
        self.assertLess(time.time() - t, 2.0)
        self.assertEqual(fm["cmp"]["ambiguous"], 3000)


class Review2Neon(unittest.TestCase):
    """review round 2 (Neon): an old poll is not whole even for a powered-off VM, the group attempt kept with its outcome, a
    crowded name keeps its VMs out of "vCenter only", each source's own gap"""

    def setUp(self):
        self.now = time.time()

    def test_old_polls_are_not_whole(self):
        r = sw_row(1, "A1")
        r["LastSync"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 7200))
        fm = wf.model(snap([r], now=self.now, age=0), None, OPTS, self.now)
        self.assertFalse(fm["complete"])
        r2 = dict(r, Status=2, Caption="VMOFF", DNS="")
        fm = wf.model(snap([r2], now=self.now, age=0), view([vm("VMOFF", power="poweredOff", hb=None)], self.now), OPTS, self.now)
        self.assertEqual((fm["nodes"][0][3], "o" in fm["nodes"][0][12], fm["complete"]), ("d", True, False))

    def test_group_attempt_with_its_outcome(self):
        class Fails(FakeClient):
            def query(self2, swql, *a, **k):
                if "FROM Orion.Nodes" in swql:
                    raise site_swis.SwisError("no answer in time", "timeout")
                return FakeClient.query(self2, swql, *a, **k)
        c = Fails([], {"list": [{"ContainerID": 1, "Name": "G", "Status": 1}], "members": []})
        r = wf.Reader(lambda: c, OPTS, clock=lambda: 1000.0)
        with self.assertRaises(site_swis.SwisError):
            r.read_once()
        sn = r.snapshot()
        self.assertEqual((sn["groups_tried"], bool(sn["groups"])), (1000.0, True))     # the groups it read are kept with the attempt

    def test_a_crowded_name(self):
        rows = [sw_row(1, "app.corp.example.mil", dns="", ip="")]
        vms = [vm("app.corp.example.mil", mid="vm-%d" % i) for i in range(80)] + [vm("OTHER")]
        fm = wf.model(snap(rows, now=self.now), view(vms, self.now), OPTS, self.now)
        self.assertEqual([r[1] for r in fm["nodes"] if "v" in r[12]], ["OTHER"])

    def test_each_sources_own_gap(self):
        s = wf.Since()
        s.update({"sw:1": ("u", 0.0), "vc:a:1": ("u", 0.0)}, 0.0)
        for t in range(60, 4000, 60):
            s.update({"sw:1": ("u", float(t))}, float(t), whole=("sw:",))
        self.assertEqual(s.update({"vc:a:1": ("d", 4000.0)}, 4000.0, whole=())["vc:a:1"], (4000.0, False))   # vCenter silent an hour


class StaleNeverGreen(unittest.TestCase):
    """the area through the wall's own model (wall_model.build / summary): green only when SolarWinds is current, the read whole
    and nothing down"""

    def area(self, fm, now):
        m = wm.build(None, None, None, {}, wm.Tracker(), now, fleet=fm)
        return m["fleet"], m

    def test_rules(self):
        now = time.time()
        up = [sw_row(1, "A1"), sw_row(2, "A2")]
        a, m = self.area(wf.model(snap(up, now=now, age=30), None, OPTS, now), now)
        self.assertEqual(a["state"], "ok")
        self.assertEqual(m["feeds"]["sw:fleet"]["fresh"], "ok")
        a, m = self.area(wf.model(snap(up, now=now, age=900), None, OPTS, now), now)
        self.assertEqual(a["state"], "stale")                           # 15 min old: never green
        a, m = self.area(wf.model(snap(up, now=now, age=240), None, OPTS, now), now)
        self.assertEqual(a["state"], "stale")                           # LATE: never green either
        a, m = self.area(wf.model(snap(up, now=now, age=30, cut=True), None, OPTS, now), now)
        self.assertEqual(a["state"], "stale")                           # cut at max_nodes: not whole
        down = [sw_row(1, "A1", status=2), sw_row(2, "A2")]
        a, m = self.area(wf.model(snap(down, now=now, age=30), None, OPTS, now), now)
        self.assertEqual((a["state"], a["down"]), ("crit", 1))
        a, m = self.area(wf.model(snap(down, now=now, age=900), None, OPTS, now), now)
        self.assertEqual(a["state"], "stale")                           # down as last known: grey, said, never green
        st = dict(snap(up, now=now), state="auth", nodes=None, at=None)
        a, m = self.area(wf.model(st, None, OPTS, now), now)
        self.assertEqual(a["state"], "stale")
        m = wm.build(None, None, None, {}, wm.Tracker(), now, fleet=None)
        self.assertFalse(any(x["id"] == "monitor" for x in m["areas"]))  # off: not on the wall at all

    def test_a_longer_interval_stretches_late(self):
        now = time.time()
        o = wf.opts_of({"seconds": 600, "poll_stale_minutes": 30})[0]
        row = dict(sw_row(1, "A1"), LastSync=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 900)))
        a, m = self.area(wf.model(snap([row], now=now, age=900), None, o, now), now)
        self.assertEqual(a["state"], "ok")                              # read every 10 min: 15 min old is inside its own LATE

    def test_on_but_not_readable_says_why(self):
        now = time.time()
        m = wm.build(None, None, None, {}, wm.Tracker(), now, fleet=None, fleet_why="no SolarWinds login")
        a = [x for x in m["areas"] if x["id"] == "monitor"][0]
        self.assertEqual((a["on"], a["why"]), (False, "no SolarWinds login"))


class SinceTracker(unittest.TestCase):
    def test_exact_after_an_up_read_and_kept_across_restarts(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "since.json")
        s = wf.Since(path)
        out = s.update({"sw:1": "d", "sw:2": "u"}, 1000)
        self.assertEqual(out["sw:1"], (1000.0, False))                 # down at the first read: "since then or earlier"
        out = s.update({"sw:1": "d", "sw:2": "d"}, 1060)
        self.assertEqual(out["sw:1"], (1000.0, False))
        self.assertEqual(out["sw:2"], (1060.0, True))                  # seen up, then down: exact
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        s2 = wf.Since(path)                                            # a restart
        self.assertEqual(s2.update({"sw:2": "d"}, 1120)["sw:2"], (1060.0, True))
        with open(path, "w") as fh:
            fh.write("not json")
        self.assertEqual(wf.Since(path).d, {})                          # an odd file: starts again, never a crash

    def test_since_in_the_rows(self):
        now = time.time()
        s = wf.Since()
        wf.model(snap([sw_row(1, "A1")], now=now, age=60), None, OPTS, now - 30, since=s)
        fm = wf.model(snap([sw_row(1, "A1", status=2)], now=now, age=0), None, OPTS, now, since=s)
        r = fm["nodes"][0]
        self.assertEqual((r[3], r[7]), ("d", 1))
        self.assertAlmostEqual(r[6], now, delta=2)


class Scale(unittest.TestCase):
    def test_three_thousand_nodes(self):
        fx = fd.fixture(4)
        now = time.time()
        sn, v = fd.FakeReader(fx).snapshot(), fd.view(now, fx)
        self.assertGreaterEqual(len(sn["nodes"]), 3000)
        t = time.time()
        fm = wf.model(sn, v, OPTS, now, since=wf.Since())
        dt = time.time() - t
        body = json.dumps(fm, separators=(",", ":"))
        self.assertLess(dt, 2.0, "the model of 3,000 nodes took %.2f s" % dt)
        self.assertLess(len(body), 450 * 1024, "the answer is %d bytes" % len(body))
        t = time.time()
        m = wm.build(v, None, None, {}, wm.Tracker(), now, fleet=fm)
        self.assertLess(time.time() - t, 1.0)
        self.assertLess(len(json.dumps(m["fleet"])), 4096)              # the wall's own answer carries only the summary


class Payload(unittest.TestCase):
    def test_compact_rows(self):
        fx = fd.fixture()
        now = time.time()
        fm = wf.model(fd.FakeReader(fx).snapshot(), fd.view(now, fx), OPTS, now, since=wf.Since())
        self.assertEqual(len(fm["row"]), len(wf.ROW))
        codes = set(r[3] for r in fm["nodes"])
        self.assertTrue(codes <= set("uwdpmx"), codes)
        for r in fm["nodes"]:
            self.assertEqual(len(r), len(wf.ROW))
            self.assertIn(r[9], list(wf.VMW) + [""])
            self.assertTrue(-1 <= r[10] < len(fm["hosts"]))
            if r[3] == "u":
                self.assertEqual((r[8], r[16]), ("", ""))                # nothing said of an up node but its numbers
        self.assertEqual((fm["counts"]["d"], fm["counts"]["p"]), (4, 9))                          # SolarWinds' nodes (the vCenter-only VM is the VMware area's)
        xss = [r for r in fm["nodes"] if "onerror" in r[1]]
        self.assertEqual(len(xss), 1)                                  # data as it came: the page and the share escape it


class FakeClient(object):
    """site_swis.Client's two calls from canned answers; every query kept"""

    def __init__(self, rows, groups=None, refuse=(), auth=False):
        self.rows, self.groups, self.refuse, self.auth, self.q = rows, groups, refuse, auth, []
        self.url = "https://swis.example.invalid:17774"

    def query(self, swql, params=None):
        self.q.append((swql, params))
        if self.auth:
            raise site_swis.SwisError("SolarWinds refused the login (HTTP 401)", "auth")
        if any(x in swql for x in self.refuse):
            raise site_swis.SwisError("SolarWinds could not run this query (HTTP 400)", "query")
        if swql.startswith("SELECT DISTINCT N.CustomProperties."):
            return [{"cp_group": r.get("cp_group")} for r in self.rows if r["NodeID"] == params["last"]]
        if "Metadata.Entity" in swql:
            return [{"FullName": n} for n in params["names"] if self.groups is not None]
        if "Orion.ContainerMembers" in swql:
            members = self.groups["members"]
            if "WITH ROWS" in swql:
                start, end = map(int, re.search(r"WITH ROWS (\d+) TO (\d+)", swql).groups())
                return members[start - 1:end]
            if "MemberPrimaryID > @member" in swql:
                cursor = (params["container"], params["member"])
                members = [m for m in members if (m["ContainerID"], m["MemberPrimaryID"]) > cursor]
            return members[:int(swql.split()[2])]
        if "Orion.Container" in swql:
            return self.groups["list"]
        top = re.match(r"SELECT TOP (\d+) ", swql)
        if top:
            limit = int(top.group(1))
            last = (params or {}).get("last", -1)
            return [r for r in self.rows if r["NodeID"] > last or (">= @last" in swql and r["NodeID"] == last)][:limit]
        start, end = re.search(r"WITH ROWS (\d+) TO (\d+)$", swql).groups()
        return self.rows[int(start)-1:int(end)]

    def paged(self, swql, order, params=None, page=1000, cap=None):
        return site_swis.Client.paged(self, swql, order, params, page, cap)


class Reader(unittest.TestCase):
    def test_selects_named_columns_and_groups(self):
        c = FakeClient([sw_row(1, "A1")], {"list": [{"ContainerID": 5, "Name": "AD", "Status": 1}],
                                           "members": [{"ContainerID": 5, "MemberPrimaryID": 1, "MemberEntityType": "Orion.Nodes"},
                                                       {"ContainerID": 5, "MemberPrimaryID": 1, "MemberEntityType": "Orion.Groups"}]})
        r = wf.Reader(lambda: c, OPTS)
        sn = r.read_once()
        self.assertEqual(sn["state"], "ok")
        self.assertEqual(sn["groups"]["members"], {"1": [5]})          # only node members, each group once
        for q, p in c.q:
            self.assertTrue(re.match(r"^SELECT ", q), q)
            self.assertNotIn("*", q)
            self.assertNotRegex(q, r"Community|LicenseKey")
        self.assertTrue(any("ToLower(MemberEntityType) = @node_type" in q and p == {"node_type": "orion.nodes"} for q, p in c.q))

    def test_a_column_orion_has_not(self):
        c = FakeClient([sw_row(1, "A1", cp="AD")], None, refuse=("LastSync",))
        o = wf.opts_of({"group_by": "custom:ServiceGroup"})[0]
        sn = wf.Reader(lambda: c, o).read_once()
        self.assertEqual(sn["state"], "ok")
        self.assertTrue(any("LastSync" in n for n in sn["notes"]), sn["notes"])
        self.assertTrue(any("cp_group" in q for q, p in c.q))
        with self.assertRaises(ValueError):
            wf.read_nodes(c, OPTS, "x; DROP")                           # never into the SWQL text

    def test_a_refused_login_waits(self):
        lines = []
        now = [1000.0]
        r = wf.Reader(lambda: FakeClient([], auth=True), OPTS, log=lines.append, clock=lambda: now[0], auth_retry=900)
        try:
            r.read_once()
        except site_swis.SwisError as e:
            r._failed(e, now[0])
        sn = r.snapshot()
        self.assertEqual(sn["state"], "auth")
        self.assertEqual(sn["next_try"], 1900.0)                        # no retry loop on a refused login
        self.assertEqual(len(lines), 1)
        self.assertNotIn("Basic ", json.dumps(lines))                   # never the login itself

    def test_groups_not_read_keep_the_nodes(self):
        c = FakeClient([sw_row(1, "A1")], None, refuse=("Orion.Container",))
        c.groups = {"list": [], "members": []}
        sn = wf.Reader(lambda: c, OPTS).read_once()
        self.assertEqual(sn["state"], "ok")
        self.assertTrue(sn["groups_why"].startswith("the groups were not read"))
        fm = wf.model(sn, None, OPTS, time.time())
        self.assertFalse(fm["complete"])                                # the services need their members: not whole, said (review 1)
        self.assertTrue(any("groups were not read" in n for n in fm["notes"]))


class LiveSwql(unittest.TestCase):
    """the reader against the fake SWIS (tests/netmap/fake_swis.py, HTTPS) with the fleet's fixture"""

    def test_read_through_the_fake(self):
        from test_netmap import Fake, PW
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        fx = fd.fixture(1, "svc_swis_ro", PW)
        with open(os.path.join(tmp, "fx.json"), "w") as fh:
            json.dump(fx, fh)
        f = Fake(tmp)
        self.addCleanup(f.stop)
        for o in (OPTS, wf.opts_of({"group_by": "custom:ServiceGroup"})[0]):
            sn = wf.Reader(f.client, o).read_once()
            self.assertEqual(sn["state"], "ok", sn["why"])
            self.assertEqual(len(sn["nodes"]), len(fx["nodes"]))
            now = time.time()
            fm = wf.model(sn, fd.view(now, fx), o, now)
            self.assertEqual((fm["counts"]["d"], fm["counts"]["p"]), (4, 9))                          # SolarWinds' nodes (the vCenter-only VM is the VMware area's)
            self.assertIn("Active Directory", [g[0] for g in fm["groups"]])
        before = sum(1 for r in sn["nodes"] if r["Status"] == 2)
        f.set_state({"down": [2002]})                                    # SITEADIRDCV02 goes down live
        sn = wf.Reader(f.client, OPTS).read_once()
        self.assertEqual(sum(1 for r in sn["nodes"] if r["Status"] == 2), before + 1)
        lines = f.lines()
        self.assertTrue(lines)
        self.assertFalse([x for x in lines if not x.startswith("POST /SolarWinds/InformationService/v3/Json/Query ")])
        self.assertFalse([x for x in lines if "SECRET" in x])
        bad = wf.Reader(lambda: f.client(password="wrong"), OPTS)
        with self.assertRaises(site_swis.SwisError) as e:
            bad.read_once()
        self.assertEqual(e.exception.kind, "auth")


# Run the production board in a VM with an in-memory DOM and a controllable wall clock.
# Attach the scenario inside the closure so the shipped board needs no test-only API.
GATE_JS = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const [dir, input, scenario] = process.argv.slice(1);
const data = JSON.parse(input);
let clock = data.now * 1000, dateOffset = 0;
function el(tag, cls, children) {
  return {tag, cls, attrs: arguments[3], insertBefore(x, before) {this.children.splice(this.children.indexOf(before), 0, x);}, focus() { env.document.activeElement = this; },
    querySelectorAll(tag) { return this.children.filter(x => x && x.querySelectorAll)
      .flatMap(x => (x.tag === tag ? [x] : []).concat(x.querySelectorAll(tag))); },
    children: (children || []).filter(x => x != null),
    get firstChild() { return this.children[0]; }, get lastChild() { return this.children.at(-1); },
    appendChild(x) { this.children.push(x); }, removeChild() { this.children.shift(); },
    classList: {add(){}, remove(){}, toggle(){}}, listeners: {}, addEventListener(type, fn) {this.listeners[type] = fn;}};
}
const api = {S: {area: "overview"}, h: el, NOW: () => clock, W: () => ({}), feed: () => null, unreach: () => false,
  dur: String, styleName: () => "", zoneName: () => "UTC", hm: String, hms: String, ago: String, word: (s, w) => w,
  nowList: () => [], src: "/api/wall"};
Object.assign(data, {boot:1, seq:1});
const env = {window: {}, document: {getElementById: () => null}, location: {origin: "https://portal.example.mil"},
  Blob, AbortController, setTimeout, clearTimeout, setInterval(){}, requestAnimationFrame(){}, assert, api, data, el,
  loadWallCards() { script("wall-cards.js", ""); },
  atob, btoa, Uint8Array, ArrayBuffer,
  loadPortal() { vm.runInContext("(function(){" + fs.readFileSync(dir + "/portal.js", "utf8") + "\n})();", env); },
  performance: {now: () => clock}, shiftDate(s) {dateOffset += s*1000;}, advance(s) { clock += s * 1000; }, Date: class extends Date { static now() { return clock + dateOffset; } }};
vm.createContext(env);
function script(name, setup) {
  const code = fs.readFileSync(dir + "/" + name, "utf8");
  vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => setup + "\n})();"), env);
}
env.fakePanel = (rows, ctx) => {
  env.panel = {rows, ctx, text: env.window.SAWallFleet.nodes.text(rows, ctx)};
  const panel = el("div", "", [el("button"), el("button")]);
  panel.__focus = panel.firstChild;
  return panel;
};
if (data.wall) {
  env.window.SAWallFleet = data.missingRenderer ? undefined : {render() {}};
  env.URLSearchParams = URLSearchParams;
  env.window.fetch = () => {};
  env.document.getElementById = () => ({getAttribute() {}, setAttribute() {}, querySelector() {return null;}});
  env.window.scrollTo = () => {};
  const partial = (name, end, setup) => vm.runInContext(fs.readFileSync(dir + "/" + name, "utf8").split(end)[0] + setup + "})();", env);
  partial("wall-page.js", "  function overallState", `
    ANCHOR = {sentMonoMs: monoNow(), serverNowMs: data.now * 1000, nowMs: function () { return this.serverNowMs + Math.max(0, monoNow() - this.sentMonoMs); }};
    W = adapt(JSON.parse(JSON.stringify(data.wall)));
    api.areaOn = areaOn; api.areaList = areaList; api.areaState = areaState; api.areaCounts = areaCounts; window.freshSignature = freshSig;`);
  env.document.getElementById = () => null;
}
env.window.tile = () => env.window.SAWallFleet.tile(api, (st, w) => el("span", "word " + st, [w]));
env.window.stage = st => { const box = el("div", "", []); env.window.SAWallFleet.groupChart(api, {id: 'monitor', st, name: 'Ops monitor'}, box); return box; };
script("wall-fleet.js", `
  const realPanel = nodesPanel; nodesPanel = fakePanel;
  A = api; F = adapt(data); B = {};
  P = {ov: el(), svc: el(), logo: el(), small: el(), site: el(), clock: el("", "", [{}, {}])};
  // The surrounding board panels do not participate in the dialog's lifecycle.
  srcs = pills = banner = notUp = compare = spotlight = footer = () => {};
  const card = () => JSON.stringify(P.ov.children);
  ` + scenario);
"""


class Gate(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time())
        self.groups = {"list": [[1, "Service", 1]], "members": {"1": [1], "2": [1]}}
        self.rows = [sw_row(1, "APP"), sw_row(2, "DB")]

    def js(self, fm, scenario):
        if not shutil.which("node"):
            self.skipTest("no node")
        result = subprocess.run(["node", "-e", GATE_JS, os.path.join(FILES, "static"), json.dumps(fm), scenario],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_network_equipment_header_renders_down_count(self):
        rows = [sw_row(1, "SWITCH01", status=2, vendor="Cisco", model="Catalyst 9300")]
        fm = wf.model(snap(rows, self.groups, self.now), None, OPTS, self.now)
        fm["network_equipment"] = {"nodes": [{"nid": "1"}], "classes": []}
        self.js(fm, """
          loadWallCards();
          SVF.query = "unmatched service filter";
          services();
          const header = P.svc.querySelectorAll("div").find(e => e.cls === "fl-sec-hdr fl-net-hdr");
          const rendered = JSON.stringify(header);
          assert(rendered.includes("fl-sec-dot is-down"), rendered);
          assert(rendered.includes("1 down"), rendered);
        """)

    def test_optional_section_403_keeps_successful_node_poll(self):
        for section, entity, other in (("alerts", "Orion.AlertActive", "temps"),
                                       ("temps", "Orion.HardwareHealth", "alerts")):
            with self.subTest(section=section):
                class RestrictedClient(FakeClient):
                    def query(client, swql, *args, **kwargs):
                        if entity in swql:
                            raise wf.site_swis.SwisError("SolarWinds refused this read (HTTP 403)", "auth")
                        if "Orion.AlertActive" in swql or "Orion.HardwareHealth" in swql:
                            return []
                        return super().query(swql, *args, **kwargs)

                rows = [sw_row(1, "APP", status=2)]
                reader = wf.Reader(lambda: RestrictedClient(rows), OPTS, clock=lambda: self.now)
                state = reader.read_once()
                self.assertEqual(state["state"], "ok")
                self.assertEqual([n["Status"] for n in state["nodes"]], [2])
                self.assertEqual(state["next_try"], self.now + OPTS["seconds"])
                self.assertIsNone(state[section])
                self.assertIn("HTTP 403", state[section + "_why"])
                self.assertEqual(state[other], [])

    def live(self, sn):
        from types import SimpleNamespace
        from site_portal import WallLive
        obj = WallLive.__new__(WallLive)
        obj.fleet = wf.Board.__new__(wf.Board)
        obj.fleet.reader = SimpleNamespace(snapshot=lambda: sn, viewed=lambda: None)
        from itertools import count
        obj.fleet.boot, obj.fleet.seq = 1, count(1)
        obj.cfg = obj.fleet.cfg = SimpleNamespace(wall_fleet_opts=OPTS)
        obj.fleet.since = obj.fleet.key = obj.fleet.cached = None
        return obj

    def test_gate_1_missing_group_member(self):
        fm = wf.model(snap(self.rows[:1], self.groups, self.now), None, OPTS, self.now)
        self.assertIn("1 group members not in the node read", fm["incomplete"])
        self.assertFalse(wf.conds(fm, self.now)[1])
        self.js(fm, 'const c = gState(F.groups[0]); assert.equal(c.n, 2); assert.equal(c.st, "stale");')

    def test_gate_2_unreadable_lastsync(self):
        for status in (1, 2, 3):
            for value, notes in ((None, []), ("invalid", []), (self.rows[0]["LastSync"], ["LastSync refused"])):
                sn = snap([dict(self.rows[0], Status=status, LastSync=value)], now=self.now)
                fm = wf.model(dict(sn, notes=notes), None, OPTS, self.now)
                self.assertIn("o", fm["nodes"][0][12])
                self.assertFalse(fm["complete"])
                self.assertEqual(fm["counts"]["u"], 0)
                self.assertFalse(wf.conds(fm, self.now)[1])

    def test_gate_3_poll_deadline_on_wall_clock(self):
        poll = self.now - 890
        row = dict(self.rows[0], LastSync=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(poll)))
        sn = snap([row], now=self.now, age=0)
        live = self.live(sn)
        fm = live.fleet.model(None, self.now)
        self.assertEqual((fm["nodes"][0][15], fm["row"][15], fm["poll_stale"]), (poll, "polled_at", 900))
        self.js(fm, 'assert.equal(shown(F.nodes[0]), "up"); advance(11); assert.equal(shown(F.nodes[0]), "unk");')
        self.assertFalse(live.fleet.model(None, self.now + 30)["complete"])
        for offset in (120, 121):
            row["LastSync"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now + offset))
            fm = wf.model(sn, None, OPTS, self.now)
            self.assertEqual("o" in fm["nodes"][0][12], offset > 120)
        row["LastSync"] = time.strftime("%Y-%m-%dT%H:%M:%S.500Z", time.gmtime(self.now + 120))
        self.assertFalse(wf.model(sn, None, OPTS, self.now)["complete"])

    def test_gate_5_refresh_open_card_and_bulk(self):
        fm = wf.model(snap(self.rows, self.groups, self.now), None, OPTS, self.now)
        self.js(fm, """
          openCard([F.by["1"]]); assert.equal(panel.rows[0].sev, "ok");
          data.feed.state = "error"; data.nodes.forEach(r => {r[18] = "unk"; r[19] = null;}); F = adapt(data); refresh();
          assert.equal(panel.rows[0].sev, "stale"); assert(panel.ctx.stale);
          assert(panel.text.startsWith("[UNKNOWN]")); assert(card().includes("tag stale"));
          openCard(F.nodes, "bulk");
          data.nodes.shift(); data.nodes[0][3] = "w"; data.nodes[0][18] = "warn"; data.nodes[0][19] = data.now + 30; data.feed.state = "ok"; F = adapt(data); refresh();
          assert.equal(OV.kind, "bulk"); assert.equal(panel.rows.length, 1);
          assert.equal(panel.rows[0].name, "DB"); assert.equal(panel.rows[0].sev, "warn");
          data.nodes = []; F = adapt(data); refresh(); assert.equal(OV, null); assert.equal(card(), "[]");
        """)

    def test_gate_6_status_words_and_unmonitored_service(self):
        for sn in (snap(self.rows, self.groups, self.now, state="error"), snap(self.rows, self.groups, self.now, cut=True)):
            fm = wf.model(sn, None, OPTS, self.now)
            area, _ = StaleNeverGreen().area(fm, self.now)
            self.assertEqual((area["state"], area["label"]), ("stale", "not current"))
            self.js(fm, """
              openCard([F.nodes[0]]); assert(panel.text.startsWith("[UNKNOWN]")); assert(panel.ctx.stale);
              assert(card().includes('"tag stale","children":["UNKNOWN"]'));
              assert(card().includes('"cls":"stale","children":["unknown'));
            """)
        rows = [dict(r, UnManaged=True) for r in self.rows]
        fm = wf.model(snap(rows, self.groups, self.now), view([vm("DB", power="poweredOff")], self.now), OPTS, self.now)
        self.assertFalse(wf.conds(fm, self.now)[1])
        only_off = wf.model(snap(rows[1:], now=self.now), view([vm("DB", power="poweredOff")], self.now), OPTS, self.now)
        self.assertFalse(wf.conds(only_off, self.now)[1])
        self.assertEqual(StaleNeverGreen().area(fm, self.now)[0]["state"], "stale")
        self.js(fm, """
          services(); assert.equal(gState(F.groups[0]).st, "stale");
          assert(JSON.stringify(P.svc).includes("not current"));
          assert(JSON.stringify(window.stage("ok")).includes("No service group with a node down or warning."));
          assert(JSON.stringify(window.stage("stale")).includes("No current data."));
        """)

    def test_gate_7_group_read_invalidates_cache(self):
        sn = snap(self.rows, self.groups, self.now)
        live = self.live(sn)
        fm = live.fleet.model(None, self.now)
        self.assertTrue(fm["complete"])
        for key, value in (("groups_why", "groups refused"), ("groups_tried", self.now), ("groups_at", self.now)):
            sn[key] = value
            updated = live.fleet.model(None, self.now)
            self.assertIsNot(updated, fm, key)
            self.assertFalse(updated["complete"])
            fm = updated

    def test_gate_8_crowded_exact_name(self):
        import tracemalloc
        name = "app.corp.example.mil"
        rows = [sw_row(i, name, dns=name, ip="") for i in range(1, 10001)]
        sn = snap(rows, now=self.now)
        vc = view([vm(name, mid=str(i)) for i in range(10000)], self.now)
        # Fail cheaply on implementations that keep all candidates per node.
        vms, _ = wf.vcenter_vms(view([vm(name) for _ in range(64)], self.now), self.now, wf.LATE_S)
        pairs = wf.match([{"name": name, "dns": name, "ip": ""}], vms)
        self.assertIsNone(pairs[0][0])
        tracemalloc.start()
        try:
            start = time.monotonic()
            fm = wf.model(sn, vc, OPTS, self.now)
            elapsed = time.monotonic() - start
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual((fm["cmp"]["ambiguous"], fm["cmp"]["vc_only"]), (10000, 0))
        self.assertLess(elapsed, 10)
        self.assertLess(peak, 150_000_000)


class Gate2(unittest.TestCase):
    setUp = Gate.setUp
    live = Gate.live
    js = Gate.js

    def test_gate2_2_impossible_clock(self):
        for stamp in ("2025-02-29T10:00:00", "2024-04-31T10:00:00", "2024-12-00T10:00:00",
                      "2024-13-01T10:00:00", "2024-02-29T24:00:00", "2024-02-29T09:60:00",
                      "2024-02-29T09:00:60", "2024-02-29T09:00:61"):
            with self.subTest(stamp=stamp):
                self.assertIsNone(wf.epoch(stamp + "Z"))
        self.assertEqual(wf.epoch("2024-02-29T00:30:00.5+01:00"), wf.epoch("2024-02-28T23:30:00.5Z"))

    def test_gate2_3_server_poll_deadline(self):
        now = self.now - self.now % 30
        for status in (1, 2, 3):
            row = dict(self.rows[0], Status=status, LastSync=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 895)))
            live = self.live(snap([row], now=now, age=0))
            fm = live.fleet.model(None, now)
            self.assertIs(fm, live.fleet.model(None, now + 4.99))
            expired = live.fleet.model(None, now + 5)
            self.assertIn("o", expired["nodes"][0][12])
            self.assertFalse(wf.conds(expired, now + 5)[1])
            self.assertEqual(fm["next_expiry"], now + 5)
            self.assertIs(expired, live.fleet.model(None, now + 31))



    def test_gate2_a_crowded_alias(self):
        rows = [sw_row(1, "hot.corp.example.mil", dns="db.prod.corp.example.mil")]
        name = "db.test.corp.example.mil"
        vms = [vm("hot.corp.example.mil", mid=str(i)) for i in range(51)] + [vm(name, hb="red", ip="192.0.2.20")]
        fm = wf.model(snap(rows, now=self.now), view(vms, self.now), OPTS, self.now)
        self.assertEqual(fm["cmp"]["ambiguous"], 1)
        self.assertEqual([(r[1], r[3]) for r in fm["nodes"] if "v" in r[12]], [(name, wf.UNKNOWN)])

    def test_gate2_b_placeholder_limits(self):
        self.groups["members"] = {str(i): [1] for i in range(1, 305)}
        for cap in (500, 20, 2):
            fm = wf.model(snap(self.rows, self.groups, self.now), None, dict(OPTS, max_nodes=cap), self.now)
            self.assertEqual(len(fm["nodes"]), min(cap, 202))
            self.assertIn("302 group members not in the node read", fm["incomplete"])
            self.assertEqual(fm["groups"][0][3]["total"], 304)
            self.assertEqual(fm["verdict"]["total"], 304)
            self.assertFalse(wf.conds(fm, self.now)[1])

        fm = wf.model(snap(self.rows, now=self.now), view([vm("EXTRA")], self.now), dict(OPTS, max_nodes=2), self.now)
        self.assertEqual((len(fm["nodes"]), fm["cmp"]["vc_only"], fm["complete"]), (2, 1, True))

    def test_gate2_c_card_refresh_and_focus(self):
        fm = wf.model(snap(self.rows + [sw_row(3, "OTHER")], now=self.now), None, OPTS, self.now)
        self.js(fm, """
          for (const kind of ["bulk", "card"]) {
            openCard(kind === "bulk" ? [F.by["1"], F.by["2"]] : [F.by["1"]], kind);
            const initial = panel, button = P.ov.querySelectorAll("button")[2];
            button.focus();
            data.nodes[2][3] = "w"; F = adapt(data); refresh();
            assert.strictEqual(panel, initial); assert.strictEqual(document.activeElement, button);
            data.nodes[0][8] += " changed"; F = adapt(data); refresh();
            assert.notStrictEqual(panel, initial);
            assert.strictEqual(document.activeElement, P.ov.querySelectorAll("button")[2]);
          }
        """)



class Gate3(unittest.TestCase):
    setUp = Gate.setUp
    js = Gate.js
    live = Gate.live

    def model(self, vc=None):
        return wf.model(snap(self.rows, self.groups, self.now), vc, OPTS, self.now)

    def expiring(self):
        self.rows[0]["LastSync"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 895))

    def test_gate3_1_overview_poll_deadline(self):
        self.expiring()
        fm = self.model()
        _, fm["wall"] = StaleNeverGreen().area(fm, self.now)
        self.js(fm, """
          api.W = () => data.wall;
          assert.equal(window.tile().big, "2/2");
          const before = window.freshSignature(); advance(6);
          assert.notEqual(before, window.freshSignature());
          const tile = window.tile();
          assert.deepEqual([tile.st, tile.big, tile.unit], ["stale", "–", "no current data"]);
          assert(!JSON.stringify(window.stage(tile.st)).includes("No service group with a node down or warning."));
        """)


    def test_gate3_3_open_comparison_refresh(self):
        fm = self.model(view([vm("EXTRA")], self.now))
        fm["next"] = self.model(view([vm("EXTRA", hb="red")], self.now))
        self.js(fm, """
          B = el(); P.cv = el(); document.addEventListener = () => {}; wire();
          const cmp = {getAttribute: () => "v"};
          B.listeners.click({target: {closest: q => q === "[data-cmp]" ? cmp : null}});

          assert(card().includes('"INFO"')); F = adapt(data.next); refresh();
          assert(card().includes('"INFO"')); assert(!card().includes('"UP"'));
          P.more = {closest: () => null}; B.listeners.click({target: P.more});
          F = adapt(data); refresh();
          assert(!card().includes("EXTRA"));
        """)

    def test_gate3_4_interrupted_body_and_retry(self):
        from threading import Lock
        live = self.live(snap(self.rows, self.groups, self.now))
        live.cfg.tz_name, live.cfg.wall_title, live.cfg.wall_enclave = "UTC", "", ""
        live.collector, live.lock = None, Lock()
        from site_portal import make_handler
        from types import SimpleNamespace
        from test_netapp_live import cfg_for
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfg_for(tmp, PORTAL_NETAPP="0", PORTAL_AD="0")
            live.viewed = lambda: None
            handler = make_handler(cfg, SimpleNamespace(log=None), tmp, live)
            request = handler.__new__(handler)
            request.path, request.headers = "/api/wall/fleet", {"If-None-Match": "*"}
            request._who = lambda api: "viewer"
            request._send = lambda code, body, ctype, headers=None: (code, body, headers)
            for _ in range(2):
                code, body, headers = request.do_GET()
                self.assertEqual((code, headers), (200, None))
                self.assertEqual(len(json.loads(body)["nodes"]), 2)
        self.js(self.model(), """
          (async () => {
            let response, headers;
            globalThis.fetch = async (_, opts) => { headers = opts.headers; return response; };
            response = {status:200, ok:true, headers:{get:()=>"v2"}, json:async()=>{throw Error("short body");}};
            await load(false); assert.equal(shown(F.nodes[0]), "unk");
            response = {status:304}; await load(false);
            assert(!("If-None-Match" in headers)); assert.equal(shown(F.nodes[0]), "unk");
            data.nodes[0][3] = "d"; data.nodes[0][18] = "down";
            response = {status:200, ok:true, json:async()=>data}; await load(false);
            assert.equal(shown(F.nodes[0]), "down");
          })();
        """)

    def test_gate3_5_vm_evidence_dated_in_share(self):
        self.rows[0]["Status"] = 2
        fm = self.model(view([vm("app.corp.example.mil")], self.now, age=181))
        self.js(fm, """
          openCard([F.by["1"]]); assert.equal(shown(F.by["1"]), "down");
          assert(card().includes("(LATE)")); assert(panel.text.includes("as of " + hm((data.now-181)*1000) + " (LATE)"));
          assert(window.SAWallFleet.nodes.html(panel.rows, panel.ctx).includes("(LATE)"));
          const painted = [];
          document.createElement = () => ({getContext: () => ({
            scale(){}, fillRect(){}, fillText(t){painted.push(t);}, measureText(t){return {width:t.length*7};}
          })});
          window.SAWallFleet.nodes.picture(panel.rows, panel.ctx);
          assert(painted.some(t => t.includes("heartbeat OK") && t.includes("(LATE)")));
          advance(600); refresh();
          assert(panel.rows[0].vc.includes("(NOT CURRENT)"));
        """)

    def test_gate3_6_slow_second_node_page(self):
        clock = [self.now]
        class Slow(FakeClient):
            def query(client, swql, params=None):
                if (params or {}).get("last") == 1000:
                    clock[0] += 240
                return super().query(swql, params)
        rows = [sw_row(i, "N%d" % i) for i in range(1, 1002)]
        client = Slow(rows, {"list": [], "members": []})
        sn = wf.Reader(lambda: client, OPTS, clock=lambda: clock[0]).read_once()
        fm = wf.model(sn, None, OPTS, clock[0])
        self.assertEqual(fm["counts"][wf.UP], 2)
        self.assertEqual([sn["nodes"][i]["_read_at"] for i in (0, 999, 1000)], [self.now, self.now + 240, self.now + 240])
        self.assertEqual((fm["complete"], fm["verdict"]["up"], fm["verdict"]["state"]), (False, 2, "stale"))

    def test_gate3_7_full_dns_join(self):
        name = "x" * 40 + "." + "y" * 22 + ".corp.example.mil"
        self.assertEqual(len(name), 80)
        self.rows[0].update(DNS=name + ".dr.corp.example.mil", Status=2)
        fm = self.model(view([vm(name, power="poweredOff")], self.now))
        self.assertEqual(by_name(fm)["APP"][9], "")
        self.assertEqual(fm["verdict"]["state"], "crit")

    def test_gate3_8_integer_status_only(self):
        for status in (True, 1.5, "1", None):
            with self.subTest(status=status):
                self.rows[0]["Status"] = status
                fm = self.model()
                self.assertEqual(by_name(fm)["APP"][18:], ["unk", None])
                self.assertEqual(fm["verdict"]["state"], "stale")

    def test_gate3_9_service_tooltip_uses_members(self):
        self.rows[0]["Status"] = 2
        self.js(self.model(), """
          services(); assert.equal(gState(F.groups[0]).st, "crit");
          assert(!P.svc.children[0].attrs.title.includes("SolarWinds says"));
          assert(JSON.stringify(P.svc).includes("1 down"));
        """)

    def test_gate3_10_monitor_only_ad_reader_off(self):
        from test_netapp_live import cfg_for
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfg_for(tmp, PORTAL_NETMAP="0", PORTAL_AD="1", PORTAL_WALL_MONITOR_OPTS={"swis_url": "https://swis.corp.example.mil"},
                          PORTAL_SWIS_LOGIN=json.dumps({"user": "viewer", "password": "example"}))
            self.assertTrue(cfg.ad_swis_why)
            self.assertEqual(cfg.wall_fleet_why, "")
            self.assertEqual(cfg.swis_url, "")

    def test_gate3_p2_2_last_known_poll_in_share(self):
        for poll in (self.now - 86400, None):
            self.rows[0].update(Status=2, LastSync=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(poll)) if poll else None)
            self.js(self.model(), """
              const n = F.by["1"]; openCard([n]);
              assert.equal(panel.rows[0].sev, "stale");
              const expected = n.polled ? "SolarWinds last polled " + hm(n.polled*1000) : "SolarWinds last poll unknown";
              assert(panel.text.startsWith("[" + ST_WORD[n.c] + " - last known, " + expected + "]"));
              assert(phrase(n).includes(expected));
            """)

    def test_gate3_p2_7_timeout_releases_busy(self):
        self.js(self.model(), """
          (async () => {
            let timeout, calls=0, ms;
            globalThis.setTimeout = (fn, delay) => { timeout=fn; ms=delay; };
            globalThis.fetch = (_, opts) => new Promise((_, reject) => {
              calls++; opts.signal.addEventListener("abort", () => reject(Error("timed out")));
            });
            const first = load(false); assert(BUSY); assert.equal(ms, 60000);
            timeout(); await first; assert(!BUSY); assert(FAIL); assert.equal(shown(F.nodes[0]), "unk");
            const second = load(false); assert.equal(calls, 2); timeout(); await second;
          })();
        """)


class Gate4(unittest.TestCase):
    setUp = Gate.setUp
    js = Gate.js
    model = Gate3.model

    def delivered(self):
        fm = self.model()
        _, fm["wall"] = StaleNeverGreen().area(fm, self.now)
        return fm

    def test_gate4_1_board_obeys_wall_feed_failure(self):
        self.js(self.model(), """
          api.feed = () => ({state:"auth"}); api.feedFresh = () => "stale";
          assert.equal(shown(F.nodes[0]), "unk");
          assert.equal(gState(F.groups[0]).st, "stale");
          openCard([F.nodes[0]]); assert(panel.text.startsWith("[UNKNOWN]"));
        """)




    @unittest.skipUnless(shutil.which("node"), "no node")
    def test_overview_expires_verdict_in_transit_and_rejects_old_answers(self):
        wall_js = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const code = fs.readFileSync(process.argv[1], "utf8");
        const head = code.split("  function overallState")[0];
        const tail = code.slice(code.indexOf("  function load(first)"), code.indexOf("  // the test harness only"));
        let clock = 1700000000000, fetchImpl;
        const root = {getAttribute(k) { return k === "data-src" ? "/api/wall" : ""; }, setAttribute() {}, querySelector() { return null; }, appendChild() {}, firstChild: null};
        const env = {
          document: {getElementById: () => root, createElement: () => ({setAttribute() {}, appendChild() {}}), createTextNode: String},
          location: {search: ""}, window: {SAWallFleet: {render() {}, failed() {return false;}}, scrollY: 0, scrollTo() {}}, URLSearchParams, console: {error() {}}, assert,
          frame() {}, render() {}, openFeedback() {}, openDetail() {},
          fetch: (...a) => fetchImpl(...a),
          Date: class extends Date { constructor(...a) { super(...(a.length ? a : [clock])); } static now() { return clock; } },
          advance(ms) { clock += ms; }, getClock: () => clock,
          setFetch(fn) { fetchImpl = fn; },
          fail(e) { process.stderr.write(String(e && e.stack || e) + "\n"); process.exit(1); }
        };
        vm.createContext(env);
        vm.runInContext(head + tail + `
          const mkWall = (now, st, until) => ({
            now, late: 180, stale: 600, zone: "UTC", conds: [],
            feeds: {"sw:fleet": {name: "SolarWinds", asof: now, state: st === "stale" ? "error" : "ok"}},
            areas: [{id: "monitor", name: "Ops monitor", built: true, on: true, complete: st !== "stale", feeds: ["sw:fleet"]}],
            fleet: {state: st, valid_until: until, total: 1, up: st === "ok" ? 1 : 0, down: st === "crit" ? 1 : 0, warn: 0}
          });
          (async () => {
            const t0 = getClock() / 1000;
            let hdrs;
            setFetch(async (_, o) => { hdrs = o.headers; return {status: 200, ok: true, headers: {get: () => "v1"}, json: async () => mkWall(t0, "ok", t0 + 180)}; });
            await load(true);
            assert.equal(areaState("monitor"), "ok");
            setFetch(async (_, o) => { hdrs = o.headers; return {status: 200, ok: true, headers: {get: () => "v2"}, json: async () => { throw Error("truncated"); }}; });
            await load(false);
            assert.equal(areaState("monitor"), "stale");
            assert.equal(ETAG, "");
            setFetch(async (_, o) => { hdrs = o.headers; return {status: 304}; });
            await load(false);
            assert(!("If-None-Match" in hdrs));
            assert.equal(areaState("monitor"), "stale");
            let resolveOld;
            setFetch(() => new Promise(r => { resolveOld = r; }));
            const pOld = load(false);
            advance(10000);
            setFetch(async () => ({status: 200, ok: true, headers: {get: () => "v3"}, json: async () => mkWall(t0 + 10, "crit", t0 + 190)}));
            await load(false);
            assert.equal(areaState("monitor"), "crit");
            resolveOld({status: 200, ok: true, headers: {get: () => "v1"}, json: async () => mkWall(t0, "ok", t0 + 180)});
            await pOld;
            assert.equal(areaState("monitor"), "crit");
            const tSent = getClock() / 1000;
            setFetch(async () => { advance(200000); return {status: 200, ok: true, headers: {get: () => "v4"}, json: async () => mkWall(tSent, "ok", tSent + 180)}; });
            await load(false);
            assert.equal(ANCHOR.sentMonoMs, tSent * 1000);
            assert.equal(areaState("monitor"), "stale");
          })().catch(fail);
        })();`, env);
        """
        subprocess.run(["node", "-e", wall_js, os.path.join(FILES, "static", "wall-page.js")], check=True)

    def test_gate4_5_copy_and_save_recompute_at_click(self):
        Gate3.expiring(self)
        self.js(self.model(), """
          (async () => {
            nodesPanel = realPanel;
            const painted = [], saved = [], copies = [];
            document.createTextNode = t => t; document.body = el();
            document.addEventListener = () => {}; document.querySelector = () => null; document.querySelectorAll = () => [];
            window.addEventListener = () => {};
            document.createElement = tag => Object.assign(el(tag), {
              setAttribute(){},
              append(...xs) { xs.forEach(x => { if (x != null) this.children.push(x); }); },
              classList: {add(){}, remove(){}, toggle(){}, contains(){ return false; }},
              getContext:()=>({scale(){}, fillRect(){}, fillText(t){painted.push(t);},
                measureText(t){return {width:t.length*6};}}),
              toBlob: cb => cb(new Blob([painted.join(" ")])), toDataURL:()=>painted.join(" "),
              click(){saved.push(this.href);}
            });
            window.ClipboardItem = globalThis.ClipboardItem = class { constructor(parts){this.parts=parts;} };
            window.isSecureContext = true;
            globalThis.navigator = {clipboard:{write:async items => copies.push(items[0].parts)}};
            loadPortal();
            openCard([F.nodes[0]]);
            const buttons = P.ov.querySelectorAll("button");
            const shareBtn = buttons.find(b => b.className && b.className.includes("share-teams"));
            assert(painted.includes("UP")); painted.length = 0; advance(6);
            shareBtn.listeners.click({ preventDefault() {}, stopPropagation() {} });
            await new Promise(r => setTimeout(r, 0));
            assert((await (await copies[0]["text/plain"]).text()).startsWith("[UNKNOWN]"));
            assert((await (await copies[0]["text/html"]).text()).includes("[UNKNOWN]"));
            assert((await (await copies[0]["image/png"]).text()).includes("UNKNOWN"));
          })();
        """)

    def test_gate4_6_down_and_conditions_ignore_vcenter(self):
        self.rows[0]["Status"] = 2
        base = self.model()
        for power in ("poweredOn", "poweredOff", "suspended"):
            fm = self.model(view([vm("app.corp.example.mil", power=power)], self.now, age=179))
            self.assertEqual(by_name(fm)["APP"][18:], by_name(base)["APP"][18:])
            self.assertEqual(fm["verdict"], base["verdict"])
            self.assertEqual(fm["next_expiry"], base["next_expiry"])
            self.assertEqual(wf.conds(fm, self.now), wf.conds(base, self.now))
            self.assertNotIn("vCenter", str(wf.conds(fm, self.now)))

    def test_gate4_7_unknown_status_suppresses_up_text(self):
        self.rows[0].update(Status=True, StatusDescription="Node status is Up.")
        self.js(self.model(), """
          const fields = cardDetails(F.by["1"], shown(F.by["1"])).filter(Boolean);
          assert(fields.some(([k,v]) => k === "SolarWinds says" && !v.includes("Node status is Up.")));
          assert(!fields.find(([k]) => k === "Status")[1].includes("Up"));
        """)

    def test_gate4_8_future_poll_stays_unknown(self):
        row = dict(self.rows[0], LastSync=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now + 181)))
        sn = snap([row], now=self.now, age=0)
        for elapsed in (0, 61):
            self.assertEqual(wf.model(sn, None, OPTS, self.now + elapsed)["nodes"][0][18:], ["unk", None])

    def test_gate4_9_keyset_survives_deletion_and_probes_cap(self):
        class Changing(FakeClient):
            def query(client, swql, params=None):
                if client.q:
                    client.rows = client.rows[1:]
                return super().query(swql, params)
        rows = [sw_row(i, str(i), status=2 if i == 1001 else 1) for i in range(1, 1003)]
        client = Changing(rows)
        read, cut, _ = wf.read_nodes(client, OPTS)
        self.assertFalse(cut)
        self.assertEqual([r["NodeID"] for r in read if r["Status"] == 2], [1001])
        self.assertIn("WHERE N.NodeID >= @last ORDER BY N.NodeID", client.q[-1][0])
        for length in (1000, 1001):
            client = FakeClient(rows[:length])
            read, cut, _ = wf.read_nodes(client, dict(OPTS, max_nodes=1000))
            self.assertEqual((len(read), cut), (1000, length > 1000))
            self.assertIn("SELECT TOP 2 ", client.q[1][0])
            if length == 1000:
                self.assertIn("N.NodeID > @last", client.q[-1][0])

    def test_gate4_10_unreadable_membership_blocks_recovery(self):
        for field in ("ContainerID", "MemberPrimaryID"):
            for bad in (None, True, 1.5, "?", []):
                members = [dict(ContainerID=1, MemberPrimaryID=1, MemberEntityType="Orion.Nodes")]
                members.append(dict(members[0], **{field: bad}))
                client = FakeClient(self.rows, {"list":[dict(ContainerID=1, Name="Service", Status=2)], "members":members})
                fm = wf.model(wf.Reader(lambda: client, OPTS).read_once(), None, OPTS, self.now)
                self.assertFalse(fm["complete"], (field, bad))
                self.assertFalse(wf.conds(fm, self.now)[1])

    def test_gate4_11_membership_deadline_blocks_recovery(self):
        sn = snap(self.rows, self.groups, self.now)
        sn["groups_at"] = self.now - wf.GROUPS_EVERY - 2 * OPTS["seconds"] + 1
        fm = wf.model(sn, None, OPTS, self.now)
        self.assertEqual(fm["verdict"]["valid_until"], self.now + 1)
        self.assertEqual(fm["groups"][0][3]["valid_until"], self.now + 1)
        self.assertFalse(wf.conds(fm, self.now + 1)[1])
        fm = wf.model(sn, None, OPTS, self.now + 2)
        self.assertTrue(all(g[3]["state"] == "stale" for g in fm["groups"]))
        self.assertEqual(by_name(fm)["APP"][18], "up")
        self.rows[1]["Status"] = 2
        fm = wf.model(sn, None, OPTS, self.now + 2)
        self.assertEqual(by_name(fm)["DB"][18], "down")
        self.assertEqual(wf.conds(fm, self.now + 2), ([], []))

    def test_gate4_12_slow_inventory_cannot_suppress_outage(self):
        self.rows[1]["Status"] = 2
        for age in (0, 179, 240):
            fm = self.model(view([vm("db.corp.example.mil", power="poweredOff")], self.now, age=age))
            area, _ = StaleNeverGreen().area(fm, self.now)
            self.assertEqual((area["state"], area["up"], area["valid_until"]), ("crit", 1, self.now + 150))

    def test_gate4_12_slow_vcenter_poll_does_not_refresh_old_page(self):
        import wall_live as wl
        clock = [float(self.now)]
        class SlowVc(object):
            kind = "vcenter"
            name = "vc01.corp.example.mil"
            key = "vcenter:vc01.corp.example.mil"
            def poll(self2):
                page1 = clock[0]
                v1 = dict(vm("db.corp.example.mil", power="poweredOff", hb=None), _read_at=page1)
                clock[0] += 240.0
                v2 = dict(vm("app.corp.example.mil", power="poweredOn", hb="green"), _read_at=clock[0])
                return {"hosts": [], "clusters": [], "datastores": [], "vms": [v1, v2]}
            def close(self2):
                pass
        col = wl.Collector([SlowVc()], seconds=60, clock=lambda: clock[0])
        col.cycle()
        v = col.view()
        self.assertEqual(v["sources"]["vcenter:vc01.corp.example.mil"]["fleet_read_at"], float(self.now))
        self.rows[1].update(Status=2, IPAddress="192.0.2.11")
        fm = wf.model(snap(self.rows, self.groups, clock[0], age=0), v, OPTS, clock[0])
        self.assertEqual((by_name(fm)["DB"][18], fm["cmp"]["vc_read"]), ("down", False))

    def test_current_unique_override_and_expiry(self):
        self.rows[1].update(Status=2, IPAddress="192.0.2.11")
        guest = vm("db.corp.example.mil", power="poweredOff")
        vc = view([guest], self.now)
        other = view([], self.now, age=179, name="vc02.corp.example.mil")["sources"]
        vc["sources"].update(other)
        fm = self.model(vc)
        db = by_name(fm)["DB"]
        self.assertEqual(db[18:], ["off", self.now + 1])
        self.assertRegex(db[8], r"^Powered off \(vCenter, as of \d\d:\d\d\)$")
        self.assertEqual((fm["verdict"]["state"], fm["verdict"]["valid_until"]), ("ok", self.now + 1))
        self.js(fm, """
            const n = F.by["2"]; assert.equal(shown(n), "off"); assert(share(n).phrase.startsWith("Powered off (vCenter, as of "));
            api.feed = k => k.startsWith("vc:") ? {} : null; api.feedFresh = () => "stale";
            assert.equal(shown(n), "unk"); assert.equal(gState(F.groups[n.g]).st, "stale");
            api.feed = () => null;
            advance(1); assert.equal(shown(n), "unk"); assert.equal(share(n).st, "UNKNOWN");
        """)
        for bad in (dict(at=None), dict(at=self.now-180), dict(state="error"), dict(snap={}),
                    dict(snap={"vms": [guest]})):
            other_row = next(iter(other.values()))
            backup = dict(other_row)
            other_row.update(bad)
            self.assertEqual(by_name(self.model(vc))["DB"][18], "down", bad)
            other_row.update(backup)
        self.rows[0]["_read_at"] = self.now - 240
        self.assertEqual(by_name(self.model(vc))["DB"][18], "down")
        del self.rows[0]["_read_at"]
        other_row["aliases"] = ["vc03.corp.example.mil"]
        self.assertEqual(by_name(self.model(vc))["DB"][18], "down")
        del other_row["aliases"]
        other_row["vcenter_omitted"] = True
        self.assertEqual(by_name(self.model(vc))["DB"][18], "down")
        del other_row["vcenter_omitted"]
        guest["_read_at"] = self.now - 240
        self.assertEqual(by_name(self.model(vc))["DB"][18], "down")
        del guest["_read_at"]
        self.rows[0]["IPAddress"] = "192.0.2.11"
        self.assertEqual(by_name(self.model(vc))["DB"][18], "down")
        self.rows[0]["IPAddress"] = "192.0.2.10"
        for name, ip, verdict in (("DB", "", "down"), ("DB", "192.0.2.11", "off"),
                                  ("other.corp.example.mil", "192.0.2.11", "down"),
                                  ("db.corp.example.mil", "192.0.2.99", "down")):
            inventory = view([vm(name, ip=ip, power="poweredOff")], self.now)
            self.assertEqual(by_name(self.model(inventory))["DB"][18], verdict)

    def test_gate4_13_vcenter_inventory_only(self):
        fm = self.model(view([vm("extra", hb="green", tools="guestToolsNotRunning")], self.now))
        self.assertEqual(fm["verdict"]["total"], 2)
        self.js(fm, """
          const n = F.nodes.find(n => n.vconly);
          assert.equal(shown(n), "info"); assert.equal(share(n).st, "INFO");
          assert.equal(gState(F.groups[n.g]).st, "info"); assert.equal(counts().up, 2);
          assert(coverageCurrent()); advance(180); assert(!coverageCurrent());
        """)

    def test_gate4_14_unique_exact_match_only(self):
        for guests, note in (([vm("APP")], ""), ([vm("other", guest="APP.CORP.EXAMPLE.MIL.")], "1"),
                             ([vm("other", ip="192.0.2.10")], "1"),
                             ([vm("app.corp.example.mil"), vm("other", ip="192.0.2.10")], "")):
            self.rows[1]["IPAddress"] = "192.0.2.11"
            fm = self.model(view(guests, self.now))
            self.assertEqual(by_name(fm)["APP"][9], note)
        self.js(self.model(view([vm("app.corp.example.mil")], self.now)), """
          openCard([F.by["1"]]);
          const note = "vCenter says: powered on · heartbeat OK, as of " + hm((data.now-20)*1000);
          assert(panel.text.includes(note)); assert(window.SAWallFleet.nodes.html(panel.rows,panel.ctx).includes(note));
          openCard([F.by["2"]]); assert(!panel.text.includes("vCenter says:")); assert(!card().includes("vCenter says:"));
        """)
        vc = view([vm("app.corp.example.mil")], self.now)
        vc["sources"]["vcenter:b"] = dict(kind="vcenter", state="never", at=None)
        self.assertEqual(by_name(self.model(vc))["APP"][9], "")

    def test_gate4_15_non_unicast_ips_never_match(self):
        self.rows[0]["Status"] = 2
        for addr in ("::", "0.0.0.0", str(__import__("ipaddress").IPv4Address(0x00010203)), "::ffff:127.0.0.1", "fe80::1", "127.0.0.1", str(__import__("ipaddress").IPv4Address(0xE0000001)), "::1", "169.254.1.2"):
            self.rows[0]["IPAddress"] = addr
            fm = self.model(view([vm("other", ip=addr, power="poweredOff")], self.now))
            self.assertEqual(by_name(fm)["APP"][18], "down", addr)
            self.assertEqual(by_name(fm)["APP"][9], "", addr)


    @unittest.skipUnless(shutil.which("node"), "no node")
    def test_gate4_16_storage_keeps_current_metric_after_area_expires(self):
        script = r"""
        const fs = require("fs"), assert = require("assert");
        const document = {getElementById: () => ({getAttribute() {}})}, window = {fetch() {}};
        const code = fs.readFileSync(process.argv[1], "utf8").split('  sec.addEventListener("click"')[0];
        eval(code + `
          const t = Date.now() / 1000;
          D0 = {now: t - 5, areas: [{id: "storage", state: "ok", big: "70 %",
                unit: "used · aggr2", metric: {asof: t-5, state: "ok"}, ok_until: t - 1}]};
          D = JSON.parse(JSON.stringify(D0)); aged();
          const a = D.areas[0];
          assert.deepEqual([a.state, a.big, a.unit, a.metric.state], ["stale", "70 %", "used · aggr2", "ok"]);
        })();`);
        """
        subprocess.run(["node", "-e", script, os.path.join(FILES, "static", "portal-looks.js")], check=True)

    def test_gate4_17_settings_only_when_enabled(self):
        from unittest.mock import patch
        from test_netapp_live import cfg_for
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(wf, "opts_of") as parse:
                for wall, monitor in (("0", {"seconds": float("inf")}), ("1", None)):
                    cfg_for(tmp, PORTAL_WALL=wall, PORTAL_WALL_MONITOR_OPTS=monitor)
                parse.assert_not_called()
        for key, low, high in (("seconds",60,3600), ("max_nodes",100,50000), ("poll_stale_minutes",5,1440)):
            for value in (float("inf"), None, "invalid"):
                opts, notes = wf.opts_of({key: value})
                self.assertEqual(opts[key], wf.DEFAULTS[key])
                self.assertTrue(notes)
            for value, expected in ((-100, low), (10**20, high)):
                self.assertEqual(wf.opts_of({key: value})[0][key], expected)

    def test_follower_does_not_register_as_monitor_viewer(self):
        from unittest.mock import Mock, patch
        from site_portal import WallLive
        live = Mock()
        live.cfg.wall_opts = {"seconds":60}
        live.viewed.side_effect = lambda: WallLive.viewed(live)
        with patch("site_portal.time.sleep", side_effect=[None, KeyboardInterrupt]), self.assertRaises(KeyboardInterrupt):
            WallLive.follow(live)
        live.nal.viewed.assert_called_once()
        live.fleet.viewed.assert_not_called()


class Gate5(unittest.TestCase):
    setUp = Gate.setUp
    js = Gate.js
    model = Gate3.model
    delivered = Gate4.delivered
    role = Path(FILES).parent




    def test_gate5_5_hit_current_row(self):
        self.js(self.model(), """
          const old = F.groups[0];
          LAY.blocks = [{g:old,name:old.name,kind:old.kind,keys:old.nodes.map(n=>n.key),x:0,y:0,top:10,w:100,rows:1,per:10}];
          P.cv = {clientWidth:100,getBoundingClientRect:()=>({left:0,top:0,width:100})};
          data.nodes[0][18] = "down"; F = adapt(data);
          const latest = hit({clientX:1,clientY:12}).n;
          assert.strictEqual(latest,F.by[old.nodes[0].key]); assert.equal(shown(latest),"down");
        """)


    def test_gate5_7_membership_cursor(self):
        members = [dict(ContainerID=1, MemberPrimaryID=i, MemberEntityType="Orion.Nodes") for i in range(1,1003)]
        class Changing(FakeClient):
            def query(client, query, params=None):
                page = super().query(query, params)
                if "FROM Orion.ContainerMembers" in query and len(members) == 1002:
                    members.pop(0)
                return page
        client = Changing([], {"list": [dict(ContainerID=1, Name="DB", Status=2)], "members": members})
        groups = wf.read_groups(client, OPTS)
        self.assertIn("1001", groups["members"])
        self.assertFalse(groups["cut"])
        self.assertIn("ContainerID > @container OR (ContainerID = @container AND MemberPrimaryID > @member)", client.q[-1][0])
        self.assertTrue(client.q[-1][0].endswith("ORDER BY ContainerID, MemberPrimaryID"))

    def test_gate5_11_contradictory_status(self):
        self.rows[0].update(Status=2, PercentLoss=0, StatusDescription="Node status is Up.")
        self.js(self.model(), """
          const n = F.by["1"], fields = cardDetails(n, shown(n));
          assert(!JSON.stringify(fields).includes("Node status is Up."));
          assert(fields.some(r=>r && r[0]==="SolarWinds says"));
          openCard([n]); assert(!panel.text.includes("Node status is Up."));
        """)

    def test_gate5_12_conflicting_node_id(self):
        self.rows = [sw_row(1,"A-down",2),sw_row(1,"Z-up")]
        fm = self.model()
        self.assertEqual([r[18] for r in fm["nodes"] if r[13]=="1"], ["unk"])
        self.assertFalse(fm["complete"])

    def test_gate5_13_invalid_deadlines(self):
        self.js(self.delivered(), """
          for (const bad of ["invalid","Infinity",null]) {
            data.wall.fleet.valid_until = bad;
            data.nodes[0][19] = data.groups[0][3].valid_until = bad;
            F = adapt(data);
            assert.deepEqual([shown(F.nodes[0]),gState(F.groups[0]).st], ["unk","stale"]);
          }
        """)

    def test_gate5_14_setting_types(self):
        from test_netapp_live import cfg_for
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp)/"settings.json"
            for url in ([],{},123):
                settings.write_text(json.dumps({"PORTAL_WALL_MONITOR_OPTS":{"swis_url":url}}))
                cfg = cfg_for(tmp, PORTAL_SETTINGS=str(settings))
                self.assertFalse(cfg.wall_fleet)
                self.assertTrue(cfg.wall_fleet_notes)
            for switch in (1, [], None, "invalid"):
                settings.write_text(json.dumps({"PORTAL_WALL_MONITOR_OPTS": switch}))
                cfg = cfg_for(tmp, PORTAL_SETTINGS=str(settings))
                self.assertFalse(cfg.wall_fleet)
            for key, value in (("seconds",True),("max_nodes",200.5),("groups",[2]),("vm_match",None),("group_by",[])):
                opts, notes = wf.opts_of({key:value})
                self.assertEqual(opts[key],wf.DEFAULTS[key])
                self.assertTrue(notes,key)

    def test_gate5_15_history_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"since.json"
            for value in (float("inf"),float("nan"),10**400,-1):
                path.write_text(json.dumps({"d":{"sw:1":["d",value,True]},"at":{"sw:":value}}))
                history = wf.Since(path)
                self.assertEqual((history.d,history.last),({},{}))

    def test_gate5_16_surrogate_response_bytes(self):
        from site_portal import WallLive
        from test_netapp_live import cfg_for
        self.groups["list"][0][1] = "DB\ud800"
        self.rows[0].update(Caption="WEB\ud800", Status=2)
        fm = self.model()
        overview = wm.build(None, None, None, {}, wm.Tracker(), self.now, fleet=fm)
        for model in (fm, overview):
            self.assertIn("DB\ufffd".encode(), json.dumps(model, ensure_ascii=False).encode("utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfg_for(tmp, PORTAL_WALL_MONITOR_OPTS={})
            live = WallLive(cfg, None, fleet=Gate.live(self, snap(self.rows, self.groups, self.now)).fleet.reader)
            for body in (live.answer()[1], live.fleet.answer(live.collector)[1]):
                self.assertIn("DB\ufffd", str(json.loads(body)))
                body.encode("utf-8")
        self.js(self.model(), r'assert.equal(encoded("DB\ud800"), "DB%EF%BF%BD");')

    def test_gate5_18_solarwinds_ca_is_private(self):
        import yaml
        tasks = yaml.safe_load((self.role/"tasks/wall_monitor.yml").read_text())
        copy = next(t["ansible.builtin.copy"] for t in tasks if t.get("ansible.builtin.copy",{}).get("src")=="{{ portal_solarwinds_ca_file }}")
        self.assertNotIn("/trust.d/",copy["dest"])
        import site_portal as sp
        from unittest.mock import patch
        from test_netapp_live import cfg_for
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfg_for(tmp, PORTAL_NETMAP="0", PORTAL_WALL_MONITOR_OPTS={"swis_url":"https://swis.corp.example.mil", "ca":"/app/solarwinds-monitor.pem"},
                          PORTAL_SWIS_LOGIN=json.dumps({"user": "reader", "password": "example"}))
            with patch.object(sp.site_aap, "Api") as aap, patch.object(site_swis, "Client") as swis:
                sp.Aap(cfg)
                sp.WallLive(cfg, None).fleet.reader.client_fn()
                self.assertTrue(aap.call_args.args[0]["verify"])
                self.assertEqual(aap.call_args.kwargs["ca_path"], "")
                self.assertEqual(swis.call_args.kwargs["ca_path"], "/app/solarwinds-monitor.pem")

    def test_gate5_19_deploy_assert_only_when_enabled(self):
        import yaml
        tasks = yaml.safe_load((self.role/"tasks/main.yml").read_text())
        assertion = next(t for t in tasks if t.get("ansible.builtin.include_tasks") == "wall_monitor.yml")
        self.assertEqual(assertion["when"], "_portal_wall_monitor | bool")

    def test_gate5_20_monitor_default_on(self):
        import yaml
        self.assertIs(yaml.safe_load((self.role/"defaults/main.yml").read_text())["portal_wall_monitor"], True)


class MonitorIsolationFixes(unittest.TestCase):
    setUp = Gate.setUp
    js = Gate.js

    def test_duplicate_on_page_boundary(self):
        rows = [sw_row(i, str(i)) for i in range(1, 1001)]
        rows.append(dict(rows[-1], Status=2))
        reader = FakeClient(rows)
        read, cut, _ = wf.read_nodes(reader, OPTS)
        self.assertFalse(cut)
        self.assertEqual([r["Status"] for r in read if r["NodeID"] == 1000], [1, 2])
        fm = wf.model(snap(read, now=self.now), None, OPTS, self.now)
        self.assertEqual(by_name(fm)["1000"][3], wf.UNKNOWN)
        limited = dict(OPTS, max_nodes=1000)
        read, cut, _ = wf.read_nodes(FakeClient(rows), limited)
        self.assertTrue(cut)
        self.assertEqual(by_name(wf.model(snap(read, cut=cut), None, limited, self.now))["1000"][3], wf.UNKNOWN)


        # An ID fills a whole page. Keep the duplicate verdict, then advance to the next ID.
        reader = FakeClient([rows[0]] * 6 + rows[1:3])
        read, _, _ = wf.read_nodes(reader, dict(OPTS, page=2))
        self.assertEqual({r["NodeID"] for r in read}, {1, 2, 3})
        self.assertEqual(by_name(wf.model(snap(read), None, OPTS, self.now))["1"][3], wf.UNKNOWN)
        crowded = [dict(rows[0], cp_group=g) for g in ["App"] * 4 + ["DB"]] + rows[1:3]
        opts = dict(OPTS, page=2, group_by="custom:Service")
        read, cut, _ = wf.read_nodes(FakeClient(crowded), opts, "Service")
        fm = wf.model(snap(read, cut=cut), None, opts, self.now)
        self.assertEqual({g[0]: g[3]["state"] for g in fm["groups"] if g[1] == "c"}, {"App": "stale", "DB": "stale"})


    def test_duplicate_claims_every_service(self):
        rows = [sw_row(1, "WEB", cp="DB"), sw_row(2, "DB", cp="App"), sw_row(2, "DB", cp="DB")]
        fm = wf.model(snap(rows, now=self.now), None, dict(OPTS, group_by="custom:Service"), self.now)
        self.assertEqual(by_name(fm)["DB"][3], wf.UNKNOWN)
        self.assertEqual({g[0]: g[3]["state"] for g in fm["groups"] if g[1] == "c"}, {"App": "stale", "DB": "stale"})
        self.assertFalse(wf.conds(fm, self.now)[1])

    def test_valid_identity_at_each_intake(self):
        for bad in ("", 0, True, 1.0, " 1", None, "0001", "12345678901"):
            with self.subTest(bad=bad):
                fm = wf.model(snap([dict(self.rows[0], NodeID=bad)]), None, OPTS, self.now)
                self.assertFalse(fm["complete"])
                self.assertEqual(fm["counts"]["u"], 0)
                groups = {"list": [{"ContainerID": bad, "Name": "DB"}], "members": []}
                self.assertTrue(wf.read_groups(FakeClient([], groups), OPTS)["cut"])
        for good in (1, "1", "1234567890", 10**11):
            self.assertTrue(wf.valid_id(good))

    def test_malformed_vm_evidence(self):
        from test_netapp_live import cfg_for
        from site_portal import WallLive
        from types import SimpleNamespace
        vc = view([vm("db.corp.example.mil", hb=["green"], ip=["192.0.2.1", {}])], self.now)
        vms, _ = wf.vcenter_vms(vc, self.now)
        self.assertIsNone(vms[0]["heartbeat"])
        self.assertEqual(vms[0]["ip"], ["192.0.2.1"])
        self.rows[1]["Status"] = 2
        reader = SimpleNamespace(snapshot=lambda: snap(self.rows, self.groups, self.now), viewed=lambda: None)
        with tempfile.TemporaryDirectory() as tmp:
            live = WallLive(cfg_for(tmp, PORTAL_WALL_MONITOR_OPTS={}), None, collector=SimpleNamespace(view=lambda: vc), fleet=reader)
            self.assertEqual(live.fleet.answer(live.collector)[0], 200)
            self.assertEqual(live.model()["fleet"]["state"], "crit")
            self.assertNotIn("monitor", [a["id"] for a in live.summary()["areas"]])
            from unittest.mock import patch
            with patch("time.time", return_value=self.now):
                code, overview, tag = live.answer()
                self.assertEqual(code, 200)
                self.assertNotIn("seq", json.loads(overview))
                self.assertEqual(live.answer(tag), (304, "", tag))
                base = WallLive(cfg_for(tmp), None, collector=live.collector)
                self.assertEqual(live.summary(), base.summary())


    def test_boot_persists_across_wall_starts(self):
        from test_netapp_live import cfg_for
        from site_portal import WallLive
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfg_for(tmp, PORTAL_WALL_MONITOR_OPTS={})
            first, second = [WallLive(cfg, None).fleet for _ in range(2)]
            self.assertEqual(second.boot, first.boot + 1)
            self.assertEqual((Path(cfg.data) / "wall-fleet-boot").read_text(), str(second.boot))
            for board in (first, second):
                code, body = board.answer(None)
                self.assertEqual((code, json.loads(body)["boot"], json.loads(body)["seq"]), (404, board.boot, 1))

    def test_ordered_board_after_restart(self):
        fm = wf.model(snap(self.rows, self.groups, self.now), None, OPTS, self.now)
        self.js(fm, """
          (async () => {
            async function reply(boot, seq, status=200) {
              globalThis.fetch = async () => ({ok:status===200,status,json:async()=>({...data,boot,seq,title:boot+"/"+seq})});
              await load(false);
            }
            await reply(9, 12); await reply(9, 11); assert.equal(F.title, "9/12");
            await reply(10, 1); assert.equal(F.title, "10/1");
            await reply(9, 20, 503); assert.equal(FAIL, "");
            await reply(10, 3, 503); assert(FAIL);
            await reply(10, 2); assert(FAIL);
            await reply(10, 4); assert.equal(FAIL, ""); assert.equal(F.title, "10/4");
          })();
        """)


NODE_JS = r"""
const fs = require("fs"), vm = require("vm");
const doc = {createElement: () => ({getContext: () => null, style: {}}), fonts: null};
const ctx = {setInterval(){}, window: {}, document: doc, navigator: {}, console: console};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx);
const N = ctx.window.SAWallFleet.nodes;
const L = JSON.parse(process.argv[3]), c = JSON.parse(process.argv[4]);
process.stdout.write(JSON.stringify({text: N.text(L, c), html: N.html(L, c), line: L.map(N.line)}));
"""


@unittest.skipUnless(shutil.which("node"), "no node")
class Gate7(unittest.TestCase):
    setUp = Gate.setUp
    js = Gate.js
    model = Gate3.model
    delivered = Gate4.delivered

    def test_map_ca_source_survives_monitor_cleanup(self):
        import yaml
        from jinja2 import Environment
        env = Environment()
        env.filters["bool"] = bool
        tasks = yaml.safe_load((Path(FILES).parent / "tasks/main.yml").read_text())
        cfg = dict(portal_config_dir="/etc/site-portal", _portal_netmap=True, _portal_wall_monitor=False)
        source = cfg["portal_solarwinds_ca_file"] = cfg["portal_config_dir"] + "/app/solarwinds-monitor.pem"
        for task in tasks:
            file = task.get("ansible.builtin.file", {})
            if file.get("state") == "absent" and env.from_string(file["path"]).render(cfg) == source:
                self.assertFalse(env.compile_expression(task["when"])(**cfg), task["name"])

    def test_container_status_blocks_recovery(self):
        for status in (2, 0, None):
            with self.subTest(status=status):
                self.groups["list"][0][2] = status
                fm = self.model()
                self.assertNotEqual(fm["groups"][0][3]["state"], "ok")
                self.assertFalse(wf.conds(fm, self.now)[1])

    def test_contradictory_up_node_is_unknown(self):
        for field, value in (("StatusDescription", "Node status is Down."), ("PercentLoss", 100), ("ResponseTime", -1)):
            with self.subTest(field=field):
                self.rows = [dict(sw_row(1, "APP"), **{field: value}), sw_row(2, "DB")]
                fm = self.model()
                self.assertEqual(by_name(fm)["APP"][18:], ["unk", None])
                self.assertFalse(wf.conds(fm, self.now)[1])

    def test_conflicting_container_names_taint_each_service(self):
        self.rows[0] = sw_row(1, "APP", 2)
        self.groups = {"list": [[1, "DB", 1], [1, "App", 1], [2, "DB", 1]], "members": {"1": [1], "2": [2]}}
        fm = self.model()
        self.assertFalse(fm["complete"])
        self.assertEqual({g[0]: (g[2], g[3]["state"], g[3]["total"]) for g in fm["groups"] if g[1] == "g"},
                         {"App": (wf.UNKNOWN, "stale", 1), "DB": (wf.UNKNOWN, "stale", 2)})
        self.assertEqual(wf.conds(fm, self.now), ([], []))
        self.assertEqual(wf.summary(fm)["worst"], [])

    def test_duplicate_blank_group_claim(self):
        rows = [sw_row(1, "WEB"), sw_row(2, "DB", 2, cp="App"), sw_row(2, "DB", 2, cp="")]
        fm = wf.model(snap(rows, now=self.now), None, dict(OPTS, group_by="custom:Service"), self.now)
        self.assertEqual([(g[0], g[3]["state"], g[3]["total"]) for g in fm["groups"]],
                         [("App", "stale", 1), (wf.NO_GROUP, "stale", 2)])
        self.assertFalse(wf.conds(fm, self.now)[1])

    def test_keyboard_before_fleet_response(self):
        self.js(self.model(), """
          F = null; api.S.area = "monitor"; B = el(); B.isConnected = true; P.cv = el();
          document.addEventListener = (type, fn) => {document[type] = fn;};
          wire();
          for (const key of ["ArrowRight", "ArrowLeft", "Enter", " "]) {
            const e = {key, target: {matches: () => true, closest: () => null},
                       preventDefault: () => assert.fail("handled key before first response")};
            document.keydown(e); B.listeners.keydown(e);
          }
        """)

    def test_missing_fleet_renderer_disables_monitor(self):
        fm = self.delivered()
        fm["missingRenderer"] = True
        self.js(fm, """
          assert(!api.areaOn("monitor"));
          assert(!api.areaList().some(a => a.id === "monitor" && a.on));
        """)


class MonitorAllowList(unittest.TestCase):
    def setUp(self):
        self.now = time.time()

    def model(self, rows, containers=(), members=None, **opts):
        groups = {"list": containers, "members": members or {}}
        return wf.model(snap(rows, groups, self.now), None, dict(OPTS, **opts), self.now)

    def test_row4_container_verdict_reaches_area_and_recovery(self):
        for status, state, label in ((14, "warn", "warning"), (3, "warn", "warning"),
                                     (2, "crit", "down"), (0, "stale", "unknown")):
            with self.subTest(status=status):
                fm = self.model([sw_row(1, "DB01")], [(10, "DB", status)], {"1": [10]})
                for verdict in (fm["groups"][0][3], wf.summary(fm)):
                    self.assertEqual((verdict["state"], verdict["label"]), (state, label))
                self.assertFalse(wf.conds(fm, self.now)[1])

    def test_row5_contradictory_node_is_grey(self):
        cases = [(22, "Node status is Down.", 100, -1)]
        cases.extend((1, desc, 0, -2) for desc in ("Node status is Unknown.", "Node status is Unreachable.",
                     "Node status is Critical.", "A" * 80 + " Node status is Down."))
        for status, desc, loss, rt in cases:
            with self.subTest(status=status, desc=desc):
                node = dict(sw_row(1, "DB01", status, loss=loss, rt=rt), StatusDescription=desc)
                fm = self.model([node], [(10, "DB", 1)], {"1": [10]})
                self.assertEqual(fm["nodes"][0][18:], ["unk", None])
                self.assertEqual(fm["groups"][0][3]["state"], "stale")
                self.assertFalse(wf.conds(fm, self.now)[1])

    def test_each_up_requirement_is_independently_necessary(self):
        for field, value in (("Status", 22), ("Status", 3), ("StatusDescription", "A" * 80 + " Warning"),
                             ("PercentLoss", 101), ("PercentLoss", None), ("ResponseTime", -2), ("ResponseTime", None)):
            with self.subTest(field=field, value=value):
                node = dict(sw_row(1, "DB01"), **{field: value})
                fm = self.model([node], [(10, "DB", 1)], {"1": [10]})
                self.assertEqual(fm["nodes"][0][18:], ["unk", None])
                self.assertFalse(wf.conds(fm, self.now)[1])

    def test_row6_container_claims_include_blank_and_filtered_names(self):
        cases = [([(1, "DB", 1), (1, "", 2)], [sw_row(1, "DB01")], {"1": [1]}, []),
                 ([(1, "App", 1), (1, "", 1)], [sw_row(1, "WEB"), sw_row(2, "DB", 2)], {"2": [1]}, []),
                 ([(1, "DB", 1), (1, "App", 1)], [sw_row(1, "WEB"), sw_row(2, "DB", 2)], {"2": [1]}, ["App"])]
        for containers, nodes, members, groups in cases:
            with self.subTest(containers=containers):
                fm = self.model(nodes, containers, members, groups=groups)
                self.assertEqual([(g[3]["state"], g[3]["total"]) for g in fm["groups"]],
                                 [("stale", 1), ("stale", len(nodes))])
                self.assertFalse(fm["complete"])
                self.assertFalse(wf.conds(fm, self.now)[1])

    def test_row7_filtered_node_claim_reaches_ungrouped(self):
        rows = [sw_row(1, "WEB", cp=""), sw_row(2, "DB", 2, cp="App"), sw_row(2, "DB", 2, cp="Other")]
        fm = self.model(rows, group_by="custom:Service", groups=["App"])
        self.assertEqual([(g[0], g[3]["state"], g[3]["total"]) for g in fm["groups"]],
                         [("App", "stale", 1), (wf.NO_GROUP, "stale", 2)])
        self.assertFalse(wf.conds(fm, self.now)[1])


@unittest.skipUnless(shutil.which("node"), "no node")
class Gate8(unittest.TestCase):
    setUp = Gate.setUp
    js = Gate.js
    model = Gate3.model

    def test_up_description_requires_a_whole_up_word(self):
        self.groups = {"list": [[10, "DB", 1]], "members": {"1": [10]}}
        for desc, up in (("Knotenstatus: Unbekannt.", False), ("Node is not responding.", False),
                         ("Backup", False), ("", True), ("Node status is Up.", True), ("node status is up", True),
                         ("Node status: UP.", False), ("Node is down (previous status: Up).", False),
                         ("Node status is unknown; last known status was Up.", False)):
            with self.subTest(desc=desc):
                self.rows = [dict(sw_row(1, "DB01"), StatusDescription=desc)]
                fm = self.model()
                self.assertEqual(fm["nodes"][0][18], "up" if up else "unk")
                self.assertEqual(fm["groups"][0][3]["state"], "ok" if up else "stale")
                self.assertEqual(bool(wf.conds(fm, self.now)[1]), up)

    def test_mixed_case_membership_keeps_down_node_in_db(self):
        self.rows = [sw_row(1, "DB01"), sw_row(2, "DB02", 2)]
        client = FakeClient(self.rows, {"list": [dict(ContainerID=10, Name="DB", Status=1)],
                            "members": [dict(ContainerID=10, MemberPrimaryID=i, MemberEntityType=t)
                                        for i, t in [(1, "Orion.Nodes"), (2, "orion.nodes")]]})
        self.groups = wf.read_groups(client, OPTS)
        self.assertEqual(self.groups["members"], {"1": [10], "2": [10]})
        fm = self.model()
        self.assertEqual(fm["groups"][0][3]["state"], "crit")
        self.assertFalse(wf.conds(fm, self.now)[1])

    def test_load_without_abort_controller(self):
        self.js(self.model(), """
          (async () => {
            delete globalThis.AbortController;
            let calls = 0;
            globalThis.fetch = (url, opts) => {
              calls++;
              assert(!("signal" in opts));
              if (calls === 1) throw Error("offline");
              return Promise.resolve({status:200, json:async () => data});
            };
            await load(false); assert(!BUSY); assert.equal(FAIL, "offline");
            await load(false); assert(!BUSY); assert.equal(FAIL, ""); assert.equal(calls, 2);
          })();
        """)

    def test_null_canvas_lists_node_and_opens_text_card(self):
        self.rows = self.rows[:1]
        self.groups["members"].pop("2")
        self.js(self.model(), """
          nodesPanel = realPanel;
          document.createTextNode = t => t;
          document.createElement = tag => Object.assign(el(tag), {setAttribute(){}, getContext:() => null});
          P.cv = document.createElement("canvas"); P.cv.style = {};
          P.gcue = el(); P.gw = Object.assign(el("div", "", [P.cv]), {isConnected:true, clientWidth:600, clientHeight:400});
          drawGrid();
          const nodeRow = P.gw.querySelectorAll("div").find(e => e.attrs && e.attrs["data-k"] === F.nodes[0].key);
          assert(nodeRow && JSON.stringify(nodeRow.children).includes("APP"));
          openCard([F.by[nodeRow.attrs["data-k"]]]);
          assert(card().includes("APP") && card().includes("Share to Teams"));
          assert(!P.ov.querySelectorAll("img").length);
        """)


class ShareText(unittest.TestCase):
    def run_js(self, L, c):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        js = os.path.join(d, "t.js")
        with open(js, "w") as fh:
            fh.write(NODE_JS)
        out = subprocess.run(["node", js, os.path.join(FILES, "static", "wall-fleet.js"), json.dumps(L), json.dumps(c)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_the_lines_the_user_asked_for(self):
        L = [{"st": "DOWN", "sev": "crit", "name": "SITEADIRDCV01", "svc": "Active Directory", "ip": "192.0.2.12",
              "host": "sitea-esx01.corp.example.mil", "phrase": "down 21 min (since 05:21)", "downSince": "05:21", "downFor": "21 min", "downSec": 1260},
             {"st": "WARN", "sev": "warn", "name": "SITEACERTV02", "svc": "Certificate Services", "ip": "",
              "phrase": "packet loss 8% (12 min, since 05:30)", "downSince": "05:30", "downFor": "12 min", "downSec": 720}]
        c = {"site": "SITEA", "stamp": "05:42", "day": "26 Nov", "zone": "Berlin", "src": "SolarWinds every 60 s", "link": "https://portal.example.mil/portal/wall?area=monitor", "stale": ""}
        o = self.run_js(L, c)
        self.assertEqual(o["line"][0], "SITEADIRDCV01 | 192.0.2.12 / sitea-esx01.corp.example.mil | Active Directory | 05:21 | 21 min")
        self.assertEqual(o["line"][1], "SITEACERTV02 | no IP | Certificate Services | 05:30 | 12 min")
        self.assertTrue(o["text"].startswith("SITEA \u00b7 26 Nov 05:42 Berlin \u00b7 1 node down, 1 warning\n\nNode | Server | Service | Down since | Down for\nSITEADIRDCV01 | 192.0.2.12 / sitea-esx01.corp.example.mil | Active Directory | 05:21 | 21 min"))
        self.assertTrue(o["text"].endswith("\nWall: https://portal.example.mil/portal/wall?area=monitor"))
        self.assertIn("<th>Node</th>", o["html"].replace(' style="text-align:left;padding:4px 10px 4px 0;border-bottom:1px solid #8b95a3;font-weight:700"', ""))

    def test_everything_escaped(self):
        bad = '<img src=x onerror="alert(1)">&\'"'
        L = [{"st": "DOWN", "sev": "crit", "name": bad, "svc": bad, "ip": bad, "phrase": bad}]
        c = {"site": bad, "stamp": "05:42", "day": "", "zone": "", "src": bad, "link": 'javascript:"><script>x()</script>', "stale": bad}
        o = self.run_js(L, c)
        h = o["html"]
        self.assertNotIn("<img", h)
        self.assertNotIn("<script", h)
        self.assertNotIn('onerror="', h)
        self.assertIn("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;&amp;&#39;&quot;", h)
        self.assertIn('<a href="#">', h)                                     # http(s) links only (the page makes it from location.origin)
        many = [dict(L[0], name="N%03d" % i, ip="192.0.2.%d" % ((i % 200) + 1), svc="Databases", downSince="05:00", downFor="42 min", downSec=2520) for i in range(250)]
        o = self.run_js(many, dict(c, site="S"))
        self.assertTrue(o["text"].startswith("S \u00b7 05:42 \u00b7 250 nodes down\n\nNode | Server | Service | Down since | Down for\n"))
        self.assertEqual(o["text"].count(" | Databases | 05:00 | 42 min"), 200)
        self.assertIn("+50 more on the wall", o["text"])
        self.assertNotIn("<script", o["html"])
        self.assertIn('<a href="#">', o["html"])

    def test_50_down_nodes_report_card_ordering_columns_none_ticked_and_picture(self):
        """1.140.0: 50 down nodes (scrambled order), full report card header, all 5 columns,
        longest down first, wall link last, none-ticked Share/Copy behaviour, and compact 50-row picture (+10 more > 40)."""
        driver = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const fleetSrc = fs.readFileSync(process.argv[1], "utf8");
        const portalSrc = fs.readFileSync(process.argv[2], "utf8");
        const painted = [];
        const canvases = [];
        const fakeCanvas = () => {
          const texts = [];
          const cv = {
            width: 0, height: 0, style: {},
            getContext: () => ({
              scale() {}, fillRect() {}, strokeRect() {}, beginPath() {}, arc() {}, stroke() {}, fill() {}, setLineDash() {},
              fillText(t) { texts.push(String(t)); },
              measureText(t) { return { width: String(t).length * 7 }; },
            }),
            toDataURL() { canvases.push({ w: cv.width, h: cv.height, texts: texts.slice() }); return "data:image/png;base64,AA=="; },
          };
          painted.push(texts);
          return cv;
        };
        function mkNode(tag) {
          const n = {
            tagName: String(tag || "div").toUpperCase(), className: "", children: [], style: {}, attrs: {}, listeners: {},
            hidden: false, disabled: false, textContent: "",
            classList: {
              _s: new Set(),
              add(...ks) { ks.forEach(k => this._s.add(k)); },
              remove(...ks) { ks.forEach(k => this._s.delete(k)); },
              contains(k) { return this._s.has(k); },
              toggle(k, f) { if (f === undefined ? this._s.has(k) : !f) this._s.delete(k); else this._s.add(k); },
            },
            get firstChild() { return this.children[0] || null; },
            get lastChild() { return this.children[this.children.length - 1] || null; },
            setAttribute(k, v) { this.attrs[k] = String(v); },
            getAttribute(k) { return this.attrs[k] || null; },
            appendChild(c) { this.children.push(c); return c; },
            append(...xs) { xs.forEach(x => { if (typeof x === "string") this.textContent += x; else if (x) this.children.push(x); }); },
            removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); },
            addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
            querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
            querySelectorAll(sel) {
              const out = [], cls = sel.startsWith(".") ? sel.slice(1) : "";
              const walk = x => {
                for (const c of (x.children || [])) {
                  if (cls && String(c.className || "").split(/\s+/).includes(cls)) out.push(c);
                  walk(c);
                }
              };
              walk(this);
              return out;
            },
            closest() { return null; },
            focus() {},
          };
          return n;
        }
        const doc = {
          hidden: false,
          documentElement: { classList: { add() {}, toggle() {} } },
          body: { dataset: {}, appendChild() {}, removeChild() {} },
          createElement: tag => (tag === "canvas" ? fakeCanvas() : mkNode(tag)),
          createTextNode: t => ({ nodeType: 3, textContent: String(t) }),
          querySelector: () => null,
          querySelectorAll: () => [],
          getElementById: () => null,
          addEventListener() {},
          fonts: null,
        };
        const nowSec = 1795852800; // 2026-11-28 08:00:00 UTC
        const win = { document: doc, isSecureContext: true, addEventListener() {}, removeEventListener() {}, setInterval() { return 0; } };
        const ctx = {
          window: win, document: doc, navigator: {}, location: { origin: "https://portal.corp.example.mil", href: "https://portal.corp.example.mil/portal/wall?area=monitor" },
          setInterval() { return 0; }, setTimeout() { return 0; }, clearTimeout() {}, requestAnimationFrame() {},
          performance: { now: () => 0 }, Blob, Promise, Uint8Array, Intl, Date, console, assert,
        };
        ctx.globalThis = ctx;
        vm.createContext(ctx);
        vm.runInContext(portalSrc, ctx);

        // Build 50 down nodes with scrambled down-since times (from 5 min ago to 50*17=850 min ago) across services & ESXi hosts
        const svcs = ["Active Directory", "Databases", "ServiceNow MID", "Certificate Services", "Network access", "Storage"];
        const hosts = ["sitea-esx01.corp.example.mil", "sitea-esx02.corp.example.mil", "sitea-esx03.corp.example.mil", ""];
        const groups = svcs.map((name, i) => [name, "g", "d", { state: "crit", label: "down", total: 10, up: 0, down: 10, warn: 0, valid_until: nowSec + 600 }]);
        const rawNodes = [];
        // Intentional non-monotonic order: rank 0..49 scrambled via (i * 19 + 7) % 50
        for (let i = 0; i < 50; i++) {
          const rank = (i * 19 + 7) % 50; // 0 = longest down (850 min), 49 = shortest down (17 min)
          const downMin = (50 - rank) * 17; // rank 0 -> 850 min (14 h 10 min); rank 49 -> 17 min
          const sinceSec = nowSec - downMin * 60;
          const gi = rank % svcs.length;
          const hi = rank % hosts.length;
          const name = "SITEANODE" + String(rank + 1).padStart(2, "0"); // SITEANODE01 = longest down, SITEANODE50 = shortest
          const ip = "192.0.2." + (10 + rank);
          rawNodes.push([gi, name, ip, "d", null, 100, sinceSec, 1, "No reply", "", hi < 3 ? hi : -1, -1, "", String(1000 + rank), [], nowSec - 20, "Node status is Down.", -1, "down", nowSec + 600]);
        }
        const fleetAnswer = {
          now: nowSec, boot: 1, seq: 1, seconds: 60, zone: "UTC", title: "Ops center", enclave: "SITEA",
          group_by: "groups", late: 180, stale: 600,
          feed: { state: "ok", asof: nowSec - 15, why: "" },
          verdict: { state: "crit", label: "down", total: 50, up: 0, down: 50, warn: 0, valid_until: nowSec + 600 },
          groups, hosts: hosts.slice(0, 3), models: [], vcs: [], vmw: {},
          nodes: rawNodes, cmp: {}, counts: { d: 50, w: 0, u: 0, p: 0, m: 0, x: 0 }, incomplete: [], notes: [],
        };
        const api = {
          h(t, c, kids, at) {
            const e = mkNode(t); e.className = c || "";
            if (at) for (const k in at) if (at[k] != null && at[k] !== false) e.setAttribute(k, at[k]);
            (kids || []).forEach(k => { if (typeof k === "string") e.textContent += k; else if (k) e.appendChild(k); });
            return e;
          },
          add(e, ks) { (ks || []).forEach(k => { if (k) e.appendChild(k); }); return e; },
          W: () => ({ enclave: "SITEA", title: "Ops center", late: 180, stale: 600, feeds: {} }),
          S: { area: "monitor" },
          NOW: () => nowSec * 1000,
          frozen: () => true,
          feed: k => (k === "sw:fleet" ? { state: "ok" } : null),
          feedFresh: () => "ok",
          unreach: () => false,
          hm: ms => new Date(ms).toISOString().slice(11, 16),
          hms: ms => new Date(ms).toISOString().slice(11, 19),
          when: ms => new Date(ms).toISOString().slice(11, 16),
          dur: ms => {
            const m = Math.max(0, Math.round(ms / 60000));
            return m < 60 ? m + " min" : Math.floor(m / 60) + " h" + (m % 60 ? " " + (m % 60) + " min" : "");
          },
          ago: s => Math.round(s) + " s ago",
          zoneName: () => "UTC",
          styleName: () => "Strata",
          word: (s, t) => mkNode("span"),
          ROT: { on: false },
          src: "/portal/api/wall",
          qs: new URLSearchParams(""),
          test: false,
        };
        ctx.api = api;
        ctx.fleetAnswer = fleetAnswer;
        ctx.canvases = canvases;
        let captured = null;
        vm.runInContext(fleetSrc.replace(/\}\)\(\);\s*$/, () => `
          A = api; F = adapt(fleetAnswer);
          build();
          notUp();
          // 1. Unified 'Share to Teams' control shows count 50; ticking 3 updates count to 3; Clear restores 50.
          assert.strictEqual(P.copyAll.querySelector(".t").textContent, "Share to Teams");
          assert.strictEqual(P.copyAll.querySelector(".cnt").textContent, "50");
          assert.strictEqual(P.selc.textContent, "0 selected");
          assert.strictEqual(P.clr.hidden, true);
          SEL["1000"] = 1; SEL["1005"] = 1; SEL["1010"] = 1; notUp();
          assert.strictEqual(P.copyAll.querySelector(".t").textContent, "Share to Teams");
          assert.strictEqual(P.copyAll.querySelector(".cnt").textContent, "3");
          assert.strictEqual(P.selc.textContent, "3 selected");
          assert.strictEqual(P.clr.hidden, false);
          SEL = Object.create(null); notUp();
          assert.strictEqual(P.copyAll.querySelector(".t").textContent, "Share to Teams");
          assert.strictEqual(P.copyAll.querySelector(".cnt").textContent, "50");

          // 2. None-ticked openCard bulk shares ALL 50 down nodes, longest down first!
          const origOpen = openCard;
          let bulkRows = null, bulkCtx = null;
          openCard = (L, kind) => {
            L = L.slice().sort(nodeOrder);
            bulkRows = L.map(share);
            bulkCtx = ctx(L, kind);
          };
          const initL = notUpList();
          openCard(initL, "bulk");
          assert.strictEqual(bulkRows.length, 50, "None ticked must share all 50 down nodes");
          assert.strictEqual(bulkRows[0].name, "SITEANODE01", "Longest down must be first");
          assert.strictEqual(bulkRows[49].name, "SITEANODE50", "Shortest down must be last");
          for (let i = 1; i < bulkRows.length; i++) {
            assert(bulkRows[i - 1].since <= bulkRows[i].since, "Must be strictly sorted longest down first at " + i);
          }

          // 3. Select all down -> selected() also strictly longest down first!
          B.listeners.click[0]({ target: P.selall });
          const selList = selected();
          assert.strictEqual(selList.length, 50);
          assert.strictEqual(selList[0].name, "SITEANODE01");
          assert.strictEqual(selList[49].name, "SITEANODE50");

          // 4. Full report card text, HTML, and picture (both 50 rows and 40 rows)
          const N = window.SAWallFleet.nodes;
          // Deliberately pass scrambled rows to verify nodes.text/html/picture also enforce longest down first!
          const scrambled = bulkRows.slice().reverse();
          const txt = N.text(scrambled, bulkCtx);
          const html = N.html(scrambled, bulkCtx);
          const lines = txt.split("\\n");
          assert.strictEqual(lines[0], "SITEA \\u00b7 28 Nov 08:00 UTC \\u00b7 50 nodes down", "Header mismatch: " + lines[0]);
          assert.strictEqual(lines[2], "Node | Server | Service | Down since | Down for");
          // First data row is SITEANODE01 (longest down: 14 h 10 min, since 17:50, IP / host)
          assert.strictEqual(lines[3], "SITEANODE01 | 192.0.2.10 / sitea-esx01.corp.example.mil | Active Directory | 17:50 | 14 h 10 min", "Row 1 mismatch: " + lines[3]);
          // 4th node (rank 3) has no ESXi host -> Server is IP only
          assert.strictEqual(lines[6], "SITEANODE04 | 192.0.2.13 | Certificate Services | 18:41 | 13 h 19 min", "Row 4 mismatch: " + lines[6]);
          // 50th node (shortest down: 17 min)
          assert.strictEqual(lines[52], "SITEANODE50 | 192.0.2.59 / sitea-esx02.corp.example.mil | Databases | 07:43 | 17 min", "Row 50 mismatch: " + lines[52]);
          // Wall link MUST be last
          assert.strictEqual(lines[lines.length - 1], "Wall: https://portal.corp.example.mil/portal/wall?area=monitor");

          // HTML table has all 5 headers, ordered rows, and Wall link last
          assert(html.includes("<b>SITEA \\u00b7 28 Nov 08:00 UTC \\u00b7 50 nodes down</b>"));
          for (const col of ["Node", "Server", "Service", "Down since", "Down for"]) assert(html.includes(">" + col + "</th>"));
          assert(html.indexOf("SITEANODE01") < html.indexOf("SITEANODE22") && html.indexOf("SITEANODE22") < html.indexOf("SITEANODE50"));
          assert(html.includes("192.0.2.10 / sitea-esx01.corp.example.mil"));
          assert(html.includes('href="https://portal.corp.example.mil/portal/wall?area=monitor"'));

          // Picture for 50 down nodes: compact rows, 40 shown, '+10 more' banner, wall link in footer, bounded height
          canvases.length = 0;
          const cv50 = N.picture(scrambled, bulkCtx);
          cv50.toDataURL();
          const p50 = canvases[0];
          assert.strictEqual(p50.w, 1120 * 2, "Picture logical width should be 1120");
          assert(p50.h / 2 <= 1300, "50-node picture logical height must stay compact & readable, got " + (p50.h / 2));
          const p50Text = p50.texts.join("\\n");
          assert(p50Text.includes("SITEA \\u00b7 28 Nov 08:00 UTC \\u00b7 50 nodes down"));
          for (const ch of ["NODE", "SERVER (IP / HOST)", "SERVICE", "DOWN SINCE", "DOWN FOR"]) assert(p50Text.includes(ch), "Missing picture column " + ch);
          assert(p50Text.includes("SITEANODE01"), "Longest down must be drawn");
          assert(p50Text.includes("SITEANODE40"), "40th longest down must be drawn");
          assert(!p50Text.includes("SITEANODE41"), "41st node must be behind +10 more");
          assert(p50Text.includes("+10 more"), "Must show +10 more for 50 rows");
          assert(p50Text.includes("Wall: https://portal.corp.example.mil/portal/wall?area=monitor"), "Picture must end with Wall link");
          assert(p50Text.indexOf("SITEANODE01") < p50Text.indexOf("SITEANODE40"), "Picture must draw longest down first");

          // Picture for 40 down nodes: NO '+n more' text!
          canvases.length = 0;
          const cv40 = N.picture(bulkRows.slice(0, 40), bulkCtx);
          cv40.toDataURL();
          const p40Text = canvases[0].texts.join("\\n");
          assert(!p40Text.includes("+0 more") && !p40Text.includes("more on the wall"), "40 rows must NOT show +n more");
          assert(p40Text.includes("SITEANODE40"));
        })();`), ctx);
        """
        subprocess.run(
            ["node", "-e", driver,
             os.path.join(FILES, "static", "wall-fleet.js"),
             os.path.join(FILES, "static", "portal.js")],
            check=True,
        )


class Deploy(unittest.TestCase):
    def test_settings_reach_the_service(self):
        import yaml
        d = yaml.safe_load(open(os.path.join(ROOT, "roles", "site_portal_stack", "defaults", "main.yml")))
        for k in ("portal_wall_monitor", "portal_wall_monitor_seconds", "portal_wall_monitor_group_by", "portal_wall_monitor_groups", "portal_wall_monitor_vm_match",
                  "portal_wall_monitor_max_nodes", "portal_wall_monitor_poll_stale_minutes"):
            self.assertIn(k, d)
        t = open(os.path.join(ROOT, "roles", "site_portal_stack", "tasks", "main.yml")).read()
        self.assertIn("PORTAL_WALL_MONITOR_OPTS", t)
        self.assertIn('_portal_has_swis: "{{ _portal_swis | bool }}"', t)                       # the login deployed for the Ops monitor area too
        self.assertIn("PORTAL_SWIS_URL: \"{{ portal_solarwinds_url | trim if _portal_netmap | bool else '' }}\"", t)
        import site_portal_filters as F
        base = {"wall": True, "vc_on": True, "ontap_on": True, "netmap_sites": {}}
        self.assertEqual(F.site_portal_wall_summary(base), "Wall: VMware on, Storage on, Map places from netmap_sites: 0")
        self.assertEqual(F.site_portal_wall_summary(dict(base, monitor_on=True, monitor_group_by="custom:ServiceGroup")),
                         "Wall: VMware on, Storage on, Map places from netmap_sites: 0, Ops monitor on (by custom:ServiceGroup)")
        self.assertEqual(F.site_portal_wall_summary(dict(base, monitor_on=False)), F.site_portal_wall_summary(base))

    def test_the_service_settings(self):
        import site_portal as sp
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        T = __import__("test_netapp_live")
        cfg = T.cfg_for(d, PORTAL_WALL_MONITOR_OPTS={})
        self.assertTrue(cfg.wall_fleet)
        self.assertIn("no SolarWinds address", cfg.wall_fleet_why)
        cfg = T.cfg_for(d, PORTAL_WALL_MONITOR_OPTS={"swis_url":"https://swis.example.invalid", "group_by":"custom:Bad Name", "seconds":120}, PORTAL_SWIS_LOGIN=json.dumps({"user": "u", "password": "p"}))
        self.assertEqual((cfg.wall_fleet_why, cfg.wall_fleet_opts["seconds"], cfg.wall_fleet_opts["group_by"]), ("", 120, "groups"))
        self.assertTrue(cfg.wall_fleet_notes)
        cfg = T.cfg_for(d, PORTAL_WALL_MONITOR_OPTS={}, PORTAL_WALL="0")
        self.assertFalse(cfg.wall_fleet)


def browser():
    for b in ("google-chrome", "chromium", "chromium-browser"):
        if shutil.which(b):
            return shutil.which(b)
    return None


@unittest.skipUnless(browser(), "no google-chrome or chromium")
class Page(unittest.TestCase):
    """the real page from a local portal with the fleet demo (tests/wall/demo.py + fleet_demo.py)"""

    @classmethod
    def setUpClass(cls):
        import demo
        cls.fx = fd.fixture()
        cls.url, cls.stop = demo.portal(vc2_state="ok", fleet=fd.FakeReader(cls.fx), collector=demo.FakeCollector(lambda: fd.view(fx=cls.fx)))

    @classmethod
    def tearDownClass(cls):
        cls.stop()

    def dom(self, query, width=1920, height=1080, url=None):
        args = [browser(), "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", "--window-size=%d,%d" % (width, height),
                "--virtual-time-budget=8000", "--dump-dom", (url or self.url) + "wall?" + query]
        return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, timeout=180).stdout

    def test_every_style_draws_the_area(self):
        for st in ("cockpit", "lights", "map"):
            out = self.dom("area=monitor&style=%s&freeze=1" % st)
            self.assertIn('data-ready="1"', out, st)
            self.assertIn('class="wx wx-fleet"', out, st)
            self.assertIn("4 down", out, st)
            self.assertIn("9 off", out, st)
            self.assertIn("SITEADIRDCV01", out, st)                     # the Not up list
            self.assertIn("VMs in vCenter, not monitored in SolarWinds", out, st)
            self.assertRegex(out, r"group \d+ of \d+ · problems first", st)    # the Spotlight's cue
            self.assertNotIn("<img src=\"x\"", out, st)                  # the markup in a caption stays text
        out = self.dom("style=cockpit&freeze=1")
        self.assertIn("Ops monitor", out)                      # its tile in the overview
        self.assertIn("Network", out)

    def test_legacy_area_url_opens_monitor(self):
        out = self.dom("area=fleet&style=cockpit&freeze=1")
        self.assertIn('aria-label="Ops monitor"', out)

    def test_card_and_bulk(self):
        out = self.dom("area=monitor&style=cockpit&monitor=one&freeze=1")
        self.assertIn('class="fl-ov on"', out)
        self.assertIn("Share to Teams", out)
        self.assertNotIn("Copy picture", out)
        self.assertNotIn("Copy both", out)
        self.assertIn("Add to selection", out)
        out = self.dom("area=monitor&style=lights&monitor=bulk&freeze=1")
        self.assertIn("Share 4 nodes to Teams", out)
        self.assertIn("4 selected", out)
        self.assertIn("Wall: " + self.url + "wall?area=monitor", out)

    def test_stale_solarwinds_is_never_green(self):
        import demo
        url, stop = demo.portal(vc2_state="ok", fleet=fd.FakeReader(self.fx, age_s=900), collector=demo.FakeCollector(lambda: fd.view(fx=self.fx, vc_age=900)))
        self.addCleanup(stop)
        for st in ("lights", "cockpit", "map"):
            out = self.dom("area=monitor&style=%s&freeze=1" % st, url=url)
            self.assertIn('data-ready="1"', out, st)
            board = out[out.index('class="wx wx-fleet"'):]
            self.assertNotIn('class="word ok"', board, st)               # no green word on the board: SolarWinds 15 min old
            self.assertIn("NOT CURRENT", board, st)
            self.assertIn("0 up", board, st)
            self.assertIn("no current data", board, st)


if __name__ == "__main__":
    unittest.main(verbosity=1)
