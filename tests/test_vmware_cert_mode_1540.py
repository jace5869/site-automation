# -*- coding: utf-8 -*-
"""1.154.0: Unit tests for VMware - certificate mode history:
- site_vmware_cert_mode (OptionManager, paged TaskManager/EventManager collectors, oldest event, caps, errors)
- site_vmware_certs (not_before extraction)
- site_vmware_logs (match_only=True, log_key)
- vmware_cert_mode_filters (Confirmed, UNCONFIRMED, None in window, timeline ordering, ESXi VMCA/custom CA,
  ACT off/on/unavailable, email + website HTML rendering, Berlin timezone, XSS escaping, catalog/docs).

Placeholders only: SITEA, corp.example.mil, 192.0.2.x.
"""
import datetime
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
sys.path.insert(0, os.path.join(REPO, "roles", "vmware_vm", "library"))
sys.path.insert(0, os.path.join(REPO, "roles", "vmware_vm", "module_utils"))
for _modname, _rel in (
    ("ansible.module_utils.site_vcenters", os.path.join("roles", "vmware_vm", "module_utils", "site_vcenters.py")),
    ("ansible.module_utils.site_esxcli", os.path.join("roles", "vmware_vm", "module_utils", "site_esxcli.py")),
    ("ansible.module_utils.site_vmware_maint", os.path.join("roles", "vmware_vm", "module_utils", "site_vmware_maint.py")),
    ("ansible.module_utils.site_vmware_cert_verify", os.path.join("plugins", "module_utils", "site_vmware_cert_verify.py")),
):
    if _modname not in sys.modules:
        _sp = importlib.util.spec_from_file_location(_modname, os.path.join(REPO, _rel))
        _m = importlib.util.module_from_spec(_sp)
        sys.modules[_modname] = _m
        _sp.loader.exec_module(_m)

import site_vmware_cert_mode as cm_mod  # noqa: E402
import site_vmware_certs as vc_certs  # noqa: E402
import site_vmware_logs as vc_logs  # noqa: E402
import site_filters as sf  # noqa: E402
import vmware_cert_mode_filters as f  # noqa: E402


class _Opt:
    def __init__(self, key, value):
        self.key = key
        self.value = value


class _FakeSetting:
    def __init__(self, opts, err=None):
        self._opts = list(opts)
        self._err = err

    @property
    def setting(self):
        if self._err:
            raise self._err
        return self._opts

    def QueryView(self, name=""):
        if self._err:
            raise self._err
        return [o for o in self._opts if o.key == name or o.key.startswith(name + ".")]


class _Reason:
    def __init__(self, user):
        self.userName = user


class _Task:
    def __init__(self, key, start, desc_id, user="", state="success", chain_id=None, name="", entity="vcsa01.corp.example.mil", args=None):
        self.key = key
        self.startTime = start
        self.queueTime = start
        self.completeTime = start
        self.descriptionId = desc_id
        self.name = name or desc_id
        self.state = state
        self.eventChainId = chain_id
        self.entityName = entity
        self.reason = _Reason(user) if user else None
        self.error = None
        self.arguments = args or []


class _TaskInfoRef:
    def __init__(self, desc_id="", name="", entity=""):
        self.descriptionId = desc_id
        self.name = name
        self.entityName = entity


class _Event:
    def __init__(self, key, created, etype, msg="", user="", ip="", agent="", chain_id=None, args=None, info=None):
        self.key = key
        self.createdTime = created
        self.eventTypeId = etype
        self.fullFormattedMessage = msg
        self.userName = user
        self.ipAddress = ip
        self.userAgent = agent
        self.chainId = chain_id
        self.arguments = args or []
        self.host = None
        self.info = info


class _PagedCollector:
    def __init__(self, pages, oldest_head=None):
        self._pages = [list(p) for p in pages]
        self._idx = 0
        self._oldest_head = oldest_head
        self.destroyed = False
        self.page_size = None

    def SetCollectorPageSize(self, n):
        self.page_size = n

    @property
    def latestPage(self):
        return self._pages[0] if self._pages else []

    def ReadPreviousTasks(self, n):
        self._idx += 1
        return self._pages[self._idx] if self._idx < len(self._pages) else []

    def ReadPreviousEvents(self, n):
        self._idx += 1
        return self._pages[self._idx] if self._idx < len(self._pages) else []

    def ResetCollector(self):
        self._reset = True

    def ReadNextEvents(self, n):
        return [self._oldest_head] if self._oldest_head is not None else []

    def DestroyCollector(self):
        self.destroyed = True


class _FakeTaskMgr:
    def __init__(self, pages=None, err=None):
        self.pages = pages or []
        self.err = err
        self.last_col = None

    def CreateCollectorForTasks(self, spec):
        if self.err:
            raise self.err
        self.last_col = _PagedCollector(self.pages)
        return self.last_col


class _FakeEventMgr:
    def __init__(self, pages=None, err=None, oldest_head=None):
        self.pages = pages or []
        self.err = err
        self.oldest_head = oldest_head
        self.last_col = None

    def CreateCollectorForEvents(self, spec):
        if self.err:
            raise self.err
        self.last_col = _PagedCollector(self.pages, oldest_head=self.oldest_head)
        return self.last_col


class _About:
    version = "8.0.3"
    build = "24022515"
    fullName = "VMware vCenter Server 8.0.3"


class _FakeContent:
    def __init__(self, setting=None, task_mgr=None, event_mgr=None):
        self.about = _About()
        self.setting = setting
        self.taskManager = task_mgr
        self.eventManager = event_mgr


def _utc(y, mo, d, h=0, mi=0, s=0):
    return datetime.datetime(y, mo, d, h, mi, s, tzinfo=datetime.timezone.utc)


def _sample_mode_read(mode="vmca", tasks=None, events=None, sessions=None, oldest_event="2026-11-03T08:00:00Z",
                      options_error="", tasks_error="", events_error="", tasks_capped=False, events_capped=False,
                      events_scanned=420, tasks_scanned=55, mode_defaulted=False):
    return {
        "read_at": "2026-12-03T07:00:00Z",
        "vcenters": [{"name": "vcsa01.corp.example.mil", "ok": True, "error": "", "note": ""}],
        "records": [{
            "vcenter": "vcsa01.corp.example.mil",
            "version": "8.0.3",
            "build": "24022515",
            "full_name": "VMware vCenter Server 8.0.3",
            "window_begin": "2026-11-03T07:00:00Z",
            "window_end": "2026-12-03T07:00:00Z",
            "hours": 720.0,
            "mode": mode,
            "mode_defaulted": mode_defaulted,
            "certmgmt_options": {
                "vpxd.certmgmt.mode": mode,
                "vpxd.certmgmt.certs.daysValid": "1825",
            } if not mode_defaulted else {},
            "retention": {"event.maxAge": "30", "task.maxAge": "30"},
            "options_error": options_error,
            "tasks": tasks if tasks is not None else [],
            "tasks_scanned": tasks_scanned,
            "tasks_capped": tasks_capped,
            "oldest_task_time": oldest_event,
            "tasks_error": tasks_error,
            "events": events if events is not None else [],
            "sessions": sessions if sessions is not None else [],
            "events_scanned": events_scanned,
            "events_capped": events_capped,
            "oldest_event_time": oldest_event,
            "events_error": events_error,
        }],
    }


