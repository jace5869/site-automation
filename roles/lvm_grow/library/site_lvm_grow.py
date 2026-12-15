#!/usr/bin/python
"""Read the device tree on the host. Only execute a plan bound to this workflow."""
import fcntl
import hashlib
import json
import os
import re
import shlex

from ansible.module_utils.basic import AnsibleModule

GIB = 1024 ** 3


def stop(number, message):
    code = "SA-LVM-%02d" % number
    raise ValueError("%s: %s. See LVM_GROW.md#%s" % (code, message, code.lower()))


def walk(rows):
    for row in rows:
        yield row
        yield from walk(row.get("children", []))


def layout(read):
    def report(tool, columns):
        data = read(tool, "--reportformat", "json", "--units", "b", "--nosuffix", "-o", columns)
        return data["report"][0][tool[:-1]]

    disks = read("lsblk", "-J", "-b", "-o", "NAME,TYPE,START,SIZE,FSTYPE,PTTYPE,LOG-SEC")["blockdevices"]
    pvs = report("pvs", "pv_name,vg_name,pv_size,pe_start,pv_uuid")
    vgs = report("vgs", "vg_name,vg_free,vg_extent_size")
    lvs = report("lvs", "vg_name,lv_name,lv_path,lv_size,lv_uuid,lv_attr")
    mounts = read("findmnt", "-J", "-b", "-o", "TARGET,SOURCE,FSTYPE,SIZE,USED")["filesystems"]
    groups = {}
    for row in vgs:
        name, free, extent = row["vg_name"], int(row["vg_free"]), int(row["vg_extent_size"])
        if name in groups or extent <= 0 or free < 0:
            stop(6, "Invalid or duplicate volume group - check vgs")
        groups[name] = dict(name=name, pvs=[], free_bytes=free, can_grow_bytes=free, extent=extent)
    devices = {}
    for disk in disks:
        if disk["type"] != "disk":
            continue
        parts = [p for p in disk.get("children", []) if p["type"] == "part"]
        path = "/dev/" + disk["name"]
        if not parts and not disk.get("pttype"):
            devices[path] = (path, None, int(disk["size"]))
        if not parts:
            continue
        last = max(parts, key=lambda p: int(p["start"]))
        # Linux partition starts are in 512-byte sectors. Leave space for the backup GPT.
        sector = int(disk.get("log-sec") or 512)
        reserved = 16384 + sector if disk.get("pttype") == "gpt" else 0
        end = int(disk["size"]) - reserved
        for part in parts:
            number = re.fullmatch(re.escape(disk["name"]) + r"p?(\d+)", part["name"])
            if not number:
                continue
            capacity = end - int(part["start"]) * 512
            if part is not last or capacity - int(part["size"]) < 1024 ** 2:
                capacity = 0
            devices["/dev/" + part["name"]] = (path, int(number[1]), capacity)
    for pv in sorted(pvs, key=lambda p: p["pv_name"]):
        vg = groups.get(pv["vg_name"])
        if not vg:
            continue
        dev = pv["pv_name"]
        disk, part, capacity = devices.get(dev, (None, None, 0))
        extent = vg["extent"]
        gain = max(0, (capacity - int(pv["pe_start"]) - int(pv["pv_size"])) // extent * extent)
        vg["pvs"].append(dict(dev=dev, disk=disk, part_no=part, disk_grown_bytes=gain, uuid=pv["pv_uuid"]))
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
        lv = by_device.get(os.path.realpath(source), {})
        vg = groups.get(lv.get("vg_name"), {})
        size, used = int(m.get("size") or 0), int(m.get("used") or 0)
        if mount == "/boot" or mount.startswith("/boot/"):
            reason = "Boot filesystem"
        elif not lv:
            reason = "Not on LVM"
        elif fs not in ("xfs", "ext4"):
            reason = "Only xfs and ext4 can grow here"
        elif not lv["lv_attr"].startswith("-w") or not size:
            reason = "Needs a writable standard LV with a known size"
        elif not vg.get("can_grow_bytes"):
            reason = "Nothing to gain"
        else:
            reason = ""
        # Usage changes during approval. Bind the plan to device identity and capacity only.
        identity = [vg, lv.get("lv_name"), lv.get("lv_uuid"), lv.get("lv_size"), mount, fs]
        room = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        volumes.append(dict(mount=mount, vg=vg.get("name", ""), lv=lv.get("lv_name", ""), fs=fs,
                            size=size, used=used, offered=not reason, reason=reason, room=room))
    return dict(vgs=list(groups.values()), lvs=volumes)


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
    commands = []
    available = vg["free_bytes"]
    if gain > available:
        for pv in vg["pvs"]:
            if pv["disk_grown_bytes"]:
                if pv["part_no"]:
                    commands.append(["growpart", pv["disk"], str(pv["part_no"])])
                commands.append(["pvresize", pv["dev"]])
                available += pv["disk_grown_bytes"]
                if available >= gain:
                    break
    size = ["-l", "+100%FREE"] if amount == "0" else ["-L", "+" + amount + "G"]
    commands.append(["lvextend", "-r"] + size + ["/dev/%s/%s" % (lv["vg"], lv["lv"])])
    commands.append(["df", "-h", "--", mount])
    return lv, gain, commands


def run(module):
    p = module.params

    def execute(argv):
        rc, output, error = module.run_command(argv, environ_update={"LC_ALL": "C"}, expand_user_and_vars=False)
        if rc:
            stop(5, "%s failed - check its output and reread the layout (%s)" %
                 (argv[0], " ".join((error or output).split())[:100]))
        return output

    def read(*args):
        return json.loads(execute(list(args)))

    data = layout(read)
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
            for tool in [cmd[0] for cmd in commands] + ["xfs_growfs" if lv["fs"] == "xfs" else "resize2fs"]:
                if not module.get_bin_path(tool):
                    stop(5, "%s unavailable - install the growth tools" % tool)
            for cmd in commands:
                if cmd[0] == "lvextend" and len(commands) > 2:
                    current = layout(read)
                    group = next(g for g in current["vgs"] if g["name"] == lv["vg"])
                    before = next(g for g in data["vgs"] if g["name"] == lv["vg"])
                    resized = {c[1] for c in commands if c[0] == "pvresize"}
                    expected = before["free_bytes"] + sum(pv["disk_grown_bytes"] for pv in before["pvs"] if pv["dev"] in resized)
                    if group["free_bytes"] != expected:
                        stop(3, "Resized space differs from the plan - check again before extending")
                result["output"] = execute(cmd)
    return result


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
