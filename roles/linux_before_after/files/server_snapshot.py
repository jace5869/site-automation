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
import ipaddress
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
BASE_SNAPSHOT_DIR = "/var/lib/site-automation"
TOPICS = ("packages", "services", "ports", "mounts", "accounts")
COMPARE_TOPICS = ("services", "ports", "accounts", "mounts", "packages")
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
_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._+-]+$")
_ASCII_DIGITS_RE = re.compile(rb"^[0-9]+$")
_CSV_DANGEROUS_START = ("=", "+", "-", "@", "\t", "\r", "\n")
_CSV_LINE_FORMULA_RE = re.compile(r"^[\s\x00-\x1f\x7f-\x9f]*[=+\-@]")


class SnapshotError(Exception):
    """Expected operational error reported as one line on stderr (exit 2)."""


def _clean_utf8(text):
    """Ensure text is valid UTF-8 without lone surrogates."""
    return str(text).encode("utf-8", errors="replace").decode("utf-8")


def _safe_text(text):
    """Escape all control characters so none are ever printed raw."""
    cleaned = _clean_utf8(text)
    out = []
    for ch in cleaned:
        code = ord(ch)
        if code < 0x20 or (0x7F <= code <= 0x9F) or code in (0x2028, 0x2029):
            if ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            elif code < 0x100:
                out.append("\\x%02x" % code)
            else:
                out.append("\\u%04x" % code)
        else:
            out.append(ch)
    return "".join(out)


def _one_line(text):
    collapsed = " ".join(_clean_utf8(text).split())
    return _safe_text(collapsed)


def _write_stream(stream, text):
    """Write UTF-8 text safely even under LC_ALL=C on Python 3.6."""
    safe = _clean_utf8(text)
    buf = getattr(stream, "buffer", None)
    if buf is not None:
        buf.write(safe.encode("utf-8", errors="replace"))
        buf.flush()
    else:
        try:
            stream.write(safe)
        except UnicodeEncodeError:
            stream.write(safe.encode("ascii", errors="backslashreplace").decode("ascii"))
        stream.flush()