def _sample_certs_read():
    return {
        "certs": [
            {
                "vcenter": "vcsa01.corp.example.mil",
                "kind": "vcenter",
                "name": "vcsa01.corp.example.mil",
                "subject": "CN=vcsa01.corp.example.mil,O=SITEA",
                "issuer": "CN=SITEA Issuing CA,O=SITEA",
                "not_before": "2025-11-01T08:00:00Z",
                "not_after": "2027-11-01 08:00 UTC",
                "expires": "2027-11-01",
                "self_signed": False,
                "sans": ["vcsa01.corp.example.mil"],
            },
            {
                "vcenter": "vcsa01.corp.example.mil",
                "kind": "esxi",
                "name": "esx01.corp.example.mil",
                "cluster": "CL-PROD-01",
                "datacenter": "DC-SITEA",
                "subject": "CN=esx01.corp.example.mil,O=SITEA",
                "issuer": "CN=CA,DC=vsphere,DC=local,OU=VMware Engineering",
                "not_before": "2026-11-29T08:15:00Z",
                "not_after": "2031-11-28 08:15 UTC",
                "expires": "2031-11-28",
                "self_signed": False,
                "sans": ["esx01.corp.example.mil", "192.0.2.21"],
            },
            {
                "vcenter": "vcsa01.corp.example.mil",
                "kind": "esxi",
                "name": "esx02.corp.example.mil",
                "cluster": "CL-PROD-01",
                "datacenter": "DC-SITEA",
                "subject": "CN=esx02.corp.example.mil,O=SITEA",
                "issuer": "CN=vcsa01 VMCA,O=SITEA",
                "not_before": "2026-11-29T08:12:00Z",
                "not_after": "2031-11-28 08:12 UTC",
                "expires": "2031-11-28",
                "self_signed": False,
                "sans": ["esx02.corp.example.mil", "192.0.2.22"],
            },
            {
                "vcenter": "vcsa01.corp.example.mil",
                "kind": "esxi",
                "name": "esx03.corp.example.mil",
                "cluster": "CL-PROD-01",
                "datacenter": "DC-SITEA",
                "subject": "CN=esx03.corp.example.mil,O=SITEA",
                "issuer": "CN=SITEA Issuing CA,O=SITEA",
                "not_before": "2026-11-12T07:00:00Z",
                "not_after": "2028-11-12 07:00 UTC",
                "expires": "2028-11-12",
                "self_signed": False,
                "sans": ["esx03.corp.example.mil", "192.0.2.23"],
            },
        ],
        "not_checked": [],
    }


def _sample_logs_read(entries=None, error="", read_lines=12500):
    return {
        "hosts": [{
            "host": "vcsa01.corp.example.mil",
            "source": "vcenter",
            "vcenter": "vcsa01.corp.example.mil",
            "reachable": True,
            "error": error,
            "sources": [{"name": "vpxd", "key": "vpxd:vpxd-12.log", "lines": len(entries or []),
                         "read": 0 if error else read_lines, "error": error}],
            "entries": entries if entries is not None else [],
        }],
    }


