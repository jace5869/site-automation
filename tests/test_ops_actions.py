#!/usr/bin/env python3
"""Operations job contracts. Runs without vCenter, SWIS or a container engine."""
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
for folder in ("plugins/filter", "plugins/module_utils", "roles/vmware_vm/library"):
    sys.path.insert(0, str(ROOT / folder))
import ops_action
import site_sw_node_manage as sw
import site_vmware_host_maint as vm


class Client:
    def __init__(self):
        self.nodes = [dict(NodeID=1, Caption="esx01", DNS="esx01.example.mil", IPAddress="192.0.2.1", UnManaged=False)]
        self.queries = []
        self.calls = []
        self.rename = self.deny = self.disagree = self.read_error = False

    def query(self, query, params):
        self.queries.append((query, params))
        if "id" in params:
            if self.rename:
                return [dict(self.nodes[0], Caption="other", DNS="")]
            if self.read_error and self.calls:
                raise sw.rs.sw.SwisError("read failed")
            return [n for n in self.nodes if n["NodeID"] == params["id"]]
        return self.nodes

    def invoke(self, verb, args):
        self.calls.append((verb, args))
        if self.deny:
            raise sw.rs.sw.SwisError("HTTP 403")
        if not self.disagree:
            if verb == "Unmanage":
                self.nodes[0].update(UnManaged=True, UnManageFrom=args[1], UnManageUntil=args[2])
            else:
                self.nodes[0].update(UnManaged=False, UnManageFrom="", UnManageUntil="")


PICK = "esx01 | 192.0.2.1 | N:1"
_UNSET = object()


def trace_run(case, **options):
    events = []
    start = sw.rs.parse("2026-01-01T10:00:00Z")

    class Recorder(Client):
        timeout = 30
        user = "operator1"

        def create(self, entity, properties):
            events.append(("create", entity, properties))

        def query(self, query, params):
            events.append(("query", query, params))
            return super().query(query, params)

        def invoke(self, verb, args):
            events.append(("invoke", verb, args))
            super().invoke(verb, args)
            if case == "still_managed":
                self.nodes[0]["UnManaged"] = False
            if case == "other_end":
                self.nodes[0]["UnManageUntil"] = "2026-01-01T10:30:00Z"

    client = Recorder()
    client.deny = case == "error"
    client.read_error = case == "read_failed"
    if case == "missing":
        client.nodes.clear()
    if case in ("already", "remanage"):
        client.nodes[0].update(UnManaged=True, UnManageUntil="2026-01-01T11:00:00Z")

    def clock():
        events.append("clock")
        if client.queries and case in ("near", "late"):
            return start + datetime.timedelta(seconds=59 if case == "near" else 61)
        return start

    action = "remanage" if case == "remanage" else "unmanage"
    rows = sw.run(client, [PICK], action, "1h", case == "check", picked=[PICK], budget=60, clock=clock, **options)
    return events, rows[0]


# Recorded on b50539fa before changing the module. Include clock reads and the full SWQL and verb bodies.
READ = ("query", "SELECT NodeID, Caption, DNS, IPAddress, UnManaged, UnManageFrom, UnManageUntil "
        "FROM Orion.Nodes WHERE NodeID = @id", {"id": 1})
READ_NOTES = ("query", "SELECT NodeNoteID, NodeID, Note, Uri FROM Orion.NodeNotes WHERE NodeID = @id", {"id": 1})
LOOKUP = ["clock", "clock", READ]
BEFORE_WRITE = LOOKUP + ["clock"]
WRITE = ("invoke", "Unmanage", ["N:1", "2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z", False])
NEAR = ("invoke", "Unmanage", ["N:1", "2026-01-01T10:00:59Z", "2026-01-01T11:00:59Z", False])
OFF = {
    "managed": (BEFORE_WRITE + [WRITE, READ], "done", "",
                "unmanaged until 2026-01-01T11:00:00Z (10:00-11:00 UTC) - to undo: run with action remanage"),
    "already": (BEFORE_WRITE, "unchanged", "", "already unmanaged until 2026-01-01T11:00:00Z - left as it is"),
    "missing": (LOOKUP, "failed", "SA-SWNODE-04",
                "SA-SWNODE-04: the picked node N:1 disappeared (run SolarWinds - refresh node pick list). "
                "Fix: Verify the node identity and run the job again."),
    "check": (BEFORE_WRITE, "would", "", "would unmanage until 2026-01-01T11:00:00Z (10:00-11:00 UTC)"),
    "near": (BEFORE_WRITE + [NEAR, READ], "done", "",
             "unmanaged until 2026-01-01T11:00:59Z (10:00-11:00 UTC) - to undo: run with action remanage"),
    "late": (BEFORE_WRITE, "failed", "SA-SWNODE-02",
             "SA-SWNODE-02: took too long - not changed. Fix: Check the SolarWinds (manage nodes) credential, "
             "connection and time budget."),
    "error": (BEFORE_WRITE + [WRITE], "failed", "SA-SWNODE-05",
              "SA-SWNODE-05: HTTP 403. Fix: Check the account's node management rights and the node state."),
    "remanage": (BEFORE_WRITE + [("invoke", "Remanage", ["N:1"]), READ], "done", "", "remanaged node"),
}
for case, detail in (("read_failed", " (the read-back failed (read failed))"),
                     ("other_end", " (SolarWinds shows the end 2026-01-01T10:30:00Z)"),
                     ("still_managed", "")):
    OFF[case] = (BEFORE_WRITE + [WRITE, READ], "done", "", OFF["managed"][3] + detail)