class _OneLineArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that reports CLI mistakes as a single stderr line, exit 2."""

    def error(self, message):
        _write_stream(sys.stderr, "error: %s\n" % _one_line(message))
        sys.exit(2)


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _split_raw_lines(raw_bytes):
    """Split raw bytes on LF only, stripping a single trailing CR per line."""
    lines = []
    for chunk in raw_bytes.split(b"\n"):
        if chunk.endswith(b"\r"):
            chunk = chunk[:-1]
        lines.append(chunk)
    return lines


def get_host_name(root="/"):
    """Return the first word of <root>/etc/hostname, else socket.gethostname(). Never DNS."""
    hostname_path = os.path.join(root, "etc", "hostname")
    try:
        with open(hostname_path, "rb") as fh:
            raw = fh.read()
    except OSError:
        raw = b""
    if raw:
        for raw_line in _split_raw_lines(raw):
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line or line.startswith("#"):
                continue
            words = line.split()
            if words:
                return _clean_utf8(words[0])
    try:
        hn = _clean_utf8(socket.gethostname() or "").strip()
    except OSError:
        hn = ""
    if hn:
        words = hn.split()
        if words:
            return words[0]
    return "unknown"


def _run_program(program, args, timeout):
    """Locate program on PATH and run without a shell under a time limit.

    Returns (ok, stdout_bytes, error_note).
    """
    exe = shutil.which(program)
    if not exe:
        return False, b"", "%s not found on PATH" % program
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
        return False, b"", "%s timed out after %ss" % (program, timeout)
    except OSError as exc:
        return False, b"", "%s could not be started: %s" % (program, _one_line(exc))
    stderr = proc.stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        first_err = _one_line(stderr.splitlines()[0])[:200] if stderr else ""
        if first_err:
            return False, b"", "%s exited with code %d: %s" % (program, proc.returncode, first_err)
        return False, b"", "%s exited with code %d" % (program, proc.returncode)
    return True, proc.stdout, ""


def _sorted_dict(mapping):
    return dict((k, mapping[k]) for k in sorted(mapping))


def collect_packages(timeout):
    ok, out_bytes, err = _run_program(
        "rpm",
        ["-qa", "--qf", r"%{NAME}.%{ARCH}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\n"],
        timeout,
    )
    if not ok:
        return {"status": "unavailable", "items": {}, "notes": [err]}
    if not out_bytes.strip():
        return {"status": "unavailable", "items": {}, "notes": ["rpm returned no output"]}
    items = {}
    bad_lines = 0
    for raw_line in _split_raw_lines(out_bytes):
        line = raw_line.decode("utf-8", errors="replace")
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
    uf_empty = False

    ok_uf, out_uf, err_uf = _run_program(
        "systemctl",
        ["list-unit-files", "--type=service", "--no-legend", "--no-pager"],
        timeout,
    )
    if ok_uf:
        if not out_uf.strip():
            uf_empty = True
            notes.append("systemctl list-unit-files returned no output")
        else:
            sources_ok += 1
            bad = 0
            for raw_line in _split_raw_lines(out_uf):
                line = raw_line.decode("utf-8", errors="replace")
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
        for raw_line in _split_raw_lines(out_lu):
            line = raw_line.decode("utf-8", errors="replace")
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

    if uf_empty:
        return {"status": "unavailable", "items": {}, "notes": notes}
    if sources_ok == 0:
        status = "unavailable"
    elif sources_ok == 2 and not parse_issues:
        status = "ok"
    else:
        status = "incomplete"
    return {"status": status, "items": _sorted_dict(items), "notes": notes}


def _unescape_ss_name(raw):
    return raw.replace('\\"', '"').replace("\\\\", "\\")


def _valid_port(port_str):
    if port_str == "*":
        return True
    if not port_str or not all("0" <= ch <= "9" for ch in port_str):
        return False
    return 0 <= int(port_str) <= 65535


def _valid_zone(zone_str):
    if not zone_str:
        return False
    for ch in zone_str:
        code = ord(ch)
        if code <= 0x20 or code == 0x7F or ch in "[]%":
            return False
    return True


def _format_ipv6(ip_str):
    addr = ipaddress.IPv6Address(ip_str)
    if addr.ipv4_mapped is not None:
        return ip_str.lower()
    return addr.compressed


def _parse_ss_addr(addr_part):
    """Parse and canonicalize an ss address (IPv4, IPv6 with optional zone, or *)."""
    if not addr_part:
        return None
    if addr_part == "*":
        return "*"
    if addr_part.startswith("*%"):
        zone = addr_part[2:]
        return addr_part if _valid_zone(zone) else None
    if addr_part.startswith("["):
        close = addr_part.find("]")
        if close < 2:
            return None
        inside = addr_part[1:close]
        rest = addr_part[close + 1:]
        if rest:
            if not rest.startswith("%") or "%" in inside:
                return None
            zone = rest[1:]
            if not _valid_zone(zone):
                return None
            ip_str = inside
        elif "%" in inside:
            ip_str, _, zone = inside.partition("%")
            if not _valid_zone(zone):
                return None
        else:
            ip_str, zone = inside, ""
        try:
            fmt_ip = _format_ipv6(ip_str)
        except ValueError:
            return None
        return "[%s]%s" % (fmt_ip, ("%" + zone) if zone else "")

    if "%" in addr_part:
        host_part, _, zone = addr_part.partition("%")
        if not _valid_zone(zone):
            return None
    else:
        host_part, zone = addr_part, ""

    try:
        ip4 = ipaddress.IPv4Address(host_part)
        return "%s%s" % (str(ip4), ("%" + zone) if zone else "")
    except ValueError:
        pass

    try:
        fmt_ip = _format_ipv6(host_part)
        return "[%s]%s" % (fmt_ip, ("%" + zone) if zone else "")
    except ValueError:
        return None


def _normalize_ss_local(raw):
    """Normalize ss Local Address:Port including zoned IPv6 and plain * addresses."""
    if not raw:
        return None
    if raw == "*":
        return "*"
    if ":" in raw:
        addr_part, _, port_part = raw.rpartition(":")
        if _valid_port(port_part):
            norm_addr = _parse_ss_addr(addr_part)
            if norm_addr is not None:
                return "%s:%s" % (norm_addr, port_part)
    return _parse_ss_addr(raw)


def collect_ports(timeout):
    ok, out_bytes, err = _run_program("ss", ["-H", "-l", "-t", "-u", "-n", "-p"], timeout)
    if not ok:
        return {"status": "unavailable", "items": {}, "notes": [err]}
    by_key = {}
    bad_lines = 0
    for raw_line in _split_raw_lines(out_bytes):
        line = raw_line.decode("utf-8", errors="replace")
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
        local_addr = _normalize_ss_local(parts[4])
        if local_addr is None:
            bad_lines += 1
            continue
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
        with open(mounts_path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        return {
            "status": "unavailable",
            "items": {},
            "notes": ["could not read %s: %s" % (mounts_path, _one_line(exc))],
        }
    items = {}
    bad_lines = 0
    for raw_line in _split_raw_lines(raw):
        line = raw_line.decode("utf-8", errors="replace")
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


def _read_account_file(path, prefix, items_lists):
    """Read /etc/passwd or /etc/group, keeping only <prefix>:<name> -> integer id(s)."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        return False, 0, "could not read %s: %s" % (path, _one_line(exc))
    bad = 0
    for raw_line in _split_raw_lines(raw):
        if not raw_line.strip():
            continue
        parts = raw_line.split(b":")
        if len(parts) < 3 or not parts[0] or not _ASCII_DIGITS_RE.match(parts[2]):
            bad += 1
            continue
        name = parts[0].decode("utf-8", errors="replace")
        items_lists.setdefault(prefix + name, []).append(int(parts[2]))
    return True, bad, ""