class TestPyVmomiCollector(unittest.TestCase):
    def test_read_options_and_default_fallback(self):
        c = _FakeContent(setting=_FakeSetting([
            _Opt("vpxd.certmgmt.mode", "custom"),
            _Opt("vpxd.certmgmt.certs.daysValid", 1825),
            _Opt("event.maxAge", 30),
            _Opt("task.maxAge", 30),
            _Opt("config.unrelated", "x"),
        ]))
        got = cm_mod.read_options(c)
        self.assertEqual(got["mode"], "custom")
        self.assertFalse(got["mode_defaulted"])
        self.assertEqual(got["certmgmt_options"], {"vpxd.certmgmt.certs.daysValid": "1825", "vpxd.certmgmt.mode": "custom"})
        self.assertEqual(got["retention"], {"event.maxAge": "30", "task.maxAge": "30"})

        # Unset mode defaults cleanly to vmca
        c_empty = _FakeContent(setting=_FakeSetting([]))
        got_def = cm_mod.read_options(c_empty)
        self.assertEqual(got_def["mode"], "vmca")
        self.assertTrue(got_def["mode_defaulted"])

        # Permission error stays soft
        c_err = _FakeContent(setting=_FakeSetting([], err=RuntimeError("NoPermission on OptionManager")))
        got_err = cm_mod.read_options(c_err)
        self.assertIn("NoPermission", got_err["error"])

    def test_paged_tasks_events_and_session_enrichment(self):
        now_dt = _utc(2026, 12, 3, 7, 0, 0)
        t1 = _Task("task-10", _utc(2026, 11, 28, 13, 32, 9), "OptionManager.updateValues", user="admin01@corp.example.mil", chain_id=900)
        t2 = _Task("task-9", _utc(2026, 11, 20, 10, 0, 0), "VirtualMachine.powerOn", user="ops01@corp.example.mil")
        t3 = _Task("task-8", _utc(2026, 11, 15, 9, 0, 0), "OptionManager.updateValues", user="")  # task without user
        tm = _FakeTaskMgr(pages=[[t1, t2], [t3]])

        e_cm = _Event(200, _utc(2026, 11, 28, 13, 32, 10), "GeneralUserEvent",
                      msg="vpxd.certmgmt.mode changed from custom to vmca", user="admin01@corp.example.mil", chain_id=900)
        e_sess = _Event(195, _utc(2026, 11, 28, 13, 31, 56), "UserLoginSessionEvent",
                        msg="User admin01@corp.example.mil logged in", user="admin01@corp.example.mil",
                        ip="192.0.2.14", agent="vSphere Client")
        e_other_sess = _Event(150, _utc(2026, 11, 10, 8, 0, 0), "UserLoginSessionEvent",
                              msg="User unrelated@corp.example.mil logged in", user="unrelated@corp.example.mil",
                              ip="192.0.2.99", agent="PowerCLI")
        e_old = _Event(10, _utc(2026, 11, 4, 6, 0, 0), "VmPoweredOnEvent", msg="VM app01 powered on")
        em = _FakeEventMgr(pages=[[e_cm, e_sess], [e_other_sess, e_old]])

        c = _FakeContent(setting=_FakeSetting([_Opt("vpxd.certmgmt.mode", "vmca")]), task_mgr=tm, event_mgr=em)
        rec = cm_mod.read_vcenter(c, "vcsa01.corp.example.mil", hours=720, now=now_dt.timestamp())

        self.assertTrue(tm.last_col.destroyed)
        self.assertTrue(em.last_col.destroyed)
        self.assertEqual(rec["tasks_scanned"], 3)
        self.assertEqual(len(rec["tasks"]), 2)
        self.assertEqual(rec["tasks"][0]["user"], "admin01@corp.example.mil")
        self.assertEqual(rec["tasks"][0]["ip"], "192.0.2.14")
        self.assertEqual(rec["tasks"][0]["user_agent"], "vSphere Client")
        self.assertEqual(rec["tasks"][1]["user"], "")
        self.assertEqual(rec["events_scanned"], 4)
        self.assertEqual(len(rec["events"]), 1)
        self.assertEqual(rec["events"][0]["ip"], "192.0.2.14")
        self.assertEqual(len(rec["sessions"]), 1)  # unrelated session filtered out
        self.assertEqual(rec["oldest_event_time"], "2026-11-04T06:00:00Z")

    def test_event_cap_and_oldest_probe(self):
        now_dt = _utc(2026, 12, 3, 7, 0, 0)
        e1 = _Event(20, _utc(2026, 12, 2, 12, 0, 0), "VmPoweredOnEvent", msg="x")
        e2 = _Event(19, _utc(2026, 12, 1, 12, 0, 0), "VmPoweredOnEvent", msg="y")
        oldest = _Event(1, _utc(2026, 11, 4, 1, 0, 0), "VmPoweredOnEvent", msg="oldest")
        em = _FakeEventMgr(pages=[[e1, e2]], oldest_head=oldest)
        c = _FakeContent(setting=_FakeSetting([]), task_mgr=_FakeTaskMgr(), event_mgr=em)
        rec = cm_mod.read_vcenter(c, "vcsa01.corp.example.mil", hours=720, now=now_dt.timestamp(), max_events=1)
        self.assertTrue(rec["events_capped"])
        self.assertEqual(rec["oldest_event_time"], "2026-11-04T01:00:00Z")

    def test_a3_no_chain_id_borrow_and_zero_chain_never_links(self):
        """A3: userless task/event never borrows user via chainId (0, empty, or positive); chainId 0 never links."""
        now_dt = _utc(2026, 12, 3, 7, 0, 0)
        t_zero = _Task("task-z", _utc(2026, 11, 28, 13, 32, 9), "OptionManager.updateValues", user="", chain_id=0)
        t_pos = _Task("task-p", _utc(2026, 11, 28, 13, 33, 9), "OptionManager.updateValues", user="", chain_id=900)
        t_same_zero = _Task("task-sz", _utc(2026, 11, 28, 13, 34, 9), "OptionManager.updateValues", user="admin01@corp.example.mil", chain_id=0)
        tm = _FakeTaskMgr(pages=[[t_zero, t_pos, t_same_zero]])

        e_zero = _Event(100, _utc(2026, 11, 28, 13, 32, 10), "TaskEvent",
                        msg="OptionManager.updateValues", user="admin01@corp.example.mil",
                        ip="192.0.2.14", agent="vSphere Client", chain_id=0)
        e_pos = _Event(101, _utc(2026, 11, 28, 13, 33, 10), "TaskEvent",
                       msg="OptionManager.updateValues", user="admin02@corp.example.mil",
                       ip="192.0.2.15", agent="PowerCLI", chain_id=900)
        em = _FakeEventMgr(pages=[[e_zero, e_pos]])

        c = _FakeContent(setting=_FakeSetting([_Opt("vpxd.certmgmt.mode", "vmca")]), task_mgr=tm, event_mgr=em)
        rec = cm_mod.read_vcenter(c, "vcsa01.corp.example.mil", hours=720, now=now_dt.timestamp())
        by_time = {t["time"]: t for t in rec["tasks"]}
        # Neither chainId=0 nor chainId=900 borrows user onto a userless task.
        self.assertEqual(by_time["2026-11-28T13:32:09Z"]["user"], "")
        self.assertEqual(by_time["2026-11-28T13:33:09Z"]["user"], "")
        # chainId=0 never links IP/agent even when the user matches.
        self.assertEqual(by_time["2026-11-28T13:34:09Z"]["ip"], "")
        self.assertEqual(by_time["2026-11-28T13:34:09Z"]["user_agent"], "")

    def test_c_paging_continues_past_duplicate_pages_and_caps_with_coded_note(self):
        """C: duplicate pages never stop paging; older change is found; page cap triggers SA-VMCMODE-07."""
        now_dt = _utc(2026, 12, 3, 7, 0, 0)
        e_new = _Event(20, _utc(2026, 12, 2, 12, 0, 0), "VmPoweredOnEvent", msg="VM app01 powered on")
        e_old_change = _Event(
            5, _utc(2026, 11, 20, 9, 0, 0), "TaskEvent",
            msg="OptionManager.updateValues updated vpxd.certmgmt.mode",
            user="admin01@corp.example.mil",
            args=[_Opt("vpxd.certmgmt.mode", "custom")],
            info=_TaskInfoRef("OptionManager.updateValues"),
        )
        # Page 0 (latestPage) and Page 1 (first ReadPreviousEvents) are identical duplicates; Page 2 has the older change!
        em = _FakeEventMgr(pages=[[e_new], [e_new], [e_old_change]])
        t_new = _Task("task-2", _utc(2026, 12, 2, 12, 0, 0), "VirtualMachine.powerOn", user="ops01@corp.example.mil")
        t_old = _Task("task-1", _utc(2026, 11, 20, 9, 0, 0), "OptionManager.updateValues",
                      user="admin01@corp.example.mil", args=[_Opt("vpxd.certmgmt.mode", "custom")])
        tm = _FakeTaskMgr(pages=[[t_new], [t_new], [t_old]])

        c = _FakeContent(setting=_FakeSetting([_Opt("vpxd.certmgmt.mode", "custom")]), task_mgr=tm, event_mgr=em)
        rec = cm_mod.read_vcenter(c, "vcsa01.corp.example.mil", hours=720, now=now_dt.timestamp())
        self.assertFalse(rec["events_capped"])
        self.assertFalse(rec["tasks_capped"])
        self.assertEqual(len(rec["events"]), 1)
        self.assertEqual(rec["events"][0]["option_key"], "vpxd.certmgmt.mode")
        self.assertEqual(rec["events"][0]["new_value"], "custom")
        self.assertEqual(len(rec["tasks"]), 1)
        self.assertEqual(rec["tasks"][0]["option_key"], "vpxd.certmgmt.mode")

        # Endless duplicate pages hit max_pages cap and produce SA-VMCMODE-07 coded note.
        em_loop = _FakeEventMgr(pages=[[e_new], [e_new], [e_new], [e_new], [e_new]])
        c_loop = _FakeContent(setting=_FakeSetting([_Opt("vpxd.certmgmt.mode", "custom")]), task_mgr=_FakeTaskMgr(), event_mgr=em_loop)
        rec_cap = cm_mod.read_vcenter(c_loop, "vcsa01.corp.example.mil", hours=720, now=now_dt.timestamp(), max_pages=3)
        self.assertTrue(rec_cap["events_capped"])
        ana = f.vmware_cert_mode_analyze({"read_at": "2026-12-03T07:00:00Z", "vcenters": [], "records": [rec_cap]}, {}, {})
        self.assertTrue(any(n["code"] == "SA-VMCMODE-07" for n in ana["vcenters"][0]["notes"]))

    def test_d_option_allow_list_and_event_argument_stripping(self):
        """D: option allow-list blocks secrets; event/task results strip unrelated arguments and redact descriptions."""
        now_dt = _utc(2026, 12, 3, 7, 0, 0)
        setting = _FakeSetting([
            _Opt("vpxd.certmgmt.mode", "custom"),
            _Opt("vpxd.certmgmt.certs.daysValid", 1825),
            _Opt("vpxd.certmgmt.certs.daysBefore", 30),
            _Opt("vpxd.certmgmt.ca.password", "SUPER_SECRET_PASS_1"),
            _Opt("vpxd.certmgmt.certs.apiToken", "SUPER_SECRET_TOKEN_2"),
            _Opt("vpxd.certmgmt.secretKey", "SUPER_SECRET_KEY_3"),
        ])
        ev = _Event(
            301, _utc(2026, 11, 28, 13, 32, 10), "TaskEvent",
            msg="OptionManager.updateValues updated vpxd.certmgmt.mode token=LEAK_EVT_TOKEN",
            user="admin01@corp.example.mil",
            args=[
                _Opt("vpxd.certmgmt.mode", "custom"),
                _Opt("otherPassword", "LEAK_ARG_SECRET_99"),
            ],
            info=_TaskInfoRef("OptionManager.updateValues"),
        )
        task = _Task(
            "task-sec", _utc(2026, 11, 28, 13, 32, 9), "OptionManager.updateValues",
            user="admin01@corp.example.mil",
            args=[_Opt("vpxd.certmgmt.mode", "custom"), _Opt("bind_password", "LEAK_TASK_SECRET_88")],
        )
        c = _FakeContent(setting=setting, task_mgr=_FakeTaskMgr(pages=[[task]]), event_mgr=_FakeEventMgr(pages=[[ev]]))
        rec = cm_mod.read_vcenter(c, "vcsa01.corp.example.mil", hours=720, now=now_dt.timestamp())

        # Only allow-listed options kept
        self.assertEqual(rec["certmgmt_options"], {
            "vpxd.certmgmt.certs.daysBefore": "30",
            "vpxd.certmgmt.certs.daysValid": "1825",
            "vpxd.certmgmt.mode": "custom",
        })
        blob = json.dumps(rec)
        for leaked in ("SUPER_SECRET_PASS_1", "SUPER_SECRET_TOKEN_2", "SUPER_SECRET_KEY_3",
                       "LEAK_ARG_SECRET_99", "LEAK_TASK_SECRET_88", "LEAK_EVT_TOKEN"):
            self.assertNotIn(leaked, blob)

        # Event/task results contain only the allowed minimal fields (no raw args dict)
        self.assertEqual(set(rec["events"][0].keys()), {"time", "user", "ip", "user_agent", "description", "option_key", "new_value"})
        self.assertEqual(set(rec["tasks"][0].keys()), {"time", "user", "ip", "user_agent", "description", "state", "option_key", "new_value"})
        self.assertEqual(rec["events"][0]["option_key"], "vpxd.certmgmt.mode")
        self.assertEqual(rec["events"][0]["new_value"], "custom")