class SolarWinds(unittest.TestCase):
    def test_released_calls_and_rows(self):
        for case, (events, result, code, why) in OFF.items():
            with self.subTest(case=case):
                expected = events, dict(host=PICK, node="esx01", result=result, code=code, why=why)
                self.assertEqual(trace_run(case), expected)
                self.assertEqual(trace_run(case, reason_to="off", reason="planned"), expected)
                if case != "remanage":
                    self.assertEqual(trace_run(case, reason_to="note", reason=" \x00\t"), expected)

    def test_note_starts_with_all_released_calls(self):
        for case, (events, result, code, why) in OFF.items():
            with self.subTest(case=case):
                summary = {}
                actual, row = trace_run(case, reason_to="note", reason="planned", summary=summary)
                self.assertEqual(actual[:len(events)], events)
                self.assertEqual((row["result"], row["code"]), (result, code))
                self.assertIn("reason_notice", summary)
                if case == "managed":
                    self.assertEqual(actual[len(events):], ["clock", ("create", "Orion.NodeNotes", dict(
                        NodeID=1, AccountID="operator1", TimeStamp=WRITE[2][1],
                        Note="Unmanaged until 2026-01-01T11:00:00Z by AAP job: planned"))])
                elif case == "near":
                    self.assertEqual(actual[len(events):], ["clock"])
                    self.assertEqual(row["why"], why + " ; node note skipped, no time left in this run")
                elif case == "remanage":
                    self.assertEqual(actual[len(events):], ["clock", READ_NOTES])
                    self.assertEqual(row["why"], why + " ; no reason note of this job on the node")
                else:
                    self.assertEqual(actual, events)
                    if case == "check":
                        why += " ; would write the reason as a node note"
                        self.assertEqual(summary["reason_notice"], sw.note_summary({}))
                    if case in ("read_failed", "other_end", "still_managed"):
                        why += " ; node note not written - SolarWinds did not confirm this window"
                        self.assertEqual(summary["reason_notice"],
                                         "Node notes: written 0, not written 0, unknown 0, skipped 0, not confirmed 1")
                    self.assertEqual(row["why"], why)

    def setUp(self):
        self.c = Client()
        self.now = sw.rs.parse("2026-01-01T10:00:00Z")

    def act(self, hosts=("esx01",), action="unmanage", duration="1h", check=False, **kw):
        kw.setdefault("clock", lambda: self.now)
        return sw.run(self.c, hosts, action, duration, check, **kw)[0]

    def test_windows(self):
        self.assertEqual(self.act(duration="4h")["result"], "done")
        self.assertEqual(self.c.calls, [("Unmanage", ["N:1", "2026-01-01T10:00:00Z", "2026-01-01T14:00:00Z", False])])
        self.assertEqual(self.act()["result"], "unchanged")
        self.assertIn("was ", self.act(duration="8h")["why"])
        self.assertEqual(self.act(action="remanage")["result"], "done")
        self.assertEqual(self.c.calls[-1], ("Remanage", ["N:1"]))
        self.assertEqual(self.act(action="remanage")["why"], "not unmanaged")
        self.assertEqual(len(self.c.calls), 3)

    def test_later_start_and_unreadable_end(self):
        self.c.nodes[0].update(UnManageFrom="2026-01-02T00:00:00Z", UnManageUntil="2026-01-03T00:00:00Z")
        self.assertIn("was ", self.act()["why"])
        self.c.nodes[0].update(UnManageUntil="?")
        self.assertEqual(self.act()["result"], "unchanged")

    def test_dry_and_until_remanage(self):
        self.assertEqual(self.act(check=True)["result"], "would")
        self.assertFalse(self.c.calls)
        self.act(duration="until_remanage", forever_days=10)
        self.assertEqual(self.c.calls[0][1][2], "2026-01-11T10:00:00Z")

    def test_matching(self):
        for names in (["absent"], ["192.0.2.1"], ["esx01", "esx01.example.mil"]):
            self.assertEqual(self.act(hosts=names)["code"], "SA-SWNODE-03")
        self.c.nodes.append(dict(self.c.nodes[0], NodeID=2))
        self.assertEqual(self.act()["code"], "SA-SWNODE-03")
        self.assertFalse(self.c.calls)

    def test_verify_identity_write_and_readback(self):
        self.c.rename = True
        self.assertEqual(self.act()["code"], "SA-SWNODE-04")
        self.assertFalse(self.c.calls)
        self.c.rename, self.c.deny = False, True
        self.assertEqual(self.act()["code"], "SA-SWNODE-05")
        self.c.deny, self.c.disagree = False, True
        self.assertEqual(self.act()["code"], "SA-SWNODE-06")
        self.c.calls.clear()
        self.c.disagree, self.c.read_error = False, True
        row = self.act()
        self.assertEqual(row["result"], "done")
        self.assertIn("the read-back failed", row["why"])

    def test_readback_end_alone_can_verify(self):
        def write(verb, args):
            self.c.nodes[0].update(UnManaged=False, UnManageFrom="", UnManageUntil="2026-01-01T12:01:30")

        self.c.invoke = write
        row = self.act(tz=datetime.timezone(datetime.timedelta(hours=1)))
        self.assertEqual(row["result"], "done")
        self.c.nodes[0].update(UnManaged=True)
        self.c.invoke = lambda verb, args: None          # the Remanage changed nothing: still unmanaged
        self.assertEqual(self.act(action="remanage")["code"], "SA-SWNODE-06")

    def test_remanage_verified_by_unmanaged_even_when_orion_keeps_the_old_end(self):
        # review 1.150.0: Orion may keep UnManageFrom / Until after a Remanage - UnManaged false is the proof
        self.c.nodes[0].update(UnManaged=True, UnManageFrom="2026-01-01T09:00:00Z", UnManageUntil="2026-01-01T18:00:00Z")

        def remanage(verb, args):
            self.c.calls.append((verb, args))
            self.c.nodes[0].update(UnManaged=False)
        self.c.invoke = remanage
        row = self.act(action="remanage")
        self.assertEqual((row["result"], row["code"]), ("done", ""), row)
        self.c.invoke = Client.invoke.__get__(self.c)
        self.assertEqual(self.act(check=True)["result"], "would")
        self.assertEqual(self.act()["result"], "done")
        self.assertEqual([verb for verb, _ in self.c.calls], ["Remanage", "Unmanage"])

    def test_a_naive_end_is_read_in_the_site_zone(self):
        # review 1.150.0: 14:30 without a zone at UTC+1 is 13:30Z - before a 4 h window from 10:00Z ends (14:00Z)
        self.c.nodes[0].update(UnManaged=True, UnManageFrom="2026-01-01T10:30:00", UnManageUntil="2026-01-01T14:30:00")
        row = self.act(duration="4h", tz=datetime.timezone(datetime.timedelta(hours=1)))
        self.assertEqual(row["result"], "done", row)
        self.assertEqual(self.c.calls[0][1][2], "2026-01-01T14:00:00Z")

    def test_budget(self):
        late = self.now + datetime.timedelta(seconds=301)
        clock = Mock(side_effect=[self.now, self.now, self.now, late])
        self.assertIn("took too long", self.act(clock=clock)["why"])
        self.assertFalse(self.c.calls)

    def test_query_failure_applies_to_every_host(self):
        self.c.query = Mock(side_effect=sw.rs.sw.SwisError("login refused"))
        rows = sw.run(self.c, ["a", "b"], "unmanage", "1h", False)
        self.assertEqual([r["code"] for r in rows], ["SA-SWNODE-02"] * 2)


class NodeNoteOpener(unittest.TestCase):
    picks = [PICK] + ["esx%02d | 192.0.2.%d | N:%d" % (i, i, i) for i in range(2, 6)]
    base = "https://sw.example.mil:17774/SolarWinds/InformationService/v3/Json/"
    uri = b'"swis://sw.example.mil/Orion/Orion.NodeNotes/NodeNoteID=42"'

    def setUp(self):
        self.now = sw.rs.parse("2026-01-01T10:00:00Z")
        self.nodes = {i: dict(NodeID=i, Caption="esx%02d" % i, UnManaged=False) for i in range(1, 6)}
        self.events = []
        self.writes = []
        self.notes = []
        self.note_rows = []
        self.note_reply = None
        self.deletes = []
        self.delete_status = 204
        self.summary = {}
        self.delay = self.note_time = 0
        self.responses = {}
        self.body = self.uri
        self.error = None
        self.apply = True
        self.after_write = {}
        self.prop_name = "UnmanageReason"
        self.prop_rows = {i: dict(NodeID=i, Uri="swis://sw.example.mil/Orion/Orion.Nodes/NodeID=%d" % i, Reason=None)
                          for i in range(1, 6)}
        self.prop_replies = []
        self.prop_posts = []
        self.prop_statuses = {}
        self.prop_readback_override = _UNSET
        self.prop_delay = 0
        self.prop_post_delay = 0
        self.prop_queries = 0
        self.client = sw.Manager("https://sw.example.mil", "CORP\\operator1", "test", timeout=30, retries=2,
                                 opener=NS(open=self.open))

    def clock(self):
        self.events.append("clock")
        return self.now

    def open(self, request, timeout):
        data = json.loads(request.data) if request.data is not None else None
        self.events.append((request.get_method(), request.full_url, data, timeout))
        if request.get_method() == "DELETE":
            reply = NS(status=self.delete_status, read=Mock(), close=Mock())
            self.deletes.append((request, reply))
            self.now += datetime.timedelta(seconds=self.note_time)
            if isinstance(self.delete_status, Exception):
                raise self.delete_status
            if self.delete_status >= 300:
                raise sw.rs.HTTPError(request.full_url, self.delete_status, "private response", {}, None)
            return reply
        if isinstance(data, list):
            self.writes.append(data)
            if self.apply:
                node = self.nodes[int(data[0][2:])]
                if len(data) == 1:
                    node.update(UnManaged=False)
                else:
                    node.update(UnManaged=True, UnManageFrom=data[1], UnManageUntil=data[2])
                node.update(self.after_write)
            if self.error:
                raise sw.rs.HTTPError(request.full_url, self.error, "error", {}, None)
            return NS(read=lambda size: b"")
        if "query" in data:
            if "N.CustomProperties." in data["query"]:
                self.prop_queries += 1
                self.now += datetime.timedelta(seconds=self.prop_delay)
                nid = data["parameters"].get("id")
                if self.prop_replies:
                    item = self.prop_replies.pop(0)
                    if isinstance(item, Exception):
                        raise item
                    if isinstance(item, bytes):
                        return NS(read=lambda size: item)
                    if isinstance(item, int):
                        raise sw.rs.HTTPError(request.full_url, item, "private-prop-body", {}, None)
                    return NS(read=lambda size: json.dumps(item).encode())
                row = self.prop_rows.get(nid)
                node = self.nodes.get(nid, {})
                rows = [dict(dict(UnManaged=node.get("UnManaged"), UnManageUntil=node.get("UnManageUntil")), **row)] if isinstance(row, dict) else ([] if row is None else list(row))
                return NS(read=lambda size: json.dumps({"results": rows}).encode())
            if "Orion.NodeNotes" in data["query"]:
                if isinstance(self.note_reply, Exception):
                    raise self.note_reply
                if self.note_reply is not None:
                    return NS(read=lambda size: self.note_reply)
                return NS(read=lambda size: json.dumps({"results": self.note_rows}).encode())
            nid = data["parameters"].get("id")
            if nid == 1 and not self.writes:
                self.now += datetime.timedelta(seconds=self.delay)
            rows = list(self.nodes.values()) if nid is None else [self.nodes[nid]] if nid in self.nodes else []
            return NS(read=lambda size: json.dumps({"results": rows}).encode())
        if request.full_url.endswith("/CustomProperties"):
            self.now += datetime.timedelta(seconds=self.prop_post_delay)
            key = next(iter(data)) if isinstance(data, dict) and data else None
            matched = [i for i, r in self.prop_rows.items() if isinstance(r, dict) and r.get("Uri") and r["Uri"] in request.full_url]
            nid = matched[0] if len(matched) == 1 else None
            status = self.prop_statuses.get(nid, 204)
            reply = NS(status=status, read=Mock(), close=Mock())
            self.prop_posts.append((request, data, timeout, reply))
            if isinstance(status, Exception):
                raise status
            if status >= 300:
                raise sw.rs.HTTPError(request.full_url, status, "private-prop-body", {}, None)
            if status in (200, 201, 204) and nid is not None and key is not None:
                if self.prop_readback_override is not _UNSET:
                    self.prop_rows[nid]["Reason"] = self.prop_readback_override
                else:
                    self.prop_rows[nid]["Reason"] = data[key]
            return reply
        self.notes.append((request, data, timeout))
        self.now += datetime.timedelta(seconds=self.note_time)
        status = self.responses.get(data["NodeID"], 201)
        if isinstance(status, Exception):
            raise status
        if status >= 300:
            raise sw.rs.HTTPError(request.full_url, status, "private response", {}, None)
        self.reply = NS(status=status, length=len(self.body), read=Mock(side_effect=lambda size: self.body[:size]),
                        close=Mock())
        return self.reply

    def act(self, hosts=(PICK,), reason="planned", reason_to="note", **kwargs):
        return sw.run(self.client, hosts, "unmanage", "1h", False, clock=self.clock, reason_to=reason_to,
                      picked=[h for h in hosts if " | " in h], reason=reason, job_id=42, summary=self.summary, **kwargs)