def collect_accounts(root):
    items_lists = {}
    notes = []
    sources_ok = 0
    parse_issues = False

    for rel_parts, prefix, label in (
        (("etc", "passwd"), "user:", "/etc/passwd"),
        (("etc", "group"), "group:", "/etc/group"),
    ):
        path = os.path.join(root, *rel_parts)
        ok, bad, err = _read_account_file(path, prefix, items_lists)
        if ok:
            sources_ok += 1
            if bad:
                parse_issues = True
                # Never echo raw passwd/group fields into notes.
                notes.append("%s had %d malformed line(s)" % (label, bad))
        else:
            notes.append(err)

    items = {}
    for key in sorted(items_lists):
        nums = items_lists[key]
        items[key] = nums[0] if len(nums) == 1 else nums

    if sources_ok == 0:
        status = "unavailable"
    elif sources_ok == 2 and not parse_issues:
        status = "ok"
    else:
        status = "incomplete"
    return {"status": status, "items": items, "notes": notes}


def take_snapshot(root="/", timeout=DEFAULT_TIMEOUT):
    return {
        "schema": SCHEMA_VERSION,
        "host": get_host_name(root=root),
        "taken": _utc_now(),
        "topics": {
            "packages": collect_packages(timeout),
            "services": collect_services(timeout),
            "ports": collect_ports(timeout),
            "mounts": collect_mounts(root),
            "accounts": collect_accounts(root),
        },
    }


def _same_path_or_file(path_a, path_b):
    abs_a = os.path.abspath(path_a)
    abs_b = os.path.abspath(path_b)
    if abs_a == abs_b:
        return True
    if os.path.realpath(abs_a) == os.path.realpath(abs_b):
        return True
    try:
        return os.path.samefile(abs_a, abs_b)
    except OSError:
        return False


def _check_output_path(path, forbidden_inputs=()):
    """Validate an output path: never overwrite input files, symlinks, devices, pipes, or dirs."""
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
        st = None
    except OSError as exc:
        raise SnapshotError("cannot inspect output path %s: %s" % (path, _one_line(exc)))
    if st is not None:
        if stat.S_ISLNK(st.st_mode):
            raise SnapshotError("refusing to write through symbolic link: %s" % path)
        if stat.S_ISDIR(st.st_mode):
            raise SnapshotError("refusing to overwrite directory: %s" % path)
        if stat.S_ISFIFO(st.st_mode):
            raise SnapshotError("refusing to overwrite pipe: %s" % path)
        if stat.S_ISCHR(st.st_mode) or stat.S_ISBLK(st.st_mode):
            raise SnapshotError("refusing to overwrite device: %s" % path)
        if not stat.S_ISREG(st.st_mode):
            raise SnapshotError("refusing to overwrite non-regular file: %s" % path)
    for inp in forbidden_inputs:
        if inp and _same_path_or_file(abs_path, inp):
            raise SnapshotError("refusing to overwrite input file: %s" % path)
    return abs_path


