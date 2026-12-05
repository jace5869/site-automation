#!/usr/bin/env python3
"""Unit tests for the Horizon 8 jobs: plugins/filter/horizon_filters.py (every decision) and the pure parts of
roles/horizon/library/site_horizon.py (the login from the credential, Horizon's answers to bulk actions). The
module part needs ansible-core importable; the filters need the standard library only.
    python3 tests/test_horizon.py"""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "plugins", "filter"))
sys.path.insert(0, os.path.join(HERE, "..", "roles", "horizon", "library"))
import horizon_filters as f  # noqa: E402

NOW = 1790000000000          # milliseconds
H = 3600 * 1000
D = 24 * H


def data(pools=(), machines=(), sessions=(), **raw):
    r = {"data": dict(desktop_pools=list(pools), machines=list(machines), sessions=list(sessions), **raw)}
    return f.hz_data(r)


IC = {"id": "p1", "name": "IC-Win11", "source": "INSTANT_CLONE", "type": "AUTOMATED", "vcenter_id": "vc1", "user_assignment": "FLOATING",
      "provisioning_settings": {"add_virtual_tpm": False},
      "pattern_naming_settings": {"max_number_of_machines": 4, "number_of_spare_machines": 1}}
FC = {"id": "p2", "name": "FC-Old", "source": "VIRTUAL_CENTER", "type": "AUTOMATED", "user_assignment": "DEDICATED",
      "pattern_naming_settings": {"max_number_of_machines": 2}}
PROT = {"id": "p3", "name": "VIP-Desk", "source": "INSTANT_CLONE", "vcenter_id": "vc1"}


def mach(i, pool, state, **kw):
    d = {"id": i, "name": "d-" + i, "desktop_pool_id": pool, "state": state}
    d.update(kw)
    return d


class Records(unittest.TestCase):
    def test_field_names_of_any_version(self):
        d = data([{"id": "p", "display_name": "Shown", "source": "instant_clone", "max_number_of_machines": "7",
                   "provisioning_status_data": {"instant_clone_pending_image_state": "PENDING"}}],
                 [{"id": "m", "dns_name": "x.corp.example.mil", "pool_id": "p", "state": "available", "user_id": "S-1-5-21-1"}],
                 [{"id": "s", "state": "disconnected", "disconnected_time": 1790000000}])   # seconds, not milliseconds
        p, m, s = d["pools"][0], d["machines"][0], d["sessions"][0]
        self.assertEqual((p["name"], p["source"], p["max"], p["pending_state"]), ("Shown", "INSTANT_CLONE", 7, "PENDING"))
        self.assertEqual((m["name"], m["pool_id"], m["state"], m["users"]), ("x.corp.example.mil", "p", "AVAILABLE", ["S-1-5-21-1"]))
        self.assertEqual((s["state"], s["disconnected_ms"]), ("DISCONNECTED", NOW))
        self.assertEqual(f._g({"a": {"b": ""}, "c": 0}, "a.b", "c"), 0)
        self.assertEqual(f._list("a, b\nc"), ["a", "b", "c"])


class Desktops(unittest.TestCase):
    def test_fix_and_held(self):
        d = data([IC, FC, PROT],
                 [mach("1", "p1", "AGENT_UNREACHABLE"), mach("2", "p1", "AGENT_ERR_NEED_REBOOT"), mach("3", "p1", "AVAILABLE"),
                  mach("4", "p1", "ERROR", session_id="s9"), mach("5", "p2", "ERROR"), mach("6", "p3", "ALREADY_USED"),
                  mach("7", "p1", "PROVISIONING_ERROR", user_ids=["S-1-5-21-1"]), mach("8", "p1", "PROVISIONING"),
                  mach("9", "px", "ALREADY_USED")],
                 [{"id": "s1", "machine_id": "1", "session_state": "PENDING"}])
        r = f.hz_desktops(d, {"protected_pools": ["vip-*"], "actions": {"agent_err_need_reboot": "restart", "PROVISIONING_ERROR": "remove"}})
        fix = dict((x["id"], x["action"]) for x in r["fix"])
        held = dict((x["id"], x["reason"]) for x in r["held"])
        self.assertEqual(fix, {"2": "restart"})
        self.assertIn("pool px is not among the pools Horizon gave", held["9"])      # never act on a pool not read
        self.assertIn("a user's session is on it (pending)", held["1"])
        self.assertIn("a user's session is on it (open)", held["4"])
        self.assertIn("pool FC-Old is full clone", held["5"])
        self.assertIn("pool VIP-Desk is protected", held["6"])
        self.assertIn("remove would take their desktop away", held["7"])
        self.assertNotIn("8", fix)
        self.assertEqual(r["by_state"]["ERROR"], 2)
        self.assertEqual(r["report"]["status"], "critical")

    def test_cap_and_unknown_action(self):
        d = data([IC], [mach(str(i), "p1", "ALREADY_USED") for i in range(5)])
        r = f.hz_desktops(d, {"max": 2})
        self.assertEqual((len(r["fix"]), len(r["held"])), (2, 3))
        self.assertIn("over horizon_fix_max (2 per run)", r["held"][0]["reason"])
        r = f.hz_desktops(d, {"default_action": "reboot"})
        self.assertIn("its action reboot is not one of", r["held"][0]["reason"])
        self.assertEqual(f.hz_desktops(data([IC], [mach("1", "p1", "AVAILABLE")]))["report"]["title"], "Horizon desktops: none broken")

    def test_recheck(self):
        ok = {"desktops": [{"id": "1", "name": "d-1", "pool_id": "p1", "action": "recover", "state": "AGENT_UNREACHABLE"},
                           {"id": "2", "name": "d-2", "pool_id": "p1", "action": "recover"},
                           {"id": "3", "name": "d-3", "pool_id": "p1", "action": "recover"},
                           {"id": "4", "name": "d-4", "pool_id": "p1", "action": "rm -rf"},
                           {"id": "9", "name": "gone", "pool_id": "p1", "action": "recover"}]}
        d = data([IC], [mach("1", "p1", "ERROR"), mach("2", "p1", "AVAILABLE"), mach("3", "p1", "ERROR", session_id="s"),
                        mach("4", "p1", "ERROR")])
        r = f.hz_desktops_recheck(ok, d, {})
        self.assertEqual([x["id"] for x in r["act"]], ["1"])
        self.assertEqual(r["act"][0]["state"], "ERROR")
        why = dict((x["id"], x["reason"]) for x in r["skipped"])
        self.assertEqual(why["2"], "it is AVAILABLE now: it recovered by itself")
        self.assertEqual(why["3"], "a user's session is on it now")
        self.assertIn("not one the job runs", why["4"])
        self.assertEqual(why["9"], "no longer in Horizon")
        self.assertEqual(f.hz_desktops_recheck({}, d, {}), {"act": [], "skipped": []})
        # every check of the check job again, on what Horizon says NOW - not on the approved record
        ok = {"desktops": [{"id": "5", "name": "d-5", "pool_id": "p1", "pool": "IC-Win11", "action": "remove"},      # assigned since
                           {"id": "6", "name": "d-6", "pool_id": "p1", "pool": "IC-Win11", "action": "recover"},     # moved to full clones
                           {"id": "7", "name": "d-7", "pool_id": "p1", "pool": "IC-Win11", "action": "recover"},     # excluded since
                           {"id": "8", "name": "d-8", "pool_id": "p1", "pool": "IC-Win11", "action": "recover"},     # moved to a protected pool
                           {"id": "10", "name": "d-10", "pool_id": "p1", "pool": "IC-Win11", "action": "recover"},   # its pool was not read
                           {"id": "11", "name": "d-11", "pool_id": "p1", "pool": "IC-Win11", "action": "remove"}]}   # still fine
        d = data([IC, FC, PROT], [mach("5", "p1", "ERROR", user_ids=["S-1-5-21-1"]), mach("6", "p2", "ERROR"), mach("7", "p1", "ERROR"),
                                  mach("8", "p3", "ERROR"), mach("10", "px", "ERROR"), mach("11", "p1", "ERROR")])
        r = f.hz_desktops_recheck(ok, d, {"protected_pools": ["VIP-*"], "exclude_machines": ["d-7"]})
        self.assertEqual([x["id"] for x in r["act"]], ["11"])
        why = dict((x["id"], x["reason"]) for x in r["skipped"])
        self.assertIn("assigned to a user now", why["5"])
        self.assertIn("recover is for instant clones, and pool FC-Old is not", why["6"])
        self.assertIn("excluded (horizon_fix_exclude_machines or site_exclude_hosts)", why["7"])
        self.assertIn("pool VIP-Desk is protected", why["8"])
        self.assertIn("pool px is not among the pools Horizon gave", why["10"])


class Sessions(unittest.TestCase):
    def test_old_ones(self):
        ss = [{"id": "a", "user_id": "S-1-5-21-1", "machine_id": "1", "desktop_pool_id": "p1", "session_state": "DISCONNECTED", "disconnected_time": NOW - 9 * H},
              {"id": "b", "user_id": "S-2", "machine_id": "1", "desktop_pool_id": "p1", "session_state": "DISCONNECTED", "disconnected_time": NOW - 2 * H},
              {"id": "c", "user_id": "S-3", "machine_id": "", "farm_id": "f1", "session_state": "DISCONNECTED", "disconnected_time": NOW - 30 * H},
              {"id": "d", "user_id": "S-4", "desktop_pool_id": "p3", "session_state": "DISCONNECTED", "disconnected_time": NOW - 30 * H},
              {"id": "e", "user_id": "S-5", "desktop_pool_id": "p1", "session_state": "DISCONNECTED"},
              {"id": "g", "user_id": "S-6", "desktop_pool_id": "p1", "session_state": "CONNECTED"},
              {"id": "h", "user_id": "S-10", "desktop_pool_id": "px", "session_state": "DISCONNECTED", "disconnected_time": NOW - 30 * H}]
        d = data([IC, PROT], [mach("1", "p1", "DISCONNECTED")], ss, farms=[{"id": "f1", "name": "Farm A"}])
        r = f.hz_sessions_old(d, {"now": NOW, "hours": 8, "protected_pools": ["VIP-*"], "names": {"S-1-5-21-1": "CORP\\jdoe"},
                                  "exclude_users": []})
        self.assertEqual([x["id"] for x in r["logoff"]], ["c", "a"])          # the oldest first
        self.assertEqual(r["logoff"][1]["label"], "CORP\\jdoe on d-1")
        self.assertEqual((r["logoff"][0]["machine"], r["logoff"][0]["pool"]), ("(an RDS host)", "farm Farm A"))
        held = dict((x["id"], x["reason"]) for x in r["held"])
        self.assertIn("pool VIP-Desk is excluded", held["d"])
        self.assertEqual(held["e"], "when it was disconnected is not known")
        self.assertIn("pool px is not among the pools Horizon gave", held["h"])
        self.assertEqual(r["recent"], 1)
        # a user whose name could not be read is left alone only while exclude_users names users (not SIDs only)
        r = f.hz_sessions_old(d, {"now": NOW, "hours": 8, "exclude_users": ["jdoe"], "unnamed": ["S-3"]})
        self.assertIn("name could not be read", dict((x["id"], x["reason"]) for x in r["held"])["c"])
        self.assertEqual(f.hz_sessions_old(d, {"now": NOW, "hours": 8, "exclude_users": ["S-1-5-21-9"], "unnamed": ["S-3"]})["logoff"][0]["id"], "c")
        r = f.hz_sessions_old(d, {"now": NOW, "hours": 8, "names": {"S-1-5-21-1": "CORP\\jdoe"}, "exclude_users": "jdoe, S-3", "max": 5})
        self.assertEqual(r["logoff"][0]["id"], "d")
        self.assertIn("the user is excluded", dict((x["id"], x["reason"]) for x in r["held"])["a"])
        self.assertEqual(len(f.hz_sessions_old(d, {"now": NOW, "max": 1})["logoff"]), 1)