class NodeNoteTests(NodeNoteOpener):
    def test_overlong_job_number_is_left_out_of_the_note(self):
        sw.run(self.client, [PICK], "unmanage", "1h", False, clock=self.clock, reason_to="note", picked=[PICK],
               reason="planned", job_id="1" * 450, summary=self.summary)
        note = self.notes[0][1]["Note"]
        self.assertRegex(note, sw.NOTE_MATCH)
        self.assertIn(" by AAP job: planned", note)

    def test_note_uri_refuses_dot_hosts(self):
        for host in (".", ".."):
            for port in ("", ":17778"):
                uri = "swis://%s%s/Orion/Orion.NodeNotes/NodeNoteID=42" % (host, port)
                self.assertIsNone(sw.NOTE_URI.fullmatch(uri))
                self.assertRaises(ValueError, self.client.delete, uri)
        self.assertTrue(sw.NOTE_URI.fullmatch("swis://sw01.corp.example.mil/Orion/Orion.NodeNotes/NodeNoteID=42"))

    def test_invalid_switch_before_any_call(self):
        self.assertIn("solarwinds_manage_reason_to", sw.ERROR_CODES["SA-SWNODE-10"])
        self.assertIn("solarwinds_manage_reason_property", sw.ERROR_CODES["SA-SWNODE-10"])
        self.assertEqual(sw.ERROR_CODES["SA-SWNODE-01"], "Supply a reason, valid options and hosts within the limit.")
        for value in (True, False, None, "", "NOTE", " note", "on", [], 1):
            with self.subTest(value=value), self.assertRaisesRegex(
                    ValueError, r'SA-SWNODE-10: .*"off", "note" or "property".*solarwinds_manage_reason_property'):
                self.act(["esx01"], reason_to=value)
        self.assertEqual(self.events, [])

    def test_create_requires_a_bounded_node_note_uri(self):
        for status, body, written in (
                (200, self.uri, True), (201, self.uri.ljust(4096), True),
                (200, b"<html>login</html>", False), (202, self.uri, False), (204, b"", False),
                (200, b"", False), (200, b"null", False), (201, b"[" + self.uri + b"]", False),
                (200, b'"Orion.NodeNotes"', False), (200, b'"NodeNoteID=42"', False),
                (200, b'\xff', False), (200, self.uri.ljust(5000), False),
                (200, self.uri[:-3] + b'"', False), (200, self.uri[:-1] + b' x"', False),
                (200, self.uri[:-1] + b'\\n"', False), (200, b'"http://sw.example.mil/Orion.NodeNotes/NodeNoteID=42"', False),
                (200, b'"swis://sw.example.mil/Orion/Orion.Nodes/NodeID=1?Orion.NodeNotes/NodeNoteID=42"', False),
                (200, b'"swis://?x/Orion/Orion.NodeNotes/NodeNoteID=42"', False),
                (200, b'"swis:///Orion/Orion.NodeNotes/NodeNoteID=42"', False),
                (200, b'"swis://sw.example.mil#x/Orion/Orion.NodeNotes/NodeNoteID=42"', False),
                (200, b'"swis://sw.example.mil/Orion/Orion.NodeNotes/NodeNoteID=0"', False),
                (200, b'"swis://SW_01.example.mil:17774/Orion/Orion.NodeNotes/NodeNoteID=7"', True)):
            with self.subTest(status=status, size=len(body), written=written):
                self.setUp()
                self.responses[1] = status
                self.body = body
                row = self.act()[0]
                self.assertEqual(len(self.notes), 1)
                self.reply.close.assert_called_once_with()
                if status in (200, 201):
                    self.reply.read.assert_called_once_with(4096)
                outcome = ("reason written as a node note" if written else
                           "node note state unknown - look at the node in SolarWinds (SA-SWNODE-09)")
                self.assertEqual(row["why"], OFF["managed"][3] + " ; " + outcome)
                counts = {"written": 1} if written else {"unknown": 1}
                self.assertEqual(self.summary["reason_notice"], sw.note_summary(counts))

    def test_note_only_for_a_window_solarwinds_itself_proves(self):
        # gate4: the row stays "done" as released, the note needs this node, a real true and the exact end
        for name, change in (("text_true", dict(UnManaged="true")), ("text_false", dict(UnManaged="false")),
                             ("number", dict(UnManaged=1)), ("other_node", dict(NodeID=2)),
                             ("a_minute_early", dict(UnManageUntil="2026-01-01T10:59:00Z")),
                             ("a_second_late", dict(UnManageUntil="2026-01-01T11:00:01Z")),
                             # gate5: the row as sent, nothing coerced
                             ("node_fraction", dict(NodeID=1.9)), ("node_true", dict(NodeID=True)),
                             ("node_text", dict(NodeID="1")), ("half_second", dict(UnManageUntil="2026-01-01T11:00:00.500Z")),
                             ("bad_offset", dict(UnManageUntil="2026-01-01T12:00:00+00:60")),
                             ("offset", dict(UnManageUntil="2026-01-01T12:00:00+01:00")),
                             ("padded", dict(UnManageUntil=" 2026-01-01T11:00:00Z")),
                             ("no_seconds", dict(UnManageUntil="2026-01-01T11:00Z")),
                             # gate6: digits that are not 0-9
                             ("wide_digits", dict(UnManageUntil="2026-\uff10\uff11-01T11:00:00Z")),
                             ("arabic_digits", dict(UnManageUntil="\u0662\u0660\u0662\u0666-01-01T11:00:00Z"))):
            with self.subTest(name=name):
                self.setUp()
                self.after_write = change
                row = self.act()[0]
                self.assertEqual(self.notes, [])
                self.assertEqual(row["result"], "done")
                self.assertEqual(row["why"], OFF["managed"][3]
                                 + " ; node note not written - SolarWinds did not confirm this window")
                self.assertEqual(self.summary["reason_notice"], sw.note_summary({"not_confirmed": 1}))
        for text in ("2026-01-01T11:00:00.000Z", "2026-01-01T11:00:00.0000000Z", "2026-01-01T11:00:00"):
            with self.subTest(text=text):
                self.setUp()
                self.after_write = dict(UnManageUntil=text)
                self.assertEqual(self.act()[0]["why"], OFF["managed"][3] + " ; reason written as a node note")

    def test_note_for_a_local_end_only_when_it_names_one_moment(self):
        import zoneinfo
        tz = zoneinfo.ZoneInfo("Europe/Berlin")
        for now, text, written in (("2026-01-01T10:00:00Z", "2026-01-01T12:00:00", True),
                                   ("2026-10-25T00:30:00Z", "2026-10-25T02:30:00", False),      # 02:30 exists twice
                                   ("2026-03-29T00:30:00Z", "2026-03-29T02:30:00", False),      # 02:30 never exists
                                   ("2026-03-29T00:30:00Z", "2026-03-29T03:30:00", True),
                                   ("2026-01-01T10:00:00Z", "2026-\uff10\uff11-01T12:00:00", False)):
            with self.subTest(text=text):
                self.setUp()
                self.now = sw.rs.parse(now)
                self.after_write = dict(UnManageUntil=text)
                row = self.act(tz=tz)[0]
                self.assertEqual(row["result"], "done")
                self.assertEqual(len(self.notes), int(written))
                self.assertIn("reason written as a node note" if written else "did not confirm this window", row["why"])

    def test_check_previews_only_would_unmanage_with_no_writes(self):
        self.nodes[2].update(UnManaged=True, UnManageUntil=WRITE[2][2])
        rows = sw.run(self.client, self.picks[:2], "unmanage", "1h", True, clock=self.clock,
                      picked=self.picks[:2], reason_to="note", reason="planned", summary=self.summary)
        self.assertEqual(rows[0]["why"], OFF["check"][3] + " ; would write the reason as a node note")
        self.assertEqual(rows[1]["why"], OFF["already"][3])
        self.assertEqual(self.summary["reason_notice"], sw.note_summary({}))
        self.assertEqual(self.writes, [])
        self.assertEqual(self.notes, [])

    def test_two_hosts_slow_first_and_exact_post(self):
        self.delay = 28
        off = self.act(self.picks[:2], reason_to="off", budget=60)
        events = self.events
        self.assertEqual(self.summary, {})
        self.setUp()
        self.delay = 28
        rows = self.act(self.picks[:2], budget=60)
        self.assertEqual(self.events[:len(events)], events)
        self.assertEqual(len(self.notes), 2)
        for i, (request, data, timeout) in enumerate(self.notes, 1):
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request.full_url, self.base + "Create/Orion.NodeNotes")
            self.assertEqual(request.get_header("Authorization"), self.client._auth)
            self.assertEqual(request.get_header("Content-type"), "application/json")
            self.assertEqual(timeout, 30)
            self.assertIs(type(data["NodeID"]), int)
            self.assertEqual(data, dict(NodeID=i, AccountID="CORP\\operator1", TimeStamp="2026-01-01T10:00:28Z",
                                        Note="Unmanaged until 2026-01-01T11:00:28Z by AAP job 42: planned"))
            self.assertEqual(rows[i-1], dict(off[i-1], why=off[i-1]["why"] + " ; reason written as a node note"))

    def test_mixed_picks_and_typed_hosts_only_written_windows(self):
        self.nodes[2].update(UnManaged=True, UnManageUntil="2026-01-01T11:00:00Z")
        del self.nodes[3]
        rows = self.act(self.picks[:3] + ["esx01", "esx04"])
        self.assertEqual([r["result"] for r in rows], ["done", "unchanged", "failed", "unchanged", "done"])
        self.assertEqual([d["NodeID"] for _, d, _ in self.notes], [1, 4])
        self.assertEqual(self.summary["reason_notice"],
                         "Node notes: written 2, not written 0, unknown 0, skipped 0, not confirmed 0")

    def test_one_create_even_on_lost_reply(self):
        self.responses = {1: 403, 2: 500, 3: TimeoutError(), 4: sw.rs.URLError("private response"), 5: 201}
        rows = self.act(self.picks)
        self.assertEqual([d["NodeID"] for _, d, _ in self.notes], [1, 2, 3, 4, 5])
        self.assertEqual(self.client.calls, 20)
        unknown = "node note state unknown - look at the node in SolarWinds (SA-SWNODE-09)"
        expected = ["node note not written (SA-SWNODE-09)", unknown, unknown, unknown, "reason written as a node note"]
        for row, outcome in zip(rows, expected):
            self.assertEqual((row["result"], row["code"]), ("done", ""))
            self.assertEqual(row["why"], OFF["managed"][3] + " ; " + outcome)
        self.assertEqual(self.summary["reason_notice"],
                         "Node notes: written 1, not written 1, unknown 3, skipped 0, not confirmed 0")

    def test_stop_with_less_than_three_seconds_left(self):
        self.note_time = 1.5
        self.responses = {2: 502}
        rows = self.act(self.picks, budget=4.5)
        self.assertEqual([timeout for _, _, timeout in self.notes], [4.5, 3])
        self.assertEqual(self.notes[1][1]["TimeStamp"], "2026-01-01T10:00:01Z")
        self.assertEqual(self.events[-1], "clock")
        self.assertEqual(self.client.timeout, 30)
        self.assertEqual([r["result"] for r in rows], ["done"] * 5)
        self.assertEqual(len(self.writes), 5)
        for row in rows[2:]:
            self.assertEqual(row["why"], OFF["managed"][3] + " ; node note skipped, no time left in this run")
        self.assertEqual(self.summary["reason_notice"],
                         "Node notes: written 1, not written 0, unknown 1, skipped 3, not confirmed 0")

    def test_whole_note_limit_after_cleaning(self):
        self.act(reason=" \tA\x00B\x7fC\x85D\r\n" + "é" * 600 + " ")
        text = self.notes[0][1]["Note"]
        self.assertEqual(len(text), 500)
        self.assertEqual(text, ("Unmanaged until 2026-01-01T11:00:00Z by AAP job 42: ABCD" + "é" * 600)[:500])

    def test_unmanage_applied_then_http_error_no_second_write_or_note(self):
        for status in (302, 400, 401, 403, 500, 502):
            with self.subTest(status=status):
                self.setUp()
                self.error = status
                row = self.act()[0]
                self.assertTrue(self.nodes[1]["UnManaged"])
                self.assertEqual(row["code"], "SA-SWNODE-05")
                self.assertIn("HTTP %s" % status, row["why"])
                self.assertEqual(self.writes, [WRITE[2]])
                self.assertEqual(self.notes, [])

    def test_failed_verification_never_gets_a_note(self):
        for mode in ("off", "note"):
            self.apply = False
            self.assertEqual(self.act(reason_to=mode)[0]["code"], "SA-SWNODE-06")
        self.assertEqual(self.notes, [])