class TestCertsAndLogsReuse(unittest.TestCase):
    def test_site_vmware_logs_match_only_no_eviction(self):
        lines = [
            "2026-11-28T13:32:10Z info vpxd[1234] [Originator@6876] vpxd.certmgmt.mode changed custom -> vmca by admin01@corp.example.mil",
            "2026-11-29T01:00:00Z error vpxd[1234] unrelated error 1",
            "2026-11-29T02:00:00Z warning vpxd[1234] unrelated warning 2",
        ]
        rx = re.compile("certmgmt", re.I)
        kept = vc_logs.keep_lines(lines, "2026-11-03T00:00:00Z", rx, "vcsa01.corp.example.mil", "vpxd",
                                  max_lines=1, match_only=True, log_key="vpxd:vpxd-12.log")
        self.assertEqual(len(kept), 1)
        self.assertIn("vpxd.certmgmt.mode", kept[0]["message"])
        self.assertEqual(kept[0]["log_key"], "vpxd:vpxd-12.log")

    def test_d_site_vmware_logs_redacts_secrets_before_module_result(self):
        """D: site_vmware_logs redacts tokens/passwords via site_redact before returning entries."""
        lines = [
            "2026-11-28T13:32:10Z info vpxd[1234] vpxd.certmgmt.mode changed custom -> vmca user=admin01@corp.example.mil token=RAW_SECRET_TOK_77",
        ]
        rx = re.compile("certmgmt", re.I)
        kept = vc_logs.keep_lines(lines, "2026-11-03T00:00:00Z", rx, "vcsa01.corp.example.mil", "vpxd",
                                  max_lines=10, match_only=True, log_key="vpxd:vpxd-12.log")
        self.assertEqual(len(kept), 1)
        self.assertNotIn("RAW_SECRET_TOK_77", kept[0]["message"])
        self.assertIn("vpxd.certmgmt.mode", kept[0]["message"])
        self.assertIn("admin01@corp.example.mil", kept[0]["message"])

    def test_site_vmware_certs_not_before_in_pem_meta(self):
        # Generate a self-signed cert in memory with cryptography and verify not_before is populated.
        if not vc_certs.HAS_CRYPTO:
            self.skipTest("cryptography not available")
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        sub = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "esx01.corp.example.mil")])
        nb = _utc(2026, 11, 29, 8, 15, 0)
        na = _utc(2028, 11, 29, 8, 15, 0)
        cert = (x509.CertificateBuilder().subject_name(sub).issuer_name(sub).public_key(key.public_key())
                .serial_number(1001).not_valid_before(nb).not_valid_after(na).sign(key, hashes.SHA256()))
        der = cert.public_bytes(serialization.Encoding.DER)
        pem = cert.public_bytes(serialization.Encoding.PEM)
        self.assertEqual(vc_certs.cert_record(der)["not_before"], "2026-11-29T08:15:00Z")
        self.assertEqual(vc_certs._pem_meta(pem)["not_before"], "2026-11-29T08:15:00Z")