USERS = [{"id": "S-1-5-21-1", "login_name": "jdoe", "display_name": "Jane Doe", "domain": "CORP", "user_principal_name": "jdoe@corp.example.mil"},
         {"id": "S-2", "login_name": "sam", "domain": "CORP"}, {"id": "S-3", "login_name": "sam", "domain": "LAB"},
         {"id": "S-9", "login_name": "jdoe", "domain": "CORP", "group": True}]


class Users(unittest.TestCase):
    def setUp(self):
        self.d = data([IC, FC], [mach("1", "p1", "CONNECTED", session_id="s1"), mach("2", "p2", "ERROR", user_ids=["S-1-5-21-1"]),
                                 mach("3", "p1", "CONNECTED")],
                      [{"id": "s1", "user_id": "S-1-5-21-1", "machine_id": "1", "desktop_pool_id": "p1", "session_state": "CONNECTED"},
                       {"id": "s2", "user_id": "S-1-5-21-1", "machine_id": "3", "desktop_pool_id": "p1", "session_state": "DISCONNECTED",
                        "disconnected_time": NOW},
                       {"id": "s3", "user_id": "S-7", "machine_id": "3", "desktop_pool_id": "p1", "session_state": "CONNECTED"},
                       {"id": "s4", "user_id": "S-8", "user_name": "CORP\\nora", "farm_id": "f", "session_state": "CONNECTED"}],
                      ad_users=USERS)

    def test_find(self):
        for who in ("jdoe", "CORP\\jdoe", "jdoe@corp.example.mil", "S-1-5-21-1"):
            u = f.hz_user(self.d, who)
            self.assertEqual((u["sid"], u["problems"]), ("S-1-5-21-1", []), who)
        u = f.hz_user(self.d, "jdoe")
        self.assertEqual(f.hz_user_label(u), "CORP\\jdoe (Jane Doe), S-1-5-21-1")
        self.assertEqual(sorted(s["id"] for s in u["sessions"]), ["s1", "s2"])
        self.assertEqual(sorted((m["name"], m["assigned"], m["others"]) for m in u["machines"]),
                         [("d-1", False, 0), ("d-2", True, 0), ("d-3", False, 1)])
        self.assertIn("2 users are sam (CORP\\sam, LAB\\sam)", f.hz_user(self.d, "sam")["problems"][0])
        self.assertEqual(f.hz_user(self.d, "LAB\\sam")["sid"], "S-3")
        self.assertEqual(f.hz_user(self.d, "sam@lab.example.mil")["sid"], "S-3")
        u = f.hz_user(self.d, "LAB\\jdoe")                    # the domain counts: never CORP's jdoe
        self.assertEqual((u["sid"], u["sessions"], u["machines"]), ("", [], []))
        self.assertIn("No user jdoe in domain LAB - Horizon knows CORP\\jdoe", u["problems"][0])
        # 1.23.0: two DNS domains are the same only when equal (corp.example.mil is not corp.yoursite.mil)
        other = data([IC], [], [], ad_users=[{"id": "S-5", "login_name": "svc_x", "domain": "corp.yoursite.mil"}])
        self.assertEqual(f.hz_user(other, "corp.example.mil\\svc_x")["sid"], "")
        self.assertEqual(f.hz_user(other, "corp.yoursite.mil\\svc_x")["sid"], "S-5")
        self.assertEqual(f.hz_user(other, "CORP\\svc_x")["sid"], "S-5")
        u = f.hz_user(self.d, "nora")                         # no AD record: the name a session carries
        self.assertEqual(([s["id"] for s in u["sessions"]], u["problems"]), (["s4"], []))
        self.assertIn("Horizon knows no user LAB\\nora", f.hz_user(self.d, "LAB\\nora")["problems"][0])
        self.assertIn("Horizon knows no user ghost", f.hz_user(self.d, "ghost")["problems"][0])
        raw = dict((k, v) for k, v in self.d["raw"].items() if k != "ad_users")   # as user_lookup.yml reads: two AD searches
        down = dict(self.d, raw=dict(raw, **{"ad_users:login": [], "ad_users:name": []}),
                    errors={"ad_users:login": "HTTP 500", "ad_users:name": "HTTP 500"})
        u = f.hz_user(down, "nora")                           # the AD search failed: no guess by a session's name
        self.assertEqual(u["sessions"], [])
        self.assertIn("AD user search did not answer (HTTP 500; HTTP 500)", u["problems"][0])
        down["errors"] = {"ad_users:login": "HTTP 400"}       # one of the two answered: as before
        self.assertEqual(f.hz_user(down, "nora")["problems"], [])
        self.assertIn("No user given", f.hz_user(self.d, " ")["problems"][0])
        self.assertIn("BROKEN", f.hz_user_machine_line(u and f.hz_user(self.d, "jdoe")["machines"][1]))

    def test_targets(self):
        u = f.hz_user(self.d, "jdoe")
        t = f.hz_user_targets(u, "logoff", self.d)
        self.assertEqual((t["target"], sorted(t["ids"])), ("sessions", ["s1", "s2"]))
        t = f.hz_user_targets(u, "disconnect", self.d)
        self.assertEqual((t["ids"], t["held"][0]["reason"]), (["s1"], "it is disconnected, not connected"))
        t = f.hz_user_targets(u, "recover", self.d, {})
        self.assertEqual(t["ids"], ["1"])
        why = dict((x["name"], x["reason"]) for x in t["held"])
        self.assertEqual(why["d-3"], "another user has a session on it")
        self.assertIn("recover is for instant clones; pool FC-Old is not", why["d-2"])
        self.assertEqual(sorted(f.hz_user_targets(u, "reset", self.d)["ids"]), ["1", "2"])
        self.assertIn("pool IC-Win11 is protected", f.hz_user_targets(u, "reset", self.d, {"protected_pools": ["ic-*"]})["held"][0]["reason"])
        t = f.hz_user_targets(u, "logoff", self.d, {"protected_pools": ["ic-*"]})      # sessions in a protected pool: left alone too
        self.assertEqual(t["ids"], [])
        self.assertEqual(sorted(x["name"] for x in t["held"]), ["connected session on d-1", "disconnected session on d-3"])
        self.assertIn("pool IC-Win11 is protected", t["held"][0]["reason"])
        self.assertEqual(f.hz_user_targets(u, "disconnect", self.d, {"protected_pools": ["ic-*"]})["ids"], [])
        unread = data([FC], self.d["raw"]["machines"], self.d["raw"]["sessions"], ad_users=USERS)   # p1 was not read
        t = f.hz_user_targets(f.hz_user(unread, "jdoe"), "logoff", unread)
        self.assertEqual((t["ids"], len(t["held"])), ([], 2))
        self.assertIn("pool p1 is not among the pools Horizon gave", t["held"][0]["reason"])
        self.assertEqual(f.hz_user_targets(u, "look", self.d)["ids"], [])
        rds = f.hz_user_targets(f.hz_user(self.d, "nora"), "reset", self.d)
        self.assertIn("RDS hosts: log them off instead", rds["held"][0]["reason"])


class Push(unittest.TestCase):
    def test_plan(self):
        pend = dict(IC, id="p4", name="IC-Busy", provisioning_status_data={"instant_clone_operation": "PUSH_IMAGE"})
        d = data([IC, FC, PROT, pend])
        pp = f.hz_push_pools(d, "IC-Win11, FC-Old, VIP-Desk, IC-Busy, Nope, ic-win11", {"protected_pools": ["VIP-*"]})
        self.assertEqual([p["id"] for p in pp["pools"]], ["p1"])
        e = " | ".join(pp["problems"])
        for want in ("pool FC-Old is not instant clones (full clone)", "pool VIP-Desk is protected", "pool IC-Busy already has a push",
                     "no desktop pool Nope"):
            self.assertIn(want, e)
        vms = [{"id": "v1", "name": "Gold", "path": "/dc/Gold"}, {"id": "v2", "name": "gold", "path": "/dc2/gold", "incompatible_reasons": ["X"]}]
        self.assertEqual(f.hz_pick(vms, "Gold")["id"], "v1")              # the exact name first
        self.assertIn("Horizon will not push golden image VM gold: X", f.hz_pick(vms, "/dc2/gold")["problem"])
        self.assertIn("2 golden image VMs are named GOLD", f.hz_pick(vms, "GOLD")["problem"])
        self.assertIn("no snapshot named s (Horizon lists none)", f.hz_pick([], "s", "snapshot")["problem"])
        start = f.hz_push_start("", NOW)
        plan = f.hz_push_plan(pp, {"vc1": f.hz_pick(vms, "Gold")}, {"vc1": {"id": "sn", "name": "s1", "path": "/s1", "warnings": []}}, start,
                              {"logoff_policy": "force_logoff"})
        self.assertEqual(plan["pools"], [{"id": "p1", "name": "IC-Win11", "vcenter_id": "vc1", "parent_vm_id": "v1", "parent_vm": "Gold",
                                          "snapshot_id": "sn", "snapshot": "/s1", "add_virtual_tpm": False}])
        self.assertIn("LOGGED OFF (FORCE_LOGOFF)", plan["lines"][0])
        self.assertEqual(plan["logoff_policy"], "FORCE_LOGOFF")
        self.assertIn("is in the past", f.hz_push_start("2020-01-01 00:00", NOW)["problem"])
        self.assertIn("is not a time", f.hz_push_start("tonight", NOW)["problem"])
        self.assertEqual(f.hz_push_start("2026-09-21T22:00-05:00", NOW)["text"], "2026-09-22 03:00 UTC")
        self.assertEqual(f.hz_push_body({"start_ms": 0}, NOW)["start_time"], NOW + 60000)   # now: in a minute
        self.assertEqual(f.hz_push_body({"start_ms": NOW + D}, NOW)["start_time"], NOW + D)
        r = f.hz_push_recheck(plan, data([pend, dict(IC, provisioning_status_data={"instant_clone_pending_image_state": "PENDING"})]), {})
        self.assertIn("a push is already scheduled", r["skipped"][0]["reason"])
        self.assertEqual(f.hz_push_recheck(plan, data([IC]), {})["push"][0]["id"], "p1")