class NodeNoteRemovalTests(NodeNoteOpener):
    read = ("POST", NodeNoteOpener.base + "Query", dict(query=READ[1], parameters={"id": 1}), 30)
    invoke = ("POST", NodeNoteOpener.base + "Invoke/Orion.Nodes/Remanage", ["N:1"], 30)
    lookup = ("POST", NodeNoteOpener.base + "Query", dict(query=READ_NOTES[1], parameters={"id": 1}), 30)

    def setUp(self):
        super().setUp()
        self.nodes[1].update(UnManaged=True, UnManageUntil=WRITE[2][2])
        self.note = dict(NodeNoteID=42, NodeID=1, Uri=json.loads(self.uri),
                         Note="Unmanaged until 2026-01-01T11:00:00Z by AAP job 42: planned")
        self.note_rows = [self.note]

    def remanage(self, check=False, reason_to="note", **kwargs):
        return sw.run(self.client, [PICK], "remanage", "1h", check, picked=[PICK], reason_to=reason_to,
                      clock=self.clock, summary=self.summary, **kwargs)[0]

    def requests(self):
        return [event for event in self.events if event != "clock"]

    def test_proven_managed_with_old_end_and_exact_delete(self):
        for status in (200, 204):
            with self.subTest(status=status):
                self.setUp()
                self.delete_status = status
                self.note["AccountID"] = "previous"
                row = self.remanage()
                self.assertEqual(self.requests(), [self.read, self.invoke, self.read, self.lookup,
                                                   ("DELETE", self.base + self.note["Uri"], None, 30)])
                self.assertEqual(self.client.calls, 5)
                request, reply = self.deletes[0]
                self.assertEqual(request.get_header("Authorization"), self.client._auth)
                reply.close.assert_called_once_with()
                reply.read.assert_not_called()
                self.assertEqual((row["result"], row["code"], row["why"]),
                                 ("done", "", "remanaged node ; removed 1 reason note"))
                self.assertEqual(self.summary["reason_notice"],
                                 "Node notes: removed 1, none 0, skipped 0, not removed 0, more remain 0")

    def test_already_managed_typed_host_and_writer_prefix(self):
        for job in ("", "123"):
            with self.subTest(job=job):
                self.setUp()
                self.nodes[1].update(UnManaged=False, UnManageUntil="2026-01-01T09:00:00Z")
                sw._write_note(self.client, 1, WRITE[2][2], " " + job if job else "", "planned", self.now, 30)
                self.note["Note"] = self.notes[0][1]["Note"]
                self.assertRegex(self.note["Note"], sw.NOTE_MATCH)
                row = sw.run(self.client, ["esx01"], "remanage", "1h", False, reason_to="note", clock=self.clock)[0]
                self.assertEqual(row["result"], "unchanged")
                self.assertEqual(row["why"], "not unmanaged ; removed 1 reason note")
                self.assertEqual(self.writes, [])
                self.assertEqual(len(self.deletes), 1)

    def test_off_and_check_send_only_released_requests(self):
        self.assertEqual(self.remanage(reason_to="off")["why"], "remanaged node")
        self.assertEqual(self.requests(), [self.read, self.invoke, self.read])
        self.assertEqual(self.summary, {})
        self.setUp()
        self.assertEqual(self.remanage(check=True)["why"], "would remanage node ; would remove this job's reason notes")
        self.assertEqual(self.requests(), [self.read])
        self.nodes[1].update(UnManaged=False, UnManageUntil="")
        self.assertEqual(self.remanage(check=True)["why"], "not unmanaged")
        self.assertEqual(self.requests(), [self.read, self.read])

    def test_unproven_raw_state_never_looks_up_notes(self):
        for change in ([dict(UnManaged=v) for v in ("false", 0, None, True)] +
                       [dict(NodeID=v) for v in (2, 1.9, True, "1")]):
            with self.subTest(change=change):
                self.setUp()
                self.after_write = change
                row = self.remanage()
                self.assertEqual(self.requests(), [self.read, self.invoke, self.read])
                self.assertEqual(row["result"], "failed" if change.get("UnManaged") else "done")
                if not change.get("UnManaged"):
                    self.setUp()
                    self.nodes[1].update(UnManaged=False, UnManageUntil="")
                    self.nodes[1].update(change)
                    self.assertEqual(self.remanage()["result"], "unchanged")
                    self.assertEqual(self.requests(), [self.read])

    def test_unrelated_or_malformed_rows_are_ignored(self):
        note = self.note
        text = note["Note"]
        rows = [None, [], "note", {}, dict(note, Uri=note["Uri"] + "?x"), dict(note, Uri=note["Uri"] + "1"),
                dict(note, Uri=None), dict(note, Note=None), dict(note, Note="other"), dict(note, Note=" " + text)]
        rows += [{k: v for k, v in note.items() if k != key} for key in note]
        rows += [dict(note, NodeNoteID=v) for v in (0, "5", "42", True, 42.0)]
        rows += [dict(note, NodeID=v) for v in (2, True, 1.0, "1")]
        rows += [dict(note, Note=text.replace("42", job)) for job in ("４２", "٤٢", "1٢", "a", "", " 2")]
        rows += [dict(note, Note=text.replace(WRITE[2][2], end)) for end in (
            "later", "2026-01-01T11:00:00", "2026-01-01T11:00:00.0Z", "2026-02-30T11:00:00Z", "２０２６-01-01T11:00:00Z")]
        self.note_rows = rows
        self.assertEqual(self.remanage()["why"], "remanaged node ; no reason note of this job on the node")
        self.assertEqual(self.requests(), [self.read, self.invoke, self.read, self.lookup])
        self.assertIn("none 1", self.summary["reason_notice"])

    def test_limit_per_node(self):
        self.note_rows = [dict(self.note, NodeNoteID=i, Uri=self.note["Uri"][:-2] + str(i)) for i in range(1, 26)]
        self.note_rows.insert(0, self.note_rows[0])
        self.assertEqual(self.remanage()["why"], "remanaged node ; removed 20 reason notes ; more remain")
        self.assertEqual(len(set(r.full_url for r, _ in self.deletes)), 20)
        self.assertEqual(self.client.calls, 24)
        self.assertIn("removed 20", self.summary["reason_notice"])
        self.assertIn("more remain 1", self.summary["reason_notice"])

    def test_deadline_before_query_and_between_deletes(self):
        self.assertIn("skipped", self.remanage(budget=2.9)["why"])
        self.assertEqual(self.requests(), [self.read, self.invoke, self.read])
        self.setUp()
        self.note_rows.append(dict(self.note, NodeNoteID=421, Uri=self.note["Uri"] + "1"))
        self.note_time = 1
        row = self.remanage(budget=3)
        self.assertIn("removed 1 reason note ; reason note removal skipped", row["why"])
        self.assertEqual([r[-1] for r in self.requests()], [30, 30, 30, 3, 3])
        self.assertEqual(self.client.timeout, 30)
        self.assertIn("skipped 1", self.summary["reason_notice"])

    def test_bad_replies_leave_host_done(self):
        for reply, status in ((None, 500), (None, TimeoutError()), (None, 202), (None, 201),
                              (b"private response", 204), (b'{"results":{}}', 204), (TimeoutError(), 204),
                              (sw.rs.HTTPError(self.base, 500, "private response", {}, None), 204)):
            with self.subTest(reply=reply, status=status):
                self.setUp()
                self.note_reply, self.delete_status = reply, status
                row = self.remanage()
                self.assertEqual((row["result"], row["code"]), ("done", ""))
                self.assertEqual(row["why"], "remanaged node ; reason notes could not be removed (SA-SWNODE-11)")
                self.assertIn("not removed 1", self.summary["reason_notice"])
                self.assertEqual(self.client.calls, 4 if reply else 5)
                self.assertEqual(self.client.retries, 2)

    def test_finish_hosts_first_and_continue_after_bad_lookup(self):
        self.nodes[2].update(UnManaged=True)
        self.note_rows.append(dict(self.note, NodeID=2, NodeNoteID=421, Uri=self.note["Uri"] + "1"))
        query = self.client.query
        before_lookup = []

        def non_list_first(text, params):
            if text == READ_NOTES[1] and params == {"id": 1}:
                before_lookup.extend(self.writes)
                return {}
            return query(text, params)

        self.client.query = non_list_first
        rows = sw.run(self.client, self.picks[:2], "remanage", "1h", False, picked=self.picks[:2],
                      clock=self.clock, reason_to="note", summary=self.summary)
        self.assertEqual(before_lookup, [["N:1"], ["N:2"]])
        self.assertEqual([r["result"] for r in rows], ["done", "done"])
        self.assertIn("SA-SWNODE-11", rows[0]["why"])
        self.assertIn("removed 1 reason note", rows[1]["why"])
        self.assertEqual([req.full_url for req, _ in self.deletes], [self.base + self.note_rows[1]["Uri"]])
        self.assertEqual(self.summary["reason_notice"],
                         "Node notes: removed 1, none 0, skipped 0, not removed 1, more remain 0")

    def test_delete_refuses_foreign_uri_before_sending(self):
        for uri in (None, "swis://corp.example.mil/Orion/Orion.Nodes/NodeID=1", self.note["Uri"] + "?x"):
            with self.assertRaises(ValueError):
                self.client.delete(uri)
        self.assertEqual((self.client.calls, self.events), (0, []))