def write_file_atomic_0600(path, data_bytes, forbidden_inputs=()):
    """Write data_bytes completely or not at all with mode 0600, refusing symlinks/devices/pipes/inputs."""
    abs_path = _check_output_path(path, forbidden_inputs=forbidden_inputs)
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
        # Re-check right before atomic replace so a symlink/pipe/device placed at FILE is refused.
        _check_output_path(abs_path, forbidden_inputs=forbidden_inputs)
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


def _reject_json_constant(token):
    raise ValueError("invalid JSON constant %r" % token)


def _validate_topic_item(tname, key, val, label, path):
    if type(key) is not str or not key.strip():
        raise SnapshotError("%s snapshot %s topic %r has invalid item key" % (label, path, tname))
    if tname == "packages":
        if type(val) is not list or not val or any(type(x) is not str or not x.strip() for x in val):
            raise SnapshotError(
                "%s snapshot %s topic %r item %r must be a non-empty list of strings"
                % (label, path, tname, key)
            )
    elif tname == "services":
        if type(val) is not str or not val.strip():
            raise SnapshotError(
                "%s snapshot %s topic %r item %r must be a non-empty string"
                % (label, path, tname, key)
            )
    elif tname == "ports":
        if type(val) is not list or any(type(x) is not str for x in val):
            raise SnapshotError(
                "%s snapshot %s topic %r item %r must be a list of strings"
                % (label, path, tname, key)
            )
    elif tname == "mounts":
        if type(val) is not str or not val.strip():
            raise SnapshotError(
                "%s snapshot %s topic %r item %r must be a non-empty string"
                % (label, path, tname, key)
            )
    elif tname == "accounts":
        if type(val) is int and val >= 0:
            return
        if type(val) is list and val and all(type(x) is int and x >= 0 for x in val):
            return
        raise SnapshotError(
            "%s snapshot %s topic %r item %r must be a non-negative integer or list of non-negative integers"
            % (label, path, tname, key)
        )