class Reports(unittest.TestCase):
    def test_health(self):
        d = data([dict(IC, provisioning_status_data={"instant_clone_current_image_state": "FAILED"})], [mach("1", "p1", "ERROR")], [],
                 connection_servers=[{"name": "cs1", "status": "OK", "certificate": {"valid": True, "valid_to": NOW + 20 * D},
                                      "services": [{"service_name": "Blast", "status": "DOWN"}]},
                                     {"name": "cs2", "status": "NOT_RESPONDING", "certificate": {"valid": False, "invalid_reason": "untrusted"}}],
                 gateways=[{"name": "uag", "status": "STALE"}], event_database=[{"status": "NOT_CONFIGURED"}],
                 license=[{"licensed": True, "expiration_time": NOW - D}],
                 ad_domains=[{"dns_name": "corp.example.mil", "connection_servers": [{"name": "cs1", "status": "CANNOT_BIND"}]}])
        d["errors"] = {"true_sso": "not in this Horizon (HTTP 404 at every API version, v9 to v1)", "gateways": "x answered HTTP 500"}
        r = f.hz_health(d, {"now": NOW})
        got = dict(((p["what"], p["text"]), p["severity"]) for p in r["problems"])
        self.assertEqual(got[("cs1", "its certificate expires in 20 days (%s)" % f._when(NOW + 20 * D))], "warning")
        self.assertEqual(got[("cs1", "service Blast is DOWN")], "critical")
        self.assertEqual(got[("cs2", "status NOT_RESPONDING")], "critical")
        self.assertEqual(got[("cs2", "its certificate is not valid (untrusted)")], "critical")
        self.assertEqual(got[("uag", "status STALE")], "warning")
        self.assertEqual(got[("-", "no event database: Horizon keeps no history of its events")], "warning")
        self.assertEqual(got[("-", "the license expired %s" % f._when(NOW - D))], "critical")
        # 1.23.0: expired 10 hours ago is expired, not "expires in 0 days"
        r10 = f.hz_health(data([], [], [], license=[{"licensed": True, "expiration_time": NOW - 10 * H}],
                               connection_servers=[{"name": "cs1", "status": "OK", "certificate": {"valid": True, "valid_to": NOW - 10 * H}}]),
                          {"now": NOW})
        late = dict(((p["what"], p["text"]), p["severity"]) for p in r10["problems"])
        self.assertEqual(late[("-", "the license expired %s" % f._when(NOW - 10 * H))], "critical")
        self.assertEqual(late[("cs1", "its certificate expired %s" % f._when(NOW - 10 * H))], "critical")
        self.assertEqual(got[("IC-Win11", "its current image is failed")], "critical")
        self.assertEqual(got[("corp.example.mil", "from Connection Server cs1: CANNOT_BIND")], "warning")
        self.assertEqual(got[("true_sso", "not in this Horizon (HTTP 404 at every API version, v9 to v1)")], "info")
        self.assertEqual(got[("gateways", "x answered HTTP 500")], "warning")
        self.assertEqual(r["report"]["status"], "critical")
        self.assertEqual(r["problems"][0]["severity"], "critical")       # problems first
        self.assertEqual(f.hz_health(data([], connection_servers=[{"name": "a", "status": "OK"}]), {"now": NOW})["report"]["title"],
                         "Horizon health report: healthy")
        self.assertIn("Horizon listed no Connection Server", str(f.hz_health(data([]), {})["problems"]))

    def test_capacity(self):
        full = dict(IC, id="pf", name="Full")
        spare = dict(IC, id="ps", name="Spare", pattern_naming_settings={"max_number_of_machines": 10, "number_of_spare_machines": 3})
        d = data([full, spare, {"id": "r", "name": "RDS", "type": "RDS"}],
                 [mach(str(i), "pf", "CONNECTED") for i in range(4)] + [mach("s1", "ps", "AVAILABLE"), mach("s2", "ps", "DISCONNECTED")])
        r = f.hz_capacity(d, {"warn_pct": 80, "crit_pct": 95})
        st = dict((p["name"], (p["status"], p["why"])) for p in r["pools"])
        self.assertEqual(st["Full"], ("critical", "full: no desktop left for the next user"))
        self.assertEqual(st["Spare"], ("warning", "fewer free desktops (1) than its spares (3)"))
        self.assertEqual(st["RDS"][0], "info")
        self.assertEqual((r["critical"], r["warning"]), (1, 1))

    def test_lines(self):
        self.assertEqual(f.hz_test_lines([{"name": "machines", "path": "rest/inventory/v3/machines", "status": "ok", "count": 2, "more": True},
                                          {"name": "license", "status": "missing", "error": "not in this Horizon"},
                                          {"name": "sessions", "status": "error", "error": "HTTP 403"}]),
                         ["PASS machines: rest/inventory/v3/machines - 2 record(s) and more", "----  license: not in this Horizon",
                          "FAIL sessions: HTTP 403"])
        self.assertEqual(f.hz_act_lines([{"id": "1", "ok": True}, {"id": "2", "ok": False, "error": "busy"}],
                                        [{"id": "1", "name": "a"}, {"id": "2", "label": "u on b"}], "reset"),
                         ["a: reset requested - Horizon took it", "u on b: REFUSED - busy"])
        self.assertEqual(f.hz_act_lines([{"id": "1", "status": "would"}], [], "reset"), ["1: would reset (a dry run)"])
        sc = f.hz_settings_check(data([IC]), {"horizon_protected_pools": ["IC-*", "nope"], "horizon_push_pools": ["x"],
                                             "horizon_broken_states": ["ERROR", "ERORR"], "horizon_fix_actions": {"ERROR": "zap"}})
        self.assertEqual(len(sc["errors"]), 2)
        self.assertIn("horizon_protected_pools: IC-* matches IC-Win11", sc["lines"])
        self.assertIn("ERORR is not a desktop state", " ".join(sc["warnings"]))


