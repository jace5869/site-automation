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
            _Opt("vpxd.certmgmt.certs.renewalPin", "987654"),
            _Opt("event.maxAge", 30),
            _Opt("task.maxAge", 30),
            _Opt("config.unrelated", "x"),
        ]))
        got = cm_mod.read_options(c)
        self.assertEqual(got["mode"], "custom")
        self.assertFalse(got["mode_defaulted"])
        # ONLY vpxd.certmgmt.mode is kept (no certs.* options).
        self.assertEqual(got["certmgmt_options"], {"vpxd.certmgmt.mode": "custom"})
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

    def test_item3_options_only_vpxd_certmgmt_mode_and_arg_stripping(self):
        """Item 3: ONLY vpxd.certmgmt.mode is kept (no certs.* like renewalPin/daysValid); raw task/event args stripped."""
        now_dt = _utc(2026, 12, 3, 7, 0, 0)
        setting = _FakeSetting([
            _Opt("vpxd.certmgmt.mode", "custom"),
            _Opt("vpxd.certmgmt.certs.daysValid", 1825),
            _Opt("vpxd.certmgmt.certs.daysBefore", 30),
            _Opt("vpxd.certmgmt.certs.renewalPin", "PIN_SECRET_998877"),
            _Opt("vpxd.certmgmt.ca.password", "SUPER_SECRET_PASS_1"),
            _Opt("vpxd.certmgmt.certs.apiToken", "SUPER_SECRET_TOKEN_2"),
            _Opt("vpxd.certmgmt.secretKey", "SUPER_SECRET_KEY_3"),
        ])
        ev = _Event(
            301, _utc(2026, 11, 28, 13, 32, 10), "TaskEvent",
            msg="OptionManager.updateValues updated vpxd.certmgmt.mode CloneTicket=LEAK_EVT_TICKET token=LEAK_EVT_TOKEN",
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

        # ONLY vpxd.certmgmt.mode kept — certs.* threshold allow-list dropped.
        self.assertEqual(rec["certmgmt_options"], {"vpxd.certmgmt.mode": "custom"})
        blob = json.dumps(rec)
        for leaked in ("PIN_SECRET_998877", "renewalPin", "daysValid", "daysBefore",
                       "SUPER_SECRET_PASS_1", "SUPER_SECRET_TOKEN_2", "SUPER_SECRET_KEY_3",
                       "LEAK_ARG_SECRET_99", "LEAK_TASK_SECRET_88", "LEAK_EVT_TOKEN", "LEAK_EVT_TICKET"):
            self.assertNotIn(leaked, blob)

        # Event/task results contain only the allowed minimal fields (no raw args dict)
        self.assertEqual(set(rec["events"][0].keys()), {"time", "user", "ip", "user_agent", "description", "option_key", "new_value"})
        self.assertEqual(
            set(rec["tasks"][0].keys()),
            {"time", "user", "ip", "user_agent", "description", "description_id", "entity", "state", "option_key", "new_value"},
        )
        self.assertEqual(rec["events"][0]["option_key"], "vpxd.certmgmt.mode")
        self.assertEqual(rec["events"][0]["new_value"], "custom")

        # Filter also drops any injected certs.* options from HTML and email reports.
        mr_inj = _sample_mode_read(mode="custom")
        mr_inj["records"][0]["certmgmt_options"]["vpxd.certmgmt.certs.renewalPin"] = "PIN_SECRET_998877"
        mr_inj["records"][0]["certmgmt_options"]["vpxd.certmgmt.certs.daysBefore"] = "30"
        ana = f.vmware_cert_mode_analyze(mr_inj, _sample_certs_read(), _sample_logs_read(), {})
        self.assertEqual(ana["vcenters"][0]["certmgmt_options"], {"vpxd.certmgmt.mode": "custom"})
        html = f.vmware_cert_mode_html(ana)
        txt = sf.report_text(f.vmware_cert_mode_report(ana))
        for out in (html, txt):
            self.assertNotIn("renewalPin", out)
            self.assertNotIn("PIN_SECRET_998877", out)
            self.assertNotIn("daysBefore", out)
            self.assertIn("vpxd.certmgmt.mode", out)

    def test_item6_deleted_task_entity_does_not_abort_scan(self):
        """Item 6: reading task.entity / entity.name on a deleted object sets entity='' and continues scanning."""
        now_dt = _utc(2026, 12, 3, 7, 0, 0)

        class _DeletedMoRef:
            @property
            def name(self):
                raise RuntimeError("vmodl.fault.ManagedObjectNotFound: vm-404 deleted")

        class _RaisingEntityTask(_Task):
            @property
            def entity(self):
                raise RuntimeError("vmodl.fault.ManagedObjectNotFound: entity gone")

        t_del_name = _Task(
            "task-del-1", _utc(2026, 11, 28, 13, 33, 0), "OptionManager.updateValues",
            user="ops01@corp.example.mil", entity="",
        )
        t_del_name.entity = _DeletedMoRef()

        t_del_prop = _RaisingEntityTask(
            "task-del-2", _utc(2026, 11, 28, 13, 32, 30), "OptionManager.updateValues",
            user="ops02@corp.example.mil", entity="",
        )

        t_ok = _Task(
            "task-ok", _utc(2026, 11, 28, 13, 32, 9), "OptionManager.updateValues",
            user="admin01@corp.example.mil", state="success",
            args=[_Opt("vpxd.certmgmt.mode", "custom")],
        )

        tm = _FakeTaskMgr(pages=[[t_del_name, t_del_prop], [t_ok]])
        c = _FakeContent(setting=_FakeSetting([_Opt("vpxd.certmgmt.mode", "custom")]), task_mgr=tm, event_mgr=_FakeEventMgr())
        rec = cm_mod.read_vcenter(c, "vcsa01.corp.example.mil", hours=720, now=now_dt.timestamp())

        self.assertEqual(rec["tasks_error"], "")
        self.assertEqual(rec["tasks_scanned"], 3)
        self.assertEqual(len(rec["tasks"]), 3)
        by_user = {t["user"]: t for t in rec["tasks"]}
        self.assertEqual(by_user["ops01@corp.example.mil"]["entity"], "")
        self.assertEqual(by_user["ops02@corp.example.mil"]["entity"], "")
        self.assertEqual(by_user["admin01@corp.example.mil"]["option_key"], "vpxd.certmgmt.mode")
        self.assertEqual(by_user["admin01@corp.example.mil"]["new_value"], "custom")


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

    def test_item4_log_analysis_compat_and_cert_mode_secret_redaction(self):
        """Item 4: existing log analysis (match_only=False) keeps old behaviour (distinct signatures, >4096 continuation);
        cert mode returns only a fixed summary and an optional mode."""
        import log_filters as lf

        # 1. Existing log analysis job (match_only=False): expired-token and invalid-credential stay distinct!
        rx_def = re.compile(vc_logs.DEFAULT_MATCH, re.I)
        la_lines = [
            "2026-11-28T13:32:10Z error vpxd[1234] auth failed: token expired for client",
            "2026-11-28T13:32:11Z error vpxd[1234] auth failed: invalid credential for client",
            "2026-11-28T13:32:12Z error vpxd[1234] startup failure:",
            "  OPENING_DETAIL_KEEP " + ("Z" * 5000),
        ]
        kept_la = vc_logs.keep_lines(la_lines, "2026-11-03T00:00:00Z", rx_def, "vcsa01.corp.example.mil", "vpxd",
                                     max_lines=10, max_chars=400, match_only=False)
        self.assertEqual(len(kept_la), 3)
        self.assertNotEqual(lf.log_signature(kept_la[0]["message"]), lf.log_signature(kept_la[1]["message"]))
        self.assertIn("token expired", kept_la[0]["message"])
        self.assertIn("invalid credential", kept_la[1]["message"])
        # >4096-char continuation is NOT dropped: its opening detail fits in max_chars.
        self.assertIn("OPENING_DETAIL_KEEP", kept_la[2]["message"])

        # Cert mode returns the same summary for collected entries and older raw report inputs.
        secrets = "<CloneTicket>CST-424242</CloneTicket> password=PW-424242"
        pem = ["-----BEGIN PRIVATE KEY-----", "PEM-BODY-424242", "-----END PRIVATE KEY-----"]
        for suffix, expected in (("=" + " " * 39 + "CUSTOM", ": custom"), (" " * 41 + "vmca", ""),
                                 ("=thumbprinted", ""), ("=thumbprint", ": thumbprint"), ("=vmca", ": vmca")):
            with self.subTest(suffix=suffix):
                msg = "vpxd.certmgmt.mode" + suffix + " " + secrets
                ts = "2026-11-28T13:32:10Z"
                kept = vc_logs.keep_lines([ts + " " + msg] + pem, "", re.compile("certmgmt"), "SITEA", "vpxd",
                                          match_only=True, log_key="vpxd:vpxd-12.log")
                summary = "mentions vpxd.certmgmt.mode" + expected
                self.assertEqual(kept, [{"time": ts, "source": "vpxd", "log_key": "vpxd:vpxd-12.log", "message": summary}])
                for entries in (kept, [dict(kept[0], message="\n".join([msg] + pem))]):
                    ana = f.vmware_cert_mode_analyze(_sample_mode_read(), _sample_certs_read(), _sample_logs_read(entries), {})
                    for out in (f.vmware_cert_mode_html(ana), sf.report_text(f.vmware_cert_mode_report(ana))):
                        self.assertIn(summary, out)
                        for marker in ("CloneTicket", "CST-424242", "PW-424242", *pem):
                            self.assertNotIn(marker, out)

    def test_match_only_source_fault_omits_message(self):
        class Diagnostics:
            def QueryDescriptions(self):
                return [_Opt("vpxd", None)]

            def BrowseDiagnosticLog(self, **kwargs):
                raise RuntimeError("https://reader:PW-424242@corp.example.mil")

        row = vc_logs._read_logs(Diagnostics(), None, "SITEA", "vcenter", "SITEA", ["vpxd"],
                                 {"read_lines": 10, "match_only": True}, "", None)
        self.assertEqual(row["sources"][0]["error"], "could not read vpxd: RuntimeError")
        self.assertEqual(row["error"], row["sources"][0]["error"])
        self.assertNotIn("PW-424242", json.dumps(row))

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
    def test_confirmed_completed_task_and_timeline_order(self):
        """Completed OptionManager.updateValues task with structured vpxd.certmgmt.mode confirms; logs stay evidence only."""
        mr = _sample_mode_read(
            mode="vmca",
            tasks=[{
                "time": "2026-11-28T13:32:09Z",
                "description": "OptionManager.updateValues",
                "description_id": "OptionManager.updateValues",
                "state": "success",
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
             "message": "vpxd.certmgmt.mode changed custom -> vmca user=other@corp.example.mil"},
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:08Z", "level": "", "app": "vpxd",
             "message": "vim.option.OptionManager.updateValues"},
        ])
        cr = _sample_certs_read()
        ana = f.vmware_cert_mode_analyze(mr, cr, lr, {"vmca_issuers": ["*vcsa01 VMCA*"], "time_zone": "Europe/Berlin", "site_label": "SITEA"})
        vc = ana["vcenters"][0]
        self.assertEqual(vc["last_change"]["status"], "confirmed")
        self.assertEqual(vc["last_change"]["user"], "admin01@corp.example.mil")
        self.assertEqual(vc["last_change"]["source"], "API task")
        self.assertEqual(vc["last_change"]["new_value"], "vmca")
        self.assertEqual(vc["host_counts"]["vmca"], 2)
        self.assertEqual(vc["host_counts"]["custom"], 1)
        # Log line is shown as evidence only ("vpxd log mentions certmgmt") and never confirmed.
        log_cand = next(c for c in vc["candidates"] if c["source"] == "vpxd log" and "certmgmt" in c["headline"])
        self.assertEqual(log_cand["headline"], "vpxd log mentions certmgmt")
        self.assertFalse(log_cand["confirmed"])
        self.assertEqual(log_cand["user"], "")
        # Newest first within candidates
        cand_times = [c["time"] for c in vc["candidates"]]
        self.assertEqual(cand_times, sorted(cand_times, reverse=True))
        # Related activity newest first (29 Nov host certs before 28 Nov login before 12 Nov custom cert)
        rel_times = [r["time"] for r in vc["related"]]
        self.assertEqual(rel_times, sorted(rel_times, reverse=True))
        # Berlin CET timezone (+1h in Nov)
        self.assertEqual(ana["tz_abbr"], "CET")
        self.assertIn("14:32:09", vc["last_change"]["label"])

    def test_item1_log_lines_never_confirm_evidence_only(self):
        """Item 1: vpxd log lines NEVER confirm anything (reads, changes, truncated usernames); shown as evidence only."""
        self.assertFalse(hasattr(f, "_extract_user"))
        mr = _sample_mode_read(mode="vmca", tasks=[], events=[])
        lr = _sample_logs_read(entries=[
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:10Z", "level": "", "app": "vpxd",
             "message": "Get current setting: vpxd.certmgmt.mode=vmca user=reader"},
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:11Z", "level": "", "app": "vpxd",
             "message": "vpxd.certmgmt.mode changed custom -> vmca user=admin01@corp.example.mil"},
            {"host": "vcsa01.corp.example.mil", "source": "vpxd", "log_key": "vpxd:vpxd-12.log",
             "time": "2026-11-28T13:32:12Z", "level": "", "app": "vpxd",
             "message": "vpxd.certmgmt.mode set to vmca user=svc"},
        ])
        ana = f.vmware_cert_mode_analyze(mr, _sample_certs_read(), lr, {"vmca_issuers": ["*vcsa01 VMCA*"]})
        vc = ana["vcenters"][0]
        self.assertEqual(vc["last_change"]["status"], "unconfirmed")
        self.assertEqual(vc["last_change"]["user"], "")
        self.assertEqual(len(vc["candidates"]), 3)
        for c in vc["candidates"]:
            self.assertFalse(c["confirmed"])
            self.assertEqual(c["user"], "")
            self.assertEqual(c["headline"], "vpxd log mentions certmgmt")
            self.assertIn("vpxd.certmgmt.mode", c["raw"])

    def test_item2_confirmed_only_completed_updatevalues_task_structured_option(self):
        """Item 2: ONLY a completed (success) OptionManager.updateValues task with structured OptionValue
        key=='vpxd.certmgmt.mode' confirms. Running/queued/error tasks, task-start events, notes text, and
        separate key/value sibling arguments NEVER confirm."""
        now_dt = _utc(2026, 12, 3, 7, 0, 0)

        # 2a. Collector: notes/description text and separate key/value sibling args must NOT extract mode or leak password.
        t_notes = _Task(
            "task-notes", _utc(2026, 11, 28, 13, 30, 0), "OptionManager.updateValues",
            user="notes_editor@corp.example.mil", state="success",
            args=[_Opt("config.notes", "vpxd.certmgmt.mode=vmca"),
                  _Opt("previousValues", [_Opt("vpxd.certmgmt.mode", "custom")])],
        )
        t_sibling = _Task(
            "task-sib", _utc(2026, 11, 28, 13, 31, 0), "OptionManager.updateValues",
            user="sib_user@corp.example.mil", state="success",
            args=[_Opt("value", "OTHER_SECRET_PW"), _Opt("key", "vpxd.certmgmt.mode")],
        )
        t_running = _Task(
            "task-run", _utc(2026, 11, 28, 13, 32, 0), "OptionManager.updateValues",
            user="runner@corp.example.mil", state="running",
            args=[_Opt("vpxd.certmgmt.mode", "vmca")],
        )
        t_queued = _Task(
            "task-q", _utc(2026, 11, 28, 13, 32, 1), "OptionManager.updateValues",
            user="queuer@corp.example.mil", state="queued",
            args=[_Opt("vpxd.certmgmt.mode", "vmca")],
        )
        t_error = _Task(
            "task-err", _utc(2026, 11, 28, 13, 32, 2), "OptionManager.updateValues",
            user="failer@corp.example.mil", state="error",
            args=[_Opt("vpxd.certmgmt.mode", "vmca")],
        )
        t_wrong_method = _Task(
            "task-vm", _utc(2026, 11, 28, 13, 32, 3), "VirtualMachine.reconfigure",
            user="vmadmin@corp.example.mil", state="success",
            args=[_Opt("vpxd.certmgmt.mode", "vmca")],
        )
        ev_start = _Event(
            401, _utc(2026, 11, 28, 13, 32, 4), "TaskEvent",
            msg="Task: Update option values vpxd.certmgmt.mode=vmca",
            user="starter@corp.example.mil",
            args=[_Opt("vpxd.certmgmt.mode", "vmca")],
            info=_TaskInfoRef("OptionManager.updateValues"),
        )
        ev_multi = _Event(
            402, _utc(2026, 11, 28, 13, 32, 5), "GeneralUserEvent",
            msg="OptionManager.updateValues",
            user="evuser@corp.example.mil",
            args=[_Opt("value", "EARLIER_PW_99"), _Opt("key", "vpxd.certmgmt.mode")],
        )
        c_unconf = _FakeContent(
            setting=_FakeSetting([_Opt("vpxd.certmgmt.mode", "vmca")]),
            task_mgr=_FakeTaskMgr(pages=[[t_notes, t_sibling, t_running, t_queued, t_error, t_wrong_method]]),
            event_mgr=_FakeEventMgr(pages=[[ev_start, ev_multi]]),
        )
        rec_unconf = cm_mod.read_vcenter(c_unconf, "vcsa01.corp.example.mil", hours=720, now=now_dt.timestamp())
        self.assertNotIn("OTHER_SECRET_PW", json.dumps(rec_unconf))
        self.assertNotIn("EARLIER_PW_99", json.dumps(rec_unconf))
        by_u = {t["user"]: t for t in rec_unconf["tasks"]}
        self.assertEqual(by_u["notes_editor@corp.example.mil"]["option_key"], "")
        self.assertEqual(by_u["sib_user@corp.example.mil"]["option_key"], "")
        self.assertEqual(by_u["sib_user@corp.example.mil"]["new_value"], "")

        ana_unconf = f.vmware_cert_mode_analyze(
            {"read_at": "2026-12-03T07:00:00Z", "vcenters": [], "records": [rec_unconf]},
            _sample_certs_read(),
            _sample_logs_read(),
            {"vmca_issuers": ["*vcsa01 VMCA*"]},
        )
        self.assertEqual(ana_unconf["vcenters"][0]["last_change"]["status"], "unconfirmed")
        self.assertEqual(ana_unconf["vcenters"][0]["last_change"]["user"], "")

        # 2b. Completed (success) OptionManager.updateValues task with nested changedValue OptionValue list CONFIRMS;
        # newer completed task beats older completed task; earlier password option never leaks.
        t_old_ok = _Task(
            "task-old-ok", _utc(2026, 11, 28, 13, 32, 9), "OptionManager.updateValues",
            user="earlier@corp.example.mil", state="success",
            args=[_Opt("vpxd.certmgmt.mode", "vmca")],
        )
        t_new_ok = _Task(
            "task-new-ok", _utc(2026, 11, 29, 10, 0, 0), "OptionManager.updateValues",
            user="reverter@corp.example.mil", state="success",
            args=[_Opt("changedValue", [_Opt("ldap.password", "SECRET_PW_NEVER"), _Opt("vpxd.certmgmt.mode", "custom")])],
        )
        c_conf = _FakeContent(
            setting=_FakeSetting([_Opt("vpxd.certmgmt.mode", "custom")]),
            task_mgr=_FakeTaskMgr(pages=[[t_new_ok, t_old_ok]]),
            event_mgr=_FakeEventMgr(),
        )
        rec_conf = cm_mod.read_vcenter(c_conf, "vcsa01.corp.example.mil", hours=720, now=now_dt.timestamp())
        self.assertNotIn("SECRET_PW_NEVER", json.dumps(rec_conf))
        ana_conf = f.vmware_cert_mode_analyze(
            {"read_at": "2026-12-03T07:00:00Z", "vcenters": [], "records": [rec_conf]},
            _sample_certs_read(),
            _sample_logs_read(),
            {"vmca_issuers": ["*vcsa01 VMCA*"]},
        )
        lc = ana_conf["vcenters"][0]["last_change"]
        self.assertEqual(lc["status"], "confirmed")
        self.assertEqual(lc["user"], "reverter@corp.example.mil")
        self.assertEqual(lc["new_value"], "custom")
        self.assertEqual(lc["time"], "2026-11-29T10:00:00Z")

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

    def test_unconfirmed_when_log_matched_without_confirming_task(self):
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

    def test_item5_act_unconfirmed_shows_only_not_shown_message(self):
        """Item 5: for a vCenter that is NOT CONFIRMED, ACT card shows ONLY
        'ACT opinion not shown: the change is not confirmed' with no model text at all; default off."""
        with open(os.path.join(REPO, "roles", "vmware_vm", "defaults", "main.yml"), encoding="utf-8") as fh:
            self.assertIn("vmware_cert_mode_act: false", fh.read())

        mr_two = _sample_mode_read(
            mode="vmca",
            tasks=[{
                "time": "2026-11-28T13:32:09Z",
                "description": "OptionManager.updateValues",
                "description_id": "OptionManager.updateValues",
                "state": "success",
                "user": "admin01@corp.example.mil", "ip": "192.0.2.14", "user_agent": "vSphere Client",
                "option_key": "vpxd.certmgmt.mode", "new_value": "vmca",
            }],
            events=[],
        )
        rec2 = dict(mr_two["records"][0])
        rec2["vcenter"] = "vcsa02.corp.example.mil"
        rec2["tasks"] = [{
            "time": "2026-11-28T13:32:09Z",
            "description": "OptionManager.updateValues",
            "description_id": "OptionManager.updateValues",
            "state": "running",
            "user": "suspect02@corp.example.mil", "ip": "192.0.2.52", "user_agent": "vSphere Client",
            "option_key": "vpxd.certmgmt.mode", "new_value": "vmca",
        }]
        mr_two["records"].append(rec2)
        mr_two["vcenters"].append({"name": "vcsa02.corp.example.mil", "ok": True, "error": "", "note": ""})

        ana = f.vmware_cert_mode_analyze(mr_two, _sample_certs_read(), _sample_logs_read(), {"vmca_issuers": ["*vcsa01 VMCA*"], "time_zone": "Europe/Berlin"})
        self.assertEqual(ana["vcenters"][0]["last_change"]["status"], "confirmed")
        self.assertEqual(ana["vcenters"][1]["last_change"]["status"], "unconfirmed")

        # ACT off (default)
        act_off = f.vmware_cert_mode_act_section(ana, {}, {"asked": False})
        self.assertFalse(act_off["shown"])
        html_off = f.vmware_cert_mode_html(ana, act_off)
        self.assertIn("ACT review not run", html_off)
        self.assertNotIn("data-vc-act=", html_off)

        # ACT input asks ONLY for confirmed vCenter (vcsa01); unconfirmed vcsa02 is not even sent to the model.
        act_in = f.vmware_cert_mode_act_input(ana)
        self.assertEqual(act_in["count"], 1)
        self.assertEqual(act_in["questions"][0]["key"], "vcsa01.corp.example.mil")
        self.assertNotIn("vcsa02.corp.example.mil", act_in["questions"][0]["evidence"])

        raw_vc1 = "%s\n%s\n%s" % (
            f.MARK_BEGIN,
            json.dumps({
                "verdict": "vpxd.certmgmt.mode switched to vmca at 14:32:09 CET.",
                "actor": "admin01@corp.example.mil",
                "likely_cause": "vSphere Client advanced setting update.",
                "confidence": 82,
                "confirmed": True,
                "checks": [{"do": "Confirm mode in PowerCLI", "cmd": "Get-AdvancedSetting -Entity $vc -Name vpxd.certmgmt.mode"}],
            }),
            f.MARK_END,
        )
        # Adversarial ACT reply injected for UNCONFIRMED vcsa02 claiming "Operator X changed the mode"
        raw_vc2 = "%s\n%s\n%s" % (
            f.MARK_BEGIN,
            json.dumps({
                "verdict": "Operator X changed the mode from custom to vmca.",
                "actor": "Operator X",
                "likely_cause": "Operator X ran OptionManager.updateValues.",
                "confidence": 91,
                "confirmed": True,
                "checks": [{"do": "Check Operator X audit trail", "cmd": "grep certmgmt /var/log/vmware/vpxd/vpxd.log"}],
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

        # vcsa02 MUST show ONLY "ACT opinion not shown: the change is not confirmed" and ZERO model text!
        self.assertFalse(c2["confirmed"])
        self.assertTrue(c2["suppressed"])
        self.assertEqual(c2["verdict"], "ACT opinion not shown: the change is not confirmed")
        self.assertEqual(c2["actor"], "")
        self.assertEqual(c2["likely_cause"], "")
        self.assertEqual(c2["checks"], [])
        self.assertEqual(c2["model"], "")

        html_on = f.vmware_cert_mode_html(ana, act_on)
        self.assertIn("ACT opinion - not evidence", html_on)
        self.assertIn("data-copy-cmd", html_on)
        self.assertIn("Share to Teams", html_on)
        m_card2 = re.search(r'<section class="act" id="act-review-vcsa02-corp-example-mil".*?</section>', html_on, re.S)
        self.assertIsNotNone(m_card2)
        self.assertIn("ACT opinion not shown: the change is not confirmed", m_card2.group(0))
        for forbidden in ("Operator X", "audit trail", "91%", "site-model", "act-actor", "OptionManager.updateValues"):
            self.assertNotIn(forbidden, m_card2.group(0))

        # Email/text report also shows ONLY the not-shown message for vcsa02 and ZERO model text.
        doc_on = f.vmware_cert_mode_report(ana, act_on)
        sec2 = next(s for s in doc_on["sections"] if s["title"] == "ACT review — vcsa02.corp.example.mil")
        sec2_txt = "\n".join(sec2["lines"])
        self.assertIn("ACT opinion not shown: the change is not confirmed", sec2_txt)
        for forbidden in ("Operator X", "audit trail", "91%", "Actor:", "Likely cause:"):
            self.assertNotIn(forbidden, sec2_txt)

        # ACT on but failed / no key on confirmed vcsa01 -> SA-VMCMODE-06, stays green
        act_fail = f.vmware_cert_mode_act_section(ana, {}, {"asked": True, "why_not": "no ACT model key"})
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



class TestModeSummary1540(unittest.TestCase):
    """Gate 4: a certmgmt line is shown only as what it names - every mode word after the key, never the line's text."""

    def test_summary(self):
        for mod in (vc_logs, f):
            self.assertEqual(mod._mode_summary("Changed vpxd.certmgmt.mode from custom -> vmca by x"),
                             "mentions vpxd.certmgmt.mode: custom -> vmca")
            self.assertEqual(mod._mode_summary("certmgmt inventory: 12 host certificates, CloneTicket=abc"), "mentions certmgmt")
            self.assertEqual(mod._mode_summary("vpxd.certmgmt.mode read"), "mentions vpxd.certmgmt.mode")
            again = mod._mode_summary("mentions vpxd.certmgmt.mode: custom -> vmca")
            self.assertEqual(again, "mentions vpxd.certmgmt.mode: custom -> vmca")


if __name__ == "__main__":
    unittest.main()
