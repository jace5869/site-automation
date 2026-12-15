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
        mounts.append(dict(target="/" + name, source=path, fstype=fs, size=10 * G, used=9 * G))
    mounts.extend([dict(target="/boot", source="/dev/sda1", fstype="ext4"),
                   dict(target="/share", source="app01:/share", fstype="nfs")])
    return {"lsblk": dict(blockdevices=disks), "findmnt": dict(filesystems=mounts),
            "pvs": dict(report=[dict(pv=pvs)]), "vgs": dict(report=[dict(vg=groups)]), "lvs": dict(report=[dict(lv=lvs)])}


class Fake:
    def __init__(self):
        self.data, self.commands, self.check_mode = outputs(), [], False
        self.params = dict(phase="check", mount="/var", amount="0", workflow="54", host=HOST, room="", approved=[])

    def get_bin_path(self, tool):
        return "/usr/bin/" + tool

    def run_command(self, cmd, **kw):
        if cmd[0] in self.data:
            return 0, json.dumps(self.data[cmd[0]]), ""
        self.commands.append(cmd)
        if cmd[0] == "pvresize":
            self.data["vgs"]["report"][0]["vg"][0]["vg_free"] = 23 * G
        return 0, "ok", ""


class Layout(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.result = lvm.run(self.fake)
        self.layout = self.result["layout"]
        self.fake.params.update(phase="grow", approved=self.result["binding"], room=self.result["binding"][-1])

    def test_room_and_reasons(self):
        root, data, log = self.layout["vgs"]
        self.assertEqual(root["can_grow_bytes"], 23 * G)
        self.assertEqual(root["pvs"][0]["part_no"], 2)
        self.assertEqual(log["can_grow_bytes"], 0)  # sda1 is not last
        self.assertEqual(data["can_grow_bytes"], 10 * G)
        self.assertEqual({v["mount"]: v["reason"] for v in self.layout["lvs"] if not v["offered"]},
                         {"/boot": "Boot filesystem", "/share": "Not on LVM", "swap": "Swap cannot grow online",
                          "/legacy": "Only xfs and ext4 can grow here", "/log": "Nothing to gain"})

    def test_last_partition_only_and_gpt(self):
        disk = self.fake.data["lsblk"]["blockdevices"][0]
        disk.update(pttype="gpt", **{"log-sec": 512})
        disk["children"].reverse()
        self.fake.params.update(phase="check", room="")
        data = lvm.run(self.fake)["layout"]
        self.assertEqual(data["vgs"][0]["can_grow_bytes"], 23 * G - 4194304)
        self.assertEqual(data["vgs"][2]["pvs"][0]["part_no"], 1)
        self.assertEqual(data["vgs"][2]["can_grow_bytes"], 0)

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
                                        ("/home", "3", ["lvextend", "df"]), ("/var", "23", ["growpart", "pvresize", "lvextend", "df"])):
            commands = lvm.plan(self.layout, mount, amount, "")[2]
            self.assertEqual([cmd[0] for cmd in commands], expected)
            if amount != "0":
                self.assertEqual(commands[-2][2:4], ["-L", "+" + amount + "G"])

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