class Gaps(unittest.TestCase):
    """0.83.0: what the desktops check holds back now, the health report's new findings, the events and settings reports."""

    def mmd(self, i, state, **mdd):
        return mach(i, "p1", state, managed_machine_data=mdd)

    def test_clone_error_kinds(self):
        for msg, kind in (("The domain join failed", "domain"), ("Trust relationship failed", "domain"),
                          ("No IP address: DHCP", "network"), ("got 169.254.3.4", "network"),
                          ("Insufficient disk space on datastore DS2", "datastore"), ("Windows activation failed (KMS)", "activation"),
                          ("Customization operation timed out", "timeout"), ("something else", "other"), ("", "")):
            self.assertEqual(f._classify(msg), kind, msg)
        self.assertEqual(f._classify("Carbon Black removed it", {"security_agent": "carbon black"}), "security_agent")
        self.assertEqual(f._classify("x", {"bad": "("}), "other")            # a broken pattern is skipped, never an error

    def test_holds(self):
        d = data([IC], [self.mmd("1", "PROVISIONING_ERROR", clone_error_message="Domain join failed"),
                        self.mmd("2", "PROVISIONING_ERROR", clone_error_message="Customization operation timed out"),
                        self.mmd("3", "ERROR", missing_in_vcenter=True),
                        self.mmd("4", "ERROR", missing_in_vcenter=True, host_name="esx9"),
                        self.mmd("5", "CUSTOMIZING", create_time=NOW - 9 * H), self.mmd("6", "CUSTOMIZING", create_time=NOW - 1 * H),
                        self.mmd("7", "DELETING", last_maintenance_time=NOW - 30 * H, create_time=NOW - 99 * H),
                        self.mmd("8", "PROVISIONING")]
                 + [self.mmd("h%d" % n, "AGENT_UNREACHABLE", host_name="esx9") for n in range(3)])
        r = f.hz_desktops(d, {"now": NOW, "host_threshold": 3})
        fix = dict((x["id"], x["action"]) for x in r["fix"])
        why = dict((x["id"], x["reason"]) for x in r["held"])
        self.assertEqual(fix, {"2": "recover", "3": "remove", "4": "remove"})        # a ghost on a failed host is still removed
        self.assertIn("domain problem", why["1"])
        self.assertIn("stuck customizing since", why["5"])
        self.assertIn("stuck deleting", why["7"])
        self.assertNotIn("6", why)                                                 # 1 hour: still being made
        self.assertNotIn("8", why)                                                 # no time given: not counted
        self.assertIn("4 desktops on ESXi host esx9 are broken at once", why["h0"])   # the ghost there too
        self.assertEqual(r["gates"]["hosts"], {"esx9": 4})
        r = f.hz_desktops(d, {"now": NOW, "host_threshold": 0, "hold_error_kinds": [], "ghost_action": "",
                              "stuck_actions": {"customizing": "recover"}})
        fix = dict((x["id"], x["action"]) for x in r["fix"])
        why = dict((x["id"], x["reason"]) for x in r["held"])
        self.assertEqual(fix.get("1"), "recover")                                 # [] = recover every kind
        self.assertEqual(fix.get("5"), "recover")
        self.assertEqual(fix.get("h0"), "recover")                                # 0 = no host check
        self.assertIn("vCenter has no such VM any more", why["3"])                # "" = left for a person

    def test_ad_gate(self):
        ad = [{"dns_name": "corp.example.mil", "connection_servers": [{"name": "cs1", "status": "FULLY_ACCESSIBLE"},
                                                                       {"name": "cs2", "status": "CANNOT_BIND"}]}]
        d = data([IC], [mach("1", "p1", "AGENT_UNREACHABLE"), mach("2", "p1", "AGENT_ERR_NEED_REBOOT")], ad_domains=ad)
        r = f.hz_desktops(d, {"actions": {"AGENT_ERR_NEED_REBOOT": "restart"}})
        self.assertEqual([x["id"] for x in r["fix"]], ["2"])                      # a restart makes no new clone
        self.assertIn("cs2: CANNOT_BIND: a new clone could not join its domain", r["held"][0]["reason"])
        self.assertEqual([x["id"] for x in f.hz_desktops(d, {"ad_gate": False})["fix"]], ["2", "1"])
        # after the approval: AD down NOW holds the approved recover
        ok = {"desktops": [{"id": "1", "action": "recover"}, {"id": "2", "action": "restart"}]}
        rc = f.hz_desktops_recheck(ok, d, {})
        self.assertEqual([x["id"] for x in rc["act"]], ["2"])
        self.assertIn("CANNOT_BIND", rc["skipped"][0]["reason"])

    def test_recheck_kinds(self):
        d = data([IC], [self.mmd("3", "ERROR", missing_in_vcenter=True), self.mmd("4", "ERROR"),
                        self.mmd("5", "CUSTOMIZING", create_time=NOW - 9 * H), self.mmd("6", "AVAILABLE", create_time=NOW - 9 * H)])
        ok = {"desktops": [{"id": "3", "action": "remove", "ghost": True}, {"id": "4", "action": "remove", "ghost": True},
                           {"id": "5", "action": "recover", "stuck": True, "state": "CUSTOMIZING"},
                           {"id": "6", "action": "recover", "stuck": True, "state": "CUSTOMIZING"}]}
        rc = f.hz_desktops_recheck(ok, d, {"now": NOW})
        self.assertEqual([x["id"] for x in rc["act"]], ["3", "5"])
        why = dict((x["id"], x["reason"]) for x in rc["skipped"])
        self.assertEqual(why["4"], "vCenter has it again")
        self.assertIn("AVAILABLE now", why["6"])

    def test_health_additions(self):
        raw = {"connection_servers": [{"name": "cs1", "status": "OK", "default_certificate": True}],
               "virtual_centers": [{"name": "vc", "datastores": [{"id": "d1", "details": {"name": "DS1", "capacity_mb": 100000}, "free_space_mb": 3000},
                                                                  {"id": "d2", "details": {"name": "DS2", "capacity_mb": 100000}, "free_space_mb": 10000}],
                                    "hosts": [{"details": {"name": "esx1"}, "status": "NOT_RESPONDING"}]}],
               "cs_config": [{"id": "1", "name": "cs1"}],
               "cs_config:1": [{"id": "1", "name": "cs1", "ldap_backup_info": {"last_ldap_backup_time": NOW - 40 * H, "last_ldap_backup_status": "OK"}}]}
        pools = [dict(IC, provisioning_settings={"base_snapshot_id": "s2"}, provisioning_status_data={"instant_clone_pending_image_state": "READY_HELD"}),
                 dict(IC, id="p9", name="IC-Two", provisioning_settings={"base_snapshot_id": "s2"})]
        ms = [mach("1", "p9", "AVAILABLE", agent_version="8.12", agent_ipv4_address="169.254.1.1", managed_machine_data={"base_vm_snapshot_id": "s1"}),
              mach("2", "p9", "AVAILABLE", agent_version="8.11", agent_ipv4_address="192.0.2.5"),
              mach("3", "p9", "CONNECTED", agent_version="8.12", agent_ipv4_address="192.0.2.5"),
              mach("4", "p9", "BLOCKED_AGENT_VERSION")]
        h = f.hz_health(data(pools, ms, **raw), {"now": NOW})
        t = " | ".join("%s %s" % (p["severity"], p["text"]) for p in h["problems"])
        for want in ("warning it serves its own self-signed certificate", "critical 3 GB free of 98 GB (3%)", "warning 10 GB free of 98 GB (10%)",
                     "warning NOT_RESPONDING (vCenter vc)", "warning its last configuration backup was 40 hours ago",
                     "warning a new image is ready but held", "low Horizon Agent of 2 versions: 8.12 (2), 8.11 (1)",
                     "blocked for their agent version: d-4", "not in use still on an older image after the push: d-1",
                     "1 with a 169.254 address", "the same IP address on two or more desktops: 192.0.2.5 (d-2, d-3)"):
            self.assertIn(want, t)
        self.assertEqual(h["report"]["sections"][-1]["title"], "Datastores")
        # the push plan: vGPU and space
        pp = f.hz_push_pools(data([dict(IC, storage_settings={"datastores": [{"datastore_id": "d1"}]})]), "IC-Win11")
        plan = f.hz_push_plan(pp, {"vc1": {"id": "v", "name": "G", "warnings": []}},
                              {"vc1": {"id": "s", "name": "s", "path": "/s", "warnings": [], "disk_mb": 40960, "vgpu": "grid_a40-2q"}},
                              f.hz_push_start("", NOW), {"datastores": f.hz_datastores(data(**raw))})
        w = " | ".join(plan["warnings"])
        self.assertIn("vGPU profile (grid_a40-2q) is not the pool's (none)", w)
        self.assertIn("datastore DS1 has 3 GB free; the new image's replica needs about 40 GB", w)

    def test_events(self):
        ev = [{"type": "BROKER_USER_AUTHFAILED_BAD_USER_PASSWORD", "severity": "AUDIT_FAIL", "time": NOW - n * H,
               "message": "User CORP\\jdoe has failed to authenticate to Horizon from 198.51.100.23"} for n in range(1, 6)]
        ev += [{"type": "BROKER_USER_NOT_ENTITLED", "severity": "AUDIT_FAIL", "time": NOW - H, "user_id": "S-1-5-21-7", "message": "no user here"},
               {"type": "BROKER_POOL_EMPTY", "severity": "ERROR", "time": NOW - H, "desktop_pool_id": "p1", "message": "Pool IC-Win11 is empty"},
               {"type": "VLSI_X", "severity": "AUDIT_SUCCESS", "module": "Vlsi", "time": NOW - H, "message": "User CORP\\adm changed it"},
               {"type": "BROKER_POOL_EMPTY", "severity": "ERROR", "time": NOW - 30 * H, "message": "old"}]
        r = f.hz_events(data([IC], audit_events=ev), {"now": NOW, "hours": 24})
        self.assertEqual((r["failed"], r["errors"], r["admin"]), (6, 1, 1))
        self.assertEqual(r["users"], {"CORP\\jdoe": 5, "S-1-5-21-7": 1})
        self.assertEqual(r["warning"], 2)
        rows = r["report"]["sections"][1]["rows"]
        self.assertEqual(rows[0][:4], ["CORP\\jdoe", 5, "bad user password (5)", "198.51.100.23"])
        self.assertEqual(r["report"]["sections"][2]["rows"][0][:3], ["BROKER_POOL_EMPTY", 1, "IC-Win11"])
        q = __import__("json").loads(f.hz_events_filter(24, NOW))
        self.assertEqual((q["name"], q["toValue"] - q["fromValue"]), ("time", 24 * H))
        r = f.hz_events({"raw": {}, "errors": {"audit_events": "HTTP 500"}}, {"now": NOW})
        self.assertEqual(r["critical"], 1)

    def test_settings(self):
        raw = {"settings_general": [{"client_idle_session_timeout_policy": "NEVER", "client_max_session_timeout_minutes": 600,
                                     "pre_login_message": "You are accessing a U.S. Government (USG) system", "nested": {"a": True}}],
               "cs_config": [{"name": "cs1", "fips_mode_enabled": True, "smart_card_support": "OPTIONAL", "ldap_backup_info": {"x": 1}},
                             {"name": "cs2", "fips_mode_enabled": False, "smart_card_support": "REQUIRED"}]}
        base = {"general.client_idle_session_timeout_policy": "timeout_after", "general.client_max_session_timeout_minutes": {"max": 720},
                "general.pre_login_message": {"contains": "u.s. government"}, "general.nested.a": True,
                "connection_server.fips_mode_enabled": True, "connection_server.smart_card_support": {"one_of": ["REQUIRED"]},
                "security.x": 1}
        r = f.hz_settings(data(**raw), base)
        res = dict(("%s@%s" % (x[0], x[1]), x[4]) for x in r["report"]["sections"][0]["rows"])
        self.assertEqual(res["general.client_idle_session_timeout_policy@global"], "DRIFT")
        self.assertEqual(res["general.client_max_session_timeout_minutes@global"], "OK")
        self.assertEqual(res["general.pre_login_message@global"], "OK")
        self.assertEqual(res["general.nested.a@global"], "OK")
        self.assertEqual((res["connection_server.fips_mode_enabled@cs1"], res["connection_server.fips_mode_enabled@cs2"]), ("OK", "DRIFT"))
        self.assertEqual(res["connection_server.smart_card_support@cs1"], "DRIFT")
        self.assertEqual(res["security.x@global"], "NOT READ")
        self.assertEqual(r["drift"], 3)
        every = [x[0] for x in r["report"]["sections"][-1]["rows"]]
        self.assertNotIn("connection_server.ldap_backup_info.x", every)
        self.assertEqual(f.hz_settings(data(**raw), {})["report"]["title"], "Horizon settings: no baseline set")
        self.assertEqual(f._expect("5", {"min": 1, "max": 10}), (True, ">= 1 and <= 10"))
        self.assertEqual(f._expect("abc", {"not": "ABC"})[0], False)
        self.assertEqual(f._expect(None, {"max": 5})[0], False)


