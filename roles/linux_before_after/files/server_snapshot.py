#!/usr/bin/env python3
"""Take and compare point-in-time Linux server snapshots.

Standard library only; compatible with Python 3.6 through 3.14.
Runs as root on the server to capture packages, services, listening ports,
mounts, and local accounts, and compares Before and After snapshots.
"""
import argparse
import csv
import datetime
import io
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys

SCHEMA_VERSION = 1
DEFAULT_TIMEOUT = 30
TOPICS = ("packages", "services", "ports", "mounts", "accounts")
VALID_STATUSES = ("ok", "incomplete", "unavailable")

# Kernel pseudo-filesystems and ephemeral user/container FUSE types that
# reflect kernel plumbing or transient sessions rather than persistent mounts.
EXCLUDED_MOUNT_FSTYPES = frozenset((
    "autofs",
    "binfmt_misc",
    "bpf",
    "cgroup",
    "cgroup2",
    "configfs",
    "debugfs",
    "devpts",
    "devtmpfs",
    "efivarfs",
    "fuse.gvfsd-fuse",
    "fuse.lxcfs",
    "fuse.portal",
    "fusectl",
    "hugetlbfs",
    "mqueue",
    "nfsd",
    "nsfs",
    "proc",
    "pstore",
    "ramfs",
    "rootfs",
    "rpc_pipefs",
    "securityfs",
    "selinuxfs",
    "sysfs",
    "tracefs",
))

# Mount-point prefixes whose runtime/ephemeral mounts appear and disappear by
# themselves (logins under /run/user, systemd credentials, container overlays).
# /tmp and /dev/shm are intentionally kept so STIG mount-option changes show up.
EXCLUDED_MOUNT_PREFIXES = (
    "/proc",
    "/sys",
    "/run",
    "/var/lib/containers/storage",
    "/var/lib/docker",
)

_SS_PROC_RE = re.compile(r'\("((?:[^"\\]|\\.)*)"[,)]')
_MOUNT_OCTAL_RE = re.compile(r"\\(040|011|012|134)")
_MOUNT_OCTAL_MAP = {
    "040": " ",
    "011": "\t",
    "012": "\n",
    "134": "\\",
}
_CSV_DANGEROUS_START = ("=", "+", "-", "@", "\t", "\r", "\n")
_CSV_DANGEROUS_STRIPPED = ("=", "+", "-", "@")


class SnapshotError(Exception):
    """Expected operational error reported as one line on stderr (exit 2)."""


class _OneLineArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that reports CLI mistakes as a single stderr line, exit 2."""

    def error(self, message):
        sys.stderr.write("error: %s\n" % _one_line(message))
        sys.exit(2)


def _one_line(text):
    return " ".join(str(text).split())


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_host_name():
    """Return the server's full host name without stalling on DNS when already an FQDN."""
    try:
        hn = (socket.gethostname() or "").strip()
    except OSError:
        hn = ""
    if "." in hn and hn.lower() != "localhost.localdomain":
        return hn
    try:
        fqdn = (socket.getfqdn(hn) if hn else socket.getfqdn()).strip()
    except OSError:
        fqdn = ""
    if fqdn and "." in fqdn:
        hn_is_local = hn.lower().startswith("localhost")
        fqdn_is_local = fqdn.lower().startswith("localhost")
        if not fqdn_is_local or hn_is_local:
            return fqdn
    return hn or fqdn or "unknown"