class NodePropertyTests(NodeNoteOpener):
    PROP = "UnmanageReason"
    EXPECTED_TEXT = "Unmanaged until 2026-01-01T11:00:00Z by AAP job 42: planned"

    def run_prop(self, hosts=(PICK,), action="unmanage", check=False, reason="planned",
                 prop=PROP, job_id=42, **kwargs):
        return sw.run(self.client, hosts, action, "1h", check, clock=self.clock,
                      reason_to="property", reason_property=prop,
                      picked=[h for h in hosts if " | " in h],
                      reason=reason, job_id=job_id, summary=self.summary, **kwargs)

    def test_written_statuses_exact_requests_and_order(self):
        for status in (200, 201, 204):
            with self.subTest(status=status):
                self.setUp()
                self.prop_statuses[1] = status
                rows = self.run_prop(self.picks[:2])
                # Both hosts unmanaged before the first property query or POST.
                methods_urls = [(e[0], e[1]) for e in self.events if e != "clock"]
                self.assertEqual(len(self.writes), 2)
                self.assertEqual(len(self.prop_posts), 2)
                self.assertEqual(self.prop_queries, 4)
                invokes = [i for i, (_, u) in enumerate(methods_urls) if "Invoke/Orion.Nodes/Unmanage" in u]
                prop_idx = [i for i, (_, u) in enumerate(methods_urls) if u.endswith("/CustomProperties")]
                self.assertLess(max(invokes), min(prop_idx))
                req, data, timeout, reply = self.prop_posts[0]
                self.assertEqual(req.get_method(), "POST")
                self.assertEqual(req.full_url, self.base + self.prop_rows[1]["Uri"] + "/CustomProperties")
                self.assertEqual(req.get_header("Authorization"), self.client._auth)
                self.assertEqual(req.get_header("Content-type"), "application/json")
                self.assertEqual(req.get_header("Accept"), "application/json")
                self.assertEqual(data, {self.PROP: self.EXPECTED_TEXT})
                self.assertEqual(timeout, 30)
                reply.read.assert_not_called()
                reply.close.assert_called_once_with()
                self.assertEqual(rows[0]["result"], "done")
                self.assertEqual(rows[0]["why"], OFF["managed"][3] + " ; reason written to property UnmanageReason")
                self.assertEqual(self.summary["reason_notice"],
                                 "Reason property UnmanageReason: written 2, not written 0, unknown 0, skipped 0, not confirmed 0")
                self.assertEqual(self.client.retries, 2)
                self.assertEqual(self.client.timeout, 30)

    def test_unconfirmed_window_and_500_char_cap(self):
        self.after_write = dict(UnManageUntil="2026-01-01T10:59:00Z")
        row = self.run_prop()[0]
        self.assertEqual(self.prop_queries, 0)
        self.assertEqual(self.prop_posts, [])
        self.assertEqual(row["result"], "done")
        self.assertIn("did not confirm this window", row["why"])
        self.assertEqual(self.summary["reason_notice"],
                         "Reason property UnmanageReason: written 0, not written 0, unknown 0, skipped 0, not confirmed 1")
        self.setUp()
        self.run_prop(reason=" \tA\x00B\x7fC\x85D\r\n" + "é" * 600 + " ")
        sent = self.prop_posts[0][1][self.PROP]
        self.assertEqual(len(sent), 500)
        self.assertEqual(sent, ("Unmanaged until 2026-01-01T11:00:00Z by AAP job 42: ABCD" + "é" * 600)[:500])

    def test_refused_400_and_500_errors_no_retry_no_leak(self):
        self.prop_statuses[1] = 400
        self.prop_statuses[2] = 500
        self.prop_statuses[3] = 403
        self.prop_statuses[4] = 202
        self.prop_statuses[5] = TimeoutError("secret-timeout")
        rows = self.run_prop(self.picks)
        self.assertEqual(len(self.prop_posts), 5)
        for row in rows:
            self.assertEqual((row["result"], row["code"]), ("done", ""))
            self.assertIn("SA-SWNODE-12", row["why"])
            self.assertNotIn("swis://", row["why"])
            self.assertNotIn("private-prop-body", row["why"])
            self.assertNotIn(self.client._auth, row["why"])
            self.assertNotIn("secret-timeout", row["why"])
        self.assertIn("not written (SA-SWNODE-12)", rows[0]["why"])
        for row in rows[1:]:
            self.assertIn("state unknown - look at the node in SolarWinds (SA-SWNODE-12)", row["why"])
        self.assertEqual(self.summary["reason_notice"],
                         "Reason property UnmanageReason: written 0, not written 1, unknown 4, skipped 0, not confirmed 0")
        self.setUp()
        self.prop_replies = [400]
        row = self.run_prop()[0]
        self.assertEqual(self.prop_posts, [])
        self.assertEqual((row["result"], row["code"]), ("done", ""))
        self.assertIn("not written (SA-SWNODE-12)", row["why"])
        self.assertNotIn("private-prop-body", row["why"])
        self.assertEqual(self.client.retries, 2)

    def test_url_error_and_broken_replies_never_raise(self):
        self.prop_statuses[1] = sw.rs.URLError("private-url-error")
        row = self.run_prop()[0]
        self.assertEqual(row["result"], "done")
        self.assertIn("state unknown", row["why"])
        self.assertNotIn("private-url-error", row["why"])
        for bad in (b"not-json", {"results": {}}, {"results": []},
                    {"results": [dict(NodeID=1, Uri=self.prop_rows[1]["Uri"])]}):
            with self.subTest(bad=bad):
                self.setUp()
                self.prop_replies = [bad]
                row = self.run_prop()[0]
                self.assertEqual((row["result"], row["code"]), ("done", ""))
                self.assertEqual(self.prop_posts, [])
                self.assertIn("not written (SA-SWNODE-12)", row["why"])
                self.assertEqual(self.client.retries, 2)
        self.setUp()
        self.prop_replies = [{"results": [dict(self.prop_rows[1], UnManaged=True, UnManageUntil=WRITE[2][2])]}, b"broken-readback"]
        row = self.run_prop()[0]
        self.assertEqual(row["result"], "done")
        self.assertEqual(len(self.prop_posts), 1)
        self.assertIn("state unknown", row["why"])
        self.assertEqual(self.client.retries, 2)

    def test_wrong_node_id_and_odd_uris(self):
        for bad_id in (2, True, 1.0, "1", None):
            with self.subTest(bad_id=bad_id):
                self.setUp()
                self.prop_rows[1]["NodeID"] = bad_id
                row = self.run_prop()[0]
                self.assertEqual(self.prop_posts, [])
                self.assertEqual(row["result"], "done")
                self.assertIn("not written (SA-SWNODE-12)", row["why"])
        self.setUp()
        self.prop_replies = [{"results": [dict(self.prop_rows[1], UnManaged=True, UnManageUntil=WRITE[2][2])]},
                             {"results": [dict(self.prop_rows[1], NodeID=True)]}]
        row = self.run_prop()[0]
        self.assertEqual(len(self.prop_posts), 1)
        self.assertIn("state unknown", row["why"])
        bad_uris = (
            "swis://./Orion/Orion.Nodes/NodeID=1",
            "swis://../Orion/Orion.Nodes/NodeID=1",
            "swis://.:17774/Orion/Orion.Nodes/NodeID=1",
            "swis://sw.example.mil/Orion/Orion.NodeNotes/NodeNoteID=1",
            "swis://sw.example.mil/Orion/Orion.Nodes/NodeID=2",
            "swis://sw.example.mil/Orion/Orion.Nodes/NodeID=0",
            "swis://sw.example.mil/Orion/Orion.Nodes/NodeID=1?x=1",
            "http://sw.example.mil/Orion/Orion.Nodes/NodeID=1",
            "swis://sw.example.mil/Orion/Orion.Nodes/NodeID=1\n",
            None,
        )
        for uri in bad_uris:
            with self.subTest(uri=uri):
                self.setUp()
                self.prop_rows[1]["Uri"] = uri
                row = self.run_prop()[0]
                self.assertEqual(self.prop_posts, [])
                self.assertIn("not written (SA-SWNODE-12)", row["why"])
                self.assertNotIn("swis://", row["why"])
                if uri != "swis://sw.example.mil/Orion/Orion.Nodes/NodeID=2":
                    with self.assertRaises(ValueError):
                        self.client.update_property(uri, self.PROP, "text")
        self.setUp()
        self.prop_rows[1]["Uri"] = "swis://SW_01.example.mil:17774/Orion/Orion.Nodes/NodeID=1"
        row = self.run_prop()[0]
        self.assertIn("reason written to property UnmanageReason", row["why"])

    def test_truncated_value_and_mismatched_readback(self):
        prefix = "Unmanaged until 2026-01-01T11:00:00Z by AAP job 42: "
        for val, outcome in ((prefix, "unknown"), (prefix + "plan", "written"),
                             (prefix[:-1], "unknown"), ("", "unknown"), (None, "unknown"),
                             (prefix + "other", "unknown")):
            with self.subTest(val=val):
                self.setUp()
                self.prop_readback_override = val
                row = self.run_prop()[0]
                expected = ("reason written to property UnmanageReason" if outcome == "written"
                            else "state unknown - look at the node in SolarWinds (SA-SWNODE-12)")
                self.assertIn(expected, row["why"])

    def test_replaced_earlier_text(self):
        old_raw = "old\x00text\r\n" + "x" * 520
        self.prop_rows[1]["Reason"] = old_raw
        row = self.run_prop()[0]
        self.assertEqual(self.prop_posts[0][1][self.PROP], self.EXPECTED_TEXT)
        self.assertEqual(row["why"], OFF["managed"][3]
                         + " ; reason written to property UnmanageReason ; replaced earlier text")
        self.setUp()
        self.prop_rows[1]["Reason"] = "earlier note"
        self.prop_statuses[1] = 400
        row = self.run_prop()[0]
        self.assertNotIn("replaced earlier text", row["why"])

    def test_another_window_keeps_its_reason(self):
        theirs = "Unmanaged until 2026-01-02T11:00:00Z by AAP job 77: theirs"
        self.prop_rows[1].update(Reason=theirs, UnManaged=True, UnManageUntil="2026-01-02T11:00:00Z")
        row = self.run_prop()[0]
        self.assertIn("SolarWinds did not confirm this window", row["why"])
        self.assertEqual(self.prop_posts, [])
        self.setUp()
        self.nodes[1].update(UnManaged=True, UnManageUntil=WRITE[2][2])
        self.prop_rows[1].update(Reason=theirs, UnManaged=True)
        row = self.run_prop(action="remanage")[0]
        self.assertIn("left as it is - the node is unmanaged again", row["why"])
        self.assertEqual(self.prop_posts, [])

    def test_the_second_look_reads_the_time_as_the_first_one_did(self):
        import zoneinfo
        tz = zoneinfo.ZoneInfo("Europe/Berlin")
        theirs = "Unmanaged until 2026-01-01T12:00:00Z by AAP job 77: theirs"
        for first, second, posts in (("2026-01-01T11:00:00", "2026-01-01T12:00:00", 0),      # UTC server: now 12:00 UTC
                                     ("2026-01-01T12:00:00", "2026-01-01T11:00:00", 0),      # local server: now 11:00 local
                                     ("2026-01-01T11:00:00", "2026-01-01T11:00:00", 1),
                                     ("2026-01-01T12:00:00", "2026-01-01T12:00:00", 1)):
            with self.subTest(first=first, second=second):
                self.setUp()
                self.after_write = dict(UnManageUntil=first)
                self.prop_rows[1].update(Reason=theirs, UnManaged=True, UnManageUntil=second)
                row = self.run_prop(tz=tz)[0]
                self.assertEqual(len(self.prop_posts), posts)
                self.assertIn("; replaced earlier text" if posts else "did not confirm this window", row["why"])
                self.assertNotIn("theirs", row["why"])

    def test_remanage_clears_ours_only(self):
        for i in range(1, 6):
            self.nodes[i].update(UnManaged=True, UnManageUntil=WRITE[2][2])
        self.prop_rows[1]["Reason"] = self.EXPECTED_TEXT
        self.prop_rows[2]["Reason"] = "Unmanaged until 2026-01-01T11:00:00Z by AAP job: old"
        self.prop_rows[3]["Reason"] = "typed by operator"
        self.prop_rows[4]["Reason"] = None
        self.prop_rows[5]["Reason"] = " " + self.EXPECTED_TEXT
        rows = self.run_prop(self.picks, action="remanage")
        self.assertEqual([req.full_url for req, _, _, _ in self.prop_posts],
                         [self.base + self.prop_rows[1]["Uri"] + "/CustomProperties",
                          self.base + self.prop_rows[2]["Uri"] + "/CustomProperties"])
        self.assertEqual([d for _, d, _, _ in self.prop_posts], [{self.PROP: ""}, {self.PROP: ""}])
        self.assertIn("cleared reason from property UnmanageReason", rows[0]["why"])
        self.assertIn("cleared reason from property UnmanageReason", rows[1]["why"])
        self.assertIn("holds other text - left as it is", rows[2]["why"])
        self.assertIn("no reason of this job in property UnmanageReason", rows[3]["why"])
        self.assertIn("holds other text - left as it is", rows[4]["why"])
        self.assertEqual(self.summary["reason_notice"],
                         "Reason property UnmanageReason: removed 2, kept 2, again 0, none 1, skipped 0, not removed 0, unknown 0")
        # Read-back None counts as removed; non-empty or missing key counts as unknown.
        for back, expected in ((None, "cleared reason from property"),
                               ("still here", "clear state unknown")):
            with self.subTest(back=back):
                self.setUp()
                self.nodes[1].update(UnManaged=True, UnManageUntil=WRITE[2][2])
                self.prop_rows[1]["Reason"] = self.EXPECTED_TEXT
                self.prop_readback_override = back
                row = self.run_prop(action="remanage")[0]
                self.assertIn(expected, row["why"])
        # Read-back missing Reason key counts as unknown (never as cleared).
        self.setUp()
        self.nodes[1].update(UnManaged=True, UnManageUntil=WRITE[2][2])
        self.prop_rows[1]["Reason"] = self.EXPECTED_TEXT
        self.prop_replies = [{"results": [dict(self.prop_rows[1], UnManaged=False)]},
                             {"results": [dict(NodeID=1, Uri=self.prop_rows[1]["Uri"])]}]
        row = self.run_prop(action="remanage")[0]
        self.assertIn("clear state unknown", row["why"])
        # Already-managed node is cleared too; 400 -> not_removed, 500 -> unknown.
        self.setUp()
        self.nodes[1].update(UnManaged=False, UnManageUntil="")
        self.prop_rows[1]["Reason"] = self.EXPECTED_TEXT
        row = self.run_prop(action="remanage")[0]
        self.assertEqual(row["result"], "unchanged")
        self.assertIn("cleared reason from property UnmanageReason", row["why"])
        self.setUp()
        self.nodes[1].update(UnManaged=True, UnManageUntil=WRITE[2][2])
        self.nodes[2].update(UnManaged=True, UnManageUntil=WRITE[2][2])
        self.prop_rows[1]["Reason"] = self.EXPECTED_TEXT
        self.prop_rows[2]["Reason"] = self.EXPECTED_TEXT
        self.prop_statuses[1], self.prop_statuses[2] = 400, 500
        rows = self.run_prop(self.picks[:2], action="remanage")
        self.assertIn("could not be cleared (SA-SWNODE-12)", rows[0]["why"])
        self.assertIn("clear state unknown", rows[1]["why"])
        # Unproven managed state never queries property.
        self.setUp()
        self.nodes[1].update(UnManaged=True, UnManageUntil=WRITE[2][2])
        self.after_write = dict(NodeID=2)
        self.run_prop(action="remanage")
        self.assertEqual(self.prop_queries, 0)
        self.assertEqual(self.prop_posts, [])

    def test_check_mode_no_property_calls(self):
        self.nodes[2].update(UnManaged=True, UnManageUntil=WRITE[2][2])
        rows = self.run_prop(self.picks[:2], action="unmanage", check=True)
        self.assertEqual(rows[0]["why"], OFF["check"][3] + " ; would write the reason to UnmanageReason")
        self.assertEqual(rows[1]["why"], OFF["already"][3])
        self.assertEqual(self.prop_queries, 0)
        self.assertEqual(self.prop_posts, [])
        self.assertEqual(self.summary["reason_notice"],
                         "Reason property UnmanageReason: written 0, not written 0, unknown 0, skipped 0, not confirmed 0")
        self.setUp()
        self.nodes[1].update(UnManaged=True, UnManageUntil=WRITE[2][2])
        row = self.run_prop(action="remanage", check=True)[0]
        self.assertEqual(row["why"], "would remanage node ; would clear this job's reason from UnmanageReason")
        self.assertEqual(self.prop_queries, 0)
        self.assertEqual(self.prop_posts, [])
        self.assertEqual(self.summary["reason_notice"],
                         "Reason property UnmanageReason: removed 0, kept 0, again 0, none 0, skipped 0, not removed 0, unknown 0")

    def test_deadline_skips_and_marks_unknown_after_post(self):
        self.prop_post_delay = 2
        rows = self.run_prop(self.picks[:2], budget=4.5)
        self.assertEqual(len(self.prop_posts), 1)
        self.assertIn("state unknown", rows[0]["why"])
        self.assertIn("skipped, no time left in this run", rows[1]["why"])
        self.assertEqual(self.client.timeout, 30)
        self.assertEqual(self.client.retries, 2)
        self.setUp()
        self.prop_delay = 2
        rows = self.run_prop(self.picks[:1], budget=4.5)
        self.assertEqual(self.prop_posts, [])
        self.assertIn("skipped, no time left in this run", rows[0]["why"])
        self.setUp()
        rows = self.run_prop(self.picks[:1], budget=2.9)
        self.assertEqual(self.prop_queries, 0)
        self.assertIn("skipped, no time left in this run", rows[0]["why"])

    def test_bad_and_boundary_property_names(self):
        for bad in ("", None, True, 123, "1bad", "bad name", "bad-name", "bad.name",
                    "UnmanageReason\n", "a" * 129, "ünicode"):
            with self.subTest(bad=bad), self.assertRaisesRegex(
                    ValueError, r"SA-SWNODE-10: .*solarwinds_manage_reason_to.*solarwinds_manage_reason_property"):
                self.run_prop(prop=bad)
        self.assertEqual(self.events, [])
        for good in ("A", "_x", "a" * 128):
            with self.subTest(good=good):
                self.setUp()
                row = self.run_prop(prop=good)[0]
                self.assertIn("reason written to property " + good, row["why"])


