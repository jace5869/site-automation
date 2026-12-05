# -*- coding: utf-8 -*-
"""What the fapolicyd job reads with (roles/fapolicyd_rules, roles/fapolicyd_fix): the
audit log's fapolicyd events (ausearch --input-logs -m FANOTIFY -i, or raw), the file each was about, a block told apart from an
audited allow (permissive mode answers allow and keeps the audit bit: a would-be denial is resp=allow with a deny
rule's number), the allow rule for a group, the review of the rules files in place, the fapolicyd package's own owner
and modes. Standard library only."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import os
import re
import subprocess

DB_SAYS = re.compile(r"db_max_size needs to be increased|might want to increase db_max_size|trust DB full|failed to grow trust DB")
CAPACITY = re.compile(r"Trust database at (\d+)% capacity - might want to increase")
JOURNAL_PREFIX = re.compile(r"^\d+\.\d+\s+\S+\s+\S+:\s+")
DB_AUTO_FIX = "look at the disk under /var/lib/fapolicyd and the trust files' size"

EXEC_CALLS = ("execve", "execveat", "uselib")
# folders a rule's dir= must never open: everything the host itself runs is under them
SYSTEM_DIRS = ("/", "/bin/", "/sbin/", "/usr/", "/usr/bin/", "/usr/sbin/", "/usr/lib/", "/usr/lib64/", "/usr/libexec/",
               "/usr/local/", "/usr/local/bin/", "/usr/local/sbin/", "/usr/local/lib/", "/usr/local/lib64/", "/lib/",
               "/lib64/", "/etc/", "/tmp/", "/var/", "/var/tmp/", "/dev/", "/dev/shm/", "/run/", "/home/", "/root/", "/opt/")
# everything under these is the host's own (RPM-owned files there are trusted already) ...
SYSTEM_ROOTS = ("/usr/", "/lib/", "/lib64/", "/bin/", "/sbin/", "/etc/")
# ... and under these a user may write
USER_ROOTS = ("/home/", "/run/user/", "/tmp/", "/var/tmp/", "/dev/shm/")
# fapolicyd's own rules files, in the order fagenrules takes them: 41 and 43 deny untrusted libraries and programs
STOCK_RULES = ("10-languages.rules", "20-dracut.rules", "21-updaters.rules", "30-patterns.rules", "40-bad-elf.rules",
               "41-shared-obj.rules", "42-trusted-elf.rules", "43-known-elf.rules", "70-trusted-lang.rules", "72-shell.rules",
               "90-deny-execute.rules", "95-allow-open.rules")
LAST_BEFORE_DENY = "41-shared-obj.rules"              # a site file must sort before this one to allow untrusted files
KV = re.compile(r'(\w+)=("[^"]*"|\S+)')
SAFE = re.compile(r"^/[A-Za-z0-9._+@%:,/=~-]*$")         # a value a rule can hold (no space, no quote)
CGROUP_ID = re.compile(r"(?:libpod-|docker-|crio-|containers/)([0-9a-f]{12,64})")
RULE = re.compile(r"^(allow|allow_audit|allow_syslog|allow_log|deny|deny_audit|deny_syslog|deny_log)\s+perm=(\S+)\s+(.+?)\s*:\s*(.+)$")
DEV = re.compile(r"^[0-9a-fA-F]+:[0-9a-fA-F]+$")


def run(args, timeout):
    """(rc, stdout text, stderr text); rc 124 on timeout, 127 when it is not there."""
    try:
        p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        return 127, "", str(e)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        return 124, "", "timed out after %d seconds" % timeout
    return p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def parse_events(text):
    """ausearch -i output -> [{syscall: {...}, paths: [{...}], cwd: str, fan: {...}, time: str}], one per event."""
    events, cur = [], None
    for line in text.splitlines():
        if line.startswith("----"):
            if cur:
                events.append(cur)
            cur = None
            continue
        if line.startswith("node="):                   # 1.158.0 gate: name_format=hostname (STIG) writes node=<host> first
            line = line.split(" ", 1)[1] if " " in line else ""
        if not line.startswith("type="):
            continue
        kind = line[5:].split(" ", 1)[0]
        head, _, body = line.partition(" : ")
        if not body and "): " in line:                 # ausearch without -i: msg=audit(...): k=v ...
            head, _, body = line.partition("): ")
        m = re.search(r"msg=audit\(([^)]*)\)", head)
        stamp = m.group(1).rsplit(":", 1)[0] if m else ""
        if cur is None:
            cur = {"syscall": {}, "paths": [], "cwd": "", "fan": {}, "time": stamp.rsplit(".", 1)[0], "proctitle": ""}
        kv = dict((k, v.strip('"')) for k, v in KV.findall(body))
        if kind == "SYSCALL":
            cur["syscall"] = kv
        elif kind == "PATH":
            cur["paths"].append(kv)
        elif kind == "CWD":
            cur["cwd"] = kv.get("cwd", "")
        elif kind == "FANOTIFY":
            cur["fan"] = kv
        elif kind == "PROCTITLE":
            cur["proctitle"] = proctitle_text(body.partition("proctitle=")[2])
    if cur:
        events.append(cur)
    return [e for e in events if e["fan"]]


def proctitle_text(value):
    """A PROCTITLE record's value as the command line: ausearch -i writes it as text; without -i it is hex, the arguments
    split by NUL bytes (or quoted text when it had no space)."""
    v = str(value or "").strip()
    if v.startswith('"') and v.endswith('"') and len(v) > 1:
        return v[1:-1]
    if v and len(v) % 2 == 0 and re.match(r"^[0-9A-Fa-f]+$", v):
        try:
            return " ".join(x for x in bytes.fromhex(v).decode("utf-8", "replace").split("\0") if x)
        except ValueError:
            return v
    return v


def from_memory(exe):
    """1.157.0: the program has no file of its own to name - it runs from memory (exe=/: a container runtime running a
    copy of itself, a memfd, a deleted file)."""
    exe = str(exe or "")
    return exe == "/" or exe.startswith("/memfd:") or exe.endswith(" (deleted)")


def real_exe(exe, isfile=os.path.isfile):
    """1.157.0: exe= may name it - an existing regular file on this host (never '/', a memfd, a deleted file, a
    container's own path that names nothing here)."""
    if from_memory(exe) or not str(exe or "").startswith("/"):
        return False
    try:
        return bool(isfile(exe))
    except (OSError, ValueError):
        return False


def proctitle_program(e):
    """The program of the event's command line (its first word), '' when the record has none."""
    return (str(e.get("proctitle") or "").split() or [""])[0]


def program_label(exe, proctitle=""):
    """1.157.0: a program as a report shows it - one run from memory says so, with its command line's program."""
    exe = str(exe or "")
    if exe and from_memory(exe) and exe.startswith("/"):
        prog = (str(proctitle or "").split() or [""])[0]
        return "%s (run from memory%s)" % (exe, (": " + prog) if prog else "")
    return exe


def event_path(e):
    """The file the event was about: (the first PATH record's name, made absolute with the CWD record; its SELinux
    label; the record itself - inode, dev)."""
    paths = sorted(e["paths"], key=lambda p: int(p.get("item", "0")) if str(p.get("item", "0")).isdigit() else 0)
    for p in paths:
        name = p.get("name", "")
        if name and name not in ("(null)", "?"):
            if not name.startswith("/") and e["cwd"].startswith("/"):
                name = os.path.normpath(os.path.join(e["cwd"], name))
            return name, p.get("obj", ""), p
    return "", "", {}


def same_file(path, rec):
    """The file at path on the host is the one the audit record is about - the same inode (and device, when the
    record has one): a host file, bind-mounted into the container at the same path. False for a file inside an image:
    its path in the record is the container's, and names nothing - or another file - on the host."""
    if not path.startswith("/"):
        return False
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return False
    inode = str(rec.get("inode", ""))
    if not inode.isdigit() or int(inode) != st.st_ino:
        return False
    dev = str(rec.get("dev", ""))
    if DEV.match(dev):
        major, minor = (int(x, 16) for x in dev.split(":"))
        return (os.major(st.st_dev), os.minor(st.st_dev)) == (major, minor)
    return True


def storage_conf(text):
    """podman's storage.conf -> (graphroot, rootless_storage_path) - podman's own defaults when not set."""
    graph, rootless = "/var/lib/containers/storage", ""
    for line in (text or "").splitlines():
        m = re.match(r'^\s*(graphroot|rootless_storage_path)\s*=\s*"?([^"#]*?)"?\s*(#.*)?$', line)
        if m and m.group(2).strip():
            if m.group(1) == "graphroot":
                graph = m.group(2).strip()
            else:
                rootless = m.group(2).strip()
    return graph.rstrip("/") or "/var/lib/containers/storage", rootless.rstrip("/")


def user_storage(user, rootless):
    """A user's own (rootless) podman storage: storage.conf's rootless_storage_path for them, or podman's default."""
    own = (rootless.replace("$HOME", user.get("home", "")).replace("$USER", user.get("name", ""))
           .replace("$UID", str(user.get("uid", ""))).rstrip("/")) if rootless else ""
    return own or (user.get("home", "").rstrip("/") + "/.local/share/containers/storage")


def podman_storage_rules(graph, rootless, users, listdir):
    """[{rule, why, note}]: the container-storage rule of each podman storage on the host that has image layers in it -
    root's (graph), then each user's own (users: [{name, uid, home}]) - offered before fapolicyd blocks a container's
    file. listdir(path) -> its names, or None when it is not there or cannot be read. Pure: testable on its own."""
    out = []
    note = ("every file in container storage, for any program: a file inside an image has no host path of its own to "
            "name, and the image's layers change at each pull")

    def layers(storage):
        return len([n for n in listdir(storage + "/overlay") or [] if n != "l"])    # l: overlay's short links
    for who, storage in [(None, graph)] + [(u, user_storage(u, rootless)) for u in users if u.get("uid", 0) >= 1000]:
        n = layers(storage) if storage.startswith("/") else 0
        if not n:
            continue
        root = storage + "/overlay/"
        if not SAFE.match(root):
            continue
        out.append({"rule": "allow perm=any all : dir=%s" % root, "user": who["name"] if who else "root",
                    "why": "podman on this host: %s's storage %s has %d image layer(s) - the containers' files allowed before "
                           "fapolicyd blocks one" % (who["name"] if who else "root", storage, n),
                    "note": note + ("; %s's own storage: anything they put there may then run - on a STIG host, prefer "
                                    "rootful containers (quadlet units)" % who["name"] if who else "")})
    return out


def storage_rule(path, exe, user, graph, rootless):
    """The rule for a file in container storage, and its note. user: {name, uid, home} of the denial's user (None =
    root, or not known). Docker's storage when the program or the file is under /var/lib/docker; the user's own
    rootless storage when the denial is a user's and that storage exists; root's otherwise - the overlay folder (every
    image's and container's files), or the volumes folder when the file is there."""
    note = ("every file in container storage, for any program: a file inside an image has no host path of its own to "
            "name (the audit log holds the container's path, and the image's layer changes at each pull)")
    if path.startswith("/var/lib/docker/") or exe.startswith("/var/lib/docker/"):
        root = "/var/lib/docker/overlay2/"
    elif path.startswith("/run/containers/storage/"):
        root = "/run/containers/storage/"
    else:
        root = graph + "/overlay/"
        if path.startswith(graph + "/volumes/"):
            root = graph + "/volumes/"
        if user and user.get("uid", 0) >= 1000:
            own = user_storage(user, rootless)
            if own.startswith("/") and os.path.isdir(own):
                root = own + ("/volumes/" if path.startswith(own + "/volumes/") else "/overlay/")
                note += ("; %s's own storage: anything they put there may then run - on a STIG host, prefer rootful "
                         "containers (quadlet units)" % user.get("name", "the user"))
    if not SAFE.match(root):
        return "", "the storage path has a character a rule cannot hold: add a rule by hand"
    return "allow perm=any all : dir=%s" % root, note


def perm_of(syscall):
    return "execute" if syscall in EXEC_CALLS else ("open" if syscall else "any")


def why_container(e, path, obj, labels, programs, paths, cgroup_of):
    """Why this denial is a container's ([] = it is not)."""
    sc = e["syscall"]
    why = []
    if labels and (labels.search(sc.get("subj", "")) or labels.search(obj)):
        why.append("container SELinux label")
    exe = sc.get("exe", "")
    if os.path.basename(exe) in programs:
        why.append("container program %s" % os.path.basename(exe))
    if any(p.search(path) or p.search(exe) for p in paths):
        why.append("container storage")
    cid = cgroup_of(sc.get("pid", "")) or cgroup_of(sc.get("ppid", ""))
    if cid:
        why.append("container cgroup")
    return why, cid


def propose(exe, path, perm, scope, with_exe, isfile=os.path.isfile):
    """(the narrowest allow rule for this group, or '', and a note why not / what it opens). 1.157.0: exe= only for a
    program that is a file on this host - one run from memory (exe=/, a memfd, deleted) or a container's own path is for a
    person, never exe=/ (and never all, which would open the file to every program)."""
    if with_exe and not real_exe(exe, isfile):
        if from_memory(exe):
            return "", "the program runs from memory (exe=%s): no rule can name it - decide by hand" % exe
        if not str(exe or "").startswith("/"):
            return "", "the program's full path is not in the audit record: decide by hand"
        return "", "the program %s is not a file on this host (a container's own path): no rule can name it - decide by hand" % exe
    if not path.startswith("/"):
        return "", "the file's full path is not in the audit record: add a rule by hand"
    obj = "path=%s" % path
    note = ""
    if scope == "dir":
        d = os.path.dirname(path).rstrip("/") + "/"
        if d in SYSTEM_DIRS:
            note = "a file's rule, not its folder's: %s is a system folder" % d
        else:
            obj = "dir=%s" % d
    if not SAFE.match(obj.split("=", 1)[1]):
        return "", "the path has a space or a character a rule cannot hold: add a rule by hand"
    subj = "all"
    if with_exe:
        if not SAFE.match(exe):
            return "", "the program's path has a character a rule cannot hold: add a rule by hand"
        subj = "exe=%s" % exe
    if subj == "all":
        note = (note + "; " if note else "") + "any program on the host may then use this file"
    return "allow perm=%s %s : %s" % (perm, subj, obj), note


# 1.157.0: a container runtime that runs a copy of itself from memory (exe=/) and is denied a trusted shared library - the
# rule the field loaded by hand, in its own file: it must sort before the stock rules (the job's 36-site-approved.rules is
# reached after 30-patterns, which denies it first)
RUNTIME_RULES = "05-site-container-runtime.rules"
RUNTIME_RULE = "allow perm=open uid=%s trust=0 comm=%s : ftype=application/x-sharedlib trust=1"
COMM = re.compile(r"^[A-Za-z0-9._+:@-]{1,15}$")
TRUST_YES = ("yes", "1")
TRUST_NO = ("no", "0")
SHARED_LIB = re.compile(r"\.so(\.[0-9.]+)?$")


def uid_number(uid, getpwnam=None):
    """The audit record's uid as a number: raw '0', or ausearch -i's 'root' (looked up); '' when it cannot be told."""
    uid = str(uid or "").strip()
    if uid.isdigit():
        return uid
    if not uid or uid in ("unset", "?", "(none)"):
        return ""
    if uid == "root":
        return "0"
    try:
        import pwd
        return str((getpwnam or pwd.getpwnam)(uid).pw_uid)
    except (KeyError, ImportError, TypeError):
        return ""


def runtime_rule(e, path, obj, labels, programs, parent_of=None, getpwnam=None):
    """1.157.0: (the rule, why) for "container runtime run from memory" - the program has no file (exe=/), it is a
    container's (its SELinux label, or its command line's or parent's program is a container program), it is untrusted
    (subj_trust no) and the file it was denied is a trusted shared library opened (obj_trust yes); ('', why not) when it
    runs from memory but is not that; (None, '') when the program has a file (not this case)."""
    sc, fan = e.get("syscall") or {}, e.get("fan") or {}
    exe = sc.get("exe", "")
    if not from_memory(exe):
        return None, ""
    prog = proctitle_program(e)
    parent = (parent_of(sc.get("ppid", "")) if parent_of else "") or ""
    why = []
    if labels and (labels.search(sc.get("subj", "")) or labels.search(obj or "")):
        why.append("container SELinux label")
    if os.path.basename(prog) in programs:
        why.append("its command line is %s" % os.path.basename(prog))
    if os.path.basename(parent) in programs:
        why.append("its parent is %s" % os.path.basename(parent))
    label = program_label(exe, e.get("proctitle"))
    if not why:
        return "", "%s is not a container's (no container label, program or parent): decide by hand" % label
    if perm_of(sc.get("syscall", "")) != "open":
        return "", "%s was denied running a file, not opening a library: decide by hand" % label
    if str(fan.get("obj_trust", "")).lower() not in TRUST_YES or str(fan.get("subj_trust", "")).lower() not in TRUST_NO:
        return "", "%s: the file is not a trusted one opened by an untrusted program: decide by hand" % label
    if not (SHARED_LIB.search(path or "") or ":lib_t:" in (obj or "")):
        return "", "%s: %s is not a shared library: decide by hand" % (label, path or "?")
    uid = uid_number(sc.get("uid", ""), getpwnam)
    comm = str(sc.get("comm", ""))
    if not uid or not COMM.match(comm):
        return "", "%s: its user (%s) or name (comm=%s) cannot go in a rule: decide by hand" % (label, sc.get("uid", "?"), comm or "?")
    return RUNTIME_RULE % (uid, comm), ("container runtime run from memory (%s): %s, uid %s, comm %s - trusted shared "
                                         "libraries only, in %s (before the stock rules)" % (label, ", ".join(why), uid, comm, RUNTIME_RULES))


# ---- 1.158.0: the container profile ----------------------------------------------------------------------------------
# A rootful container runtime runs a copy of itself from memory (CVE-2019-5736 protection): podman's crun shows exe=/ and
# comm=3 (the memfd's fd number), docker's (containerd's) runc exe=/runc (comm 6 or 7: none in its rules). The copy has no
# file, so it is untrusted, and the stock ld_so pattern rule (30-patterns.rules) denies every open it makes - the
# container never starts, `podman exec` fails. The profile lets that copy OPEN (never execute) only what it needs, in
# its own 04-site-container-profile.rules (before 30-patterns.rules: first match wins). Lab-proven on EL9 (fapolicyd 2.0.1, crun
# 1.29, runc of containerd 2.4): 40 scenarios x 2 runs, zero denials. Rootless podman and rootless docker need none.
PROFILE_FILE = "04-site-container-profile.rules"       # re-gate: its own file, only this job writes it (before 05-)
CRUN_SUBJ = "allow perm=open uid=0 exe=/ comm=3 trust=0"
RUNC_SUBJ = "allow perm=open uid=0 exe=/runc trust=0"
LIBS = "ftype=application/x-sharedlib trust=1"
DEFAULT_STORAGE = "/var/lib/containers/"
PROFILE_BEFORE = "30-patterns.rules"                   # a profile line counts only in a file that sorts before this one
PROFILE_FORM = re.compile(r"^container profile: [A-Za-z0-9._+-]+\.rules - .+ - \d+ rules?$")
JOURNAL_RUNTIME = re.compile(r"(crun|runc|conmon|OCI runtime).*(error while loading shared libraries.*(Operation not permitted|"
                             r"Permission denied)|can't copy bootstrap data to pipe)|error while loading shared libraries: "
                             r"lib\S+: cannot open shared object file: Operation not permitted")


def rules_order(name):
    """fagenrules' order of a rules file's name (digits as numbers)."""
    return [int(c) if c.isdigit() else c for c in re.split(r"(\d+)", os.path.basename(str(name)))]


def norm_rule(line):
    return " ".join(str(line or "").split())


def runtime_of(e):
    """1.158.0: 'crun' (exe=/ with a number for comm - podman's crun from memory), 'runc' (exe=/runc, or runc's memfd -
    docker's or podman's runc from memory) or '' for an audit event."""
    sc = e.get("syscall") or {}
    exe, comm = str(sc.get("exe", "")), str(sc.get("comm", ""))
    if exe == "/runc" or exe.startswith("/memfd:runc"):
        return "runc"
    if exe == "/" and comm.isdigit():
        return "crun"
    if from_memory(exe) and os.path.basename(proctitle_program(e)) in ("crun", "runc"):
        return os.path.basename(proctitle_program(e))
    return ""


def _dir_obj(path):
    """'dir=<path>/' for a folder a profile line may open - never a system folder, never a value a rule cannot hold."""
    d = str(path or "").rstrip("/") + "/"
    if not d.startswith("/") or d in SYSTEM_DIRS or not SAFE.match(d):
        return ""
    return "dir=" + d


def storage_dir(graphroot):
    """1.158.0: the folder crun reads under podman's storage: the graphroot's parent when it ends in /storage
    (/var/lib/containers/storage -> /var/lib/containers/), else the graphroot itself; '' when neither may go in a rule."""
    g = str(graphroot or "").rstrip("/")
    if not g.startswith("/"):
        return ""
    if os.path.basename(g) == "storage":
        d = _dir_obj(os.path.dirname(g))
        if d:
            return d
    return _dir_obj(g)


def run_dir(runroot):
    """1.158.0: podman's runroot as a profile folder - '' when it is under /run/containers/ (in the profile already)."""
    r = str(runroot or "").rstrip("/")
    if r.startswith("/var/run/"):
        r = r[4:]                                              # /var/run is /run: fapolicyd sees the real path
    if not r or r.startswith("/run/containers/") or r == "/run/containers":
        return ""
    return _dir_obj(r)


def container_profile(runtimes, graphroot="", runroot="", podman_runc=False):
    """1.158.0: the container profile for what was found - runtimes: 'crun' and/or 'runc'; graphroot / runroot: root's
    podman storage; podman_runc: podman runs runc (EL8) - runc then reads podman's state too. -> [(comment, [rules])]."""
    groups = []
    store = [d for d in (storage_dir(graphroot),) if d and d != "dir=" + DEFAULT_STORAGE]
    runs = [d for d in (run_dir(runroot),) if d]
    nss = ["path=/etc/passwd", "path=/etc/nsswitch.conf", "dir=/usr/share/zoneinfo/"]
    state = ["dir=/run/containers/", "dir=" + DEFAULT_STORAGE] + store + runs
    extra = (" - storage " + ", ".join(x[4:] for x in store + runs)) if store or runs else ""
    if "crun" in runtimes:
        objs = [LIBS, "path=/etc/ld.so.cache"] + nss + ["dir=/run/crun/"] + state
        groups.append(("crun (podman, root): exe=/ comm=3 - libraries, ld.so.cache, nss files, time zones, runtime state" + extra,
                       ["%s : %s" % (CRUN_SUBJ, o) for o in objs]))
    if "runc" in runtimes:
        objs = [LIBS, "path=/etc/ld.so.cache"]
        what = "runc (docker / containerd, root): exe=/runc - libraries and ld.so.cache only"
        if podman_runc:
            objs += nss + ["dir=/run/runc/"] + state
            what = "runc (podman, and docker if any, root): exe=/runc - libraries, ld.so.cache, nss files, time zones, runtime state" + extra
        groups.append((what, ["%s : %s" % (RUNC_SUBJ, o) for o in objs]))
    return groups


def profile_rules(groups):
    return [r for _, rs in groups for r in rs]


def profile_line(found, groups, file_name=PROFILE_FILE):
    """1.158.0: the one line a person approves for the whole profile - what it is for, so a host whose setup changed gets a
    new line: 'container profile: 04-site-container-profile.rules - podman crun, docker runc - folders /data/containers/
    - 11 rules'."""
    parts = []
    pod = found.get("podman") or {}
    if pod.get("rootful"):
        parts.append("podman %s" % (pod.get("runtime") or "crun"))      # its storage: in the folders (gate)
    if (found.get("docker") or {}).get("rootful"):
        parts.append("docker runc")
    for rt in found.get("seen") or []:
        if not any(rt in p for p in parts):
            parts.append("%s seen denied" % rt)
    n = len(profile_rules(groups))
    # gate: every folder beyond the fixed ones is in the line - another storage or runroot is a new line to approve
    # each runtime's own state folder is fixed only for that runtime (/run/runc/ in crun's lines is a folder to name)
    common = ("dir=/usr/share/zoneinfo/", "dir=/run/containers/", "dir=" + DEFAULT_STORAGE)
    extra = []
    for r in profile_rules(groups):
        subj, o = r.split(" : ", 1)
        own = "dir=/run/crun/" if subj == CRUN_SUBJ else "dir=/run/runc/"
        if o.startswith("dir=") and o not in common and o != own and o[4:] not in extra:
            extra.append(o[4:])
    return "container profile: %s - %s%s - %d rule%s" % (file_name, ", ".join(parts) or "?",
                                                         (" - folders " + " ".join(extra)) if extra else "", n, "" if n == 1 else "s")


PROFILE_HEADER = "# Managed by site-automation (playbooks/fapolicyd.yml): the container profile, approved for this host."


def profile_file_text(groups, kept=()):
    """1.158.0: 04-site-container-profile.rules as the job writes it - its own file, only this job writes it: a header, the
    rules it held already (re-gate 3: the file only grows - kept first, never one taken out), then the profile's new
    rules. Nothing else; no other file is ever rewritten."""
    kept = [norm_rule(k) for k in kept if norm_rule(k)]
    out = [PROFILE_HEADER,
           "# Do not edit: approve the profile in the fapolicyd job and run it. Must sort before 30-patterns.rules.",
           "# Rootful container runtimes run a copy of themselves from memory (exe=/ or exe=/runc), untrusted: the stock",
           "# ld_so pattern rule denies every open it makes. These allow ONLY perm=open (never execute), for root, for that copy.",
           "# Rootless podman and rootless docker need no rule."]
    if kept:
        out += ["", "# approved before (kept: the file only grows)"] + kept
    for what, rules in groups:
        new = [r for r in rules if norm_rule(r) not in kept]
        if new:
            out += ["", "# " + what] + new
    return "\n".join(out) + "\n"


def profile_state(rules, files, loaded=None):
    """1.158.0: each profile rule -> (in place, missing, late, not loaded). files: [(name, text)] of rules.d in place; loaded: the
    rule texts fapolicyd has (fapolicyd-cli --list), None when it cannot say. A rule counts in place only in a file that
    sorts before 30-patterns.rules (first match wins) and, when fapolicyd can say, loaded."""
    early, late = set(), {}
    for name, text in files:
        for x in str(text or "").splitlines():
            x = norm_rule(x)
            if not x or x.startswith("#"):
                continue
            if rules_order(name) < rules_order(PROFILE_BEFORE):
                early.add(x)
            else:
                late.setdefault(x, name)
    have = set(norm_rule(x) for x in loaded) if loaded is not None else None
    inplace, missing, after, unloaded = [], [], [], []
    for r in rules:
        r = norm_rule(r)
        if r in early and (have is None or r in have):
            inplace.append(r)
        else:
            missing.append(r)
            if r in early:
                unloaded.append(r)
            elif r in late:
                after.append("%s (in %s: after %s, never reached)" % (r, late[r], PROFILE_BEFORE))
    return inplace, missing, after, unloaded


def containers_conf_runtime(texts):
    """containers.conf texts, in podman's order (the last one that sets it wins) -> runtime name, '' when none sets it."""
    rt = ""
    for text in texts:
        section = ""
        for line in str(text or "").splitlines():
            s = line.split("#", 1)[0].strip()
            m = re.match(r"^\[(\S+)\]$", s)
            if m:
                section = m.group(1)
                continue
            m = re.match(r'^runtime\s*=\s*"?([A-Za-z0-9._/-]+)"?$', s)
            if m and section == "engine":
                rt = os.path.basename(m.group(1))
    return rt


def storage_runroot(text):
    """podman's storage.conf -> runroot ('' when not set: /run/containers/storage, podman's default)."""
    for line in (text or "").splitlines():
        m = re.match(r'^\s*runroot\s*=\s*"?([^"#]*?)"?\s*(#.*)?$', line)
        if m and m.group(1).strip():
            return m.group(1).strip().rstrip("/")
    return ""


def _values(text):
    """'exe=/x dir=/y/' -> [(name, value)]; 'all' -> [('all', '')]."""
    return [(a.partition("=")[0], a.partition("=")[2]) for a in text.split()]


def review_rules(files, rpm_owned, last_before_deny=LAST_BEFORE_DENY):
    """The rules files in place -> what to tighten: [{file, line, rule, what, status}]. files: [(name, text)], in
    fagenrules' order; rpm_owned(path) -> the package that owns it, or ''. Line 0 is about the file itself."""
    out = []
    seen = {}
    for name, text in files:
        if name in STOCK_RULES:                        # fapolicyd's own: not reviewed
            continue
        allows_untrusted = False
        for no, raw in enumerate(text.splitlines(), 1):
            line = " ".join(raw.split())
            if not line or line.startswith("#"):
                continue
            m = RULE.match(line)
            if not m:
                out.append({"file": name, "line": no, "rule": line, "status": "warning", "what": "not a rule fapolicyd reads: decision perm=... SUBJECT : OBJECT"})
                continue
            decision, perm, subj, obj = m.groups()
            allow = decision.startswith("allow")
            sv, ov = _values(subj), _values(obj)
            findings = []
            # 1.158.0: an untrusted subject (trust=0, a runtime run from memory: exe=/, exe=/runc) is denied by the ld_so
            # pattern rule whatever the file's trust - "RPM-owned, trusted already" never holds for it (the container profile)
            fileless = ("trust", "0") in sv or any(k == "exe" and (v in ("/", "/runc") or v.startswith("/memfd:")) for k, v in sv)
            # re-gate: "adds nothing" only when the subject itself is trusted (trust=1, no exe=/ or memfd); never otherwise
            untrusted = ("trust", "1") not in sv or fileless
            dirs = [v for k, v in ov if k == "dir"]
            if any(("*" in v or "?" in v or "[" in v) for k, v in sv + ov if k in ("dir", "path", "exe", "device")):
                findings.append(("warning", "matches nothing: fapolicyd has no wildcards - name each folder or file"))
                dirs = []                              # what it would open does not matter: it opens nothing
            if allow and subj == "all" and (obj == "all" or ("dir", "/") in ov):
                findings.append(("critical", "allows everything (%s): fapolicyd is off for that - the last rule must be the deny" % perm))
            if allow and any(d in SYSTEM_DIRS or d.startswith(SYSTEM_ROOTS) for d in dirs) and not (("dir", "/") in ov):
                if subj == "all":
                    findings.append(("warning", "any program may then run any untrusted file under a system folder; RPM-owned files "
                                                "there are trusted already (trust=1) - name the file (path=) or the program (exe=)"))
                elif not fileless:
                    findings.append(("info", "untrusted files under a system folder, for that program; RPM-owned files there are trusted already"))
            if allow and subj == "all" and any(d.startswith(USER_ROOTS) for d in dirs):
                findings.append(("warning", "any user who can write there may then run anything they put there"))
            if line in seen:
                findings.append(("info", "repeats line %d of %s" % seen[line]))
            else:
                seen[line] = (no, name)
            if allow and not findings and not untrusted:
                for k, v in ov:
                    if k == "path" and v.startswith("/"):
                        pkg = rpm_owned(v)
                        if pkg:
                            findings.append(("info", "RPM-owned (%s): trusted already, the rule adds nothing" % pkg))
            if allow and ("trust", "1") not in ov and perm in ("any", "execute", "open"):
                allows_untrusted = True
            for st, what in findings:
                out.append({"file": name, "line": no, "rule": line, "status": st, "what": what})
        if allows_untrusted and name not in STOCK_RULES and name > last_before_deny:
            out.append({"file": name, "line": 0, "rule": "", "status": "warning",
                        "what": "sorts after %s: the stock 41-shared-obj and 43-known-elf rules deny untrusted libraries and "
                                "programs before this file is reached - name it 3x-... (the job's own is 35-site-containers.rules)"
                                % last_before_deny})
    return out


# ---- blocks: denied, or would be denied (permissive) --------------------------------------------------------------
DENY_RESP = ("deny", "2", "0x2", "0x02")
ALLOW_RESP = ("allow", "1", "0x1", "0x01")


def fan_rule(fan):
    """The rule number of a FANOTIFY record, as fapolicyd-cli --list numbers them ('' = none). The kernel writes fan_info
    in hex; ausearch -i (audit 3.1 and later) writes it in decimal, with fan_type=rule_info; older audit leaves both as
    the kernel wrote them (fan_type=1, fan_info in hex)."""
    fan = fan or {}
    t, v = str(fan.get("fan_type", "")), str(fan.get("fan_info", ""))
    try:
        if t == "rule_info":
            return str(int(v, 10))
        if t == "1":
            return str(int(v, 16))
    except ValueError:
        pass
    return ""


def block_kind(e, rule_text, permissive):
    """'denied' (resp=deny), 'would deny' (resp=allow - permissive mode answers allow and keeps the audit bit - with a
    deny rule's number, or, without the rule's number - a kernel without rule info, RHEL 8 - any audited allow while
    fapolicyd is permissive), or '' (an allow_audit rule's allow)."""
    fan = e.get("fan") or {}
    resp = str(fan.get("resp", "")).lower()
    if resp in DENY_RESP:
        return "denied"
    if resp not in ALLOW_RESP:
        return ""
    no = fan_rule(fan)
    rule = rule_text.get(no) if no else None
    if rule is not None:
        return "would deny" if rule.startswith("deny") else ""
    return "would deny" if permissive else ""


def rule_list(text):
    """fapolicyd-cli --list -> {rule number: rule text} (the %set lines left out)."""
    found = {}
    for line in str(text).splitlines():
        m = re.match(r"\s*(\d+)\.\s+(.*\S)", line)
        if m:
            found[m.group(1)] = m.group(2)
    return found


# ---- the fapolicyd package's own owner, group and modes -----------------------------------------------------------
def perms_mode(text):
    """'-rw-r--r--' -> 0o644 (the permission bits only)."""
    bits = 0
    for i, ch in enumerate(str(text)[1:10]):
        if ch not in "-ST":
            bits |= 1 << (8 - i)
    return bits


def rpm_reference(text):
    """rpm -q --qf '[%{FILEMODES:perms} %{FILEUSERNAME} %{FILEGROUPNAME} %{FILENAMES}\\n]' fapolicyd ->
    {'dir' | 'trust' | 'trust.d': (owner, group, mode)} for /etc/fapolicyd, its fapolicyd.trust and trust.d."""
    keys = {"/etc/fapolicyd": "dir", "/etc/fapolicyd/fapolicyd.trust": "trust", "/etc/fapolicyd/trust.d": "trust.d"}
    ref = {}
    for line in str(text).splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[3].strip() in keys:
            ref[keys[parts[3].strip()]] = (parts[1], parts[2], perms_mode(parts[0]))
    return ref


def conf_values(text):
    """fapolicyd.conf -> {key: value} (comments and blank lines left out)."""
    out = {}
    for line in str(text).splitlines():
        line = line.split("#", 1)[0].strip()
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out