def _run_program(program, args, timeout):
    """Locate program on PATH and run without a shell under a time limit.

    Returns (ok, stdout_text, error_note).
    """
    exe = shutil.which(program)
    if not exe:
        return False, "", "%s not found on PATH" % program
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    try:
        proc = subprocess.run(
            [exe] + list(args),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return False, "", "%s timed out after %ss" % (program, timeout)
    except OSError as exc:
        return False, "", "%s could not be started: %s" % (program, _one_line(exc))
    stdout = proc.stdout.decode("utf-8", errors="replace")
    stderr = proc.stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        first_err = _one_line(stderr.splitlines()[0])[:200] if stderr else ""
        if first_err:
            return False, "", "%s exited with code %d: %s" % (program, proc.returncode, first_err)
        return False, "", "%s exited with code %d" % (program, proc.returncode)
    return True, stdout, ""


def _sorted_dict(mapping):
    return dict((k, mapping[k]) for k in sorted(mapping))


def collect_packages(timeout):
    ok, out, err = _run_program(
        "rpm",
        ["-qa", "--qf", r"%{NAME}.%{ARCH}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\n"],
        timeout,
    )
    if not ok:
        return {"status": "unavailable", "items": {}, "notes": [err]}
    items = {}
    bad_lines = 0
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
            bad_lines += 1
            continue
        key = parts[0].strip()
        ver = parts[1].strip()
        items.setdefault(key, []).append(ver)
    sorted_items = dict((k, sorted(items[k])) for k in sorted(items))
    notes = []
    status = "ok"
    if bad_lines:
        status = "incomplete"
        notes.append("rpm output had %d unparseable line(s)" % bad_lines)
    return {"status": status, "items": sorted_items, "notes": notes}


def collect_services(timeout):
    items = {}
    notes = []
    sources_ok = 0
    parse_issues = False

    ok_uf, out_uf, err_uf = _run_program(
        "systemctl",
        ["list-unit-files", "--type=service", "--no-legend", "--no-pager"],
        timeout,
    )
    if ok_uf:
        sources_ok += 1
        bad = 0
        for line in out_uf.splitlines():
            if not line.strip():
                continue
            parts = line.split()
            if len(parts) < 2:
                bad += 1
                continue
            items["enabled:" + parts[0]] = parts[1]
        if bad:
            parse_issues = True
            notes.append("systemctl list-unit-files had %d unparseable line(s)" % bad)
    else:
        notes.append("systemctl list-unit-files failed: %s" % err_uf)

    ok_lu, out_lu, err_lu = _run_program(
        "systemctl",
        ["list-units", "--type=service", "--all", "--no-legend", "--no-pager", "--plain"],
        timeout,
    )
    if ok_lu:
        sources_ok += 1
        bad = 0
        for line in out_lu.splitlines():
            if not line.strip():
                continue
            parts = line.split()
            if len(parts) < 4:
                bad += 1
                continue
            items["running:" + parts[0]] = "%s/%s" % (parts[2], parts[3])
        if bad:
            parse_issues = True
            notes.append("systemctl list-units had %d unparseable line(s)" % bad)
    else:
        notes.append("systemctl list-units failed: %s" % err_lu)

    if sources_ok == 0:
        status = "unavailable"
    elif sources_ok == 2 and not parse_issues:
        status = "ok"
    else:
        status = "incomplete"
    return {"status": status, "items": _sorted_dict(items), "notes": notes}


def _unescape_ss_name(raw):
    return raw.replace('\\"', '"').replace("\\\\", "\\")


def collect_ports(timeout):
    ok, out, err = _run_program("ss", ["-H", "-l", "-t", "-u", "-n", "-p"], timeout)
    if not ok:
        return {"status": "unavailable", "items": {}, "notes": [err]}
    by_key = {}
    bad_lines = 0
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split(None, 6)
        if len(parts) < 6:
            bad_lines += 1
            continue
        proto = parts[0].lower()
        if proto not in ("tcp", "udp"):
            bad_lines += 1
            continue
        local_addr = parts[4]
        key = "%s %s" % (proto, local_addr)
        names = by_key.setdefault(key, set())
        if len(parts) == 7:
            for match in _SS_PROC_RE.findall(parts[6]):
                names.add(_unescape_ss_name(match))
    sorted_items = dict((k, sorted(by_key[k])) for k in sorted(by_key))
    notes = []
    status = "ok"
    if bad_lines:
        status = "incomplete"
        notes.append("ss output had %d unparseable line(s)" % bad_lines)
    return {"status": status, "items": sorted_items, "notes": notes}


def _unescape_mount_path(path):
    return _MOUNT_OCTAL_RE.sub(lambda m: _MOUNT_OCTAL_MAP[m.group(1)], path)


def _is_excluded_mount(mountpoint, fstype):
    if fstype in EXCLUDED_MOUNT_FSTYPES:
        return True
    for prefix in EXCLUDED_MOUNT_PREFIXES:
        if mountpoint == prefix or mountpoint.startswith(prefix + "/"):
            return True
    return False


def collect_mounts(root):
    mounts_path = os.path.join(root, "proc", "self", "mounts")
    try:
        with open(mounts_path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError as exc:
        return {
            "status": "unavailable",
            "items": {},
            "notes": ["could not read %s: %s" % (mounts_path, _one_line(exc))],
        }
    items = {}
    bad_lines = 0
    for line in lines:
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) < 4:
            bad_lines += 1
            continue
        mountpoint = _unescape_mount_path(parts[1])
        fstype = parts[2]
        if _is_excluded_mount(mountpoint, fstype):
            continue
        opts = ",".join(sorted(opt for opt in parts[3].split(",") if opt))
        items[mountpoint] = "%s %s" % (fstype, opts) if opts else fstype
    notes = []
    status = "ok"
    if bad_lines:
        status = "incomplete"
        notes.append("%s had %d unparseable line(s)" % (mounts_path, bad_lines))
    return {"status": status, "items": _sorted_dict(items), "notes": notes}


def _read_account_file(path, prefix, items):
    """Read /etc/passwd or /etc/group, keeping only <prefix>:<name> -> integer id."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError as exc:
        return False, 0, "could not read %s: %s" % (path, _one_line(exc))
    bad = 0
    for line in lines:
        if not line.strip():
            continue
        parts = line.split(":")
        if len(parts) < 3 or not parts[0] or not parts[2].isdigit():
            bad += 1
            continue
        items[prefix + parts[0]] = int(parts[2])
    return True, bad, ""


def collect_accounts(root):
    items = {}
    notes = []
    sources_ok = 0
    parse_issues = False

    for rel_parts, prefix, label in (
        (("etc", "passwd"), "user:", "/etc/passwd"),
        (("etc", "group"), "group:", "/etc/group"),
    ):
        path = os.path.join(root, *rel_parts)
        ok, bad, err = _read_account_file(path, prefix, items)
        if ok:
            sources_ok += 1
            if bad:
                parse_issues = True
                # Never echo raw passwd/group fields into notes.
                notes.append("%s had %d malformed line(s)" % (label, bad))
        else:
            notes.append(err)

    if sources_ok == 0:
        status = "unavailable"
    elif sources_ok == 2 and not parse_issues:
        status = "ok"
    else:
        status = "incomplete"
    return {"status": status, "items": _sorted_dict(items), "notes": notes}


def take_snapshot(root="/", timeout=DEFAULT_TIMEOUT):
    return {
        "schema": SCHEMA_VERSION,
        "host": get_host_name(),
        "taken": _utc_now(),
        "topics": {
            "packages": collect_packages(timeout),
            "services": collect_services(timeout),
            "ports": collect_ports(timeout),
            "mounts": collect_mounts(root),
            "accounts": collect_accounts(root),
        },
    }


def _check_output_path(path):
    """Validate an output path: non-empty, existing parent dir, never a symlink or directory."""
    if not path or not str(path).strip():
        raise SnapshotError("output file path is empty")
    if path.endswith(os.sep) or (os.altsep and path.endswith(os.altsep)):
        raise SnapshotError("output path must be a file, not a directory: %s" % path)
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path)
    if not os.path.isdir(parent):
        raise SnapshotError("output directory does not exist: %s" % parent)
    try:
        st = os.lstat(abs_path)
    except FileNotFoundError:
        return abs_path
    except OSError as exc:
        raise SnapshotError("cannot inspect output path %s: %s" % (path, _one_line(exc)))
    if stat.S_ISLNK(st.st_mode):
        raise SnapshotError("refusing to write through symbolic link: %s" % path)
    if not stat.S_ISREG(st.st_mode):
        raise SnapshotError("refusing to overwrite non-regular file: %s" % path)
    return abs_path


def write_file_atomic_0600(path, data_bytes):
    """Write data_bytes completely or not at all with mode 0600, refusing symlinks at path."""
    abs_path = _check_output_path(path)
    parent = os.path.dirname(abs_path)
    base = os.path.basename(abs_path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    tmp_path = None
    fd = None
    try:
        for _ in range(16):
            token = os.urandom(8).hex()
            cand = os.path.join(parent, ".%s.tmp.%d.%s" % (base, os.getpid(), token))
            try:
                fd = os.open(cand, flags, 0o600)
                tmp_path = cand
                break
            except FileExistsError:
                continue
        if fd is None:
            raise SnapshotError("could not create temporary file in %s" % parent)
        os.fchmod(fd, 0o600)
        view = memoryview(data_bytes)
        written = 0
        while written < len(view):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError("short write")
            written += n
        os.fsync(fd)
        os.close(fd)
        fd = None
        # Re-check right before atomic replace so a symlink placed at FILE is refused.
        _check_output_path(abs_path)
        os.replace(tmp_path, abs_path)
        tmp_path = None
    except SnapshotError:
        raise
    except OSError as exc:
        raise SnapshotError("could not write %s: %s" % (path, _one_line(exc)))
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def load_snapshot(path, label):
    """Load and strictly validate a schema-1 snapshot file."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except OSError as exc:
        raise SnapshotError("cannot read %s snapshot %s: %s" % (label, path, _one_line(exc)))
    except UnicodeDecodeError as exc:
        raise SnapshotError("%s snapshot %s is not valid UTF-8: %s" % (label, path, _one_line(exc)))
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise SnapshotError("%s snapshot %s is not valid JSON: %s" % (label, path, _one_line(exc)))
    if not isinstance(data, dict):
        raise SnapshotError("%s snapshot %s is not a snapshot object" % (label, path))
    schema = data.get("schema")
    if type(schema) is not int:
        raise SnapshotError("%s snapshot %s is missing integer schema version" % (label, path))
    if schema != SCHEMA_VERSION:
        raise SnapshotError(
            "%s snapshot %s has unsupported schema version %d (expected %d)"
            % (label, path, schema, SCHEMA_VERSION)
        )
    host = data.get("host")
    if not isinstance(host, str) or not host.strip():
        raise SnapshotError("%s snapshot %s is missing host name" % (label, path))
    taken = data.get("taken")
    if not isinstance(taken, str) or not taken.strip():
        raise SnapshotError("%s snapshot %s is missing taken timestamp" % (label, path))
    topics = data.get("topics")
    if not isinstance(topics, dict) or not topics:
        raise SnapshotError("%s snapshot %s is missing topics" % (label, path))
    for tname, tdata in topics.items():
        if not isinstance(tname, str) or not tname.strip():
            raise SnapshotError("%s snapshot %s has an invalid topic name" % (label, path))
        if not isinstance(tdata, dict):
            raise SnapshotError("%s snapshot %s topic %r is not an object" % (label, path, tname))
        if tdata.get("status") not in VALID_STATUSES:
            raise SnapshotError(
                "%s snapshot %s topic %r has invalid status %r"
                % (label, path, tname, tdata.get("status"))
            )
        if not isinstance(tdata.get("items"), dict):
            raise SnapshotError("%s snapshot %s topic %r items must be an object" % (label, path, tname))
        notes = tdata.get("notes")
        if not isinstance(notes, list) or any(not isinstance(n, str) for n in notes):
            raise SnapshotError("%s snapshot %s topic %r notes must be a list of strings" % (label, path, tname))
    return data


def _side_reason(side_label, topic_data):
    if topic_data is None:
        return "missing in %s" % side_label
    status = topic_data["status"]
    if status == "ok":
        return ""
    notes = [n.strip() for n in topic_data.get("notes", []) if n.strip()]
    if notes:
        return "%s in %s (%s)" % (status, side_label, "; ".join(notes))
    return "%s in %s" % (status, side_label)


def compare_snapshots(before, after, other_host=False):
    """Compare two validated snapshots.

    Returns dict with differences, not_compared (list of strings),
    not_compared_rows (list of structured dicts for CSV), and compared_topics.
    """
    if not other_host and before["host"] != after["host"]:
        raise SnapshotError(
            "snapshots are for different hosts (%s vs %s); use --other-host to compare anyway"
            % (before["host"], after["host"])
        )
    b_topics = before["topics"]
    a_topics = after["topics"]
    extra = sorted((set(b_topics.keys()) | set(a_topics.keys())) - set(TOPICS))
    ordered_topics = list(TOPICS) + [t for t in extra if t not in TOPICS]

    differences = []
    not_compared = []
    not_compared_rows = []
    compared_topics = []

    for topic in ordered_topics:
        bt = b_topics.get(topic)
        at = a_topics.get(topic)
        b_why = _side_reason("before", bt)
        a_why = _side_reason("after", at)
        if b_why or a_why:
            parts = [w for w in (b_why, a_why) if w]
            reason = "%s: %s" % (topic, "; ".join(parts))
            not_compared.append(reason)
            not_compared_rows.append({
                "topic": topic,
                "key": "",
                "change": "not_compared",
                "before": b_why or "ok",
                "after": a_why or "ok",
            })
            continue

        compared_topics.append(topic)
        b_items = bt["items"]
        a_items = at["items"]
        for key in sorted(set(b_items.keys()) | set(a_items.keys())):
            in_b = key in b_items
            in_a = key in a_items
            if not in_b and in_a:
                differences.append({
                    "topic": topic,
                    "key": key,
                    "change": "new",
                    "before": None,
                    "after": a_items[key],
                })
            elif in_b and not in_a:
                differences.append({
                    "topic": topic,
                    "key": key,
                    "change": "gone",
                    "before": b_items[key],
                    "after": None,
                })
            elif b_items[key] != a_items[key]:
                differences.append({
                    "topic": topic,
                    "key": key,
                    "change": "changed",
                    "before": b_items[key],
                    "after": a_items[key],
                })

    return {
        "differences": differences,
        "not_compared": not_compared,
        "not_compared_rows": not_compared_rows,
        "compared_topics": compared_topics,
    }


def _format_value(val):
    if val is None:
        return ""
    if isinstance(val, list):
        if not val:
            return "(none)"
        return ", ".join(str(x) for x in val)
    return str(val)


def _csv_value(val):
    if val is None:
        return ""
    if isinstance(val, list):
        text = ", ".join(str(x) for x in val)
    else:
        text = str(val)
    if text and (text[0] in _CSV_DANGEROUS_START or text.lstrip().startswith(_CSV_DANGEROUS_STRIPPED)):
        return "'" + text
    return text


def format_compare_text(before, after, result):
    """Render plain-word comparison lines without ever implying uncompared topics matched."""
    lines = []
    if before["host"] == after["host"]:
        lines.append("Host: %s (%s -> %s)" % (before["host"], before["taken"], after["taken"]))
    else:
        lines.append(
            "Hosts: %s (%s) -> %s (%s)"
            % (before["host"], before["taken"], after["host"], after["taken"])
        )

    diffs = result["differences"]
    not_compared = result["not_compared"]
    compared = result["compared_topics"]

    if diffs:
        by_topic = {}
        topic_order = []
        for row in diffs:
            t = row["topic"]
            if t not in by_topic:
                by_topic[t] = []
                topic_order.append(t)
            by_topic[t].append(row)
        for topic in topic_order:
            lines.append("%s:" % topic)
            for row in by_topic[topic]:
                chg = row["change"]
                if chg == "new":
                    lines.append("  new     %s: %s" % (row["key"], _format_value(row["after"])))
                elif chg == "gone":
                    lines.append("  gone    %s: %s" % (row["key"], _format_value(row["before"])))
                else:
                    lines.append(
                        "  changed %s: %s -> %s"
                        % (row["key"], _format_value(row["before"]), _format_value(row["after"]))
                    )
        if not_compared:
            lines.append("Not compared:")
            for item in not_compared:
                lines.append("  %s" % item)
        n_new = sum(1 for r in diffs if r["change"] == "new")
        n_gone = sum(1 for r in diffs if r["change"] == "gone")
        n_chg = sum(1 for r in diffs if r["change"] == "changed")
        if not_compared:
            lines.append(
                "Summary: %d difference(s) in %d compared topic(s) (%d new, %d gone, %d changed); %d topic(s) not compared."
                % (len(diffs), len(compared), n_new, n_gone, n_chg, len(not_compared))
            )
        else:
            lines.append(
                "Summary: %d difference(s) (%d new, %d gone, %d changed); all %d topics compared."
                % (len(diffs), n_new, n_gone, n_chg, len(compared))
            )
    elif not_compared:
        if compared:
            lines.append("Compared topics (%s): no differences." % ", ".join(compared))
        else:
            lines.append("No topics could be compared.")
        lines.append("Not compared:")
        for item in not_compared:
            lines.append("  %s" % item)
    else:
        lines.append(
            "No differences across all %d topics (%s)." % (len(compared), ", ".join(compared))
        )

    return "\n".join(lines) + "\n"


def render_csv_bytes(result):
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["topic", "key", "change", "before", "after"])
    for row in result["differences"]:
        writer.writerow([
            _csv_value(row["topic"]),
            _csv_value(row["key"]),
            _csv_value(row["change"]),
            _csv_value(row["before"]),
            _csv_value(row["after"]),
        ])
    for row in result["not_compared_rows"]:
        writer.writerow([
            _csv_value(row["topic"]),
            _csv_value(row["key"]),
            _csv_value(row["change"]),
            _csv_value(row["before"]),
            _csv_value(row["after"]),
        ])
    return buf.getvalue().encode("utf-8")