def load_snapshot(path, label):
    """Load and strictly validate a schema-1 snapshot file."""
    try:
        st = os.stat(path)
    except OSError as exc:
        raise SnapshotError("cannot read %s snapshot %s: %s" % (label, path, _one_line(exc)))
    if not stat.S_ISREG(st.st_mode):
        raise SnapshotError("%s snapshot %s is not a regular file" % (label, path))
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except OSError as exc:
        raise SnapshotError("cannot read %s snapshot %s: %s" % (label, path, _one_line(exc)))
    except UnicodeDecodeError as exc:
        raise SnapshotError("%s snapshot %s is not valid UTF-8: %s" % (label, path, _one_line(exc)))
    try:
        data = json.loads(raw, parse_constant=_reject_json_constant)
    except ValueError as exc:
        raise SnapshotError("%s snapshot %s is not valid JSON: %s" % (label, path, _one_line(exc)))
    if type(data) is not dict:
        raise SnapshotError("%s snapshot %s is not a snapshot object" % (label, path))
    expected_top = {"schema", "host", "taken", "topics"}
    extra_top = set(data.keys()) - expected_top
    if extra_top:
        raise SnapshotError(
            "%s snapshot %s has unexpected key(s): %s" % (label, path, ", ".join(sorted(extra_top)))
        )
    schema = data.get("schema")
    if type(schema) is not int:
        raise SnapshotError("%s snapshot %s is missing integer schema version" % (label, path))
    if schema != SCHEMA_VERSION:
        raise SnapshotError(
            "%s snapshot %s has unsupported schema version %d (expected %d)"
            % (label, path, schema, SCHEMA_VERSION)
        )
    host = data.get("host")
    if type(host) is not str or not host.strip() or "\n" in host or "\r" in host:
        raise SnapshotError("%s snapshot %s has invalid host name" % (label, path))
    taken = data.get("taken")
    if type(taken) is not str or not _TIMESTAMP_RE.match(taken):
        raise SnapshotError("%s snapshot %s has invalid taken timestamp" % (label, path))
    try:
        datetime.datetime.strptime(taken, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise SnapshotError("%s snapshot %s has invalid taken timestamp" % (label, path))
    topics = data.get("topics")
    if type(topics) is not dict or not topics:
        raise SnapshotError("%s snapshot %s is missing topics" % (label, path))
    expected_topic_keys = {"status", "items", "notes"}
    for tname, tdata in topics.items():
        if type(tname) is not str or tname not in TOPICS:
            raise SnapshotError("%s snapshot %s has invalid topic name %r" % (label, path, tname))
        if type(tdata) is not dict:
            raise SnapshotError("%s snapshot %s topic %r is not an object" % (label, path, tname))
        if set(tdata.keys()) != expected_topic_keys:
            raise SnapshotError(
                "%s snapshot %s topic %r must have keys status, items, notes" % (label, path, tname)
            )
        status = tdata["status"]
        if type(status) is not str or status not in VALID_STATUSES:
            raise SnapshotError(
                "%s snapshot %s topic %r has invalid status %r" % (label, path, tname, status)
            )
        items = tdata["items"]
        if type(items) is not dict:
            raise SnapshotError("%s snapshot %s topic %r items must be an object" % (label, path, tname))
        notes = tdata["notes"]
        if type(notes) is not list or any(type(n) is not str for n in notes):
            raise SnapshotError("%s snapshot %s topic %r notes must be a list of strings" % (label, path, tname))
        for key, val in items.items():
            _validate_topic_item(tname, key, val, label, path)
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
    """Compare two validated snapshots in COMPARE_TOPICS order.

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

    differences = []
    not_compared = []
    not_compared_rows = []
    compared_topics = []

    for topic in COMPARE_TOPICS:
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


def _csv_needs_quote(text):
    if not text:
        return False
    if text[0] in _CSV_DANGEROUS_START:
        return True
    if _CSV_LINE_FORMULA_RE.match(text):
        return True
    if "\n" in text or "\r" in text:
        for line in re.split(r"[\r\n]+", text):
            if _CSV_LINE_FORMULA_RE.match(line):
                return True
    return False


def _csv_value(val):
    if val is None:
        return ""
    if isinstance(val, list):
        text = ", ".join(str(x) for x in val)
    else:
        text = str(val)
    if _csv_needs_quote(text):
        return "'" + text
    return text


def format_compare_lines(before, after, result, max_per_topic=0):
    """Render plain-word comparison lines, safe against control characters.

    Not-compared topics are always shown above entries. Topics appear in
    COMPARE_TOPICS order with new/gone/changed counts and optional per-topic cap.
    """
    lines = []
    b_host = _safe_text(before["host"])
    a_host = _safe_text(after["host"])
    b_taken = _safe_text(before["taken"])
    a_taken = _safe_text(after["taken"])
    if before["host"] == after["host"]:
        lines.append("Host: %s (%s -> %s)" % (b_host, b_taken, a_taken))
    else:
        lines.append("Hosts: %s (%s) -> %s (%s)" % (b_host, b_taken, a_host, a_taken))

    diffs = result["differences"]
    not_compared = result["not_compared"]
    compared = result["compared_topics"]

    if not_compared:
        lines.append("Not compared:")
        for item in not_compared:
            lines.append("  %s" % _safe_text(item))

    if diffs:
        by_topic = {}
        for row in diffs:
            by_topic.setdefault(row["topic"], []).append(row)
        for topic in compared:
            rows = by_topic.get(topic, [])
            t_new = sum(1 for r in rows if r["change"] == "new")
            t_gone = sum(1 for r in rows if r["change"] == "gone")
            t_chg = sum(1 for r in rows if r["change"] == "changed")
            lines.append("%s: %d new, %d gone, %d changed" % (topic, t_new, t_gone, t_chg))
            shown = rows[:max_per_topic] if max_per_topic > 0 else rows
            for row in shown:
                chg = row["change"]
                key = _safe_text(row["key"])
                if chg == "new":
                    lines.append("  new     %s: %s" % (key, _safe_text(_format_value(row["after"]))))
                elif chg == "gone":
                    lines.append("  gone    %s: %s" % (key, _safe_text(_format_value(row["before"]))))
                else:
                    lines.append(
                        "  changed %s: %s -> %s"
                        % (key, _safe_text(_format_value(row["before"])), _safe_text(_format_value(row["after"])))
                    )
            if max_per_topic > 0 and len(rows) > max_per_topic:
                lines.append("  and %d more" % (len(rows) - max_per_topic))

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
    else:
        lines.append(
            "No differences across all %d topics (%s)." % (len(compared), ", ".join(compared))
        )

    return lines


def format_compare_text(before, after, result, max_per_topic=0):
    return "\n".join(format_compare_lines(before, after, result, max_per_topic=max_per_topic)) + "\n"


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


def _validate_snapshot_dir_string(raw_dir):
    """Validate that raw_dir is strictly below BASE_SNAPSHOT_DIR with no '..' or bad parts."""
    if not isinstance(raw_dir, str):
        raise SnapshotError("snapshot directory must be a path below %s/" % BASE_SNAPSHOT_DIR)
    cleaned = raw_dir.strip().rstrip("/")
    prefix = BASE_SNAPSHOT_DIR + "/"
    if not cleaned.startswith(prefix) or ".." in cleaned:
        raise SnapshotError(
            "refusing snapshot directory %r: must be below %s/ with no '..'"
            % (raw_dir, BASE_SNAPSHOT_DIR)
        )
    rel = cleaned[len(prefix):]
    if not rel:
        raise SnapshotError("refusing snapshot directory %r: must be below %s/" % (raw_dir, BASE_SNAPSHOT_DIR))
    parts = rel.split("/")
    for seg in parts:
        if not seg or seg in (".", "..") or not _SAFE_SEGMENT_RE.match(seg):
            raise SnapshotError("refusing snapshot directory %r: invalid path segment %r" % (raw_dir, seg))
    return cleaned


def _path_prefixes(abs_path):
    """Yield every non-root prefix from '/' down to abs_path."""
    parts = [p for p in abs_path.split("/") if p]
    cur = ""
    for part in parts:
        cur = cur + "/" + part
        yield cur


def _check_no_symlinks_in_dir_path(target_dir):
    """Refuse if any existing component of target_dir is a symbolic link or non-directory."""
    for prefix in _path_prefixes(target_dir):
        try:
            st = os.lstat(prefix)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise SnapshotError("cannot inspect snapshot path %s: %s" % (prefix, _one_line(exc)))
        if stat.S_ISLNK(st.st_mode):
            raise SnapshotError("refusing snapshot path with symbolic link: %s" % prefix)
        if not stat.S_ISDIR(st.st_mode):
            raise SnapshotError("refusing snapshot path (not a directory): %s" % prefix)


def _ensure_snapshot_dir(target_dir):
    """Create missing directories along target_dir without ever changing an existing dir's mode."""
    _check_no_symlinks_in_dir_path(target_dir)
    for prefix in _path_prefixes(target_dir):
        try:
            st = os.lstat(prefix)
            if stat.S_ISLNK(st.st_mode):
                raise SnapshotError("refusing snapshot path with symbolic link: %s" % prefix)
            if not stat.S_ISDIR(st.st_mode):
                raise SnapshotError("refusing snapshot path (not a directory): %s" % prefix)
            continue
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise SnapshotError("cannot inspect snapshot path %s: %s" % (prefix, _one_line(exc)))

        is_ours = prefix.startswith(BASE_SNAPSHOT_DIR + "/")
        if not is_ours and prefix != BASE_SNAPSHOT_DIR:
            raise SnapshotError("parent directory does not exist: %s" % prefix)
        mode = 0o700 if is_ours else 0o755
        old_umask = os.umask(0o077 if is_ours else 0o022)
        try:
            os.mkdir(prefix, mode)
        except FileExistsError:
            st = os.lstat(prefix)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                raise SnapshotError("refusing snapshot path: %s" % prefix)
        except OSError as exc:
            raise SnapshotError("cannot create directory %s: %s" % (prefix, _one_line(exc)))
        finally:
            os.umask(old_umask)


def _list_before_snapshots(snap_dir):
    """Return regular before-*.json snapshot paths sorted oldest to newest."""
    try:
        entries = os.listdir(snap_dir)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise SnapshotError("cannot list snapshot directory %s: %s" % (snap_dir, _one_line(exc)))
    found = []
    for name in entries:
        if not (name.startswith("before-") and name.endswith(".json")):
            continue
        full = os.path.join(snap_dir, name)
        try:
            st = os.lstat(full)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        found.append((st.st_mtime_ns, name, full))
    found.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in found]


