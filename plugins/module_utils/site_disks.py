"""Guest filesystem space policy shared by the report filters and the portal."""
import re
import sys
from functools import lru_cache

PROTECTED = {"c:", "/", "/boot", "/usr", "/var", "/var/log", "/var/log/audit", "/tmp", "/home"}
# SQL_TEMPDB, TempDB01 and Quorum1 count as well; "myquorum" or "Witnesses" do not.
NAMES = r"(?<![a-z])(?:temp[\s_-]*db|quorum|witness|page[\s_-]*files?|msdtc)(?![a-z])"
SETTING = "site_disks_full_on_purpose"


def mount_labels(lines):
    """findmnt -rn -o TARGET,LABEL, prefixed with B to separate it from df."""
    labels = {}
    for line in lines:
        if line.startswith("B "):
            parts = line[2:].split(None, 1)
            if len(parts) == 2:
                labels[parts[0].replace(r"\x20", " ")] = parts[1].replace(r"\x20", " ")
    return labels


def path_key(path):
    path = str(path or "").strip()
    if re.fullmatch(r"[a-zA-Z]:[\\/]*", path):
        return path[:2].upper()
    return path.rstrip("/") or ("/" if path else "")


@lru_cache(maxsize=256)
def _compile(number, fields):
    try:
        tests = [(key, re.compile(pattern, re.I)) for key, pattern in fields]
    except (re.error, OverflowError, RecursionError):
        print("SA-DISK-06: invalid regex in %s rule %d - skipped." % (SETTING, number), file=sys.stderr)
        return []
    if not any(k in ("path", "label") for k, _ in tests) or any(
            not rx.pattern.strip() or rx.search("") for _, rx in tests):
        print("SA-DISK-06: %s rule %d skipped - require a path or label and patterns that cannot match empty text."
              % (SETTING, number), file=sys.stderr)
        return []
    return tests


class Policy:
    def __init__(self, opts=None):
        opts = opts or {}
        self.rules = []
        rules = opts.get(SETTING) or []
        if isinstance(rules, list):
            for i, rule in enumerate(rules, 1):
                if not isinstance(rule, dict) or set(rule) - {"host", "path", "label", "why"}:
                    continue
                fields = tuple((k, str(rule[k] or "")) for k in ("host", "path", "label") if k in rule)
                tests = _compile(i, fields)
                if tests:
                    self.rules.append((tests, rule.get("why") or "Site rule %d" % i))
        if str(opts.get(SETTING + "_defaults", True)).lower() not in ("false", "0", "off", "no"):
            for k in ("label", "leaf"):
                self.rules.append(([(k, re.compile(NAMES, re.I))], ""))
        self.overrides = {path_key(k) for name in ("win_check_disk_overrides", "check_disk_overrides")
                          for k in opts.get(name) or {}}

    def match(self, host, path, label=""):
        key = path_key(path)
        if not key or key.lower() in PROTECTED or key in self.overrides:
            return ""
        values = {"host": str(host or ""), "path": key, "label": str(label or ""),
                  "leaf": key.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]}
        for tests, why in self.rules:
            for field, regex in tests:
                hit = regex.search(values[field]) if values[field] else None
                if not hit:
                    break
            else:
                return why or hit.group()
        return ""

    def finding(self, host, finding):
        """Recheck older saved space findings before offering a remediation."""
        data = finding.get("data") or {}
        if not isinstance(data, dict) or data.get("disk_override") or finding.get("disk_override"):
            return False
        fid = str(finding.get("id") or "")
        if finding.get("kind") == "swr_vol":
            return bool(self.row(host, {"caption": finding.get("title", "").rsplit(" at ", 1)[0]}))
        if fid in ("disk:df", "disk:check-error"):
            return False
        if fid.startswith(("disk:", "disk-forecast:", "mount-full:", "console:disk:")):
            path = fid.split("disk:", 1)[-1] if "disk:" in fid else fid.partition(":")[2]
        elif fid.startswith("disk_full:" + host + ":") or finding.get("kind") == "disk_full":
            path = data.get("mount") or fid.split(":", 2)[-1]
        else:
            return False
        return bool(self.match(host, path, data.get("label") or finding.get("label")))

    def row(self, host, disk):
        path, label = identity(disk)
        why = self.match(host, path, label)
        if why:
            pct = disk.get("used_pct", disk.get("pct"))
            if pct is None and disk.get("free_pct") is not None:
                pct = round(100 - float(disk["free_pct"]), 1)
            try:
                used = "%g%%" % float(pct) if float(pct) >= 0 else "?"
            except (TypeError, ValueError):
                used = "?"
            return [host, path, label, used, why]


def identity(disk):
    path = disk.get("mount") or disk.get("drive") or disk.get("path")
    caption = str(disk.get("caption") or "").strip()
    parts = re.split(r"\s*Label:\s*", caption, maxsplit=1, flags=re.I)
    label = re.split(r"\s*Serial Number\b", parts[1], flags=re.I)[0].strip() if len(parts) == 2 else ""
    drive = re.match(r"^[A-Za-z]:(?=[\\/]?(?:\s|$))", caption)        # a folder mount keeps its path
    return path_key(path or (drive.group() if drive else parts[0])), disk.get("label") or label


def sections(rows):
    unique = {}
    for row in rows:
        if row:
            unique.setdefault((str(row[0] or "").lower(), row[1]), row)
    if not unique:
        return []
    return [{"title": "Full on purpose (%d)" % len(unique), "collapsed": True, "counted": False, "rail": False, "role": "notes",
             "columns": ["Host", "Disk", "Label", "Used", "Why"], "rows": list(unique.values()), "full_on_purpose": True}]


def combine(secs, rows):
    """Health can see the same drive locally and in SolarWinds."""
    other = []
    rows = list(rows)
    for sec in secs:
        if sec.get("full_on_purpose"):
            rows.extend(sec["rows"])
        else:
            other.append(sec)
    return other + sections(rows)