class Batch2(unittest.TestCase):
    """0.85.0: the sessions and logon times reports, messages, host maintenance."""

    def sess(self, i, user, mach, state="CONNECTED", start_h=1, **kw):
        d = {"id": i, "user_id": user, "machine_id": mach, "desktop_pool_id": "p1", "session_state": state, "start_time": NOW - start_h * H,
             "session_protocol": "BLAST", "client_data": {"type": "WINDOWS", "version": "8.12.0"}}
        d.update(kw)
        return d

    def test_versions(self):
        self.assertLess(f._version("8.9.0"), f._version("8.10"))
        self.assertLess(f._version("2306"), f._version("2312"))
        self.assertEqual(f._version("5.5.0 build-123"), (5, 5, 0))
        self.assertEqual(f._version(""), ())

    def test_sessions_report(self):
        ms = [mach("1", "p1", "CONNECTED"), mach("2", "p1", "AGENT_UNREACHABLE"), mach("3", "p1", "CONNECTED")]
        ss = [self.sess("a", "S-1", "1", client_data={"type": "WINDOWS", "version": "8.9.0"}),
              self.sess("b", "S-2", "2", "DISCONNECTED", 2),
              self.sess("c", "S-1", "3", "PENDING", 0.5, session_protocol="PCOIP"),
              self.sess("d", "S-3", "", "CONNECTED", 80, session_type="APPLICATION", client_data={"type": "MAC", "version": "8.1"})]
        r = f.hz_sessions_report(data([IC], ms, ss), {"now": NOW, "client_min": {"WINDOWS": "8.10", "*": "8.0"}, "pending_minutes": 10,
                                                      "long_hours": 72, "protocols": ["blast"]})
        self.assertEqual((r["old_clients"], r["pending"], r["on_broken"], r["long"], r["duplicates"]), (1, 1, 1, 1, 1))
        self.assertEqual(r["unnamed"], ["S-1", "S-2", "S-3"])
        self.assertEqual((r["warning"], r["low"]), (2, 2))                   # 1.56.0: old client, other protocol are low
        r = f.hz_sessions_report(data([IC], ms, ss, ad_users=[{"id": "S-1", "login_name": "jdoe", "domain": "CORP"}]), {"now": NOW})
        self.assertNotIn("S-1", r["unnamed"])
        self.assertEqual(r["old_clients"], 0)                                     # no baseline
        self.assertEqual(r["pending"], 1)                                         # 10 minutes by default

    def test_logon(self):
        tree = {"n": "brokerLaunch", "d": 90, "c": [{"n": "machineSelection", "d": 5},
                                                    {"n": "clientLogon", "d": 80, "c": [{"n": "userProfile", "d": 60}, {"n": "userGpo", "d": 15}]}]}
        self.assertEqual(f._phases(tree)[0], ("brokerLaunch", 90.0, 0))
        self.assertEqual(f._phases({"logon": {"duration_ms": 45000}}), [("logon", 45.0, 0)])
        raw = {"logon:a": [{"logon_segment_data": __import__("json").dumps(tree)}], "logon:b": [{}],
               "logon:c": [{"logon_segment_data": [{"n": "x", "d": 20}, {"n": "y", "d": 30}]}]}
        ss = [self.sess("a", "S-1", "1"), self.sess("b", "S-2", "2"), self.sess("c", "S-3", "3")]
        r = f.hz_logon(data([IC], [mach("1", "p1", "CONNECTED")], ss, **raw), {"warn_s": 60, "crit_s": 120})
        self.assertEqual((r["timed"], r["missing"], r["warning"], r["critical"]), (2, 1, 1, 0))
        slow = r["report"]["sections"][1]["rows"][0]
        self.assertEqual((slow[4], slow[5]), ("90", "userProfile 60 s"))          # the innermost phase, not clientLogon
        self.assertEqual(r["report"]["sections"][1]["rows"][1][4], "50")          # no root: the phases summed
        r = f.hz_logon(data([IC], [], ss, **{"logon:b": [{}]}), {})
        self.assertIn("turn on the timing profiler", r["report"]["sections"][0]["text"])
        self.assertEqual(f.hz_recent_sessions(data([IC], [], ss + [self.sess("o", "S-9", "", start_h=30)]), 24, NOW, 2), ["a", "b"])

    def test_messages(self):
        ms = [mach("1", "p1", "CONNECTED", managed_machine_data={"host_name": "esx1.example.mil"}), mach("2", "p3", "CONNECTED")]
        ss = [self.sess("a", "S-1", "1"), self.sess("b", "S-2", "2", desktop_pool_id="p3")]
        d = data([IC, PROT], ms, ss, ad_users=[{"id": "S-2", "login_name": "asmith", "domain": "CORP"}])
        t = lambda **o: [x["id"] for x in f.hz_msg_targets(d, dict(o, message="hi"))["sessions"]]   # noqa: E731
        self.assertEqual(t(pools=["IC-*"]), ["a"])
        self.assertEqual(t(host="esx1"), ["a"])
        self.assertEqual(t(users=["CORP\\asmith"]), ["b"])
        self.assertEqual(t(users=["asmith"]), ["b"])
        self.assertEqual(t(all=True), ["a", "b"])
        self.assertIn("Nobody to message", f.hz_msg_targets(d, {"message": "hi"})["problems"][0])
        self.assertIn("No message", f.hz_msg_targets(d, {"all": True})["problems"][0])

    def test_host_maintenance(self):
        on = {"host_name": "esx2.example.mil"}
        ms = [mach("1", "p1", "AVAILABLE", managed_machine_data=on), mach("2", "p1", "CONNECTED", managed_machine_data=on),
              mach("3", "p3", "AVAILABLE", managed_machine_data=on), mach("4", "p1", "MAINTENANCE", managed_machine_data=on),
              mach("5", "p1", "AVAILABLE", managed_machine_data={"host_name": "esx3.example.mil"})]
        d = data([IC, PROT], ms, [self.sess("s", "S-1", "2")])
        p = f.hz_host_plan(d, "ESX2", {"protected_pools": ["VIP-*"]})
        self.assertEqual([x["id"] for x in p["desktops"]], ["1"])
        self.assertEqual(sorted(x["id"] for x in p["held"]), ["2", "3", "4"])
        self.assertEqual([x["id"] for x in p["sessions"]], ["s"])
        self.assertEqual(p["unnamed"], ["S-1"])
        self.assertIn("Horizon has no desktop on host esx9 (hosts it knows: esx2.example.mil, esx3.example.mil)",
                      f.hz_host_plan(d, "esx9")["problems"][0])
        # after the approval: moved, taken
        ms2 = [mach("1", "p1", "AVAILABLE", managed_machine_data={"host_name": "esx3.example.mil"})]
        rc = f.hz_host_recheck({"host": "esx2", "desktops": p["desktops"]}, data([IC], ms2), {})
        self.assertEqual(rc["skipped"][0]["reason"], "it is on host esx3.example.mil now")
        rc = f.hz_host_recheck({"host": "esx2", "desktops": p["desktops"]}, d, {"protected_pools": ["VIP-*"]})
        self.assertEqual(([x["id"] for x in rc["act"]], [x["id"] for x in rc["sessions"]]), (["1"], ["s"]))
        back = f.hz_host_in_maintenance(data([IC, PROT], ms + [mach("6", "p3", "MAINTENANCE", managed_machine_data=on)]), "esx2",
                                        {"protected_pools": ["VIP-*"]})
        self.assertEqual(([x["id"] for x in back["act"]], [x["id"] for x in back["held"]]), (["4"], ["6"]))

    def test_host_names_in_full(self):
        """1.23.0: two full names, or two addresses, match only when equal; a short name still finds its full name."""
        a, b = {"host_name": "esx01.sitea.corp.example.mil"}, {"host_name": "esx01.siteb.corp.example.mil"}
        ms = [mach("1", "p1", "AVAILABLE", managed_machine_data=a), mach("2", "p1", "AVAILABLE", managed_machine_data=b),
              mach("3", "p1", "MAINTENANCE", managed_machine_data=a), mach("4", "p1", "MAINTENANCE", managed_machine_data=b)]
        d = data([IC], ms)
        self.assertEqual([x["id"] for x in f.hz_host_plan(d, "esx01.sitea.corp.example.mil")["desktops"]], ["1"])
        self.assertEqual(sorted(x["id"] for x in f.hz_host_plan(d, "esx01")["desktops"]), ["1", "2"])
        rc = f.hz_host_recheck({"host": "esx01.sitea.corp.example.mil", "desktops": [{"id": "2", "name": "d-2"}]}, d, {})
        self.assertEqual(rc["act"], [])
        back = f.hz_host_in_maintenance(d, "esx01.siteb.corp.example.mil", {})
        self.assertEqual([x["id"] for x in back["act"]], ["4"])
        ips = [mach(str(i), "p1", "AVAILABLE", managed_machine_data={"host_name": "192.0.2.%d" % (10 + i)}) for i in range(5)]
        self.assertEqual([x["id"] for x in f.hz_host_plan(data([IC], ips), "192.0.2.10")["desktops"]], ["0"])


class Module(unittest.TestCase):
    def setUp(self):
        try:
            import site_horizon
        except ImportError:                    # no ansible-core here: the filters are tested, the module is not
            self.skipTest("ansible-core is not importable")
        self.m = site_horizon

    def test_connection(self):
        c = self.m.connection({"HORIZON_URL": "horizon.example.mil/rest/", "HORIZON_USERNAME": "CORP\\svc", "HORIZON_PASSWORD": "p",
                               "HORIZON_VERIFY_SSL": "False"})
        self.assertEqual((c["url"], c["domain"], c["user"], c["verify"]), ("https://horizon.example.mil", "CORP", "svc", False))
        c = self.m.connection({"HORIZON_URL": "https://h.example.mil", "HORIZON_USER": "svc@corp.example.mil", "HORIZON_PASSWORD": "p"})
        self.assertEqual((c["domain"], c["user"], c["verify"]), ("corp.example.mil", "svc", True))
        api = self.m.Api(self.m.connection({}))
        self.assertIn('attach a credential of type "Horizon API"', api.login())
        api = self.m.Api(self.m.connection({"HORIZON_URL": "h", "HORIZON_USERNAME": "svc", "HORIZON_PASSWORD": "p"}))
        self.assertIn("No domain for the Horizon login", api.login())

    def test_bulk(self):
        r = self.m.bulk_results(["a", "b", "c"], 200, [{"id": "a", "status_code": 200}, {"id": "b", "status_code": 400,
                                                        "errors": [{"error_message": "in use"}]}], "reset")
        self.assertEqual([(x["id"], x["ok"]) for x in r], [("a", True), ("b", False), ("c", False)])   # 1.157.2: left out = unknown
        self.assertEqual(r[1]["error"], "reset refused (HTTP 400): in use")
        r = self.m.bulk_results(["a"], 403, {"error_message": "Not authorized"}, "reset")
        self.assertEqual(r[0]["error"], "HTTP 403: Not authorized")
        self.assertEqual(self.m.error_text({"errors": [{"error_key": "k"}]}), "k")

    def test_act_check_mode_and_verbs(self):
        api = self.m.Api(self.m.connection({}))
        self.assertEqual(self.m.act(api, "machines", "recover", ["1"], {}, {}, "v1", True)[0]["status"], "would")
        with self.assertRaises(ValueError):
            self.m.act(api, "machines", "format", ["1"], {}, {}, "v1", True)
        with self.assertRaises(ValueError):
            self.m.act(api, "pool", "delete", ["1"], {}, {}, "v1", True)
        self.assertEqual(self.m.act(api, "sessions", "logoff", [" "], {}, {}, "v1", False), [])



# ---- 1.157.2 Horizon QA fixes (~/relpub/review-vdi/verified.md): each test failed on v1.157.0 -------------------
AD_OK = [{"dns_name": "corp.example.mil", "connection_servers": [{"name": "cs1", "status": "FULLY_ACCESSIBLE"}]}]