def _unique_stamp(snap_dir, prefixes):
    base = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S-%fZ")
    cand = base
    idx = 0
    while True:
        clash = False
        for pfx, ext in prefixes:
            if os.path.lexists(os.path.join(snap_dir, "%s%s%s" % (pfx, cand, ext))):
                clash = True
                break
        if not clash:
            return cand
        idx += 1
        cand = "%s-%d" % (base, idx)


def run_job(step, snap_dir, timeout, host_label, check=False, root="/", max_per_topic=10):
    """Execute one Ansible job step on the server. Returns (changed, lines)."""
    if step not in ("before", "after"):
        raise SnapshotError("before_after_step must be 'before' or 'after' (got %r)" % step)
    clean_dir = _validate_snapshot_dir_string(snap_dir)
    _check_no_symlinks_in_dir_path(clean_dir)

    label = _safe_text(host_label or get_host_name(root=root))
    safe_dir = _safe_text(clean_dir)
    before_files = _list_before_snapshots(clean_dir)
    newest_before = before_files[-1] if before_files else None

    if step == "after" and newest_before is None:
        return False, [
            "%s: No Before snapshot found in %s. Nothing written; run with before_after_step=before first."
            % (label, safe_dir)
        ]

    if check:
        if step == "before":
            return False, [
                "%s (check mode): would save a Before snapshot in %s (%d existing Before snapshot(s) kept). Nothing written."
                % (label, safe_dir, len(before_files))
            ]
        return False, [
            "%s (check mode): would save an After snapshot in %s and compare with %s. Nothing written."
            % (label, safe_dir, _safe_text(newest_before))
        ]

    if step == "before":
        _ensure_snapshot_dir(clean_dir)
        stamp = _unique_stamp(clean_dir, (("before-", ".json"),))
        out_path = os.path.join(clean_dir, "before-%s.json" % stamp)
        snap = take_snapshot(root=root, timeout=timeout)
        payload = (json.dumps(snap, indent=2, sort_keys=False) + "\n").encode("utf-8")
        write_file_atomic_0600(out_path, payload, forbidden_inputs=_take_input_paths(root))
        lines = [
            "%s: Before snapshot saved to %s (%d Before snapshot(s) in %s)."
            % (label, _safe_text(out_path), len(before_files) + 1, safe_dir)
        ]
        parts = [
            "%s=%s (%d)" % (t, snap["topics"][t]["status"], len(snap["topics"][t]["items"]))
            for t in COMPARE_TOPICS
        ]
        lines.append("Topics: " + ", ".join(parts))
        for t in COMPARE_TOPICS:
            t_notes = snap["topics"][t]["notes"]
            if t_notes:
                lines.append("Note - %s: %s" % (t, "; ".join(_safe_text(n) for n in t_notes)))
        return True, lines

    # step == "after" and newest_before exists
    before_snap = load_snapshot(newest_before, "before")
    after_snap = take_snapshot(root=root, timeout=timeout)
    result = compare_snapshots(before_snap, after_snap, other_host=False)

    _ensure_snapshot_dir(clean_dir)
    stamp = _unique_stamp(clean_dir, (("after-", ".json"), ("compare-", ".json"), ("compare-", ".csv")))
    after_path = os.path.join(clean_dir, "after-%s.json" % stamp)
    json_path = os.path.join(clean_dir, "compare-%s.json" % stamp)
    csv_path = os.path.join(clean_dir, "compare-%s.csv" % stamp)

    forbidden = [newest_before] + list(_take_input_paths(root))
    write_file_atomic_0600(
        after_path,
        (json.dumps(after_snap, indent=2, sort_keys=False) + "\n").encode("utf-8"),
        forbidden_inputs=forbidden,
    )
    json_doc = {
        "differences": result["differences"],
        "not_compared": result["not_compared"],
    }
    write_file_atomic_0600(
        json_path,
        (json.dumps(json_doc, indent=2, sort_keys=False) + "\n").encode("utf-8"),
        forbidden_inputs=forbidden + [after_path],
    )
    write_file_atomic_0600(
        csv_path,
        render_csv_bytes(result),
        forbidden_inputs=forbidden + [after_path, json_path],
    )

    lines = [
        "%s: After snapshot saved to %s (compared with %s)."
        % (label, _safe_text(after_path), _safe_text(newest_before))
    ]
    lines.extend(format_compare_lines(before_snap, after_snap, result, max_per_topic=max_per_topic))
    lines.append("Full result (JSON): %s" % _safe_text(json_path))
    lines.append("Full result (CSV): %s" % _safe_text(csv_path))
    return True, lines


