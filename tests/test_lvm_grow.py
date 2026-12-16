"""Workflow 54 with fake Linux command output. No block devices are opened."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "roles/lvm_grow/library"))
import site_lvm_grow as lvm  # noqa: E402

G = lvm.GIB
HOST = "app01.corp.example.mil"


def outputs():
    parts = [dict(name="sda1", type="part", start=2048, size=G - 1048576),
             dict(name="sda2", type="part", start=G // 512, size=43 * G)]
    disks = [dict(name="sda", type="disk", size=64 * G, children=parts),
             dict(name="sdb", type="disk", size=40 * G), dict(name="dm-9", type="lvm", fstype="swap", size=G)]
    groups = [dict(vg_name=name, vg_free=free * G, vg_extent_size=4194304)
              for name, free in (("rootvg", 3), ("datavg", 0), ("logvg", 0))]
    pvs = [dict(pv_name="/dev/" + dev, vg_name=vg, pv_size=size * G, pe_start=0, pv_uuid=dev)
           for dev, vg, size in (("sda1", "logvg", 1), ("sda2", "rootvg", 43), ("sdb", "datavg", 30))]
    lvs, mounts = [], []
    for name, vg, fs in (("var", "rootvg", "xfs"), ("home", "rootvg", "ext4"), ("log", "logvg", "xfs"),
                         ("data", "datavg", "ext4"), ("legacy", "rootvg", "ext3")):
        path = "/dev/" + vg + "/" + name
        lvs.append(dict(lv_name=name, vg_name=vg, lv_path=path, lv_size=10 * G, lv_uuid=name, lv_attr="-wi-ao----"))
        mounts.append(dict(target="/" + name, source=path, fstype=fs, uuid="fs-" + name, size=10 * G, used=9 * G))
    mounts.extend([dict(target="/boot", source="/dev/sda1", fstype="ext4"),
                   dict(target="/share", source="app01:/share", fstype="nfs")])
    return {"lsblk": dict(blockdevices=disks), "findmnt": dict(filesystems=mounts),
            "pvs": dict(report=[dict(pv=pvs)]), "vgs": dict(report=[dict(vg=groups)]), "lvs": dict(report=[dict(lv=lvs)])}


class Fake:
    def __init__(self):
        self.data, self.commands, self.check_mode = outputs(), [], False
        self.tables = {"/dev/sda": "dos"}   # blkid -p PTTYPE; rc 2 = no partition table
        self.missing, self.stdin = set(), []
        self.params = dict(phase="check", mount="/var", amount="0", workflow="54", host=HOST, room="", approved=[])

    def get_bin_path(self, tool):
        return None if tool in self.missing else "/usr/bin/" + tool

    def run_command(self, cmd, **kw):
        if cmd[0] == "findmnt" and "--target" in cmd:
            rows = [m for m in self.data["findmnt"]["filesystems"] if m["target"] == cmd[-1]]
            return 0, json.dumps(dict(filesystems=rows[-1:])), ""
        if cmd[0] in self.data:
            return 0, json.dumps(self.data[cmd[0]]), ""
        if cmd[0] == "blkid":
            return (0, self.tables[cmd[-1]] + "\n", "") if cmd[-1] in self.tables else (2, "", "")
        self.commands.append(cmd)
        if cmd[0] == "sfdisk" and "--dump" in cmd:
            return 0, "".join("/dev/%s : start=%12d, size=%12d, type=8e\n" % (p["name"], p["start"], p["size"] // 512)
                              for p in self.data["lsblk"]["blockdevices"][0]["children"]), ""
        if cmd[0] == "sfdisk":
            self.stdin.append(kw.get("data"))
            start, size = map(int, kw["data"].split(","))
            part = self.data["lsblk"]["blockdevices"][0]["children"][int(cmd[cmd.index("-N") + 1]) - 1]
            assert start == part["start"]
            part["size"] = size * 512
        groups = {g["vg_name"]: g for g in self.data["vgs"]["report"][0]["vg"]}
        if cmd[0] == "growpart":
            # like growpart: up to the disk end, the backup GPT kept
            reserve = 33 * 512                                   # growpart pads 33 sectors on GPT and MBR
            self.data["lsblk"]["blockdevices"][0]["children"][1]["size"] = 63 * G - reserve
        if cmd[0] == "pvresize":
            pv = next(row for row in self.data["pvs"]["report"][0]["pv"] if row["pv_name"] == cmd[1])
            nodes = lvm.walk(self.data["lsblk"]["blockdevices"])
            capacity = next(n["size"] for n in nodes if "/dev/" + n["name"] == cmd[1])
            extent = groups[pv["vg_name"]]["vg_extent_size"]
            capacity = pv["pv_size"] + (capacity - pv["pe_start"] - pv["pv_size"]) // extent * extent   # whole extents
            groups[pv["vg_name"]]["vg_free"] += capacity - pv["pv_size"]
            pv["pv_size"] = capacity
        if cmd[0] == "lvextend":
            lv = next(row for row in self.data["lvs"]["report"][0]["lv"] if row["lv_path"] == cmd[-1])
            vg = groups[lv["vg_name"]]
            gain = vg["vg_free"] if cmd[3] == "+100%FREE" else int(cmd[3]) * vg["vg_extent_size"]
            lv["lv_size"] += gain
            vg["vg_free"] -= gain
        return 0, "ok", ""


class Layout(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.result = lvm.run(self.fake)
        self.layout = self.result["layout"]
        self.fake.params.update(phase="grow", approved=self.result["binding"], room=self.result["binding"][-1])

    def test_room_and_reasons(self):
        root, data, log = self.layout["vgs"]
        self.assertEqual(root["can_grow_bytes"], 23 * G - 4194304)   # growpart stops 33 sectors short, MBR too
        self.assertEqual(root["pvs"][0]["part_no"], 2)
        self.assertEqual(log["can_grow_bytes"], 0)  # sda1 is not last
        self.assertEqual(data["can_grow_bytes"], 10 * G)
        self.assertEqual({v["mount"]: v["reason"] for v in self.layout["lvs"] if not v["offered"]},
                         {"/boot": "Boot filesystem", "/share": "Not on LVM", "swap": "Swap cannot grow online",
                          "/legacy": "Only xfs and ext4 can grow here", "/log": "Nothing to gain"})

    def test_last_partition_only_and_gpt(self):
        disk = self.fake.data["lsblk"]["blockdevices"][0]
        disk["log-sec"] = 512
        self.fake.tables["/dev/sda"] = "gpt"
        disk["children"].reverse()
        self.fake.params.update(phase="check", room="")
        data = lvm.run(self.fake)["layout"]
        self.assertEqual(data["vgs"][0]["can_grow_bytes"], 23 * G - 4194304)
        self.assertEqual(data["vgs"][2]["pvs"][0]["part_no"], 1)
        self.assertEqual(data["vgs"][2]["can_grow_bytes"], 0)

    def test_lsblk_without_start_column(self):
        # 1.179.1 field: RHEL 8/9 lsblk has no START column ("unknown column: START,...") - starts come from sysfs
        want = lvm.layout(lambda tool, *args: self.fake.data[tool])
        argv = []
        for part in self.fake.data["lsblk"]["blockdevices"][0]["children"]:
            del part["start"]
        starts = {"sda1": 2048, "sda2": G // 512}
        got = lvm.layout(lambda tool, *args: argv.append((tool,) + args) or self.fake.data[tool], start=starts.__getitem__)
        self.assertEqual(got, want)
        self.assertNotIn("START", ",".join(next(a for a in argv if a[0] == "lsblk")).split(","))

        def unreadable(name):
            raise OSError(2, "No such file")
        for part in self.fake.data["lsblk"]["blockdevices"][0]["children"]:
            part.pop("start", None)
        with self.assertRaises(ValueError) as ctx:
            lvm.layout(lambda tool, *args: self.fake.data[tool], start=unreadable)
        self.assertIn("SA-LVM-05", str(ctx.exception))

    def test_rhel8_lsblk_without_pttype_column(self):
        # 1.179.2 field: RHEL 8 lsblk (util-linux 2.32) has no PTTYPE column ("unknown column: PTTYPE,LOG-SEC") - blkid reads it
        self.fake.data["lsblk"]["blockdevices"].append(dict(name="sdc", type="disk", size=G))
        self.fake.params.update(phase="check", room="")
        argv = []
        run = self.fake.run_command
        self.fake.run_command = lambda cmd, **kw: argv.append(cmd) or run(cmd, **kw)
        data = lvm.run(self.fake)["layout"]
        lsblk = next(a for a in argv if a[0] == "lsblk")
        self.assertNotIn("PTTYPE", lsblk[lsblk.index("-o") + 1].split(","))
        self.assertIn(["blkid", "-p", "-o", "value", "-s", "PTTYPE", "/dev/sda"], argv)
        self.assertNotIn(["blkid", "-p", "-o", "value", "-s", "PTTYPE", "/dev/sdc"], argv)   # no PV on it: never asked
        self.assertEqual(data["vgs"][1]["can_grow_bytes"], 10 * G)   # sdb: no table (blkid rc 2) = whole-disk PV
        self.fake.run_command = lambda cmd, **kw: (4, "", "blkid: error: /dev/sda: Permission denied") if cmd[0] == "blkid" else run(cmd, **kw)
        with self.assertRaises(ValueError) as ctx:
            lvm.run(self.fake)
        self.assertIn("SA-LVM-05: blkid failed", str(ctx.exception))

    def test_grow_template_never_alone(self):
        # 1.179.1 field: "Linux - grow volume" got the portal label - the grow playbook is never a label or a card alone
        root = Path(__file__).resolve().parents[1]
        for rel in ("plugins/module_utils/site_aap_workflows.py", "roles/site_portal_stack/files/site_portal.py"):
            src = (root / rel).read_text()
            block = src[src.index("NEVER_ALONE = (" if "module_utils" in rel else "LOCAL_ONLY_PLAYBOOKS = "):][:400]
            self.assertIn('"playbooks/lvm_grow.yml"', block, rel)

    def test_missing_tool_stops_before_writes(self):
        self.fake.get_bin_path = lambda tool: None if tool == "lvextend" else tool
        with self.assertRaisesRegex(ValueError, "SA-LVM-05"):
            lvm.run(self.fake)
        self.assertFalse(self.fake.commands)

    def test_plan_and_bounds(self):
        for mount, amount, code in [("/var", x, 4) for x in ("-1", "1.5", "24", "", "01")] + [("/boot", "0", 2), ("/gone", "1", 2)]:
            with self.assertRaisesRegex(ValueError, "SA-LVM-%02d" % code):
                lvm.plan(self.layout, mount, amount, "")
        for mount, amount, expected in (("/data", "0", ["pvresize", "lvextend", "df"]),
                                        ("/home", "3", ["lvextend", "df"]), ("/var", "22", ["growpart", "pvresize", "lvextend", "df"])):
            commands = lvm.plan(self.layout, mount, amount, "")[2]
            self.assertEqual([cmd[0] for cmd in commands], expected)
            if amount != "0":
                self.assertEqual(commands[-2][2:4], ["-l", "+%d" % (int(amount) * 256)])

    def test_read_only_preview_apply_and_replay(self):
        self.fake.check_mode = True
        self.assertTrue(lvm.run(self.fake)["changed"])
        self.assertFalse(self.fake.commands)
        self.fake.check_mode = False
        lvm.run(self.fake)
        self.assertEqual(self.fake.commands, [["growpart", "/dev/sda", "2"], ["pvresize", "/dev/sda2"],
                                             ["lvextend", "-r", "-l", "+100%FREE", "/dev/rootvg/var"], ["df", "-h", "--", "/var"]])
        with self.assertRaisesRegex(ValueError, "SA-LVM-03"):
            lvm.run(self.fake)
        self.assertEqual(len(self.fake.commands), 4)

    def test_gpt_grow_via_blkid(self):
        # 1.179.2: the reread before lvextend asks blkid too - the same table type, so the same room
        self.fake.tables["/dev/sda"] = "gpt"
        self.fake.data["lsblk"]["blockdevices"][0]["log-sec"] = 512
        self.approve("/var", "0")
        lvm.run(self.fake)
        self.assertEqual([c[0] for c in self.fake.commands], ["growpart", "pvresize", "lvextend", "df"])

    def test_no_growpart_util_linux_does_it(self):
        # 1.179.3 field: "SA-LVM-05: growpart unavailable" - without cloud-utils-growpart, sfdisk -N + partx do what it does
        self.fake.missing.add("growpart")
        result = lvm.run(self.fake)
        self.assertEqual([c[:3] for c in self.fake.commands],
                         [["sfdisk", "--unit", "S"], ["sfdisk", "--no-reread", "--force"], ["partx", "--update", "--nr"],
                          ["pvresize", "/dev/sda2"], ["lvextend", "-r", "-l"], ["df", "-h", "--"]])
        self.assertEqual(self.fake.commands[1], ["sfdisk", "--no-reread", "--force", "-N", "2", "/dev/sda"])
        # the same end growpart picks: 33 sectors before the disk end
        self.assertEqual(self.fake.stdin, ["%d,%d\n" % (G // 512, (64 * G - 33 * 512) // 512 - G // 512)])
        self.assertEqual(result["output"], "ok")                  # df's output, the last command
        self.fake.__init__()
        self.fake.missing.update({"growpart", "partx"})
        self.approve("/var", "0")
        with self.assertRaisesRegex(ValueError, "SA-LVM-05: growpart unavailable - install cloud-utils-growpart"):
            lvm.run(self.fake)
        self.assertEqual(self.fake.commands, [])

    def test_fallback_never_shrinks_and_mbr_logical(self):
        # 1.179.3 gate: a table on disk larger than the kernel said stops before sfdisk writes; logical MBR parts never grow
        self.fake.missing.add("growpart")
        run = self.fake.run_command
        self.fake.run_command = lambda cmd, **kw: ((0, "/dev/sda2 : start=%12d, size=%12d, type=8e\n" % (G // 512, 63 * G // 512), "")
                                                   if cmd[:2] == ["sfdisk", "--unit"] else run(cmd, **kw))
        with self.assertRaisesRegex(ValueError, "SA-LVM-05: Partition 2 of /dev/sda is already"):
            lvm.run(self.fake)
        self.assertFalse([c for c in self.fake.commands if c[:2] == ["sfdisk", "--no-reread"]])
        self.fake.__init__()
        self.fake.data["lsblk"]["blockdevices"][0]["children"][1]["name"] = "sda5"
        self.fake.data["pvs"]["report"][0]["pv"][1]["pv_name"] = "/dev/sda5"
        self.fake.params.update(phase="check", room="")
        self.assertEqual(lvm.run(self.fake)["layout"]["vgs"][0]["can_grow_bytes"], 3 * G)   # free space only

    def approve(self, mount, amount):
        self.fake.params.update(phase="check", mount=mount, amount=amount, room="")
        result = lvm.run(self.fake)
        self.fake.params.update(phase="grow", approved=result["binding"], room=result["binding"][-1])
        return result

    def test_free_space_replay(self):
        self.approve("/home", "3")
        lvm.run(self.fake)
        self.assertEqual(self.fake.data["lvs"]["report"][0]["lv"][1]["lv_size"], 13 * G)
        # Replenish the free space so only the LV size invalidates the plan.
        self.fake.data["vgs"]["report"][0]["vg"][0]["vg_free"] = 3 * G
        with self.assertRaisesRegex(ValueError, "SA-LVM-03"):
            lvm.run(self.fake)
        self.assertEqual([cmd[0] for cmd in self.fake.commands], ["lvextend", "df"])

    def test_hidden_mount(self):
        self.fake.data["findmnt"]["filesystems"].append(dict(target="/var", source="tmpfs", fstype="tmpfs"))
        layout = lvm.layout(lambda tool, *args: self.fake.data[tool])
        self.assertFalse(any(v["offered"] for v in layout["lvs"] if v["mount"] == "/var"))
        with self.assertRaisesRegex(ValueError, "SA-LVM-0[23]"):
            lvm.run(self.fake)
        self.assertFalse(self.fake.commands)

    def test_hidden_before_free_space_extend(self):
        self.approve("/home", "3")
        run = self.fake.run_command
        reads = []

        def hide(cmd, **kw):
            if "--target" in cmd:
                reads.append(cmd)
                if len(reads) == 2:
                    return 0, json.dumps(dict(filesystems=[dict(target="/", source="tmpfs", fstype="tmpfs")])), ""
            return run(cmd, **kw)

        self.fake.run_command = hide
        with self.assertRaisesRegex(ValueError, "SA-LVM-02"):
            lvm.run(self.fake)
        self.assertFalse(self.fake.commands)

    def test_replaced_lv_during_growpart(self):
        run = self.fake.run_command

        def rename(cmd, **kw):
            if cmd[0] == "growpart":
                var, home = self.fake.data["lvs"]["report"][0]["lv"][:2]
                for key in ("lv_name", "lv_path"):
                    var[key], home[key] = home[key], var[key]
            return run(cmd, **kw)

        self.fake.run_command = rename
        with self.assertRaisesRegex(ValueError, "SA-LVM-03"):
            lvm.run(self.fake)
        self.assertEqual([cmd[0] for cmd in self.fake.commands], ["growpart", "pvresize"])

    def test_filesystem_binding(self):
        self.approve("/home", "3")
        home = self.fake.data["findmnt"]["filesystems"][1]
        for key, value in (("uuid", "new"), ("size", 8 * G)):
            old = home[key]
            home[key] = value
            with self.assertRaisesRegex(ValueError, "SA-LVM-03"):
                lvm.run(self.fake)
            home[key] = old
        self.assertFalse(self.fake.commands)

    def test_resume_after_growpart(self):
        self.fake.data["lsblk"]["blockdevices"][0]["children"][1]["size"] = 63 * G
        self.fake.data["vgs"]["report"][0]["vg"][0]["vg_free"] = 0
        result = self.approve("/var", "0")
        self.assertIn("+20.000 GiB", result["summary"]["title"])
        lvm.run(self.fake)
        self.assertEqual([cmd[0] for cmd in self.fake.commands], ["pvresize", "lvextend", "df"])

    def test_whole_extents(self):
        self.fake.data["vgs"]["report"][0]["vg"][0].update(vg_free=4 * G, vg_extent_size=2 * G)
        with self.assertRaisesRegex(ValueError, "SA-LVM-04"):
            self.approve("/home", "1")
        result = self.approve("/home", "3")
        self.assertIn("+2.000 GiB", result["summary"]["title"])
        lvm.run(self.fake)
        self.assertEqual(self.fake.commands[0], ["lvextend", "-r", "-l", "+1", "/dev/rootvg/home"])

    def test_freshness_and_workflow(self):
        self.fake.data["lsblk"]["blockdevices"][0]["size"] += G
        with self.assertRaisesRegex(ValueError, "SA-LVM-03"):
            lvm.run(self.fake)
        self.fake.params["workflow"] = "55"
        with self.assertRaisesRegex(ValueError, "SA-LVM-01"):
            lvm.run(self.fake)
        self.assertFalse(self.fake.commands)


if __name__ == "__main__":
    unittest.main()