class VMware(unittest.TestCase):
    def setUp(self):
        self.cluster = NS(name="cluster1")
        self.hosts = []
        for short in ("esx01", "esx02", "esx03"):
            host = NS(name=short + ".example.mil", parent=self.cluster, vm=[], overallStatus="green",
                      runtime=NS(connectionState="connected", powerState="poweredOn", inMaintenanceMode=False))
            self.hosts.append(("vc01", host))
        self.cluster.host = [h for _, h in self.hosts]

    def act(self, names, action="enter", dry=False, cluster=""):
        return vm.perform(self.hosts, [("vc01", self.cluster)], names, cluster, action, "noAction", 30, dry)

    def test_resolution(self):
        self.assertIs(vm.resolve("ESX01", self.hosts)[1], self.cluster.host[0])
        self.assertIs(vm.resolve("ESX01.example.mil", self.hosts)[1], self.cluster.host[0])
        self.assertIsNone(vm.resolve("esx01", self.hosts * 2)[1])
        self.assertEqual(self.act(["missing"])[0]["code"], "SA-HOSTMM-02")

    def test_list_guard_and_dry_run(self):
        self.assertEqual(len(self.act([], "list", cluster="cluster1")), 3)
        with self.assertRaisesRegex(vm.Refused, "SA-HOSTMM-02"):
            self.act([], "list", cluster="missing")
        with self.assertRaisesRegex(vm.Refused, "SA-HOSTMM-06"):
            self.act([], cluster="cluster1")
        self.assertEqual(self.act(["esx01"], dry=True)[0]["result"], "would")
        self.assertFalse(any(h.runtime.inMaintenanceMode for h in self.cluster.host))

    def test_stop_and_continue(self):
        first, second = self.cluster.host[:2]
        first.runtime.connectionState = "disconnected"
        rows = self.act(["esx01", "esx02"])
        self.assertEqual([r["code"] for r in rows], ["SA-HOSTMM-03"] * 2)
        self.assertIn("stopped after esx01 failed", rows[1]["detail"])
        first.runtime.inMaintenanceMode = second.runtime.inMaintenanceMode = True
        rows = self.act(["esx01", "esx02"], "exit", True)
        self.assertEqual(rows[0]["code"], "SA-HOSTMM-07")
        self.assertEqual(rows[1]["result"], "would")

    def test_enter_preflight_needs_the_maintenance_privilege(self):
        """SA-HOSTMM-09: one host without Host.Config.Maintenance stops every entry, in the dry run as well."""
        esx02 = self.cluster.host[1]
        checked = []

        def privileged(center, h):
            checked.append(h.name)
            return h is not esx02
        for dry in (True, False):
            rows = vm.perform(self.hosts, [("vc01", self.cluster)], ["esx01", "esx02"], "", "enter", "noAction", 30, dry,
                              privileged=privileged)
            self.assertEqual([r["code"] for r in rows], ["SA-HOSTMM-09"] * 2)
            self.assertIn("not tried: the maintenance privilege is not verified on esx02", rows[0]["detail"])
            self.assertIn("maintenance privilege could not be verified on esx02.example.mil", rows[1]["detail"])
            self.assertFalse(any(h.runtime.inMaintenanceMode for h in self.cluster.host))
        self.assertIn("esx01.example.mil", checked)

    def test_exit_privilege_is_per_host_and_errors_count_as_missing(self):
        first, second, third = self.cluster.host
        first.runtime.inMaintenanceMode = second.runtime.inMaintenanceMode = True

        def privileged(center, h):
            if h is second:
                raise RuntimeError("NoPermission")
            if h is third:
                raise AssertionError("a host that would not change is not checked")
            return True
        rows = vm.perform(self.hosts, [("vc01", self.cluster)], ["esx01", "esx02", "esx03"], "", "exit", "noAction", 30, True,
                          privileged=privileged)
        self.assertEqual([r["result"] for r in rows], ["would", "failed", "unchanged"])
        self.assertEqual(rows[1]["code"], "SA-HOSTMM-09")

    def test_exit_needs_a_green_host(self):
        """1.148.5's health check: a host vCenter does not call green stays in maintenance (SA-HOSTMM-07)."""
        h = self.cluster.host[0]
        h.runtime.inMaintenanceMode, h.overallStatus = True, "yellow"
        row = self.act(["esx01"], "exit", True)[0]
        self.assertEqual(row["code"], "SA-HOSTMM-07")
        self.assertIn("overallStatus is yellow", row["detail"])
        h.overallStatus = "green"
        self.assertEqual(self.act(["esx01"], "exit", True)[0]["result"], "would")

    def test_entry_and_exit_tasks(self):
        h = self.cluster.host[0]
        task = NS(info=NS(state="success"))

        def enter(**kw):
            self.assertFalse(kw["evacuatePoweredOffVms"])
            h.runtime.inMaintenanceMode = True
            return task

        def leave(**kw):
            h.runtime.inMaintenanceMode = False
            return task

        h.EnterMaintenanceMode_Task = enter
        h.ExitMaintenanceMode_Task = leave
        self.assertEqual(self.act(["esx01"])[0]["result"], "done")
        self.assertEqual(self.act(["esx01"])[0]["result"], "unchanged")
        self.assertEqual(self.act(["esx01"], "exit")[0]["result"], "done")
        self.assertEqual(self.act(["esx01"], "exit")[0]["result"], "unchanged")
        h.EnterMaintenanceMode_Task = Mock(side_effect=RuntimeError("task fault"))
        self.assertEqual(self.act(["esx01"])[0]["code"], "SA-HOSTMM-05")

    def test_an_unknown_name_stops_every_enter(self):
        # review 1.150.0: a typo later in the list must not leave the hosts before it in maintenance mode
        h = self.cluster.host[0]
        h.EnterMaintenanceMode_Task = Mock(side_effect=AssertionError("entered"))
        rows = self.act(["esx01", "esx0x"])
        self.assertEqual([r["code"] for r in rows], ["SA-HOSTMM-02"] * 2)
        self.assertIn("esx0x is not a unique host", rows[0]["detail"])
        self.assertFalse(h.runtime.inMaintenanceMode)
        self.assertEqual(self.act(["esx0x", "esx01"], "exit", True)[1]["result"], "unchanged")   # exit goes on

    def test_running_vm_refused(self):
        self.cluster.host[0].vm = [NS(name="guest", runtime=NS(powerState="poweredOn"))]
        self.assertEqual(self.act(["esx01"])[0]["code"], "SA-HOSTMM-04")


