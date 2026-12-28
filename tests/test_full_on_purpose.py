#!/usr/bin/env python3
"""1.193.0. Exercise the report inputs, role templates and saved portal data offline."""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stderr

import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar
try:
    from ansible.template import trust_as_template
except ImportError:
    def trust_as_template(text):
        return text

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / d) for d in ("plugins/filter", "plugins/module_utils", "roles/site_portal_stack/files",
                                        "roles/aap_health/filter_plugins")]
import aap_health_filters as aap
import ad_filters as ad
import console_filters as console
import servicenow_mid_filters as mid
import disk_report_filters as disk
import finding_filters
import host_sheet
import server_view_filters as sv
import servicenow_node_filters as sn
import site_disks as sd
import solarwinds_report_filters as sw
import to_fix
import vmware_rightsize_filters as vm
from test_wall_health_139 import NOW, sample_swis, wh

CAPTION = "T:\\ Label:TempDB Serial Number 123"
RULE = {"host": "^db01$", "path": "^T:$", "why": "SQL scratch"}
OFF = {sd.SETTING + "_defaults": False}


def tasks(path):
    return yaml.safe_load((ROOT / path).read_text())


def render(expr, data):
    return Templar(loader=DataLoader(), variables=data).template(trust_as_template(expr))


class Purpose(unittest.TestCase):
    def test_refuse_host_only_empty_and_universal_patterns(self):
        for rule in (dict(host="^app01$", why="tempdb"), dict(host="^app01$", path=""), dict(path=""),
                     dict(label=" "), dict(path=".*"), dict(label="^.*$"), dict(host="", path="^D:$")):
            with self.subTest(rule=rule), redirect_stderr(io.StringIO()) as buf:
                policy = sd.Policy({sd.SETTING: [rule]})
                self.assertFalse(policy.match("app01", "D:", "SQL_DATA"))
                self.assertIn("SA-DISK-06", buf.getvalue())

    def test_tempdb_boundaries_mount_leaf_and_system_caption(self):
        policy = sd.Policy()
        for path in ("/data/tempdba", "/srv/tempdbbackup", "/srv/witness/backups", "/opt/quorum/data"):
            self.assertFalse(policy.row("app01", dict(path=path, used_pct=99)))
        for label in ("TEMPDBBACKUP", "TEMPDBA"):
            self.assertFalse(policy.match("app01", "D:", label))
        self.assertTrue(policy.match("app01", "/sql/tempdb/"))
        self.assertTrue(sd.Policy({sd.SETTING: [dict(path="^/srv/witness/backups$")]}).match("app01", "/srv/witness/backups"))
        disk = dict(caption="C:\\ OS Pagefile", used_pct=99)
        self.assertEqual(sd.identity(disk)[0], "C:")
        self.assertFalse(policy.row("app01", disk))

    def test_a_folder_mount_in_a_caption_is_not_its_drive(self):
        data = dict(caption="E:\\SQL\\Data Label:SQL_DATA Serial Number 1", used_pct=99)
        self.assertEqual(sd.identity(data), (sd.path_key("E:\\SQL\\Data"), "SQL_DATA"))
        self.assertFalse(sd.Policy({sd.SETTING: [dict(path="^E:$")]}).row("sql01", data))
        self.assertTrue(sd.Policy().row("sql01", dict(caption="E:\\SQL\\TempDB", used_pct=99)))
        self.assertFalse(sd.Policy({"win_check_disk_overrides": {"E:\\SQL\\TempDB": dict(warn=98)}}).row(
            "sql01", dict(caption="E:\\SQL\\TempDB Label:TempDB", used_pct=99)))
        for caption in ("E:", "E:\\", "E:\\ Label:DATA Serial Number 1", "E: Label:DATA"):
            self.assertEqual(sd.identity(dict(caption=caption))[0], "E:", caption)

    def test_saved_label_short_name_must_be_unique_and_agree(self):
        guest = dict(name="app01", hostname="app01.prod.corp.example.mil", disks=[dict(path="D:", capacity_gb=100, free_gb=2)])
        saved = dict(host="app01", fqdn="app01.dev.corp.example.mil", node=dict(node_id=1),
                     volumes=[dict(drive="D:", label="TempDB")])
        labels = vm.saved_disk_labels({}, dict(hosts=[saved]))
        node = dict(saved, fqdn="", node=dict(node_id=1, name=saved["fqdn"]))
        for source in (labels, vm.saved_disk_labels({}, dict(hosts=[node]))):
            self.assertEqual(vm.rightsize(guest, dict(disk_labels=source))["disk"]["used_pct"], 98)
        self.assertIsNone(vm.rightsize(dict(guest, hostname=saved["fqdn"]), dict(disk_labels=labels))["disk"])
        self.assertIsNone(vm.rightsize(guest, dict(disk_labels={"app01": {"D:": "TempDB"}}))["disk"])
        labels = vm.saved_disk_labels({}, dict(hosts=[saved, dict(saved, fqdn=guest["hostname"])]))
        self.assertTrue(vm.rightsize(dict(guest, hostname=""), dict(disk_labels=labels))["disk"]["full"])

    def test_override_reaches_portal_for_forecast_mount_and_console(self):
        path = "/mnt/tempdb"
        data = tasks("roles/check_disk/defaults/main.yml")
        data.update(tasks("roles/check_mounts/defaults/main.yml"))
        data.update(inventory_hostname="app01", check_disk_overrides={path: dict(warn=98, crit=99)},
                    _disk_now=100000, _disk_hist={path: [[1, 0]]}, _disk_lvm=dict(pools=[]),
                    _disk=dict(stdout_lines=["S xfs 100 98 2 98% " + path]), _mounts=dict(stdout_lines=["NETUSE 99 /mnt/tempdb nfs"]))
        for role in ("check_disk", "check_mounts"):
            for task in tasks("roles/" + role + "/tasks/main.yml"):
                for k, expr in task.get("ansible.builtin.set_fact", {}).items():
                    if k in ("_disk_rows", "_disk_findings", "_mounts_purpose", "_mounts_findings"):
                        data[k] = render(expr, data)
        profile = console.collect(dict(host="app01", graphroot=path, df="@@ /mnt/tempdb\n/dev/sda 100 99 1 99% /mnt/tempdb"),
                                  dict(check_disk_overrides=data["check_disk_overrides"]))
        findings = data["_disk_findings"] + data["_mounts_findings"] + console.findings(profile)
        for prefix in ("disk-forecast:", "mount-full:", "console:disk:"):
            with self.subTest(prefix=prefix):
                finding = next(f for f in findings if f["id"] == prefix + path)
                self.assertFalse(sd.Policy().finding("app01", finding))
                self.assertFalse(sd.Policy().finding("app01", sv._normalize_finding("app01", finding)))
                entry, = finding_filters.health_entries(finding, "app01", "linux")
                self.assertTrue(entry["data"].get("disk_override"))

    def purpose(self, sections, count=1):
        sec, = [s for s in sections if s.get("full_on_purpose")]
        self.assertEqual(sec["title"], "Full on purpose (%d)" % count)
        self.assertTrue(sec["collapsed"])
        self.assertFalse(sec["counted"])
        return sec["rows"]

    def test_whole_words_and_protected(self):
        p = sd.Policy()
        for word in ("TempDB", "Temp DB", "Quorum", "witness", "PageFile", "Page File", "MSDTC",
                     "SQL_TEMPDB", "TempDB01", "tempdb_data", "Quorum1", "Q_Quorum", "Page Files", "MSDTC-01"):
            self.assertTrue(p.match("db01", "T:", "SQL " + word))
            self.assertTrue(p.match("db01", "/sql/" + word))
        for word in ("Template", "Temporary", "Temp", "myquorum", "Witnesses", "Eyewitness", "Homepage files"):
            self.assertFalse(p.match("db01", "/sql/" + word, word))
        p = sd.Policy({sd.SETTING: [{"host": ".*"}]})
        for path in ("C:", "c:\\", "/", "/boot", "/usr", "/var", "/var/log", "/var/log/audit/", "/tmp", "/home"):
            self.assertFalse(p.match("db01", path, "TempDB"))
        self.assertFalse(p.finding("db01", {"id": "disk:df"}))

    def test_site_all_keys_defaults_and_bad_rule(self):
        buf = io.StringIO()
        with redirect_stderr(buf):
            p = sd.Policy({sd.SETTING: [{"label": "[", "path": ".*"}, dict(RULE, label="^work$")]})
        self.assertEqual(len(buf.getvalue().splitlines()), 1)
        self.assertIn("SA-DISK-06", buf.getvalue())
        self.assertEqual(p.match("DB01", "t:\\", "WORK"), RULE["why"])
        self.assertTrue(p.match("db02", "t:", "tempdb"))
        for args in (("db02", "T:", "work"), ("db01", "U:", "work"), ("db01", "T:", "")):
            self.assertFalse(p.match(*args))
        self.assertFalse(sd.Policy(OFF).match("db01", "/tempdb"))

    def test_windows_role_at_100_and_overrides(self):
        volumes = [dict(drive=d, label="TempDB", used_pct=100) for d in ("C:", "T:", "F:")]
        raw = dict(facts=dict(volumes=volumes), findings=[dict(id="disk:" + d["drive"], severity="critical") for d in volumes])
        data = dict(inventory_hostname="db01", win_check_disk_overrides={"f:\\": {"warn": 80}}, _win_check="disk",
                    _win_check_out=dict(stdout_lines=["###SITE-JSON### " + json.dumps(raw)]), site_findings=[])
        task = tasks("roles/site_findings/tasks/win_result.yml")[-1]
        for key in ("_win_raw", "_win_result"):
            data[key] = render(task["vars"][key], data)
        result = {k: render(expr, data) for k, expr in task["ansible.builtin.set_fact"].items()}
        self.assertEqual([x["id"] for x in result["site_findings"]], ["disk:C:", "disk:F:"])
        self.assertEqual(self.purpose(disk.disk_sections([], [result]))[0][:4], ["db01", "T:", "TempDB", "100%"])
        self.assertEqual(disk.win_disk_result(raw, "db01", [], False)["findings"][1]["id"], "disk:T:")

    def test_linux_role_space_forecast_inodes_lvm_and_plan(self):
        data = tasks("roles/check_disk/defaults/main.yml")
        data.update(inventory_hostname="db01", _disk_now=100000, _disk_hist={"/data": [[1, 0]]},
                    _disk_lvm=dict(pools=[]), _disk=dict(stdout_lines=[
                        "S xfs 100 100 0 100% /data", "B /data TempDB", "I xfs 100 1 99 1% /data",
                        "S xfs 100 100 0 100% /proc/quorum"]))
        def run():
            for task in tasks("roles/check_disk/tasks/main.yml"):
                for k, expr in task.get("ansible.builtin.set_fact", {}).items():
                    if k in ("_disk_rows", "_disk_findings"):
                        data[k] = render(expr, data)
            return [x["id"] for x in data["_disk_findings"]]
        self.assertEqual(run(), [])
        self.assertEqual(len(data["_disk_rows"]), 1)
        data["site_findings"] = data["_disk_findings"]
        plan = next(t["ansible.builtin.set_fact"]["_disk_full_mounts"] for t in tasks("playbooks/disk_report.yml")[-1]["tasks"]
                    if "_disk_full_mounts" in t.get("ansible.builtin.set_fact", {}))
        self.assertEqual(render(plan, data), [])
        data["_disk"]["stdout_lines"][0] = "S xfs 100 94 6 94% /data"
        self.assertEqual(run(), [])
        data["_disk"]["stdout_lines"][2] = "I xfs 100 99 1 99% /data"
        data["_disk_lvm"]["pools"] = [dict(vg="vg", lv="pool", kind="thin pool", invalid=False, data=100, meta=1)]
        self.assertCountEqual(run(), ["disk-inodes:/data", "disk-lvm:vg/pool:data"])
        inv = dict(filesystems=data["_disk_rows"], lvm=data["_disk_lvm"])
        secs = disk.disk_report_sections([dict(check_disk_inventory=inv, inventory_hostname="db01")])
        self.assertEqual(self.purpose(secs)[0][1], "/data")
        self.assertEqual(secs[0]["cell_status"][0][4:9], ["", "", "", "", "critical"])
        data["check_disk_overrides"] = {"/data": {"warn": 80}}
        self.assertIn("disk:/data", run())
        self.assertIn("disk-forecast:/data", run())

    def test_disk_report_and_cleanup(self):
        host = dict(inventory_hostname="db01", check_disk_inventory=dict(filesystems=[dict(mount="/tempdb", pct=100)]),
                    disk_tmp_plan=[dict(mount="/tempdb", path="/tempdb/tmp", files=2)])
        secs = disk.disk_report_sections([host], show_all=True)
        self.assertEqual(self.purpose(secs)[0][3], "100%")
        self.assertEqual(secs[0]["rows"], [])
        self.assertEqual(len(secs), 2)
        self.assertEqual(disk.disk_report_sections([dict(host, **OFF)])[0]["status"], "critical")

    def test_both_solarwinds_views_and_live_health(self):
        read = dict(ok=True, volumes=True, hosts=[dict(host="db01", node=dict(node_id=1, status="Up"),
                                                      volumes=[dict(caption=CAPTION, used_pct=100)])])
        result = sw.swr_health(read, {})
        self.assertEqual(self.purpose(result["web_sections"])[0][:4], ["db01", "T:", "TempDB", "100%"])
        self.purpose(sw.swr_troubleshoot(read)["web_sections"])
        self.assertEqual(result["web_sections"][0]["rows"][0][5], "-")
        self.assertEqual(sv.swr_server_view(read)["servers"][0]["findings"], [])
        self.assertEqual(sv.swr_server_view(read, {}, OFF)["servers"][0]["findings"][0]["kind"], "swr_vol")
        snap = sample_swis(vol_pct=100)
        snap["volumes"][0]["caption"] = CAPTION
        live = wh.build_health_model(snap, {}, None, {}, {}, wh.HealthTracker(), NOW)
        self.assertEqual(live["counts"]["full"], 0)
        self.assertEqual(live["full_on_purpose"][0][1:3], ["T:", "TempDB"])
        snap["volumes"][0]["caption"] = CAPTION.replace("T:", "C:")
        live = wh.build_health_model(snap, {}, None, {}, {}, wh.HealthTracker(), NOW)
        self.assertEqual(live["counts"]["full"], 1)

    def test_vi_storage_keeps_its_own_alerts(self):
        from test_portal_vinetapp_153 import make_rich_fixture, ops_model, NOW as vi_now
        view, _, nal = make_rich_fixture()
        volume = view["sources"]["ontap:na-sitea-01"]["snap"]["volumes"][2]
        volume.update(name="TempDB", size=100, used=99)
        store = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]["datastores"][0]
        store.update(name="Quorum", free=0)
        doc = ops_model.build_ops_model(view, nal_shown=nal, now=vi_now)
        for group, name in [(doc["netapp"]["volumes"], "TempDB"), (doc["datastores"], "Quorum")]:
            self.assertEqual(next(d["sev"] for d in group if d["name"] == name), "crit")

    def test_vm_saved_labels_and_next_fullest(self):
        labels = vm.saved_disk_labels({"db01": dict(win_facts=dict(disk=dict(volumes=[dict(drive="T:", label="TempDB")])))},
                                      dict(hosts=[dict(host="db02", node={"node_id": 1}, volumes=[dict(caption=CAPTION)])]))
        guest = dict(name="db01", disks=[dict(path="T:\\", capacity_gb=100, free_gb=0)])
        for name in ("db01", "DB02"):
            sized = vm.vm_rightsize([dict(guest, name=name)], dict(disk_labels=labels))
            doc = vm.vm_rightsize_doc({}, sized)
            self.assertEqual(self.purpose(doc["sections"])[0][2], "TempDB")
            self.assertEqual(vm.vm_rightsize_xlsx(sized)[1]["rows"][0][-2:], ["TempDB", "TempDB"])
            self.assertIsNone(sized[0]["size"]["disk"])
            self.assertNotIn("Disks nearly full", [x["label"] for x in doc["summary"]])
        self.assertTrue(vm.rightsize(dict(guest, name="db03"), dict(disk_labels=labels))["disk"]["full"])
        self.assertTrue(vm.rightsize(guest)["disk"]["full"])
        guest["disks"].append(dict(path="D:", capacity_gb=100, free_gb=4))
        self.assertEqual(vm.rightsize(guest, {sd.SETTING: [RULE]})["disk"]["path"], "D:")

    def test_saved_portal_finding_and_host_sheet(self):
        f = dict(id="disk:/tempdb", title="100% full", severity="critical", buttons=[
            dict(action="clean", url="/?target=db01&report_job=1&finding_id=disk_full:db01:/tempdb")])
        server = dict(host="db01", status="critical", worst=f["title"], findings=[f])
        entry, = finding_filters.health_entries(f, "db01", "linux")
        self.assertTrue(disk.purpose_finding(entry))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "health.json"
            path.write_text(json.dumps(dict(job=1, report=dict(sections=[dict(server_view=True, servers=[server])]))))
            report = dict(name="Health", path=str(path), href="/", job="1", when=1, due=None, worse=False)
            action = dict(kinds=["disk_full"], name="clean", title="Clean up", aap={"name": "Clean up"})
            readers = {"reports": lambda: [report]}
            answer, hosts, sources = to_fix.snapshot("/", "", {"clean": action}, {}, readers, 2)
            self.assertEqual(answer["n"], 0)
            self.assertTrue(all(s["ok"] for s in answer["sources"]))
            self.assertEqual(host_sheet.find("db", [{"name": "db01"}], [], [], [], hosts, "/")["hosts"][0]["open"], 0)
            self.assertEqual(host_sheet.sheet({"name": "db01", "os": "Linux"}, "/", sources, {}, [])["cards"][0]["sev"], "ok")
            self.assertEqual(to_fix.snapshot("/", "", {"clean": action}, {}, readers, 2, OFF)[0]["n"], 1)

    def test_single_closed_section_in_each_web_look(self):
        from test_report_rules import _render, sf
        rows = [["db01", "T:", "TempDB", "100%", "SQL workspace"]]
        extras = sd.combine(sd.sections(rows), rows)
        doc = sf.findings_report({"db01": []}, "Disk", checks=["disk"], extra=extras)
        for look in ("atlas", "brief", "ops"):
            html = _render("report_" + look + ".html.j2", doc)
            self.assertEqual(html.count("<h2>Full on purpose (1)</h2>"), 1)
            part = html.split("<h2>Full on purpose (1)")[0].rsplit("<details", 1)[1]
            self.assertNotIn(" open", part.split(">")[0])
            self.assertNotIn('class="count"', part)
            self.assertIn("SQL workspace", html)

    def test_vi_storage_remains_checked(self):
        from test_portal_vinetapp_153 import make_rich_fixture, ops_model
        view, _, nal = make_rich_fixture()
        volume = view["sources"]["ontap:na-sitea-01"]["snap"]["volumes"][2]
        volume.update(name="TempDB", size=100, used=99)
        doc = ops_model.build_ops_model(view, nal_shown=nal, opts={sd.SETTING: [{"host": ".*"}]}, now=NOW)
        row = next(v for v in doc["netapp"]["volumes"] if v["name"] == "TempDB")
        self.assertEqual(row["sev"], "crit")

    def test_service_drives(self):
        drive = dict(drive="T:", free_pct=0, label="TempDB")
        dc = dict(name="dc01", domain="corp.example.mil", disks=[drive])
        report = ad.ad_report([dict(host="dc01", reachable=True, data=dc)], [])
        self.assertFalse(any(f["area"] == "disk" for f in report["problems"]))
        self.purpose(report["report"]["sections"])
        from test_servicenow_mid import mid as agent
        hosts = [dict(host="db01", mids=[dict(agent(), disk=drive)])]
        self.assertFalse(any(f["id"].endswith(":disk") for f in mid.sn_mid_host_findings(hosts)))
        self.assertTrue(any(f["id"].endswith(":disk") for f in mid.sn_mid_host_findings(hosts, OFF)))
        self.purpose(mid.sn_mid_purpose(hosts))
        raw = dict(host="db01", graphroot="/data", df="B /data TempDB\n@@ /data\n/dev/sda 100 100 0 100% /data")
        profile = console.collect(raw)
        self.assertFalse(profile["disks"])
        self.purpose(disk.disk_sections([], [dict(site_console=profile)]))

    def test_unrelated_findings_and_overrides_survive(self):
        original = dict(host="db01", status="critical", findings=[
            dict(id="disk:/tempdb", severity="critical"), dict(id="disk-inodes:/tempdb", severity="warning", title="inodes")])
        filtered = to_fix.filtered_server(original, sd.Policy())
        self.assertEqual((filtered["status"], filtered["worst"]), ("warning", "inodes"))
        self.assertEqual(to_fix.filtered_server(original, sd.Policy({"check_disk_overrides": {"/tempdb": {}}})), original)
        self.assertFalse(disk.purpose_finding(dict(host="db01", kind="disk_full", data=dict(mount="/tempdb", disk_override=True))))

    def test_other_filesystem_checks(self):
        self.assertEqual(len(disk.df_purpose(["NETUSE 100 /witness server", "SPACE 100 /quorum", "SPACE 100 /"], "db01")), 2)
        self.assertEqual(disk.df_purpose(["B /data TempDB", "SPACE 100 /data"], "db01")[0][2], "TempDB")
        rows = aap._df_rows("B /sql TempDB\n### /sql\n/dev/sda 100 100 0 100% /sql", "disk", 85, 95, {"cfg": {"host": "db01"}})
        self.assertEqual(sum(aap.counts(rows).values()), 0)
        self.purpose(aap.email_sections(rows, ["os"]))
        db = dict(host="db01", disk=[dict(mount="/tempdb", used_pct=100)],
                  db=dict(datadir_fs=dict(mount="/tempdb", free_b=0, used_pct=100), history=dict(per_day_bytes=1)))
        self.assertEqual(sn.sn_db_findings([db]), [])
        self.purpose(sn.sn_node_sections([], hosts=[dict(host="db01", reached=True, result=db)]))


if __name__ == "__main__":
    unittest.main()