class QaFilters(unittest.TestCase):
    def test_01_remove_deletes_from_disk_only_for_clones(self):
        ic = dict(IC, user_assignment="FLOATING")
        d = data([ic, FC, {"id": "p9", "name": "Odd"}],
                 [mach("1", "p1", "ERROR", managed_machine_data={"missing_in_vcenter": True}),
                  mach("2", "p2", "ERROR", user_ids=[], managed_machine_data={"missing_in_vcenter": True}),
                  mach("3", "p9", "ERROR", managed_machine_data={"missing_in_vcenter": True})], ad_domains=AD_OK)
        ok = {"desktops": [{"id": i, "action": "remove", "ghost": True} for i in ("1", "2", "3")]}
        rc = f.hz_desktops_recheck(ok, d, {})
        disk = dict((x["id"], x.get("delete_from_disk")) for x in rc["act"])
        self.assertEqual(disk, {"1": True, "2": False})                       # the full clone: its record only
        self.assertIn("SA-HZ-05", rc["skipped"][0]["reason"])                 # pool type not known: held

    def test_07_rebuild_held_on_assigned_dedicated(self):
        d = data([FC, dict(FC, id="p4", user_assignment=None)],
                 [mach("1", "p2", "ERROR", user_ids=["S-1-5-21-9"]), mach("2", "p2", "ERROR", user_ids=[]), mach("3", "p4", "ERROR")],
                 ad_domains=AD_OK)
        r = f.hz_desktops(d, {"actions": {"ERROR": "rebuild"}})
        why = dict((x["id"], x["reason"]) for x in r["held"])
        self.assertIn("it is assigned to a user in a dedicated pool", why["1"])
        self.assertIn("SA-HZ-05", why["3"])                                    # user_assignment not given
        self.assertEqual([x["id"] for x in r["fix"]], ["2"])
        rc = f.hz_desktops_recheck({"desktops": [{"id": "1", "action": "rebuild"}]}, d, {})
        self.assertEqual(rc["act"], [])

    def test_05_ad_gate_fails_closed_and_reads_v3_field(self):
        ms = [mach("1", "p1", "AGENT_UNREACHABLE"), mach("2", "p1", "AGENT_ERROR_NEEDS_REBOOT")]
        v4 = [{"dns_name": "corp.example.mil", "connection_servers_v3": [{"name": "cs2", "status": "CANNOT_BIND", "connection_status": "ERROR"}]}]
        r = f.hz_desktops(data([IC], ms, ad_domains=v4), {"actions": {"AGENT_ERROR_NEEDS_REBOOT": "restart"}})
        self.assertEqual([x["id"] for x in r["fix"]], ["2"])
        self.assertIn("CANNOT_BIND", r["held"][0]["reason"])
        res = f.hz_data({"data": {"desktop_pools": [IC], "machines": ms, "sessions": [], "ad_domains": []},
                         "errors": {"ad_domains": "the account may not read rest/monitor/v2/ad-domains (HTTP 403)"}})
        r = f.hz_desktops(res, {"actions": {"AGENT_ERROR_NEEDS_REBOOT": "restart"}})
        self.assertEqual([x["id"] for x in r["fix"]], ["2"])
        self.assertIn("SA-HZ-04", r["held"][0]["reason"])
        nostatus = [{"dns_name": "corp.example.mil", "connection_servers": []}]
        self.assertIn("SA-HZ-04", f._ad_problem(data([IC], ms, ad_domains=nostatus)))
        unknown = [{"dns_name": "corp.example.mil", "connection_servers_v3": [{"name": "cs1", "status": "UNKNOWN"}]}]
        self.assertIn("UNKNOWN", f._ad_problem(data([IC], ms, ad_domains=unknown)))
        self.assertEqual(f._ad_problem(data([IC], ms, ad_domains=AD_OK)), "")

    def test_08_passed_window_refuses(self):
        plan = {"start_ms": NOW - 30 * 60000, "logoff_policy": "FORCE_LOGOFF"}
        self.assertIn("SA-HZ-02", f.hz_push_window(plan, NOW))
        self.assertEqual(f.hz_push_window({"start_ms": NOW - 2 * 60000}, NOW), "")       # a few minutes late: still its window
        self.assertEqual(f.hz_push_window({"start_ms": 0}, NOW), "")                     # as soon as approved
        self.assertEqual(f.hz_push_body({"start_ms": 0}, NOW)["start_time"], NOW + 60000)
        self.assertEqual(f.hz_push_body({"start_ms": NOW + H}, NOW)["start_time"], NOW + H)

    def test_09_vtpm_kept_per_pool(self):
        p1 = dict(IC, provisioning_settings={"add_virtual_tpm": True})
        p2 = dict(IC, id="p5", name="IC-B", provisioning_settings={"add_virtual_tpm": False})
        p3 = dict(IC, id="p6", name="IC-C", provisioning_settings={})
        r = f.hz_push_pools(data([p1, p2, p3]), ["IC-Win11", "IC-B", "IC-C"])
        self.assertEqual([(x["name"], x["add_virtual_tpm"]) for x in r["pools"]], [("IC-Win11", True), ("IC-B", False)])
        self.assertTrue(any("SA-HZ-03" in x and "IC-C" in x for x in r["problems"]))
        pick = {"vc1": {"id": "vm", "name": "G", "path": "/G"}}
        plan = f.hz_push_plan(r, pick, {"vc1": {"id": "s", "name": "s", "path": "/s"}}, {"ms": 0, "text": "now"})
        self.assertEqual([x["add_virtual_tpm"] for x in plan["pools"]], [True, False])
        # the pool's vTPM changed after the approval: left alone
        later = data([dict(p1, provisioning_settings={"add_virtual_tpm": False})])
        rc = f.hz_push_recheck({"pools": [plan["pools"][0]]}, later, {})
        self.assertIn("vTPM", rc["skipped"][0]["reason"])

    def test_15_real_state_names_and_old_spelling(self):
        d = data([IC], [mach("1", "p1", "AGENT_ERROR_NEEDS_REBOOT"), mach("2", "p1", "AGENT_ERROR_DOMAIN_FAILURE")], ad_domains=AD_OK)
        r = f.hz_desktops(d, {"actions": {"AGENT_ERROR_NEEDS_REBOOT": "restart"}})
        self.assertEqual(sorted((x["id"], x["action"]) for x in r["fix"]), [("1", "restart"), ("2", "recover")])
        r = f.hz_desktops(d, {"broken_states": ["AGENT_ERR_NEED_REBOOT"], "actions": {"AGENT_ERR_NEED_REBOOT": "restart"}})
        self.assertEqual([(x["id"], x["action"]) for x in r["fix"]], [("1", "restart")])
        chk = f.hz_settings_check(d, {"horizon_broken_states": ["AGENT_ERROR_NEEDS_REBOOT", "AGENT_ERR_NEED_REBOOT"]})
        self.assertEqual(chk["warnings"], [])

    def test_n1_health_reads_renamed_fields(self):
        for ver, vc in ((3, {"name": "vc", "connection_servers": [{"name": "cs1", "status": "OK"}],
                             "hosts_v2": [{"details": {"name": "esx1"}, "status": "DISCONNECTED"}]}),
                        (4, {"name": "vc", "connection_servers_v3": [{"name": "cs1", "status": "CANNOT_LOGIN"}],
                             "hosts_v3": [{"details": {"name": "esx1"}, "status": "DISCONNECTED"}]}),
                        (5, {"name": "vc", "connection_servers_v3": [{"name": "cs1", "status": "CANNOT_LOGIN"}],
                             "hosts_v4": [{"details": {"name": "esx1"}, "status": "NOT_RESPONDING"}],
                             "datastores_v2": [{"id": "ds1", "details": {"name": "DS1"}, "capacity_mb": 1000, "free_space_mb": 10}]})):
            d = data([], [], virtual_centers=[vc], connection_servers=[{"name": "cs1", "status": "OK"}],
                     ad_domains=[{"dns_name": "corp.example.mil", "connection_servers_v3": [{"name": "cs1", "status": "CANNOT_BIND"}]}])
            text = str(f.hz_health(d, {"now": NOW})["problems"])
            self.assertIn("esx1", text, ver)
            self.assertIn("CANNOT_BIND", text, ver)
            if ver >= 4:
                self.assertIn("CANNOT_LOGIN", text, ver)
            if ver == 5:
                self.assertIn("DS1", text)
                self.assertEqual(f.hz_datastores(d)["ds1"]["free_mb"], 10)

    def test_27_datastores_without_id(self):
        d = data([], [], virtual_centers=[{"name": "vc", "datastores": [{"details": {"name": "DS1"}, "capacity_mb": 9, "free_space_mb": 1}]}])
        self.assertEqual(f.hz_datastores(d), {})
        pools = {"pools": [{"id": "p1", "name": "IC-Win11", "vcenter_id": "vc1", "datastores": ["ds1"]}], "problems": []}
        plan = f.hz_push_plan(pools, {"vc1": {"id": "vm", "name": "G", "path": "/G"}}, {"vc1": {"id": "s", "name": "s", "path": "/s", "disk_mb": 5}},
                              {"ms": 0, "text": "now"}, {"datastores": {}})
        self.assertTrue(any("free space was not checked" in w for w in plan["warnings"]))

    def test_25_all_pools_needs_message_all(self):
        d = data([IC, FC], [], [{"id": "s1", "user_id": "u", "machine_id": "", "desktop_pool_id": "p1", "session_state": "CONNECTED"}])
        r = f.hz_msg_targets(d, {"pools": ["*"], "message": "x"})
        self.assertTrue(any("SA-HZ-09" in p for p in r["problems"]))
        self.assertEqual(f.hz_msg_targets(d, {"pools": ["*"], "all": True, "message": "x"})["problems"], [])
        self.assertEqual(f.hz_msg_targets(d, {"pools": ["IC-*"], "message": "x"})["problems"], [])

    def test_28_unnamed_counts_sids_not_looked_up(self):
        self.assertEqual(f.hz_unnamed(["a", "b", "c"], {"a": "CORP\\a"}), ["b", "c"])

    def test_02_reconnected_session_left_alone(self):
        ss = [{"id": "s1", "user_id": "u1", "desktop_pool_id": "p1", "session_state": "DISCONNECTED", "disconnected_time": NOW - 20 * H},
              {"id": "s2", "user_id": "u2", "desktop_pool_id": "p1", "session_state": "DISCONNECTED", "disconnected_time": NOW - 20 * H}]
        first = f.hz_sessions_old(data([IC], [], ss), {"now": NOW})
        now = data([IC], [], [ss[0], dict(ss[1], session_state="CONNECTED", disconnected_time=None)])
        r = f.hz_sessions_still(first, now)
        self.assertEqual([x["id"] for x in r["logoff"]], ["s1"])
        self.assertIn("reconnected since the first look", r["held"][0]["reason"])