def _positive_timeout(raw):
    try:
        val = float(raw)
    except ValueError:
        raise argparse.ArgumentTypeError("timeout must be a positive number")
    if val <= 0 or val != val or val == float("inf"):
        raise argparse.ArgumentTypeError("timeout must be a positive finite number")
    return val


def build_parser():
    parser = _OneLineArgumentParser(
        prog="server_snapshot.py",
        description="Take and compare Linux server snapshots.",
    )
    sub = parser.add_subparsers(dest="command")
    sub.required = True

    p_take = sub.add_parser("take", help="Take a snapshot and write JSON.")
    p_take.add_argument("--out", required=True, metavar="FILE", help="Output snapshot JSON file.")
    p_take.add_argument("--root", default="/", metavar="DIR", help="Root directory for /proc and /etc reads.")
    p_take.add_argument(
        "--timeout",
        default=DEFAULT_TIMEOUT,
        type=_positive_timeout,
        metavar="SECONDS",
        help="Per-command time limit in seconds (default: %d)." % DEFAULT_TIMEOUT,
    )

    p_cmp = sub.add_parser("compare", help="Compare a Before snapshot and an After snapshot.")
    p_cmp.add_argument("before", metavar="BEFORE", help="Before snapshot JSON file.")
    p_cmp.add_argument("after", metavar="AFTER", help="After snapshot JSON file.")
    p_cmp.add_argument("--json", dest="json_out", metavar="FILE", help="Write JSON comparison output.")
    p_cmp.add_argument("--csv", dest="csv_out", metavar="FILE", help="Write spreadsheet-safe CSV output.")
    p_cmp.add_argument(
        "--other-host",
        action="store_true",
        help="Allow comparing snapshots taken on different hosts.",
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "take":
            _check_output_path(args.out)
            snap = take_snapshot(root=args.root, timeout=args.timeout)
            payload = (json.dumps(snap, indent=2, sort_keys=False) + "\n").encode("utf-8")
            write_file_atomic_0600(args.out, payload)
            return 0

        if args.command == "compare":
            if args.json_out is not None:
                _check_output_path(args.json_out)
            if args.csv_out is not None:
                _check_output_path(args.csv_out)
            if (
                args.json_out is not None
                and args.csv_out is not None
                and os.path.abspath(args.json_out) == os.path.abspath(args.csv_out)
            ):
                raise SnapshotError("--json and --csv must point to different files")
            before = load_snapshot(args.before, "before")
            after = load_snapshot(args.after, "after")
            result = compare_snapshots(before, after, other_host=args.other_host)

            if args.json_out is not None:
                json_doc = {
                    "differences": result["differences"],
                    "not_compared": result["not_compared"],
                }
                write_file_atomic_0600(
                    args.json_out,
                    (json.dumps(json_doc, indent=2, sort_keys=False) + "\n").encode("utf-8"),
                )
            if args.csv_out is not None:
                write_file_atomic_0600(args.csv_out, render_csv_bytes(result))

            sys.stdout.write(format_compare_text(before, after, result))
            if result["differences"]:
                return 1
            if result["not_compared"]:
                return 3
            return 0

        raise SnapshotError("unknown command: %s" % args.command)
    except SnapshotError as exc:
        sys.stderr.write("error: %s\n" % _one_line(exc))
        return 2
    except Exception as exc:
        sys.stderr.write("error: %s\n" % _one_line(exc))
        return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.stderr.write("error: interrupted\n")
        sys.exit(2)
