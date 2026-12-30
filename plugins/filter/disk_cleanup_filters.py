"""Workflow 49. Turn disk_clean.sh totals into the plan, short approval lines and the result."""

NAMES = {"tmp": "Temporary files", "dnf": "Package cache", "journal": "Archived journals",
         "rotated": "Rotated logs in /var/log", "crash": "Crash dumps", "audit": "Rotated audit logs"}


def _size(n):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return ("%d B" % n) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0


def disk_cleanup_result(stdout, rules, finding, job, phase, check=False, only=None):
    data = finding["data"]
    mount, warn = data["mount"], int(data.get("warn") or 0)
    kinds, tmp, rows, left, errors, freed = [], [], [], [], [], []
    covered = blocked = partial = False
    folders = []
    total = 0
    for line in stdout.splitlines():
        c = line.split()
        if not c:
            continue
        if c[0] == "df":
            used, avail, before = map(int, (c[1], c[2], c[3].rstrip("%")))
        elif c[0] == "plan":
            now, audit_dir = int(c[1]), line.split(" ", 2)[2]
        elif c[0] == "folder":
            folders.append(line.split(" ", 1)[1])
        elif c[0] == "after":
            after = int(c[1].rstrip("%"))
        elif c[0] == "big":
            left.append("%s  %s" % (_size(int(c[1])), line.split(" ", 2)[2]))
        elif c[0] == "partial":
            partial = True
        elif c[0] == "blocked":
            blocked = True
        elif c[0] == "tmp":
            tmp.append((line.split(" ", 2)[2], c[1]))
        elif c[0] == "kind":
            _, kind, here, failed, files, size, gain, oldest, newest, proof = c
            covered |= here == "1"
            if failed == "1":
                errors.append(kind)
            freed.append("%s %s B" % (kind, gain))
            if failed == "1" or not int(size):
                continue
            kinds.append(kind)
            total += int(size)
            if kind == "tmp":
                age = ", ".join("%s >%sd" % pair for pair in tmp)
            elif kind == "dnf":
                age = "all ages"
            else:
                age = "older than %s days" % rules[kind]
            unit = "file" if files == "1" else "files"
            text = "%s, %s %s, %s, %s" % (NAMES[kind], files, unit, _size(int(size)), age)
            if kind == "audit":
                text += ", %s to %s. " % (oldest, newest)
                if proof not in ("none", "-"):
                    text += "%s. " % proof
                if rules["policy"] == "always":
                    text += "These records exist nowhere else and will be lost."
                else:
                    text += "It proves the sending is set up, not that every record arrived."
            rows.append({"what": text, "level": "critical" if kind == "audit" else "warning"})

    capacity = max(1, used + avail)
    estimate = (100 * max(0, used - total) + capacity - 1) // capacity
    title = "%s %s%% used, estimated %s%% after cleanup, warning at %s%%" % (mount, before, estimate, warn)
    if phase == "plan" and only:
        title = "Planned with only: %s. %s" % (", ".join(only), title)
    if blocked:
        title += ". Audit kept (no forwarding evidence)"
    biggest = "Biggest files left%s" % (" (partial scan)" if partial else "")
    info = [{"what": "%s, %s" % (biggest, item), "level": "info", "note": True} for item in left]
    cause = ("SA-DISK-02: audit forwarding not found" if blocked else
             "SA-DISK-01: nothing old enough" if covered else "SA-DISK-03: mount not covered")
    status = ("Failed: %s. " % ", ".join(errors)) if errors else ""
    return {"plan": {"mount": mount, "finding": finding["id"], "job": str(job), "rules": rules,
                     "now": now, "audit_dir": audit_dir, "folders": folders,
                     "kinds": kinds, "tmp": [path for path, _ in tmp]},
            "title": title, "blocked": blocked, "items": rows + info, "errors": errors,
            "stop": "%s - Grow a Linux volume. %s: %s" % (cause, biggest, ", ".join(left) or "none"),
            "before": before, "after": after, "warn": warn,
            "summary": status + ("Check only. Nothing deleted." if check else "Freed " + ", ".join(freed))}


class FilterModule(object):
    def filters(self):
        return {"disk_cleanup_result": disk_cleanup_result}
