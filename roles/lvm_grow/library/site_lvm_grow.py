#!/usr/bin/python
"""Read the device tree on the host. Only execute a plan bound to this workflow."""
from collections import Counter
import fcntl
import hashlib
import json
import os
import re
import shlex

from ansible.module_utils.basic import AnsibleModule

GIB = 1024 ** 3
MBR_MAX = 2 ** 32 - 1
PACKAGES = {"growpart": "cloud-utils-growpart", "pvresize": "lvm2", "lvextend": "lvm2", "xfs_growfs": "xfsprogs",
            "resize2fs": "e2fsprogs", "df": "coreutils"}


def stop(number, message):
    code = "SA-LVM-%02d" % number
    raise ValueError("%s: %s. See LVM_GROW.md#%s" % (code, message, code.lower()))


def walk(rows):
    for row in rows:
        yield row
        yield from walk(row.get("children", []))


def sys_start(name):
    # 1.179.1: lsblk before util-linux 2.38 (RHEL 8/9) has no START column; the kernel has the start on every release
    with open("/sys/class/block/%s/start" % name) as fh:
        return int(fh.read().strip())


def layout(read, selected="", start=sys_start, table=None):
    def report(tool, columns):
        data = read(tool, "--reportformat", "json", "--units", "b", "--nosuffix", "-o", columns)
        return data["report"][0][tool[:-1]]

    # 1.179.2: lsblk before util-linux 2.33 (RHEL 8) has no PTTYPE column - blkid reads the partition table type
    disks = read("lsblk", "-J", "-b", "-o", "NAME,TYPE,SIZE,FSTYPE,LOG-SEC")["blockdevices"]
    pvs = report("pvs", "pv_name,vg_name,pv_size,pe_start,pv_uuid")
    vgs = report("vgs", "vg_name,vg_free,vg_extent_size")
    lvs = report("lvs", "vg_name,lv_name,lv_path,lv_size,lv_uuid,lv_attr")
    columns = "TARGET,SOURCE,FSTYPE,UUID,SIZE,USED"
    mounts = read("findmnt", "-J", "-b", "-o", columns)["filesystems"]
    targets = Counter(m["target"] for m in walk(mounts))
    if selected:
        # A mount over a parent directory can hide even a unique target.
        visible = read("findmnt", "-J", "-b", "-o", columns, "--first-only", "--target", selected)["filesystems"]
        if len(visible) != 1 or visible[0]["target"] != selected:
            stop(2, "Mount missing or hidden - check the host again")
    groups = {}
    for row in vgs:
        name, free, extent = row["vg_name"], int(row["vg_free"]), int(row["vg_extent_size"])
        if name in groups or extent <= 0 or free < 0:
            stop(6, "Invalid or duplicate volume group - check vgs")
        groups[name] = dict(name=name, pvs=[], free_bytes=free, can_grow_bytes=free, extent=extent)
    devices, tables = {}, {}
    growpart = set()
    for disk in disks:
        if disk["type"] != "disk":
            continue
        parts = [p for p in disk.get("children", []) if p["type"] == "part"]
        for part in parts:
            if part.get("start") is None:
                try:
                    part["start"] = start(part["name"])
                except (OSError, ValueError):
                    stop(5, "Start of /dev/%s unreadable in /sys/class/block - check the disk and reread the layout" % part["name"])
        path = "/dev/" + disk["name"]
        if "pttype" not in disk:
            # only disks that hold a PV: an unrelated disk blkid cannot read never stops the check
            used = {path} | {"/dev/" + p["name"] for p in parts}
            disk["pttype"] = table(path) if table and used & {pv["pv_name"] for pv in pvs} else ""
        if not parts and not disk.get("pttype"):
            devices[path] = (path, None, int(disk["size"]))
        if not parts:
            continue
        last = max(parts, key=lambda p: int(p["start"]))
        # Linux partition starts are in 512-byte sectors. 1.179.3: end where growpart ends, on GPT and MBR alike - 33 sectors
        # before the disk end (the backup GPT), and an MBR partition no further than 2^32 - 1 sectors.
        sector = int(disk.get("log-sec") or 512)
        end = int(disk["size"]) - 33 * sector
        if disk.get("pttype") == "dos":
            end = min(end, MBR_MAX * sector)
        tables[path] = dict(sector=sector, end=end, starts={})
        for part in parts:
            number = re.fullmatch(re.escape(disk["name"]) + r"p?(\d+)", part["name"])
            if not number:
                continue
            tables[path]["starts"][int(number[1])] = int(part["start"])
            capacity = end - int(part["start"]) * 512
            dev = "/dev/" + part["name"]
            # an MBR logical partition (5+) sits inside its extended one: growpart cannot move that end either
            logical = disk.get("pttype") == "dos" and int(number[1]) > 4
            if part is last and not logical and capacity - int(part["size"]) >= 1024 ** 2:
                growpart.add(dev)
            else:
                # A previous growpart may have finished before pvresize ran.
                capacity = int(part["size"])
            devices[dev] = (path, int(number[1]), capacity)
    for pv in sorted(pvs, key=lambda p: p["pv_name"]):
        vg = groups.get(pv["vg_name"])
        if not vg:
            continue
        dev = pv["pv_name"]
        disk, part, capacity = devices.get(dev, (None, None, 0))
        extent = vg["extent"]
        gain = max(0, (capacity - int(pv["pe_start"]) - int(pv["pv_size"])) // extent * extent)
        vg["pvs"].append(dict(dev=dev, disk=disk, part_no=part, growpart=dev in growpart,
                              disk_grown_bytes=gain, uuid=pv["pv_uuid"]))
        vg["can_grow_bytes"] += gain

    by_device = {os.path.realpath(l["lv_path"]): l for l in lvs if l["lv_path"]}
    volumes = []
    for node in walk(disks):
        if node.get("fstype") == "swap":
            if not any(v["mount"] == "swap" for v in volumes):
                volumes.append(dict(mount="swap", vg="", lv="", fs="swap", size=int(node["size"]), used=0,
                                    offered=False, reason="Swap cannot grow online"))
    for m in walk(mounts):
        mount, fs, source = m["target"], m["fstype"], m["source"]
        if not source.startswith("/dev/") and fs not in ("nfs", "nfs4", "cifs"):
            continue
        if selected and mount == selected and any(m.get(k) != visible[0].get(k) for k in ("source", "fstype", "uuid", "size")):
            stop(3, "Mounted filesystem changed - start a new check")
        lv = by_device.get(os.path.realpath(source), {})
        vg = groups.get(lv.get("vg_name"), {})
        size, used = int(m.get("size") or 0), int(m.get("used") or 0)
        if mount == "/boot" or mount.startswith("/boot/"):
            reason = "Boot filesystem"
        elif not lv:
            reason = "Not on LVM"
        elif targets[mount] != 1:
            reason = "Ambiguous mount"
        elif fs not in ("xfs", "ext4"):
            reason = "Only xfs and ext4 can grow here"
        elif not lv.get("lv_uuid") or not m.get("uuid"):
            reason = "Missing LV or filesystem UUID"
        elif not lv["lv_attr"].startswith("-w") or not size:
            reason = "Needs a writable standard LV with a known size"
        elif not vg.get("can_grow_bytes"):
            reason = "Nothing to gain"
        else:
            reason = ""
        # Only usage and VG capacity may change during the resize.
        target = dict(mount=mount, vg=vg.get("name", ""), lv=lv.get("lv_name", ""), lv_uuid=lv.get("lv_uuid"),
                      lv_size=lv.get("lv_size"), fs=fs, fs_uuid=m.get("uuid"), size=size)
        room = hashlib.sha256(json.dumps([vg, target], sort_keys=True).encode()).hexdigest()
        volumes.append(dict(target, used=used, offered=not reason, reason=reason, room=room))
    return dict(vgs=list(groups.values()), lvs=volumes, disks=tables)


def plan(data, mount, amount, room):
    hits = [v for v in data["lvs"] if v["mount"] == mount]
    if len(hits) != 1:
        stop(2, "Mount missing or ambiguous - check the host again")
    lv = hits[0]
    if room and lv["room"] != room:
        stop(3, "Room or device changed - start a new check")
    if not lv["offered"]:
        stop(2, "Mount not offered - " + lv["reason"])
    vg = next(g for g in data["vgs"] if g["name"] == lv["vg"])
    if not re.fullmatch(r"0|[1-9][0-9]{0,9}", amount) or int(amount) * GIB > vg["can_grow_bytes"]:
        stop(4, "Size outside available space - choose Max or whole GiB in range")
    gain = int(amount) * GIB or vg["can_grow_bytes"]
    gain -= gain % vg["extent"]
    if not gain:
        stop(4, "Size below one physical extent - choose a larger size")
    commands = []
    available = vg["free_bytes"]
    if gain > available:
        for pv in vg["pvs"]:
            if pv["disk_grown_bytes"]:
                if pv["growpart"]:
                    commands.append(["growpart", pv["disk"], str(pv["part_no"])])
                commands.append(["pvresize", pv["dev"]])
                available += pv["disk_grown_bytes"]
                if available >= gain:
                    break
    size = ["-l", "+100%FREE"] if amount == "0" else ["-l", "+%d" % (gain // vg["extent"])]
    commands.append(["lvextend", "-r"] + size + ["/dev/%s/%s" % (lv["vg"], lv["lv"])])
    commands.append(["df", "-h", "--", mount])
    return lv, gain, commands


def run(module):
    p = module.params

    def execute(argv, data=None):
        rc, output, error = module.run_command(argv, data=data, binary_data=data is not None,
                                               environ_update={"LC_ALL": "C"}, expand_user_and_vars=False)
        if rc:
            stop(5, "%s failed - check its output and reread the layout (%s)" %
                 (argv[0], " ".join((error or output).split())[:100]))
        return output

    def read(*args):
        return json.loads(execute(list(args)))

    def table(path):
        rc, output, error = module.run_command(["blkid", "-p", "-o", "value", "-s", "PTTYPE", path],
                                               environ_update={"LC_ALL": "C"}, expand_user_and_vars=False)
        if rc == 2:                       # nothing found: no partition table
            return ""
        if rc:
            stop(5, "blkid failed - check its output and reread the layout (%s)" % " ".join((error or output).split())[:100])
        return output.strip()

    data = layout(read, p["mount"] if p["phase"] == "grow" else "", table=table)
    result = dict(changed=False, layout=data)
    if p["phase"] == "recheck" or (p["phase"] == "check" and not p["mount"] and not p["workflow"]):
        return result
    key = [p[k] for k in ("workflow", "host", "mount", "amount")]
    if p["phase"] == "grow" and (not p["workflow"] or not p["room"] or p["approved"] != key + [p["room"]]):
        stop(1, "Missing matching workflow plan - run workflow 54")
    lv, gain, commands = plan(data, p["mount"], p["amount"], p["room"])
    title = "%s %s/%s +%.3f GiB" % (lv["mount"], lv["vg"], lv["lv"], gain / GIB)
    lines = ["%.2f GiB (%d%% used) to about %.2f GiB (%d%% used)" %
             (lv["size"] / GIB, round(100 * lv["used"] / lv["size"]), (lv["size"] + gain) / GIB,
              round(100 * lv["used"] / (lv["size"] + gain)))]
    lines.extend(" ".join(map(shlex.quote, cmd)) for cmd in commands)
    preview = [round(100 * lv["used"] / size) for size in (lv["size"], lv["size"] + gain)]
    result.update(binding=key + [lv["room"]], summary=dict(title=title, lvm_usage=preview, items=[
        dict(host=p["host"], what=line, level="warning" if i == 0 else "info") for i, line in enumerate(lines)]))
    if p["phase"] == "grow":
        result["changed"] = True
        if not module.check_mode:
            builtin = not module.get_bin_path("growpart") and module.get_bin_path("sfdisk") and module.get_bin_path("partx")
            for tool in [cmd[0] for cmd in commands] + ["xfs_growfs" if lv["fs"] == "xfs" else "resize2fs"]:
                if tool == "growpart" and builtin:
                    continue
                if not module.get_bin_path(tool):
                    stop(5, "%s unavailable - install %s (dnf install %s)" % (tool, PACKAGES.get(tool, "the growth tools"),
                                                                        PACKAGES.get(tool, tool)))
            for cmd in commands:
                if cmd[0] == "lvextend":
                    current = layout(read, lv["mount"], table=table)
                    matches = [v for v in current["lvs"] if v.get("lv_uuid") == lv["lv_uuid"] and v["mount"] == lv["mount"]]
                    if len(matches) != 1 or not matches[0]["offered"] or any(
                            matches[0][k] != lv[k] for k in ("vg", "lv", "lv_size", "fs", "fs_uuid", "size")):
                        stop(3, "Mount or device changed - start a new check")
                    group = next(g for g in current["vgs"] if g["name"] == lv["vg"])
                    before = next(g for g in data["vgs"] if g["name"] == lv["vg"])
                    resized = {c[1] for c in commands if c[0] == "pvresize"}
                    expected = before["free_bytes"] + sum(pv["disk_grown_bytes"] for pv in before["pvs"] if pv["dev"] in resized)
                    if group["free_bytes"] != expected or group["extent"] != before["extent"]:
                        stop(3, "Resized space differs from the plan - check again before extending")
                if cmd[0] == "growpart" and builtin:
                    result["output"] = grow_partition(execute, data, cmd[1], int(cmd[2]))
                    continue
                result["output"] = execute(cmd)
    return result


def grow_partition(execute, data, disk, number):
    """growpart DISK N without growpart: what it does with util-linux alone (1.179.3, a host without cloud-utils-growpart).
    One partition's table entry moves its end (sfdisk -N, start and type kept), then the kernel learns the new size (partx)."""
    row = data["disks"][disk]
    sector, start = row["sector"], row["starts"][number] * 512 // row["sector"]
    size = row["end"] // sector - start
    before = execute(["sfdisk", "--unit", "S", "--dump", disk])
    line = next((ln for ln in before.splitlines() if re.match(r"\S+ : start=\s*%d," % start, ln)), "")
    old = re.search(r"\bsize=\s*(\d+)", line)
    if not line or not old:
        stop(5, "Partition %d of %s not found in sfdisk --dump - check the disk and reread the layout" % (number, disk))
    if size <= int(old[1]):
        # never shrink: the table on disk is not what the kernel reported
        stop(5, "Partition %d of %s is already %s sectors, the plan gives %d - reread the layout" % (number, disk, old[1], size))
    execute(["sfdisk", "--no-reread", "--force", "-N", str(number), disk], "%d,%d\n" % (start, size))
    execute(["partx", "--update", "--nr", str(number), disk])
    return "growpart not installed: sfdisk -N %d %s (start %d, size %d sectors), partx --update. Before: %s" % (
        number, disk, start, size, line.strip())


def main():
    module = AnsibleModule(argument_spec=dict(
        phase=dict(required=True, choices=["check", "grow", "recheck"]), host=dict(required=True),
        mount=dict(default=""), amount=dict(default=""), room=dict(default=""), workflow=dict(default=""),
        approved=dict(type="list", elements="str", default=[])), supports_check_mode=True)
    try:
        if module.params["phase"] == "grow" and not module.check_mode:
            # Serialize the live read and mutation even across separate workflow launches.
            with open("/run/lock/site-lvm-grow.lock", "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                result = run(module)
        else:
            result = run(module)
    except OSError as error:
        module.fail_json(msg="SA-LVM-05: Cannot lock or run the grow - check permissions. See LVM_GROW.md#sa-lvm-05",
                         cause=str(error))
    except (ValueError, KeyError, TypeError, IndexError, StopIteration) as error:
        if str(error).startswith("SA-LVM-"):
            module.fail_json(msg=str(error))
        module.fail_json(msg="SA-LVM-06: Incomplete layout - check command output. See LVM_GROW.md#sa-lvm-06")
    module.exit_json(**result)


if __name__ == "__main__":
    main()