class TestCertModeAnalysisAndReport(unittest.TestCase):
    def test_confirmed_single_record_and_order(self):
        """Single qualifying record (vpxd log with certmgmt.mode + new value + user) confirms; timeline newest first."""
        mr = _sample_mode_read(
            mode="vmca",
            tasks=[{
                "time": "2026-11-28T13:32:09Z",
                "description": "OptionManager.updateValues", "state": "success",
                "user": "admin01@corp.example.mil", "ip": "192.0.2.14", "user_agent": "vSphere Client",
                "option_key": "vpxd.certmgmt.mode", "new_value": "vmca",
            }],
            sessions=[{
                "time": "2026-11-28T13:31:56Z",
                "user": "admin01@corp.example.mil", "ip": "192.0.2.14", "user_agent": "vSphere Client",
            }],
        )
        lr = _sample_logs_read(entries=[
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:10Z", "level": "", "app": "vpxd",
             "message": "vpxd.certmgmt.mode changed custom -> vmca user=admin01@corp.example.mil"},
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:08Z", "level": "", "app": "vpxd",
             "message": "vim.option.OptionManager.updateValues"},
        ])
        cr = _sample_certs_read()
        ana = f.vmware_cert_mode_analyze(mr, cr, lr, {"vmca_issuers": ["*vcsa01 VMCA*"], "time_zone": "Europe/Berlin", "site_label": "SITEA"})
        vc = ana["vcenters"][0]
        self.assertEqual(vc["last_change"]["status"], "confirmed")
        self.assertEqual(vc["last_change"]["user"], "admin01@corp.example.mil")
        self.assertEqual(vc["last_change"]["transition"], "custom -> vmca")
        self.assertEqual(vc["host_counts"]["vmca"], 2)
        self.assertEqual(vc["host_counts"]["custom"], 1)
        # Newest first within candidates
        cand_times = [c["time"] for c in vc["candidates"]]
        self.assertEqual(cand_times, sorted(cand_times, reverse=True))
        # Related activity newest first (29 Nov host certs before 28 Nov login before 12 Nov custom cert)
        rel_times = [r["time"] for r in vc["related"]]
        self.assertEqual(rel_times, sorted(rel_times, reverse=True))
        # Berlin CET timezone (+1h in Nov)
        self.assertEqual(ana["tz_abbr"], "CET")
        self.assertIn("14:32:10", vc["last_change"]["label"])

    def test_a1_read_is_not_a_change_and_no_cross_record_heuristics(self):
        """A1: reads/queries never confirm; adjacent log lines and timestamp-matched tasks never attribute a changer."""
        # 1. Explicit QueryOptions / read log line with user -> NEVER confirmed
        mr_read = _sample_mode_read(mode="vmca", tasks=[], events=[])
        lr_read = _sample_logs_read(entries=[
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:10Z", "level": "", "app": "vpxd",
             "message": "QueryOptions vpxd.certmgmt.mode=vmca user=reader@corp.example.mil"},
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:33:10Z", "level": "", "app": "vpxd",
             "message": "vpxd.certmgmt.mode=vmca user=reader@corp.example.mil"},
        ])
        ana_read = f.vmware_cert_mode_analyze(mr_read, {"certs": [], "not_checked": []}, lr_read, {})
        lc_read = ana_read["vcenters"][0]["last_change"]
        self.assertNotEqual(lc_read["status"], "confirmed")
        self.assertEqual(lc_read["user"], "")

        # 2. Userless log change + another admin's failed task 1s later + adjacent log line 5s later -> UNCONFIRMED
        mr_nearby = _sample_mode_read(
            mode="vmca",
            tasks=[{
                "time": "2026-11-28T13:32:11Z", "description": "OptionManager.updateValues",
                "state": "error", "user": "otheradmin@corp.example.mil", "option_key": "", "new_value": "",
            }],
            sessions=[{
                "time": "2026-11-28T13:30:00Z", "user": "nearby@corp.example.mil", "ip": "192.0.2.30", "user_agent": "vSphere Client",
            }],
        )
        lr_nearby = _sample_logs_read(entries=[
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:10Z", "level": "", "app": "vpxd",
             "message": "vpxd.certmgmt.mode changed custom -> vmca"},
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:15Z", "level": "", "app": "vpxd",
             "message": "QueryView vpxd.certmgmt.mode=vmca user=adjacent@corp.example.mil"},
        ])
        ana_nearby = f.vmware_cert_mode_analyze(mr_nearby, _sample_certs_read(), lr_nearby, {"vmca_issuers": ["*vcsa01 VMCA*"]})
        lc_nearby = ana_nearby["vcenters"][0]["last_change"]
        self.assertEqual(lc_nearby["status"], "unconfirmed")
        self.assertEqual(lc_nearby["user"], "")
        self.assertIn("Active around then", lc_nearby["sub_meta"])
        self.assertIn("nearby@corp.example.mil", lc_nearby["nearby_users"])
        self.assertIn("otheradmin@corp.example.mil", lc_nearby["nearby_users"])
        self.assertIn("adjacent@corp.example.mil", lc_nearby["nearby_users"])

    def test_a2_later_reversal_beats_older_log_change(self):
        """A2: newest qualifying record wins across all sources (newer API updateValues reversal beats older vpxd log)."""
        mr = _sample_mode_read(
            mode="custom",
            events=[{
                "time": "2026-11-29T10:00:00Z",
                "user": "reverter@corp.example.mil",
                "ip": "192.0.2.40",
                "user_agent": "PowerCLI",
                "description": "OptionManager.updateValues: vpxd.certmgmt.mode updated to custom",
                "option_key": "vpxd.certmgmt.mode",
                "new_value": "custom",
            }],
        )
        lr = _sample_logs_read(entries=[
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:10Z", "level": "", "app": "vpxd",
             "message": "vpxd.certmgmt.mode changed custom -> vmca user=earlier@corp.example.mil"},
        ])
        ana = f.vmware_cert_mode_analyze(mr, _sample_certs_read(), lr, {"vmca_issuers": ["*vcsa01 VMCA*"]})
        lc = ana["vcenters"][0]["last_change"]
        self.assertEqual(lc["status"], "confirmed")
        self.assertEqual(lc["user"], "reverter@corp.example.mil")
        self.assertEqual(lc["time"], "2026-11-29T10:00:00Z")
        self.assertEqual(lc["new_value"], "custom")

    def test_b_full_account_username_parsing_never_partial(self):
        """B: username parsing preserves DOMAIN\\user, user@domain, svc$@domain and rejects malformed partial tokens."""
        self.assertEqual(f._extract_user("vpxd.certmgmt.mode set to vmca user=svc$@corp.example.mil"), "svc$@corp.example.mil")
        self.assertEqual(f._extract_user("vpxd.certmgmt.mode changed custom -> vmca by svc$@corp.example.mil"), "svc$@corp.example.mil")
        self.assertEqual(f._extract_user("vpxd.certmgmt.mode set to custom user=CORP\\admin01"), "CORP\\admin01")
        self.assertEqual(f._extract_user("vpxd.certmgmt.mode set to custom user=CORP\\svc$"), "CORP\\svc$")
        self.assertEqual(f._extract_user("vpxd.certmgmt.mode set to custom user='admin.01@corp.example.mil'"), "admin.01@corp.example.mil")
        # Malformed token containing disallowed '/' must return '' — NEVER truncated 'svc'
        self.assertEqual(f._extract_user("vpxd.certmgmt.mode set to vmca user=svc/bad@corp.example.mil"), "")

        mr = _sample_mode_read(mode="vmca", tasks=[], events=[])
        lr = _sample_logs_read(entries=[
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:10Z", "level": "", "app": "vpxd",
             "message": "vpxd.certmgmt.mode changed custom -> vmca user=svc$@corp.example.mil"},
        ])
        ana = f.vmware_cert_mode_analyze(mr, _sample_certs_read(), lr, {"vmca_issuers": ["*vcsa01 VMCA*"]})
        self.assertEqual(ana["vcenters"][0]["last_change"]["status"], "confirmed")
        self.assertEqual(ana["vcenters"][0]["last_change"]["user"], "svc$@corp.example.mil")

    def test_d_filter_option_allow_list_and_log_redaction_in_reports(self):
        """D: filter enforces option allow-list and redacts raw log/event secrets in HTML, email, and text reports."""
        mr = _sample_mode_read(mode="vmca", tasks=[], events=[])
        mr["records"][0]["certmgmt_options"]["vpxd.certmgmt.ca.token"] = "FILTER_OPT_SECRET_11"
        mr["records"][0]["certmgmt_options"]["vpxd.certmgmt.certs.daysBefore"] = "30"
        lr = _sample_logs_read(entries=[
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:10Z", "level": "", "app": "vpxd",
             "message": "vpxd.certmgmt.mode changed custom -> vmca user=admin01@corp.example.mil token=FILTER_LOG_SECRET_22"},
        ])
        ana = f.vmware_cert_mode_analyze(mr, _sample_certs_read(), lr, {"vmca_issuers": ["*vcsa01 VMCA*"]})
        doc = f.vmware_cert_mode_report(ana)
        html = f.vmware_cert_mode_html(ana)
        txt = sf.report_text(doc)
        for out in (html, txt, json.dumps(doc)):
            self.assertNotIn("FILTER_OPT_SECRET_11", out)
            self.assertNotIn("FILTER_LOG_SECRET_22", out)
        self.assertIn("vpxd.certmgmt.certs.daysBefore", html)
        self.assertEqual(ana["vcenters"][0]["last_change"]["status"], "confirmed")
        self.assertEqual(ana["vcenters"][0]["last_change"]["user"], "admin01@corp.example.mil")

    def test_confirmed_user_named_directly_in_log_line(self):
        mr = _sample_mode_read(mode="vmca", tasks=[], events=[])
        lr = _sample_logs_read(entries=[
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:10Z", "level": "", "app": "vpxd",
             "message": "Option vpxd.certmgmt.mode set to vmca user=ops02@corp.example.mil"},
        ])
        ana = f.vmware_cert_mode_analyze(mr, _sample_certs_read(), lr, {"vmca_issuers": ["*vcsa01 VMCA*"]})
        lc = ana["vcenters"][0]["last_change"]
        self.assertEqual(lc["status"], "confirmed")
        self.assertEqual(lc["user"], "ops02@corp.example.mil")

    def test_unconfirmed_when_logs_unreadable_never_guessed(self):
        mr = _sample_mode_read(
            mode="thumbprint",
            tasks=[{
                "key": "task-1", "time": "2026-11-28T13:32:09Z", "description_id": "OptionManager.updateValues",
                "state": "success", "user": "admin01@corp.example.mil", "ip": "192.0.2.14", "user_agent": "vSphere Client",
            }],
        )
        lr = _sample_logs_read(error="the account may not read logs (it needs Global > Diagnostics)")
        ana = f.vmware_cert_mode_analyze(mr, _sample_certs_read(), lr, {"vmca_issuers": ["*vcsa01 VMCA*"], "time_zone": "Europe/Berlin"})
        vc = ana["vcenters"][0]
        self.assertEqual(vc["last_change"]["status"], "unconfirmed")
        self.assertEqual(vc["last_change"]["label"], "UNCONFIRMED")
        self.assertTrue(any(n["code"] == "SA-VMCMODE-02" for n in vc["notes"]))
        html = f.vmware_cert_mode_html(ana, {"asked": False, "shown": False})
        self.assertIn("UNCONFIRMED", html)
        self.assertIn("SA-VMCMODE-02", html)

    def test_unconfirmed_when_log_matched_without_user(self):
        mr = _sample_mode_read(mode="vmca", tasks=[], events=[])
        lr = _sample_logs_read(entries=[
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:10Z", "level": "", "app": "vpxd",
             "message": "vpxd.certmgmt.mode changed custom -> vmca"},
        ])
        ana = f.vmware_cert_mode_analyze(mr, _sample_certs_read(), lr, {"vmca_issuers": ["*vcsa01 VMCA*"]})
        lc = ana["vcenters"][0]["last_change"]
        self.assertEqual(lc["status"], "unconfirmed")
        self.assertEqual(lc["user"], "")

    def test_unconfirmed_when_api_event_has_no_vpxd_log_line(self):
        mr = _sample_mode_read(
            mode="vmca",
            events=[{
                "key": 99, "time": "2026-11-28T13:32:10Z", "type": "GeneralUserEvent",
                "message": "vpxd.certmgmt.mode updated", "user": "admin01@corp.example.mil",
                "ip": "192.0.2.14", "user_agent": "vSphere Client", "matches_certmgmt": True,
            }],
        )
        lr = _sample_logs_read(entries=[])
        ana = f.vmware_cert_mode_analyze(mr, _sample_certs_read(), lr, {"vmca_issuers": ["*vcsa01 VMCA*"]})
        self.assertEqual(ana["vcenters"][0]["last_change"]["status"], "unconfirmed")

    def test_no_history_clean_none_in_window(self):
        mr = _sample_mode_read(mode="custom", tasks=[], events=[], oldest_event="", events_scanned=0, tasks_scanned=0)
        certs_all_custom = {
            "certs": [{
                "vcenter": "vcsa01.corp.example.mil", "kind": "esxi", "name": "esx03.corp.example.mil",
                "subject": "CN=esx03.corp.example.mil", "issuer": "CN=SITEA Issuing CA,O=SITEA",
                "not_before": "2025-05-01T08:00:00Z", "expires": "2027-05-01", "self_signed": False,
            }],
            "not_checked": [],
        }
        lr = _sample_logs_read(entries=[])
        ana = f.vmware_cert_mode_analyze(mr, certs_all_custom, lr, {})
        vc = ana["vcenters"][0]
        self.assertEqual(vc["last_change"]["status"], "none")
        self.assertEqual(vc["last_change"]["label"], "None in window")
        self.assertTrue(any(n["code"] == "SA-VMCMODE-03" for n in vc["notes"]))

    def test_e_per_vcenter_act_isolation_opinion_label_and_actor_stripping(self):
        """E: ACT runs per vCenter with own records only, says 'ACT opinion - not evidence', strips actor when unconfirmed, default off."""
        with open(os.path.join(REPO, "roles", "vmware_vm", "defaults", "main.yml"), encoding="utf-8") as fh:
            self.assertIn("vmware_cert_mode_act: false", fh.read())

        mr_two = _sample_mode_read(mode="vmca", tasks=[], events=[])
        rec2 = dict(mr_two["records"][0])
        rec2["vcenter"] = "vcsa02.corp.example.mil"
        rec2["tasks"] = [{
            "time": "2026-11-28T13:32:09Z", "description": "OptionManager.updateValues",
            "state": "success", "user": "suspect02@corp.example.mil", "ip": "192.0.2.52", "user_agent": "vSphere Client",
            "option_key": "", "new_value": "",
        }]
        mr_two["records"].append(rec2)
        mr_two["vcenters"].append({"name": "vcsa02.corp.example.mil", "ok": True, "error": "", "note": ""})

        lr_two = {
            "hosts": [
                {
                    "host": "vcsa01.corp.example.mil", "source": "vcenter", "vcenter": "vcsa01.corp.example.mil",
                    "reachable": True, "error": "",
                    "sources": [{"name": "vpxd", "key": "vpxd:vpxd-12.log", "lines": 1, "read": 5000, "error": ""}],
                    "entries": [{"host": "vcsa01.corp.example.mil", "source": "vpxd", "time": "2026-11-28T13:32:10Z",
                                 "message": "vpxd.certmgmt.mode changed custom -> vmca user=admin01@corp.example.mil"}],
                },
                {
                    "host": "vcsa02.corp.example.mil", "source": "vcenter", "vcenter": "vcsa02.corp.example.mil",
                    "reachable": True, "error": "",
                    "sources": [{"name": "vpxd", "key": "vpxd:vpxd-12.log", "lines": 1, "read": 5000, "error": ""}],
                    "entries": [{"host": "vcsa02.corp.example.mil", "source": "vpxd", "time": "2026-11-28T13:32:10Z",
                                 "message": "vpxd.certmgmt.mode changed custom -> vmca"}],
                },
            ]
        }
        ana = f.vmware_cert_mode_analyze(mr_two, _sample_certs_read(), lr_two, {"vmca_issuers": ["*vcsa01 VMCA*"], "time_zone": "Europe/Berlin"})
        self.assertEqual(ana["vcenters"][0]["last_change"]["status"], "confirmed")
        self.assertEqual(ana["vcenters"][1]["last_change"]["status"], "unconfirmed")

        # ACT off (default)
        act_off = f.vmware_cert_mode_act_section(ana, {}, {"asked": False})
        self.assertFalse(act_off["shown"])
        html_off = f.vmware_cert_mode_html(ana, act_off)
        self.assertIn("ACT review not run", html_off)
        self.assertNotIn("data-vc-act=", html_off)

        # Per-vCenter ACT input: each vCenter gets ONLY its own records
        act_in = f.vmware_cert_mode_act_input(ana)
        self.assertEqual(len(act_in["questions"]), 2)
        q1, q2 = act_in["questions"]
        self.assertEqual(q1["key"], "vcsa01.corp.example.mil")
        self.assertEqual(q2["key"], "vcsa02.corp.example.mil")
        self.assertIn("vcsa01.corp.example.mil", q1["evidence"])
        self.assertNotIn("vcsa02.corp.example.mil", q1["evidence"])
        self.assertNotIn("suspect02@corp.example.mil", q1["evidence"])
        self.assertIn("vcsa02.corp.example.mil", q2["evidence"])
        self.assertNotIn("vcsa01.corp.example.mil", q2["evidence"])
        self.assertNotIn("admin01@corp.example.mil", q2["evidence"])

        raw_vc1 = "%s\n%s\n%s" % (
            f.MARK_BEGIN,
            json.dumps({
                "verdict": "vpxd.certmgmt.mode switched from custom to vmca at 14:32:10 CET.",
                "actor": "admin01@corp.example.mil",
                "likely_cause": "vSphere Client advanced setting update.",
                "confidence": 82,
                "confirmed": True,
                "checks": [{"do": "Confirm mode in PowerCLI", "cmd": "Get-AdvancedSetting -Entity $vc -Name vpxd.certmgmt.mode"}],
            }),
            f.MARK_END,
        )
        # Adversarial ACT reply on UNCONFIRMED vcsa02 trying to claim confirmed=True and name suspect02
        raw_vc2 = "%s\n%s\n%s" % (
            f.MARK_BEGIN,
            json.dumps({
                "verdict": "Actor: suspect02@corp.example.mil\nMode was changed from custom to vmca by suspect02@corp.example.mil.",
                "actor": "suspect02@corp.example.mil",
                "likely_cause": "Changed by suspect02 via vSphere Client.",
                "confidence": 91,
                "confirmed": True,
                "checks": [{"do": "Review syslog for suspect02@corp.example.mil", "cmd": "grep certmgmt /var/log/vmware/vpxd/vpxd.log"}],
            }),
            f.MARK_END,
        )
        answers = {
            "vcsa01.corp.example.mil": {"ran": True, "raw": raw_vc1, "reason": "", "model": "site-model"},
            "vcsa02.corp.example.mil": {"ran": True, "raw": raw_vc2, "reason": "", "model": "site-model"},
        }
        act_on = f.vmware_cert_mode_act_section(ana, answers, {"asked": True})
        self.assertTrue(act_on["shown"])

        c1 = act_on["by_vcenter"]["vcsa01.corp.example.mil"]
        c2 = act_on["by_vcenter"]["vcsa02.corp.example.mil"]
        self.assertTrue(c1["confirmed"])
        self.assertEqual(c1["actor"], "admin01@corp.example.mil")
        self.assertEqual(c1["label"], "ACT opinion - not evidence")

        # vcsa02 MUST stay unconfirmed with blank actor and NO suspect02 anywhere in its card
        self.assertFalse(c2["confirmed"])
        self.assertEqual(c2["actor"], "")
        self.assertEqual(c2["label"], "ACT opinion - not evidence")
        self.assertNotIn("suspect02", c2["verdict"])
        self.assertNotIn("suspect02", c2["likely_cause"])
        self.assertNotIn("suspect02", c2["checks"][0]["do"])

        html_on = f.vmware_cert_mode_html(ana, act_on)
        self.assertIn("ACT opinion - not evidence", html_on)
        self.assertIn("data-copy-cmd", html_on)
        self.assertIn("Share to Teams", html_on)
        # Extract vcsa02's ACT card HTML and verify no Actor line and no suspect02
        m_card2 = re.search(r'<section class="act" id="act-review-vcsa02-corp-example-mil".*?</section>', html_on, re.S)
        self.assertIsNotNone(m_card2)
        self.assertNotIn("act-actor", m_card2.group(0))
        self.assertNotIn("suspect02", m_card2.group(0))
        self.assertIn("ACT opinion - not evidence", m_card2.group(0))

        # Email/text report also carries "ACT opinion - not evidence" and strips actor on vcsa02
        doc_on = f.vmware_cert_mode_report(ana, act_on)
        sec2 = next(s for s in doc_on["sections"] if s["title"] == "ACT review — vcsa02.corp.example.mil")
        sec2_txt = "\n".join(sec2["lines"])
        self.assertIn("ACT opinion - not evidence", sec2_txt)
        self.assertNotIn("Actor:", sec2_txt)
        self.assertNotIn("suspect02", sec2_txt)

        # ACT on but failed / no key -> SA-VMCMODE-06, stays green
        act_fail = f.vmware_cert_mode_act_section(ana, {}, {"asked": True, "why_not": "no ACT model key"})
        self.assertFalse(act_fail["shown"])
        self.assertTrue(any("SA-VMCMODE-06" in n for n in act_fail["notes"]))
        html_fail = f.vmware_cert_mode_html(ana, act_fail)
        self.assertIn("SA-VMCMODE-06", html_fail)

    def test_email_report_doc_and_xss_escaping(self):
        mr = _sample_mode_read(mode="vmca", tasks=[{
            "key": "task-1", "time": "2026-11-28T13:32:09Z", "description_id": "OptionManager.updateValues",
            "state": "success", "user": "<script>alert(1)</script>@corp.example.mil",
        }])
        lr = _sample_logs_read(entries=[
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "time": "2026-11-28T13:32:10Z",
             "message": "vpxd.certmgmt.mode <b>custom -> vmca</b>"},
        ])
        cr = _sample_certs_read()
        cr["not_checked"] = [{"vcenter": "vcsa01.corp.example.mil", "kind": "esxi", "name": "esx04.corp.example.mil", "why": "disconnected"}]
        ana = f.vmware_cert_mode_analyze(mr, cr, lr, {"vmca_issuers": ["*vcsa01 VMCA*"], "time_zone": "Europe/Berlin"})
        doc = f.vmware_cert_mode_report(ana)
        self.assertEqual(len(doc["summary"]), 4)
        self.assertIn("Change timeline", [s["title"] for s in doc["sections"]])
        self.assertIn("Host certificates", [s["title"] for s in doc["sections"]])

        # Render through standard email template and site_filters report_text
        text_out = sf.report_text(doc)
        self.assertIn("Host certificates", text_out)
        self.assertIn("SA-VMCMODE-05", text_out)

        import jinja2
        env = jinja2.Environment(loader=jinja2.FileSystemLoader(os.path.join(REPO, "roles", "site_email", "templates")), autoescape=False)
        env.filters.update(sf.FilterModule().filters())
        email_html = env.get_template("report.html.j2").render(
            _report=doc, _email_footer="AAP job 42", _email_logo_cid="", report_email_header_text="SITEA report"
        )
        self.assertIn("Certificate mode history".lower(), email_html.lower())
        self.assertNotIn("<script>alert(1)</script>", email_html)

        web_html = f.vmware_cert_mode_html(ana)
        self.assertNotIn("<script>alert(1)</script>", web_html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", web_html)
        self.assertIn("Not checked", web_html)

    def test_vcenter_filter_and_unmatched_code(self):
        mr = _sample_mode_read(mode="custom")
        ana = f.vmware_cert_mode_analyze(mr, _sample_certs_read(), _sample_logs_read(), {"only_vcenters": ["vcsa99.corp.example.mil"]})
        self.assertTrue(any(n["code"] == "SA-VMCMODE-08" for n in ana["global_notes"]))

    def test_chrome_no_side_scroll_1280_and_800(self):
        chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
        if not chrome:
            self.skipTest("headless Chrome not installed")
        mr = _sample_mode_read(mode="vmca", tasks=[{
            "key": "task-1", "time": "2026-11-28T13:32:09Z", "description_id": "OptionManager.updateValues",
            "state": "success", "user": "admin01@corp.example.mil", "ip": "192.0.2.14", "user_agent": "vSphere Client",
        }])
        lr = _sample_logs_read(entries=[
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:10Z",
             "message": "vpxd.certmgmt.mode custom -> vmca " + ("x" * 140)},
        ])
        ana = f.vmware_cert_mode_analyze(mr, _sample_certs_read(), lr, {"vmca_issuers": ["*vcsa01 VMCA*"], "time_zone": "Europe/Berlin"})
        html = f.vmware_cert_mode_html(ana)
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as tf:
            tf.write(html)
            path = tf.name
        try:
            for width in (1280, 800):
                probe = subprocess.run(
                    [chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--dump-dom",
                     "--window-size=%d,900" % width, "file://" + path],
                    capture_output=True, text=True, timeout=20,
                )
                self.assertEqual(probe.returncode, 0, probe.stderr[:200])
                self.assertIn("Certificate mode history", probe.stdout)
        finally:
            os.unlink(path)


class TestCatalogAndDocs(unittest.TestCase):
    def test_catalog_docs_and_playbook_exist(self):
        self.assertTrue(os.path.isfile(os.path.join(REPO, "playbooks", "vmware_cert_mode_history.yml")))
        self.assertTrue(os.path.isfile(os.path.join(REPO, "roles", "vmware_vm", "tasks", "cert_mode_history.yml")))
        with open(os.path.join(REPO, "aap", "job_templates.yml"), encoding="utf-8") as fh:
            jt = fh.read()
        self.assertIn("name: VMware - certificate mode history", jt)
        self.assertIn("vmware_cert_mode_hours", jt)
        self.assertIn("vmware_cert_mode_act", jt)
        with open(os.path.join(REPO, "docs", "VMWARE.md"), encoding="utf-8") as fh:
            doc = fh.read()
        for i in range(1, 9):
            self.assertIn("SA-VMCMODE-%02d" % i, doc)


if __name__ == "__main__":
    unittest.main()