class QaModule(unittest.TestCase):
    def setUp(self):
        try:
            import site_horizon
        except ImportError:
            self.skipTest("ansible-core is not importable")
        self.m = site_horizon

    def fake(self, answers=None):
        """An Api whose calls are recorded and answered from {path prefix: (code, data, headers)} (default 200 [])."""
        m = self.m

        class Fake(m.Api):
            def __init__(self):
                m.Api.__init__(self, m.connection({"HORIZON_URL": "https://h.example.mil", "HORIZON_USERNAME": "CORP\\s", "HORIZON_PASSWORD": "p"}))
                self.calls = []

            def call(self, method, path, body=None, still_ok=None):
                self.calls.append((method, path, body))
                for k, v in (answers or {}).items():
                    if path.startswith(k):
                        return v
                return 200, [], {}
        return Fake()

    def test_03_21_bulk_results_unknown(self):
        r = self.m.bulk_results(["a", "b"], 200, [{"id": "a", "status_code": 200}], "enter-maintenance")
        self.assertEqual([(x["id"], x["ok"], x["status"]) for x in r], [("a", True, "done"), ("b", False, "unknown")])
        self.assertIn("SA-HZ-06", r[1]["error"])
        r = self.m.bulk_results(["a"], 200, [], "remove")
        self.assertEqual((r[0]["ok"], r[0]["status"]), (True, "done"))
        self.assertIn("no per-ID result", r[0]["note"])
        r = self.m.bulk_results(["a"], 200, [{"id": "a", "status_code": 400, "error_messages": ["in use by a task"]}], "reset")
        self.assertIn("in use by a task", r[0]["error"])
        r = self.m.bulk_results(["a"], -1, {"error_message": "timed out"}, "remove")
        self.assertEqual(r[0]["status"], "unknown")
        self.assertIn("check Horizon Console", r[0]["error"])

    def test_31_password_kept(self):
        self.assertEqual(self.m.connection({"HORIZON_PASSWORD": " pw "})["password"], " pw ")

    def test_06_https_only(self):
        for url in ("http://192.0.2.10", "https://svc:pw@h.example.mil"):
            api = self.m.Api(self.m.connection({"HORIZON_URL": url, "HORIZON_USERNAME": "CORP\\svc", "HORIZON_PASSWORD": "p"}))
            api.raw = lambda *a, **k: self.fail("connected to " + url)
            self.assertIn("SA-HZ-01", api.login())
        api = self.m.Api(self.m.connection({"HORIZON_URL": "http://127.0.0.1:1", "HORIZON_USERNAME": "CORP\\svc", "HORIZON_PASSWORD": "p"}))
        api.raw = lambda *a, **k: (401, {}, {})
        self.assertNotIn("SA-HZ-01", api.login())

    def test_18_list_answered_with_one_record(self):
        api = self.fake({"rest/inventory/v1/machines": (200, {"id": "x"}, {})})
        rows, why = api.get_all("rest/inventory/v1/machines")
        self.assertIn("SA-HZ-08", why)

    def test_19_read_by_id_probes_one_record(self):
        api = self.fake()
        self.m.read(api, [{"name": "ad_users", "key": "user:S-1", "id": "S-1"}])
        # never a whole-directory list to find the path (1.157.2 + N4: ad_users is v1, read by /{id}, no probe)
        self.assertEqual([p for _, p, _ in api.calls], ["rest/external/v1/ad-users-or-groups/S-1"])
        api = self.fake()
        self.m.read(api, ["machines"])
        self.assertIn("size=1", api.calls[0][1])                                     # a probe asks one record

    def test_20_logon_segment_pinned_to_v1(self):
        api = self.fake({"rest/helpdesk/v1/": (200, {}, {}), "rest/helpdesk/": (400, {"error_message": "internal_session_id"}, {})})
        path, why = api.find("logon_segment", "?session_id=s1")
        self.assertEqual((path, why), ("rest/helpdesk/v1/logon-timing/logon-segment", ""))

    def test_29_every_route_is_in_the_api(self):
        import json
        routes = json.load(open(os.path.join(HERE, "horizon", "routes.json")))
        known, bodies = routes["routes"], routes["bodies"]
        built = []
        for target, verbs in (("machines", self.m.MACHINE_VERBS), ("sessions", self.m.SESSION_VERBS), ("pool", ("push-image",))):
            for verb in verbs:
                api = self.fake()
                body = {"add_virtual_tpm": True, "parent_vm_id": "v", "snapshot_id": "s"} if target == "pool" else (
                    {"message": "x"} if verb == "send-message" else {})
                query = {"forced": True} if verb == "logoff" else {}
                self.m.act(api, target, verb, ["id1"], body, query, "v1", False)
                for method, path, b in [c for c in api.calls if c[0] != "GET"]:      # a GET: restart asks which release
                    route, _, q = path.partition("?")
                    key = "%s /%s" % (method, re.sub(r"desktop-pools/[^/]+/", "desktop-pools/{id}/", route[len("rest/"):]))
                    built.append(key)
                    self.assertIn(key, known, "%s %s builds a route Horizon does not have" % (target, verb))
                    for name in [kv.split("=")[0] for kv in q.split("&") if kv]:
                        self.assertIn(name, known[key]["query"], "%s: query %s" % (key, name))
                    if verb == "remove":
                        self.assertLessEqual(set(b), set(bodies["MachineDeleteSpec"]))
                        self.assertLessEqual(set(b["machine_delete_data"]), set(bodies["MachineDeleteData"]))
                        self.assertIs(b["machine_delete_data"]["delete_from_disk"], False)      # record only unless told
                    if target == "pool":
                        self.assertLessEqual(set(b), set(bodies["DesktopPoolPushImageSpec"]))
        self.assertIn("POST /inventory/v1/machines/action/enter-maintenance", built)



class QaNeon(unittest.TestCase):
    """1.157.2, ~/relpub/review-vdi/verified-neon.md "add to 1.157.2"."""
    def setUp(self):
        try:
            import site_horizon
        except ImportError:
            self.skipTest("ansible-core is not importable")
        self.m = site_horizon

    def fake(self, answers=None):
        return QaModule.fake(self, answers)

    def test_n3_restart_body_by_release(self):
        api = self.fake({"rest/inventory/v9/machines": (200, [], {})})          # machines v9: Horizon 2512+
        self.m.act(api, "machines", "restart", ["a", "a", "b"], {}, {}, "v1", False)
        self.assertEqual(api.calls[-1][2], {"machineIds": ["a", "b"]})            # 23: an ID once
        api = self.fake({"rest/inventory/v9/": (404, {}, {}), "rest/inventory/v8/": (404, {}, {}), "rest/inventory/v7/": (404, {}, {}),
                         "rest/inventory/v6/": (404, {}, {})})                    # machines v5 at most: 2406 and before
        self.m.act(api, "machines", "restart", ["a"], {}, {}, "v1", False)
        self.assertEqual(api.calls[-1][2], ["a"])
        api = self.fake({"rest/inventory/": (403, {}, {})})                       # cannot tell: refused, nothing sent
        r = self.m.act(api, "machines", "restart", ["a"], {}, {}, "v1", False)
        self.assertIn("SA-HZ-10", r[0]["error"])
        self.assertFalse([c for c in api.calls if c[0] == "POST"])

    def test_n4_ad_users_pinned_to_v1(self):
        api = self.fake()
        self.m.read(api, [{"name": "ad_users", "query": {"filter": {"type": "Equals", "name": "login_name", "value": "jdoe"}}}])
        self.assertTrue(api.calls and all("/external/v1/ad-users-or-groups" in p for _, p, _ in api.calls), api.calls)

    def test_02_no_negative_cache_for_one_item(self):
        api = self.fake({"rest/helpdesk/v1/logon-timing/logon-segment?session_id=s1": (404, {"error_message": "none"}, {})})
        data, _, errors = self.m.read(api, [{"name": "logon_segment", "key": "logon:s1", "query": {"session_id": "s1"}},
                                            {"name": "logon_segment", "key": "logon:s2", "query": {"session_id": "s2"}}])
        self.assertIn("logon:s1", errors)
        self.assertNotIn("logon:s2", errors)

    def test_26_scheme_case_and_bad_ca(self):
        self.assertEqual(self.m.connection({"HORIZON_URL": "HTTPS://cs.example.mil"})["url"], "https://cs.example.mil")
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as fh:
            fh.write("not a certificate")
        try:
            api = self.m.Api(self.m.connection({"HORIZON_URL": "https://cs.example.mil", "HORIZON_USERNAME": "CORP\\s", "HORIZON_PASSWORD": "p"}),
                             ca_path=fh.name)
            self.assertIn("SA-HZ-11", api.login())
        finally:
            os.unlink(fh.name)

    def test_37_cut_reply_is_no_answer(self):
        import http.client
        api = self.m.Api(self.m.connection({"HORIZON_URL": "https://cs.example.mil"}))
        def cut(*a, **k):
            raise http.client.IncompleteRead(b"{")
        api.opener.open = cut
        code, data, _ = api.raw("GET", "rest/x")
        self.assertEqual(code, -1)

    def test_04_relogin_once(self):
        m = self.m
        api = m.Api(m.connection({"HORIZON_URL": "https://cs.example.mil", "HORIZON_USERNAME": "CORP\\s", "HORIZON_PASSWORD": "p"}))
        seen = []

        def raw(method, path, body=None, auth=True):
            seen.append(path)
            if path == "rest/login":
                return 200, {"access_token": "t%d" % len(seen), "refresh_token": "r"}, {}
            if path == "rest/refresh":
                return 400, {}, {}
            return (401, {}, {}) if api.token == "t1" else (200, [], {})
        api.raw = raw
        self.assertEqual(api.login(), "")
        self.assertEqual(api.call("GET", "rest/x")[0], 200)
        self.assertEqual(seen.count("rest/login"), 2)


class QaNeonFilters(unittest.TestCase):
    def test_15b_application_sessions_on_a_protected_farm(self):
        ss = [{"id": "s8", "user_id": "u1", "machine_id": "", "desktop_pool_id": "", "farm_id": "f1", "session_state": "DISCONNECTED",
               "disconnected_time": NOW - 30 * H},
              {"id": "s9", "user_id": "u2", "machine_id": "", "desktop_pool_id": "", "farm_id": "", "session_state": "DISCONNECTED",
               "disconnected_time": NOW - 30 * H}]
        d = f.hz_data({"data": {"desktop_pools": [IC], "machines": [], "sessions": ss, "farms": [{"id": "f1", "name": "RDS-Farm"}]}})
        r = f.hz_sessions_old(d, {"now": NOW, "protected_pools": ["RDS-*"]})
        why = dict((x["id"], x["reason"]) for x in r["held"])
        self.assertIn("farm RDS-Farm is protected", why["s8"])
        self.assertIn("neither a pool nor a farm", why["s9"])
        r = f.hz_sessions_old(d, {"now": NOW, "exclude_pools": ["RDS-Farm"]})
        self.assertIn("s8", [x["id"] for x in r["held"]])
        u = f.hz_user(d, "S-1-5-21-0")
        u["sessions"] = [{"id": "s8", "machine_id": "", "machine": "(an RDS host)", "pool_id": "", "farm_id": "f1", "state": "DISCONNECTED"}]
        t = f.hz_user_targets(u, "logoff", d, {"protected_pools": ["RDS-Farm"]})
        self.assertEqual(t["ids"], [])

    def test_31f_not_in_use_is_not_red(self):
        d = data([], [], connection_servers=[{"name": "cs1", "status": "OK", "services": [{"service_name": "Blast", "status": "NOT_IN_USE"}]}])
        self.assertEqual(f.hz_health(d, {"now": NOW})["problems"], [])