def _take_input_paths(root):
    return (
        os.path.join(root, "etc", "hostname"),
        os.path.join(root, "etc", "passwd"),
        os.path.join(root, "etc", "group"),
        os.path.join(root, "proc", "self", "mounts"),
    )


def _positive_timeout(raw):
    try:
        val = float(raw)
    except ValueError:
        raise argparse.ArgumentTypeError("timeout must be a positive number")
    if val <= 0 or val != val or val == float("inf"):
        raise argparse.ArgumentTypeError("timeout must be a positive finite number")
    return val


def _non_negative_int(raw):
    try:
        val = int(raw)
    except ValueError:
        raise argparse.ArgumentTypeError("value must be a non-negative integer")
    if val < 0:
        raise argparse.ArgumentTypeError("value must be a non-negative integer")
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
    p_cmp.add_argument(
        "--max-per-topic",
        default=0,
        type=_non_negative_int,
        metavar="N",
        help="Show at most N entries per topic (0 = all).",
    )

    p_job = sub.add_parser("job", help="Run one Ansible Before/After job step on the server.")
    p_job.add_argument("--step", required=True, choices=("before", "after"), help="Job step.")
    p_job.add_argument("--dir", required=True, dest="snap_dir", metavar="DIR", help="Snapshot directory.")
    p_job.add_argument("--timeout", default=DEFAULT_TIMEOUT, type=_positive_timeout, metavar="SECONDS")
    p_job.add_argument("--host-label", default="", metavar="HOST")
    p_job.add_argument("--root", default="/", metavar="DIR")
    p_job.add_argument("--max-per-topic", default=10, type=_non_negative_int, metavar="N")
    p_job.add_argument("--check", action="store_true", help="Preview without writing.")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "take":
            inputs = _take_input_paths(args.root)
            _check_output_path(args.out, forbidden_inputs=inputs)
            snap = take_snapshot(root=args.root, timeout=args.timeout)
            payload = (json.dumps(snap, indent=2, sort_keys=False) + "\n").encode("utf-8")
            write_file_atomic_0600(args.out, payload, forbidden_inputs=inputs)
            return 0

        if args.command == "compare":
            inputs = (args.before, args.after)
            if args.json_out is not None:
                _check_output_path(args.json_out, forbidden_inputs=inputs)
            if args.csv_out is not None:
                _check_output_path(args.csv_out, forbidden_inputs=inputs)
            if (
                args.json_out is not None
                and args.csv_out is not None
                and _same_path_or_file(args.json_out, args.csv_out)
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
                    forbidden_inputs=inputs,
                )
            if args.csv_out is not None:
                write_file_atomic_0600(args.csv_out, render_csv_bytes(result), forbidden_inputs=inputs)

            _write_stream(sys.stdout, format_compare_text(before, after, result, max_per_topic=args.max_per_topic))
            if result["differences"]:
                return 1
            if result["not_compared"]:
                return 3
            return 0

        if args.command == "job":
            changed, lines = run_job(
                step=args.step,
                snap_dir=args.snap_dir,
                timeout=args.timeout,
                host_label=args.host_label,
                check=args.check,
                root=args.root,
                max_per_topic=args.max_per_topic,
            )
            marker = json.dumps({"changed": bool(changed), "lines": lines}, separators=(",", ":"), sort_keys=True)
            _write_stream(sys.stdout, "__SA_BA_RESULT__ %s\n" % marker)
            return 0

        raise SnapshotError("unknown command: %s" % args.command)
    except SnapshotError as exc:
        msg = _one_line(exc)
        if getattr(args, "command", None) == "job":
            _write_stream(sys.stdout, "__SA_BA_ERROR__ %s\n" % msg)
        _write_stream(sys.stderr, "error: %s\n" % msg)
        return 2
    except Exception as exc:
        msg = _one_line(exc)
        if getattr(args, "command", None) == "job":
            _write_stream(sys.stdout, "__SA_BA_ERROR__ %s\n" % msg)
        _write_stream(sys.stderr, "error: %s\n" % msg)
        return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        _write_stream(sys.stderr, "error: interrupted\n")
        sys.exit(2)