class Survey(unittest.TestCase):
    def test_inputs(self):
        for hosts in ("a, B,,\n A\nb", ["a", " B ", "", "A"]):
            self.assertEqual(ops_action.host_names(hosts), ["a", "B"])

    def test_audit_line(self):
        record = dict(job="VMware - host maintenance mode", action="enter", duration="", dry_run=False,
                      by="operator1", job_id=42, reason="Planned maintenance")
        self.assertEqual(ops_action.audit(record, ["esx01", "esx02"]),
                         "AUDIT: VMware - host maintenance mode | by operator1 | AAP job 42 | enter | dry run: no"
                         " | hosts: esx01, esx02 | reason: Planned maintenance")

    def playbook(self, pb, extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("VMWARE_", "SOLARWINDS_MANAGE_"))}
        env.update(ANSIBLE_NOCOLOR="1", ANSIBLE_SHOW_CUSTOM_STATS="true")
        args = dict(extra, ansible_python_interpreter=sys.executable)
        command = [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", "--check",
                   "playbooks/" + pb + ".yml", "-e", json.dumps(args)]
        return subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_refused_requests(self):
        for extra, code in (
                ({"sw_node_cluster": "cluster1"}, "SA-SWNODE-01"),
                ({"sw_node_hosts": "a,b", "sw_node_max_hosts": 1, "sw_node_reason": "planned"}, "SA-SWNODE-01"),
                ({"sw_node_cluster": "cluster1", "sw_node_reason": "planned"}, "SA-SWNODE-07")):
            run = self.playbook("solarwinds_node_manage", extra)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn(code, run.stdout, run.stdout)
            self.assertNotIn("AUDIT:", run.stdout)

    def test_reason_setting_in_play(self):
        extra = dict(sw_node_hosts="esx01", sw_node_reason="planned")
        run = self.playbook("solarwinds_node_manage", dict(extra, solarwinds_manage_reason_to="yes"))
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("SA-SWNODE-10: set solarwinds_manage_reason_to", run.stdout, run.stdout)
        self.assertNotIn("SA-SWNODE-08", run.stdout)
        run = self.playbook("solarwinds_node_manage", dict(extra, solarwinds_manage_reason_to="note"))
        self.assertIn("SA-SWNODE-08", run.stdout, run.stdout)
        self.assertEqual(run.stdout.count("Node notes: written 0, not written 0, unknown 0, skipped 0, not confirmed 0"),
                         1, run.stdout)
        run = self.playbook("solarwinds_node_manage",
                            dict(extra, sw_node_action="remanage", solarwinds_manage_reason_to="note"))
        self.assertIn("SA-SWNODE-08", run.stdout, run.stdout)
        self.assertIn("Node notes: removed 0, none 0, skipped 0, not removed 0, more remain 0", run.stdout)
        for bad_prop in ("", "1bad", "bad-name", "UnmanageReason\n"):
            run = self.playbook("solarwinds_node_manage",
                                dict(extra, solarwinds_manage_reason_to="property",
                                     solarwinds_manage_reason_property=bad_prop))
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("SA-SWNODE-10: set solarwinds_manage_reason_to", run.stdout, run.stdout)
            self.assertIn("solarwinds_manage_reason_property", run.stdout, run.stdout)
            self.assertNotIn("SA-SWNODE-08", run.stdout)
        run = self.playbook("solarwinds_node_manage",
                            dict(extra, solarwinds_manage_reason_to="property",
                                 solarwinds_manage_reason_property="UnmanageReason"))
        self.assertIn("SA-SWNODE-08", run.stdout, run.stdout)
        self.assertEqual(run.stdout.count(
            "Reason property UnmanageReason: written 0, not written 0, unknown 0, skipped 0, not confirmed 0"),
            1, run.stdout)
        run = self.playbook("solarwinds_node_manage",
                            dict(extra, sw_node_action="remanage", solarwinds_manage_reason_to="property",
                                 solarwinds_manage_reason_property="UnmanageReason"))
        self.assertIn("SA-SWNODE-08", run.stdout, run.stdout)
        self.assertIn(
            "Reason property UnmanageReason: removed 0, kept 0, again 0, none 0, skipped 0, not removed 0, unknown 0",
            run.stdout)

    def test_playbook_contract_without_credentials(self):
        # Exercise role discovery, module packaging, Check mode and artifact ordering on each core.
        for pb, prefix, title, action, code in (
                ("solarwinds_node_manage", "sw_node", "SolarWinds - unmanage / re-manage hosts", "unmanage 1h", "SA-SWNODE-08"),
                ("vmware_host_maintenance", "vmware_host_maint", "VMware - host maintenance mode", "enter", "SA-HOSTMM-08")):
            extra = {prefix + "_hosts": "a, B, A", prefix + "_reason": "planned", "awx_user_name": "operator1", "awx_job_id": 41}
            run = self.playbook(pb, extra)
            self.assertNotEqual(run.returncode, 0)
            audit = f"AUDIT: {title} | by operator1 | AAP job 41 | {action} | dry run: yes | hosts: a, B | reason: planned"
            self.assertGreaterEqual(run.stdout.count(audit), 2, run.stdout)
            self.assertIn(code, run.stdout)
            self.assertIn("host | node/state | result | why", run.stdout)
            self.assertIn("ops_action", run.stdout)
            self.assertNotIn("Node notes:", run.stdout)


if __name__ == "__main__":
    unittest.main()