class QaGate(unittest.TestCase):
    """1.157.2 gate review (~/relpub/review-15702/gate.log): each failed before its fix."""
    def test_p1_unknown_or_odd_source_held_and_disk_only_for_two(self):
        odd = dict(FC, id="p7", source="UNKNOWN", user_assignment="FLOATING")
        ice = dict(IC, id="p8", source="INSTANT_CLONE_ENGINE")
        d = data([odd, ice], [mach("1", "p7", "ERROR", managed_machine_data={"missing_in_vcenter": True}),
                              mach("2", "p8", "ERROR", managed_machine_data={"missing_in_vcenter": True})], ad_domains=AD_OK)
        rc = f.hz_desktops_recheck({"desktops": [{"id": "1", "action": "remove", "ghost": True},
                                                 {"id": "2", "action": "remove", "ghost": True}]}, d, {})
        why = dict((x["id"], x["reason"]) for x in rc["skipped"])
        self.assertIn("SA-HZ-05", why["1"])
        self.assertIn("SA-HZ-05", why["2"])                                    # not a source Horizon documents: held
        self.assertEqual(f.CLONES, ("INSTANT_CLONE", "LINKED_CLONE"))

    def test_p1_dedicated_without_assignment_field_held(self):
        m = {"id": "1", "name": "d-1", "desktop_pool_id": "p2", "state": "ERROR"}              # no user_ids, no user_id
        r = f.hz_desktops(data([FC], [m], ad_domains=AD_OK), {"actions": {"ERROR": "rebuild"}})
        self.assertEqual(r["fix"], [])
        self.assertIn("SA-HZ-05", r["held"][0]["reason"])

    def test_p1_ad_one_server_without_status(self):
        ad = [{"dns_name": "corp.example.mil", "connection_servers": [{"name": "cs1", "status": "FULLY_ACCESSIBLE"}, {"name": "cs2"}]}]
        self.assertIn("SA-HZ-04", f._ad_problem(data([IC], [], ad_domains=ad)))

    def test_p1_user_help_recover_waits_for_ad(self):
        ad = [{"dns_name": "corp.example.mil", "connection_servers": [{"name": "cs1", "status": "CANNOT_BIND"}]}]
        d = data([IC], [mach("1", "p1", "AGENT_UNREACHABLE")], ad_domains=ad)
        u = {"machines": [{"id": "1", "name": "d-1", "pool_id": "p1", "pool": "IC-Win11", "others": 0}], "sessions": []}
        t = f.hz_user_targets(u, "recover", d, {})
        self.assertEqual(t["ids"], [])
        self.assertIn("CANNOT_BIND", t["held"][0]["reason"])
        self.assertEqual(f.hz_user_targets(u, "restart", d, {})["ids"], ["1"])

    def test_p2_farm_checked_with_a_pool(self):
        rds = {"id": "p9", "name": "RDS-Desk", "source": "RDS", "type": "RDS"}
        ss = [{"id": "s1", "user_id": "u", "desktop_pool_id": "p9", "farm_id": "f1", "session_state": "DISCONNECTED",
               "disconnected_time": NOW - 30 * H}]
        d = f.hz_data({"data": {"desktop_pools": [rds], "machines": [], "sessions": ss, "farms": [{"id": "f1", "name": "Farm-Prot"}]}})
        r = f.hz_sessions_old(d, {"now": NOW, "protected_pools": ["Farm-Prot"]})
        self.assertEqual(r["logoff"], [])

    def test_p3_reconnect_status_recomputed(self):
        ss = [{"id": "s1", "user_id": "u1", "desktop_pool_id": "p1", "session_state": "DISCONNECTED", "disconnected_time": NOW - 20 * H}]
        first = f.hz_sessions_old(data([IC], [], ss), {"now": NOW})
        r = f.hz_sessions_still(first, data([IC], [], [dict(ss[0], session_state="CONNECTED", disconnected_time=None)]))
        self.assertEqual(r["report"]["status"], "ok")

    def test_p2_capacity_title_says_not_read(self):
        res = f.hz_data({"data": {"desktop_pools": [IC], "machines": [], "sessions": []}, "errors": {"machines": "HTTP 403"}})
        r = f.hz_capacity(res, {})
        self.assertIn("not read in full", r["report"]["title"])


class QaGateModule(unittest.TestCase):
    def setUp(self):
        try:
            import site_horizon
        except ImportError:
            self.skipTest("ansible-core is not importable")
        self.m = site_horizon

    def test_p1_bulk_rows_without_id_or_status(self):
        r = self.m.bulk_results(["a", "b"], 200, [{"status_code": 400}], "enter-maintenance")
        self.assertEqual([x["status"] for x in r], ["unknown", "unknown"])
        r = self.m.bulk_results(["a"], 200, [{"id": "a"}], "enter-maintenance")
        self.assertEqual(r[0]["status"], "unknown")
        r = self.m.bulk_results(["a"], 200, [], "enter-maintenance")       # documented per-ID answer: empty is not proof
        self.assertEqual(r[0]["status"], "unknown")
        r = self.m.bulk_results(["a"], 200, {}, "remove")                  # DELETE machines: "No Content"
        self.assertEqual(r[0]["status"], "done")

    def test_p2_restart_ambiguous_under_a_low_ceiling(self):
        api = QaModule.fake(self, {"rest/inventory/v5/machines": (200, [], {})})
        api.newest = 5
        r = self.m.act(api, "machines", "restart", ["a"], {}, {}, "v1", False)
        self.assertIn("SA-HZ-10", r[0]["error"])

    def test_p2_item_404_not_cached(self):
        api = QaModule.fake(self)
        def call(method, path, body=None, still_ok=None):
            api.calls.append((method, path, body))
            return (404, {}, {}) if "base_vm_id=x" in path else (200, [], {})
        api.call = call
        data, _, errors = self.m.read(api, [{"name": "base_snapshots", "key": "s:x", "query": {"vcenter_id": "v", "base_vm_id": "x"}},
                                            {"name": "base_snapshots", "key": "s:y", "query": {"vcenter_id": "v", "base_vm_id": "y"}}])
        self.assertNotIn("s:y", errors)



class QaGate2(unittest.TestCase):
    """1.157.2 focused re-gate (~/relpub/review-15702/gate2.log)."""
    def test_assignment_null_or_odd_is_unknown(self):
        for bad in (None, {}):
            m = {"id": "1", "name": "d-1", "desktop_pool_id": "p2", "state": "ERROR", "user_ids": bad}
            r = f.hz_desktops(data([FC], [m], ad_domains=AD_OK), {"actions": {"ERROR": "rebuild"}})
            self.assertEqual(r["fix"], [], bad)

    def test_ad_null_row_closes(self):
        ad = [{"dns_name": "corp.example.mil", "connection_servers": [{"name": "cs1", "status": "FULLY_ACCESSIBLE"}, None]}]
        self.assertIn("SA-HZ-04", f._ad_problem(data([IC], [], ad_domains=ad)))

    def test_bulk_status_below_200_unknown_and_delete_confirmed(self):
        try:
            import site_horizon as m
        except ImportError:
            self.skipTest("ansible-core is not importable")
        self.m = m
        r = m.bulk_results(["a"], 200, [{"id": "a", "status_code": 100}], "enter-maintenance")
        self.assertEqual(r[0]["status"], "unknown")
        api = QaModule.fake(self, {"rest/inventory/v1/machines/a": (404, {}, {}), "rest/inventory/v1/machines/b": (200, {"id": "b"}, {}),
                                   "rest/inventory/v1/machines": (200, {}, {})})
        r = m.act(api, "machines", "remove", ["a", "b"], {}, {}, "v1", False)
        self.assertEqual([x["status"] for x in r], ["done", "unknown"])            # an empty answer: each record looked up

    def test_push_window_on_the_wall_clock(self):
        try:
            import site_horizon as m
        except ImportError:
            self.skipTest("ansible-core is not importable")
        import time
        self.m = m
        api = QaModule.fake(self)
        r = m.act(api, "pool", "push-image", ["p1"], {"logoff_policy": "FORCE_LOGOFF", "window_end_ms": int(time.time() * 1000) - 1000},
                  {}, "v1", False)
        self.assertIn("SA-HZ-02", r[0]["error"])
        self.assertEqual(api.calls, [])
        m.act(api, "pool", "push-image", ["p1"], {"logoff_policy": "FORCE_LOGOFF", "window_end_ms": 0}, {}, "v1", False)
        self.assertNotIn("window_end_ms", api.calls[-1][2])

    def test_push_window_checked_again_after_a_token_refresh(self):
        try:
            import site_horizon as m
        except ImportError:
            self.skipTest("ansible-core is not importable")
        clock = [1000.0]
        api = m.Api(m.connection({"HORIZON_URL": "https://cs.example.mil", "HORIZON_USERNAME": "CORP\\s", "HORIZON_PASSWORD": "p"}))
        api.token, api.refresh, sent = "t", "r", []

        def raw(method, path, body=None, auth=True):
            sent.append(path)
            clock[0] += 1.0                     # each answer takes a second: the refresh ends after the window
            if path == "rest/refresh":
                return 200, {"access_token": "t2"}, {}
            return (401, {}, {}) if len(sent) == 1 else (200, {}, {})
        api.raw = raw
        real = m.time.time
        m.time.time = lambda: clock[0]
        try:
            r = m.act(api, "pool", "push-image", ["p1"], {"logoff_policy": "FORCE_LOGOFF", "window_end_ms": 1001500}, {}, "v1", False)
        finally:
            m.time.time = real
        self.assertEqual(sent.count("rest/inventory/v1/desktop-pools/p1/action/schedule-push-image"), 1)
        self.assertIn("SA-HZ-02", r[0]["error"])


if __name__ == "__main__":
    unittest.main()
