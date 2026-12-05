#!/usr/bin/python
# -*- coding: utf-8 -*-
"""fapolicyd's blocks and rules on a Linux host, each change worded as the line someone approves: what it blocked -
or, permissive, would block - with a trust entry (a host file, pinned to its size and hash) or an allow rule (a
container's file) for each; the rules files' clean-up (a repeated rule, a wildcard that matches nothing, a rule for an
RPM-owned file, a rule that opens too much, a file that sorts after the stock deny rules); and permissive mode on or
off. Read-only. Standard library only."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_fapolicyd_rules
short_description: fapolicyd's blocks and rules, and the change for each, for approval
description:
  - Reads fapolicyd's audit events (C(ausearch --input-logs -m FANOTIFY -ts since -i)) - denials (resp=deny), and in permissive mode
    the would-be denials (resp=allow with a deny rule's number; without rule info - RHEL 8 kernels - any audited allow
    while permissive) - grouped by program, file, permission.
  - For each group, the change that lets it through - a trust entry for a host file (pinned to its size and sha256:
    a changed file is a new line), an allow rule for a container's file (as the containers job) - or why a person must
    decide (a file in a folder users can write, ...).
  - A rootful container runtime run from memory (crun exe=/ comm=N, runc exe=/runc) is the container profile's (1.158.0;
    1.157.0 offered one library rule). No other rule ever names exe=/, a memfd, a deleted file or a program that is not a
    file on the host - any other such denial is for a person.
  - 1.158.0 - the container profile. What runs containers here (rootful podman - its runtime crun or runc and its storage,
    from C(podman info) - docker or containerd as root, users with rootless podman or docker) and the rootful runtimes' own
    denials over C(ctr_since) and the journal; the profile's rules (open only, for root's runtime run from memory) that are
    not in a file before 30-patterns.rules, or not loaded, give ONE line
    C(container profile: 04-site-container-profile.rules - <what> - N rules); approved, the job writes its own file (no other).
    Rootless only: nothing. C(containers) in the result says what was found.
  - With C(podman) in C(offer), a host whose podman storage (root's, or a user's own) has images gets the container
    storage's allow rule as a line before fapolicyd blocks anything of theirs - the rule a container's block would get.
  - With C(offer), lines for what was for a person before - a trusted file that changed since (C(update): its trust
    entry updated, pinned to its size and sha256 now), a file trusted as it is but not loaded, or an RPM-owned file that
    still matches its package (C(reload): the trust database reloaded), an RPM-owned file that no longer matches its
    package (C(reinstall): the package reinstalled, the same version), a file over C(hash_max_mb) up to C(large_mb)
    (C(large): hashed, its trust entry). A file in a folder users can write stays for a person.
  - Reviews the rules files (rules.d, fapolicyd's own and those listed in never_edit left out) and proposes their
    clean-up - a rule commented out, a file renamed - saying whether it changes what runs.
  - Proposes permissive = 0 (it is on: a STIG finding) or permissive = 1 (blocks seen while enforcing: to see all it
    would block, blocking nothing, before approving).
  - Changes nothing; a dry run reads too.
options:
  since: {description: "ausearch -ts: recent, today, yesterday, this-week, boot, or a date and time.", type: str, default: today}
  dir: {description: fapolicyd's folder., type: str, default: /etc/fapolicyd}
  own_rules: {description: The rules file (in rules.d) the job writes its allow rules to., type: str, default: 36-site-approved.rules}
  own_trust: {description: The trust file (in trust.d) the job writes its trust entries to., type: str, default: site-approved}
  never_edit: {description: Rules files (in rules.d) the job reviews but never changes., type: list, elements: str, default: [35-site-containers.rules]}
  labels: {description: Regular expression on the SELinux labels of the program and the file that marks a container., type: str, default: ''}
  programs: {description: Container programs (base names)., type: list, elements: str, default: []}
  paths: {description: Regular expressions on the program's or the file's path that mark container storage., type: list, elements: str, default: []}
  user_dirs: {description: "Folders users can write: a blocked file there gets no trust entry (a person decides).", type: list, elements: str, default: [/home/, /run/user/, /tmp/, /var/tmp/, /dev/shm/]}
  ansible_users: {description: "1.79.15 - the users Ansible runs as here (the connecting user; root under become): a rule on their remote tmp is never proposed for removal.", type: list, elements: str, default: []}
  ansible_tmp: {description: "1.79.15 - Ansible's remote_tmp (~ is each user's home).", type: list, elements: str, default: ["~/.ansible/tmp"]}
  hash_max_mb: {description: A file larger than this is not hashed (a person adds it - or large in offer)., type: int, default: 512}
  large_mb: {description: "With large in offer: a file up to this many MB is hashed too, and gets its trust entry.", type: int, default: 4096}
  offer:
    description: "Lines offered for what was for a person before: update, reload, reinstall, large ([] = all for a person); and
      podman: the container storage's rule on a host with podman images, before anything is blocked."
    type: list
    elements: str
    default: [update, reload, reinstall, large, podman]
  max_groups: {description: At most this many groups returned (the most blocked first)., type: int, default: 200}
  timeout: {description: Seconds for each command., type: int, default: 120}
  storage_conf: {description: podman's storage.conf (its storage folders)., type: str, default: /etc/containers/storage.conf}
  ctr_profile: {description: "1.158.0 - offer the container profile (04-site-container-profile.rules) where a rootful runtime runs.", type: bool, default: true}
  ctr_path: {description: "1.158.0 - the folders podman, dockerd, containerd, crun and runc are looked for in.", type: str, default: "/usr/bin:/usr/sbin:/usr/local/bin:/bin:/sbin"}
  ctr_since: {description: "1.158.0 - ausearch -ts for the runtimes' own denials (wider than since; '' = since).", type: str, default: week-ago}
  ctr_journal_days: {description: "1.158.0 - days of the journal read for the runtime's own error (0 = not read).", type: int, default: 7}
  ctr_containers_conf: {description: "1.158.0 - containers.conf files and .d folders, in podman's order (its runtime).", type: list, elements: str}
  ctr_quadlet_dirs: {description: "1.158.0 - root's quadlet folders (a unit there = rootful podman).", type: list, elements: str}
author: site automation
'''

RETURN = r'''
state:
  description: "read, not installed, or not read (with error)."
  type: str
  returned: always
changes:
  description: "Each change with its approval line: [{kind (trust, update, reload, reinstall, rule, remove, rename, permissive), line, why,
    effect}]."
  type: list
  returned: success
blocks:
  description: The blocks, grouped, the most first.
  type: list
  returned: success
'''

import glob
import hashlib
import json
import os
import pwd
import re
import stat
import sys
import time

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_fapolicyd import (
    CGROUP_ID, JOURNAL_RUNTIME, PROFILE_FILE, PROFILE_HEADER, RULE, RUNTIME_RULES, SAFE, STOCK_RULES, block_kind, fan_rule, conf_values,
    container_profile, containers_conf_runtime, event_path, from_memory, norm_rule, parse_events, perm_of, podman_storage_rules,
    profile_file_text, profile_line, profile_rules, profile_state, program_label, propose, review_rules, rpm_reference, rule_list, rules_order,
    run, runtime_of, same_file, storage_conf, storage_rule, storage_runroot, user_storage, why_container)

MIB = 1024 * 1024
# what each review finding becomes: (the change, its effect on what runs)
SAME = "no change in what runs"
RELOAD_LINE = "reload trust database (fapolicyd-cli --update)"
STRICTER = "blocks more: what the rule let through is checked again"
LOOSER = "lets more through: its allow rules are reached"
RENAMED_DENY = "blocks more and lets more through: its allow rules and its deny rules are reached before the stock ones"


def cleanup_of(finding):
    """A review finding -> (kind, effect) of its clean-up, or None when only a person can say (a program's own folder)."""
    what, line = finding.get("what", ""), finding.get("line", 0)
    if line == 0:
        return ("rename", LOOSER) if "sorts after" in what else None
    # what opens too much first: its text names RPM-owned files too
    if "allows everything" in what or "any program may then run" in what or "any user who can write there" in what:
        return ("remove", STRICTER)
    if "repeats line" in what or "matches nothing" in what or what.startswith("RPM-owned") or "not a rule fapolicyd reads" in what:
        return ("remove", SAME)
    return None


# 1.79.15: folders a rule may open that are never Ansible's own tmp, whatever is under them - a rule on them is reviewed as
# any other (its clean-up proposed); one on Ansible's remote tmp itself, under it, or on a folder above it that is not one
# of these (a user's own home, /root too) is never proposed for removal
GENERIC = ("/", "/tmp", "/var/tmp", "/home", "/var", "/run", "/dev/shm", "/usr", "/opt", "/srv")
RULE_PATH = re.compile(r"\b(?:dir|path)=(\S+)")


def _expand(t, home, home_of):
    """~/x -> home/x; ~name/x -> name's home/x; /x as it is; anything else (relative, a variable) -> ''."""
    if t == "~" or t.startswith("~/"):
        return (home.rstrip("/") + t[1:]) if home else ""
    if t.startswith("~"):
        name, _, rest = t[1:].partition("/")
        h = home_of(name)
        return (h.rstrip("/") + ("/" + rest if rest else "")) if h else ""
    return t if t.startswith("/") else ""


def ansible_dirs(users, tmps, home_of):
    """1.79.15: where Ansible puts its module files on this host (remote_tmp of the connecting user, and of root under
    become; ~ is each user's home, ~name that user's) -> [absolute folders]."""
    out = []
    for u in users or [""]:
        home = home_of(u) if u else ""
        for t in tmps or []:
            out.append(_expand(str(t or "").strip(), home, home_of))
    return sorted(set(os.path.normpath(x) for x in out if x))


def needed_by_ansible(rule, dirs):
    """1.79.15: the Ansible folder a rule lets Ansible's module files run from, or '' - such a rule is never proposed for
    removal. Each value of its dir= or path= (a comma list too): any folder named .ansible* (whoever logs in - the login
    user may be one this host cannot tell), Ansible's remote tmp itself, under it, or a folder above it not generic."""
    for vals in RULE_PATH.findall(rule or ""):
        for v in vals.split(","):
            v = os.path.normpath(v.strip()) if v.strip().startswith("/") else ""
            if not v:
                continue
            for a in dirs or []:
                if v == a or v.startswith(a + "/") or (a.startswith(v.rstrip("/") + "/") and v not in GENERIC):
                    return a
            if any(part.startswith(".ansible") for part in v.split("/")):
                return v
    return ""


def renamed(name, existing):
    """99-local.rules -> 39-local.rules: after 30-patterns, before 40-bad-elf and the stock deny rules."""
    base = re.sub(r"^\d+-", "", name)
    for n in range(39, 30, -1):
        new = "%d-%s" % (n, base)
        if new not in existing:
            return new
    return ""


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def trusted_lines(d):
    """{path: (size, sha256, trust file)} from fapolicyd.trust and trust.d/* - 'path size sha256' lines."""
    out = {}
    for f in [os.path.join(d, "fapolicyd.trust")] + sorted(glob.glob(os.path.join(d, "trust.d", "*"))):
        try:
            with open(f) as fh:
                for line in fh:
                    parts = line.strip().rsplit(" ", 2)
                    if len(parts) == 3 and parts[0].startswith("/"):
                        out[parts[0]] = (parts[1], parts[2], f)
        except (IOError, OSError, UnicodeDecodeError):
            continue
    return out


def event_epoch(stamp):
    """ausearch -i's '10/30/2026 08:00:01' (local time) -> seconds, None when it does not read."""
    for fmt in ("%m/%d/%Y %H:%M:%S", "%m/%d/%y %H:%M:%S"):
        try:
            return time.mktime(time.strptime(stamp, fmt))
        except (ValueError, OverflowError):
            continue
    return None


class Reader(object):
    def __init__(self, module):
        self.m = module
        self.p = module.params
        self._cg = {}
        self._rpm = {}
        self._verify = {}

    def cgroup_of(self, pid):
        if not str(pid).isdigit():
            return ""
        if pid not in self._cg:
            try:
                with open("/proc/%s/cgroup" % pid) as f:
                    m = CGROUP_ID.search(f.read())
                self._cg[pid] = m.group(1)[:12] if m else ""
            except (IOError, OSError):
                self._cg[pid] = ""
        return self._cg[pid]

    @staticmethod
    def parent_of(ppid):
        """1.157.0: the parent's program name (/proc/PPID/comm), '' when it is gone."""
        if not str(ppid).isdigit():
            return ""
        try:
            with open("/proc/%s/comm" % ppid) as f:
                return f.read().strip()
        except (IOError, OSError):
            return ""

    def rpm_owned(self, path):
        if path not in self._rpm:
            if len(self._rpm) >= 200:
                return ""
            rc, out, _ = run(["rpm", "-qf", path], 30)
            self._rpm[path] = out.strip().splitlines()[0] if rc == 0 and out.strip() and "not owned" not in out else ""
        return self._rpm[path]

    def rpm_changed(self, pkg, path):
        """True when rpm -V says the package's file is not as installed (its size or digest), False when it is, None when rpm
        cannot say."""
        if pkg not in self._verify:
            if len(self._verify) >= 50:
                return None
            rc, out, _ = run(["rpm", "-V", pkg], 120)
            got = {}
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[-1].startswith("/") and len(parts[0]) >= 9 and parts[0] != "missing":
                    got[parts[-1]] = parts[0]
            self._verify[pkg] = got if rc in (0, 1) else None
        got = self._verify[pkg]
        if got is None:
            return None
        flags = got.get(path, "")
        return bool(flags) and (flags[0] == "S" or flags[2] == "5")

    @staticmethod
    def home_of(name):
        try:
            return pwd.getpwnam(name).pw_dir
        except (KeyError, TypeError):
            return ""

    def users(self):
        """The accounts that may have their own podman storage: uid 1000 and up (not nobody)."""
        try:
            return [{"name": u.pw_name, "uid": u.pw_uid, "home": u.pw_dir} for u in pwd.getpwall()
                    if 1000 <= u.pw_uid < 65534 and u.pw_dir.startswith("/")]
        except Exception:                       # noqa: BLE001
            return []

    @staticmethod
    def listdir(path):
        try:
            return os.listdir(path)
        except (OSError, ValueError):
            return None

    # ---- 1.158.0: the container runtimes on this host, for the container profile ----------------------------------
    def tool(self, name):
        """A container tool's file in ctr_path (the folders it is looked for in), '' when it is not there."""
        for d in str(self.p.get("ctr_path") or "").split(":"):
            f = os.path.join(d, name)
            if d and os.path.isfile(f) and os.access(f, os.X_OK):
                return f
        return ""

    @staticmethod
    def read_text(path):
        try:
            with open(path) as f:
                return f.read()
        except (IOError, OSError, UnicodeDecodeError):
            return ""

    def conf_texts(self):
        """containers.conf and its .d folders, in podman's order (the last that sets a value wins)."""
        out = []
        for c in self.p.get("ctr_containers_conf") or []:
            if os.path.isdir(c):
                out += [self.read_text(os.path.join(c, f)) for f in sorted(self.listdir(c) or []) if f.endswith(".conf")]
            else:
                out.append(self.read_text(c))
        return out

    def podman_info(self, podman, t):
        """podman info as root -> (graphroot, runroot, runtime), '' each it does not say."""
        rc, out, _ = run([podman, "info", "--format", "json"], min(t, 60))
        if rc != 0:
            return "", "", ""
        try:
            info = json.loads(out)
        except ValueError:
            return "", "", ""
        store, host = info.get("store") or {}, info.get("host") or {}
        rt = (host.get("ociRuntime") or {}).get("name") or ""
        return str(store.get("graphRoot") or ""), str(store.get("runRoot") or ""), os.path.basename(str(rt))

    def unit_state(self, unit, t):
        """'enabled', 'active', or '' - a root (system) service of docker or containerd."""
        if run(["systemctl", "is-active", unit], t)[1].strip() == "active":
            return "active"
        return "enabled" if run(["systemctl", "is-enabled", unit], t)[1].strip() == "enabled" else ""

    def containers(self, graph, rootless, runroot, t):
        """What runs containers here: rootful podman (its runtime crun or runc, its storage), docker / containerd as root
        (runc), and the users with rootless podman or docker (nothing to add for them). Read only."""
        found = {"podman": {}, "docker": {}, "rootless": [], "notes": []}
        users = self.users()
        podman = self.tool("podman")
        if podman:
            pod = {"installed": True, "graphroot": graph, "runroot": runroot or "/run/containers/storage"}
            layers = len([n for n in self.listdir(graph + "/overlay") or [] if n != "l"])
            ctrs = len(self.listdir(graph + "/overlay-containers") or [])
            quad = [f for d in self.p.get("ctr_quadlet_dirs") or [] for f in sorted(self.listdir(d) or [])
                    if f.endswith((".container", ".kube", ".pod", ".build", ".image"))]
            why = (["%d image layer(s) in %s" % (layers, graph)] if layers else []) + (["%d container(s)" % ctrs] if ctrs else []) \
                + (["quadlet unit(s): %s" % ", ".join(quad[:3])] if quad else [])
            # gate: a user's own storage with anything in it, whatever its driver (overlay, vfs, ...)
            own = [u["name"] for u in users if self.listdir(user_storage(u, rootless))]
            found["rootless"] += ["%s (podman)" % u for u in own]
            if why:
                pod["rootful"], pod["why"] = True, ", ".join(why)
            elif own:
                pod["rootful"], pod["why"] = False, "rootless only (%s): nothing to add" % ", ".join(own)
            else:
                pod["rootful"], pod["why"] = True, "installed, no containers yet: root's first container would be denied"
            # podman info only where root's storage is set up (images, containers): elsewhere - unused, or a quadlet unit
            # staged but never started - it would set up root's storage (a read-only job)
            if layers or ctrs:
                g, r, rt = self.podman_info(podman, t)
                pod["info"] = bool(g or r or rt)
                if g.startswith("/"):
                    pod["graphroot"] = os.path.realpath(g)
                if r.startswith("/"):
                    pod["runroot"] = r
                pod["runtime"] = rt if rt in ("crun", "runc") else ""
            pod["runtime"] = pod.get("runtime") or containers_conf_runtime(self.conf_texts()) \
                or ("crun" if self.tool("crun") else ("runc" if self.tool("runc") else "crun"))
            if pod["runtime"] not in ("crun", "runc"):
                found["notes"].append("podman's runtime is %s: the profile knows crun and runc only - decide by hand (SA-FAPO-04)" % pod["runtime"])
                pod["rootful"] = False
            found["podman"] = pod
        dockerd, containerd = self.tool("dockerd"), self.tool("containerd")
        if dockerd or containerd:
            dk = {"installed": True, "units": {}}
            for unit, have in (("docker", dockerd), ("docker.socket", dockerd), ("containerd", containerd)):
                st = self.unit_state(unit, t) if have else ""
                if st:
                    dk["units"][unit] = st
            own = [u["name"] for u in users if os.path.isdir(u.get("home", "").rstrip("/") + "/.local/share/docker")]
            found["rootless"] += ["%s (docker)" % u for u in own]
            dk["rootful"] = bool(dk["units"])
            dk["why"] = (", ".join("%s %s" % kv for kv in sorted(dk["units"].items())) + " as root (runc)") if dk["units"] else \
                ("rootless only (%s): nothing to add" % ", ".join(own) if own else "installed, not enabled or running as root")
            found["docker"] = dk
        return found

    def runtime_denials(self, since, main_since, main_events, t):
        """The rootful runtimes' own denials (exe=/ or exe=/runc, root) over a wider window than the job's (the window
        or a lost read must not hide them) - and the runtime's own error in the journal. -> {crun, runc, since, last,
        journal, journal_last}."""
        out = {"crun": 0, "runc": 0, "since": since or main_since, "last": "", "journal": 0, "journal_last": ""}
        events = main_events
        if since and since != main_since:
            rc, text, err = run(["ausearch", "--input-logs", "-m", "FANOTIFY", "-ts"] + since.split() + ["-i"], t)
            if rc == 0:
                events = parse_events(text)
            elif rc == 1 and "no matches" in (err + text).lower():
                events = []
            else:                              # gate: never the job's window relabelled as the wider one
                out["wide_error"] = "ausearch -ts %s: exit %d %s" % (since, rc, (err or text).strip()[:120])
                out["since"] = "%s (%s not read)" % (main_since, since)
        for e in events:
            rt = runtime_of(e)
            if not rt or str((e.get("fan") or {}).get("resp", "")).lower() not in ("deny", "2", "0x2", "0x02"):
                continue
            if str((e.get("syscall") or {}).get("uid", "")) not in ("0", "root"):
                continue
            out[rt] += 1
            out["last"] = max(out["last"], e.get("time", ""))
        days = self.p.get("ctr_journal_days")
        if days:
            rc, text, _ = run(["journalctl", "--no-pager", "-q", "-o", "short-iso", "--since", "-%dd" % int(days), "_UID=0",
                               "-g", "error while loading shared libraries|can't copy bootstrap data"], t)
            lines = [x for x in text.splitlines() if JOURNAL_RUNTIME.search(x)] if rc in (0, 1) else []
            out["journal"] = len(lines)
            out["journal_last"] = lines[-1][:300] if lines else ""
            for x in lines:
                for rt in ("crun", "runc"):
                    if rt in x and not out[rt]:
                        out[rt + "_journal"] = True
        return out

    def user_of(self, name):
        if not name or name in ("root", "unset", "?"):
            return None
        try:
            pw = pwd.getpwnam(name) if not str(name).isdigit() else pwd.getpwuid(int(name))
        except (KeyError, ValueError, OverflowError):
            return None
        return {"name": pw.pw_name, "uid": pw.pw_uid, "home": pw.pw_dir}

    def host_change(self, path, trusted):
        """The trust entry for a host file - or (None, why a person must decide)."""
        real = os.path.realpath(path)
        if real.startswith(tuple(self.p["user_dirs"])):
            return None, ("%s is in a folder users can write: trusting it lets whoever writes there run anything put in its "
                          "place - move it to a system folder (e.g. /opt) first" % real)
        try:
            st = os.stat(real)
        except OSError:
            return None, "%s is not there now: nothing to trust" % real
        if not stat.S_ISREG(st.st_mode):
            return None, "%s is not a regular file" % real
        if not SAFE.match(real):
            return None, "%s has a space or a character a trust line cannot hold: add it by hand (fapolicyd-cli --file add)" % real
        offer = self.p["offer"]
        pkg = self.rpm_owned(real)
        if pkg:
            changed = self.rpm_changed(pkg, real) if ("reinstall" in offer or "reload" in offer) else None
            if changed and "reinstall" in offer:
                return {"kind": "reinstall", "package": pkg, "path": real,
                        "line": "reinstall package: %s (%s does not match it)" % (pkg, real),
                        "effect": "puts the package's own file back (dnf reinstall, the same version)"}, ""
            if changed is False and "reload" in offer:
                return {"kind": "reload", "line": RELOAD_LINE, "path": real,
                        "effect": "lets through what is trusted already (the RPM database as it is now)"}, ""
            return None, ("%s is RPM-owned (%s), so trusted already: fapolicyd's trust database is out of date (fapolicyd-cli "
                          "--update) or the file no longer matches the package (rpm -V %s)" % (real, pkg, pkg.rsplit("-", 2)[0]))
        large = st.st_size > self.p["hash_max_mb"] * MIB
        if large and ("large" not in offer or st.st_size > self.p["large_mb"] * MIB):
            return None, "%s is %.0f MB: not hashed here - add it by hand after review" % (real, st.st_size / float(MIB))
        sha = sha256_of(real)
        if real in trusted:
            size, hx, where = trusted[real]
            if (size, hx) == (str(st.st_size), sha):
                if "reload" in offer:
                    return {"kind": "reload", "line": RELOAD_LINE, "path": real,
                            "effect": "lets through what is trusted already (the trust files as they are now)"}, ""
                return None, "%s is in %s already as it is now: fapolicyd has not loaded it (fapolicyd-cli --update)" % (real, where)
            if "update" in offer:
                return {"kind": "update", "path": real, "size": st.st_size, "sha256": sha, "file": where,
                        "line": "trust update: %s size %d sha256 %s" % (real, st.st_size, sha),
                        "effect": "lets the file through as it is now (its trust entry in %s, was %s bytes)" % (os.path.basename(where), size)}, ""
            return None, ("%s is in %s, but it changed since it was trusted (now %d bytes): if the change is approved, "
                          "fapolicyd-cli --file update %s" % (real, where, st.st_size, real))
        out = {"kind": "trust", "path": real, "size": st.st_size, "sha256": sha,
               "line": "trust file: %s size %d sha256 %s" % (real, st.st_size, sha)}
        if large:
            out["effect"] = "lets this through - a large file, %.0f MB: look at what it is first" % (st.st_size / float(MIB))
        return out, ""

    def read(self):
        p, t, d = self.p, self.p["timeout"], self.p["dir"].rstrip("/")
        r = {"state": "read", "error": "", "changes": [], "blocks": [], "by_hand": [], "review": [], "rules_files": {},
             "python": sys.executable}
        rc, out, _ = run(["rpm", "-q", "fapolicyd"], t)
        if rc != 0:
            r["state"] = "not installed"
            return r
        r["version"] = out.strip()
        r["active"] = run(["systemctl", "is-active", "fapolicyd"], t)[1].strip() or "unknown"
        r["auditd"] = run(["systemctl", "is-active", "auditd"], t)[1].strip() or "unknown"
        try:
            with open(d + "/fapolicyd.conf") as f:
                conf = conf_values(f.read())
        except (IOError, OSError) as e:
            r["error"] = "cannot read %s/fapolicyd.conf: %s" % (d, e)
            return r
        permissive = conf.get("permissive", "0") == "1"
        r["permissive"] = permissive
        rules_d = d + "/rules.d"
        r["rules_d"] = os.path.isdir(rules_d)
        r["fagenrules"] = bool(self.m.get_bin_path("fagenrules"))
        rc, out, _ = run(["rpm", "-q", "--qf", "[%{FILEMODES:perms} %{FILEUSERNAME} %{FILEGROUPNAME} %{FILENAMES}\\n]", "fapolicyd"], t)
        ref = rpm_reference(out if rc == 0 else "").get("trust", ("root", "fapolicyd", 0o644))
        r["trust_ref"] = {"owner": ref[0], "group": ref[1], "mode": "%04o" % ref[2]}
        own_rules = os.path.join(rules_d, p["own_rules"])
        own_trust = os.path.join(d, "trust.d", p["own_trust"])
        r["own_rules"] = own_rules
        r["own_trust"] = own_trust
        r["own_rules_exists"] = os.path.isfile(own_rules)
        r["own_trust_exists"] = os.path.isfile(own_trust)
        try:
            with open(own_rules) as f:
                r["managed"] = [x.strip() for x in f if x.strip() and not x.strip().startswith("#")]
        except (IOError, OSError):
            r["managed"] = []
        # 1.157.0: the container runtime's own rules file (a runtime run from memory): it sorts before the stock rules
        runtime_rules = os.path.join(rules_d, RUNTIME_RULES)
        r["runtime_rules"] = runtime_rules
        r["runtime_rules_exists"] = os.path.isfile(runtime_rules)
        try:
            with open(runtime_rules) as f:
                r["runtime_managed"] = [" ".join(x.split()) for x in f if x.strip() and not x.strip().startswith("#")]
        except (IOError, OSError, UnicodeDecodeError):
            r["runtime_managed"] = []
        # 1.158.0: the container profile's own file - only this job writes it (never another file)
        r["profile_rules"] = os.path.join(rules_d, PROFILE_FILE)
        r["profile_rules_exists"] = os.path.isfile(r["profile_rules"])
        # re-gate 3: ours only with our header as its first line - a site's own file of that name is never overwritten
        r["profile_ours"], r["profile_kept"] = True, []
        if r["profile_rules_exists"]:
            try:
                with open(r["profile_rules"]) as f:
                    text = f.read().splitlines()
                r["profile_ours"] = bool(text) and text[0].strip() == PROFILE_HEADER
                r["profile_kept"] = [" ".join(x.split()) for x in text if x.strip() and not x.strip().startswith("#")]
            except (IOError, OSError, UnicodeDecodeError):
                r["profile_ours"] = False

        # the rules as fapolicyd numbers them, and since when (an older event's number may point at another rule now)
        rc, out, _ = run(["fapolicyd-cli", "--list"], t)
        rule_text = rule_list(out) if rc == 0 else {}
        try:
            compiled_at = os.stat(d + "/compiled.rules").st_mtime
        except OSError:
            compiled_at = 0

        # the blocks
        if r["auditd"] != "active":
            r["by_hand"].append("auditd is %s: fapolicyd's blocks are not recorded - start auditd" % r["auditd"])
        # 1.158.0: --input-logs - without it ausearch reads its stdin when that is a pipe (Ansible with pipelining), finds
        # nothing there and says "<no matches>": every denial hidden
        rc, out, err = run(["ausearch", "--input-logs", "-m", "FANOTIFY", "-ts"] + p["since"].split() + ["-i"], t)
        if rc == 124 or (rc != 0 and "no matches" not in (err + out).lower()):
            r["error"] = "ausearch failed (exit %d): %s" % (rc, (err or out).strip()[:200])
            return r
        sconf = self.read_text(p["storage_conf"])
        graph, rootless = storage_conf(sconf)
        runroot = storage_runroot(sconf)
        storage_roots = tuple(x for x in (graph + "/", rootless and rootless.split("$")[0], "/run/containers/storage/", "/var/lib/docker/") if x)
        labels = re.compile(p["labels"]) if p["labels"] else None
        cpaths = [re.compile(x) for x in p["paths"]]
        programs = set(p["programs"])
        groups = {}
        events = parse_events(out)
        for e in events:
            when = event_epoch(e["time"])
            fresh = when is not None and when >= compiled_at
            kind = block_kind(e, rule_text if fresh else {}, permissive)
            if not kind:
                continue
            sc = e["syscall"]
            path, obj, rec = event_path(e)
            exe = sc.get("exe", "")
            perm = perm_of(sc.get("syscall", ""))
            key = (exe, path, perm, kind)
            rt = runtime_of(e) if str(sc.get("uid", "")) in ("0", "root") else ""
            if from_memory(exe):                # 1.157.0: each runtime run from memory by its user and name
                key += (sc.get("uid", ""), sc.get("comm", "") if rt != "runc" else "")
            g = groups.get(key)
            if g is None:
                why, cid = why_container(e, path, obj, labels, programs, cpaths, self.cgroup_of)
                no = fan_rule(e["fan"])
                g = groups[key] = {"exe": exe, "path": path, "perm": perm, "kind": kind, "count": 0, "first": e["time"],
                                   "last": e["time"], "rule_no": no, "rule": rule_text.get(no, "") if fresh else "",
                                   "container": bool(why), "why": why, "uid": sc.get("uid", ""), "rec": rec,
                                   "program": program_label(exe, e.get("proctitle")),
                                   "rt": rt}
            g["count"] += 1
            g["last"] = e["time"]
        trusted = trusted_lines(d)
        seen = set()
        files = []
        for f in sorted(glob.glob(os.path.join(rules_d, "*.rules")), key=lambda x: [int(c) if c.isdigit() else c for c in re.split(r"(\d+)", os.path.basename(x))]):
            try:
                with open(f) as fh:
                    text = fh.read()
            except (IOError, OSError, UnicodeDecodeError):
                text = ""
            files.append((os.path.basename(f), text))
        in_files = {}
        for name, text in files:
            for x in text.splitlines():
                x = " ".join(x.split())
                if x and not x.startswith("#"):
                    in_files.setdefault(x, name)

        # 1.158.0: the container profile - what runs containers here (not what was denied: a window, a lost read or a
        # log rotated must not hide it), the runtimes' own denials over a wider window, the lines it needs, where they are
        found = self.containers(graph, rootless, runroot, t) if p.get("ctr_profile", True) else {"podman": {}, "docker": {}, "rootless": [], "notes": []}
        found["denials"] = self.runtime_denials(p.get("ctr_since") or "", p["since"], events, t)
        found["seen"] = sorted(rt for rt in ("crun", "runc") if found["denials"][rt] or found["denials"].get(rt + "_journal"))
        pod, dk = found.get("podman") or {}, found.get("docker") or {}
        runtimes = set(found["seen"])
        if pod.get("rootful"):
            runtimes.add(pod.get("runtime") or "crun")
        if dk.get("rootful"):
            runtimes.add("runc")
        pgroups = container_profile(runtimes, pod.get("graphroot") or graph, pod.get("runroot") or runroot,
                                    pod.get("rootful") and pod.get("runtime") == "runc")
        prules = profile_rules(pgroups)
        inplace, missing, late, unloaded = profile_state(prules, files, list(rule_text.values()) if rule_text else None)
        profile = {"file": PROFILE_FILE, "rules": prules, "in_place": len(inplace), "missing": missing, "late": late,
                   "unloaded": unloaded, "line": ""}
        profile_change = None
        if not p.get("ctr_profile", True):
            profile["state"] = "off (fapolicyd_rules_ctr_profile: false)"
        elif not prules:
            profile["state"] = "not needed" + (" (rootless only)" if found["rootless"] else "")
        elif not missing:
            profile["state"] = "in place (%d rules)" % len(prules)
        elif not r["profile_ours"]:
            profile["state"] = "refused: %s is not this job's (SA-FAPO-09)" % PROFILE_FILE
            r["by_hand"].append("containers: %s exists and is not this job's (no site-automation header): the profile is not "
                                "written over it - rename or merge it by hand (SA-FAPO-09)" % r["profile_rules"])
        else:
            profile["line"] = profile_line(found, pgroups)
            profile["state"] = "missing %d of %d rules" % (len(missing), len(prules))
            what = []
            if pod.get("rootful"):
                what.append("podman as root (%s; %s)" % (pod.get("runtime"), pod.get("why")))
            if dk.get("rootful"):
                what.append("docker / containerd as root (%s)" % dk.get("why"))
            dn = found["denials"]
            if dn["crun"] or dn["runc"]:
                what.append("%d runtime denial(s) since %s (crun %d, runc %d), last %s" % (dn["crun"] + dn["runc"], dn["since"], dn["crun"],
                                                                                      dn["runc"], dn["last"] or "?"))
            if dn["journal"]:
                what.append("the runtime's own error in the journal x%d" % dn["journal"])
            profile_change = {"kind": "profile", "line": profile["line"], "file": PROFILE_FILE, "rules": prules,
                              "content": profile_file_text(pgroups, r["profile_kept"]),
                              "why": "; ".join(what) + " - %d of %d profile rules missing (SA-FAPO-02)%s%s%s" % (
                                  len(missing), len(prules), (" (%s - SA-FAPO-03)" % "; ".join(late)) if late else "",
                                  (" - %d in a rules file but not loaded (SA-FAPO-06)" % len(unloaded)) if unloaded else "",
                                  ("; also in %s (kept as it is)" % RUNTIME_RULES) if r["runtime_managed"] else ""),
                              "effect": "lets the rootful container runtime (its copy run from memory) open what it needs - open only, never execute; %s, before the stock rules" % PROFILE_FILE}
        found["profile"] = profile
        r["containers"] = found
        for g in sorted(groups.values(), key=lambda g: (-g["count"], g["exe"], g["path"]))[:p["max_groups"]]:
            rec = g.pop("rec")
            rt = g.pop("rt")
            change, note = None, ""
            in_storage = g["path"].startswith("/") and (g["path"].startswith(storage_roots) or not same_file(g["path"], rec))
            if rt:
                # 1.158.0: a rootful container runtime run from memory (crun exe=/, runc exe=/runc) - the container profile
                g["where"] = "container runtime run from memory"
                if profile_change:
                    change = profile_change
                elif profile["rules"] and not profile["missing"]:
                    note = "the container profile is in place (%s): blocked before it was loaded" % PROFILE_FILE
                else:
                    note = "%s: the container profile is %s - decide by hand" % (rt, profile.get("state", "?"))
            elif from_memory(g["exe"]) and not (g["container"] and g["path"].startswith(storage_roots)):
                # run from memory, not a container runtime: never exe=/ - a person decides
                g["where"] = "run from memory"
                note = "%s runs from memory, not a rootful crun or runc: no rule can name it - decide by hand" % g["program"]
            elif g["container"]:
                if in_storage:
                    rule, note = storage_rule(g["path"], g["exe"], self.user_of(g["uid"]), graph, rootless)
                    g["where"] = "container storage"
                else:
                    rule, note = propose(g["exe"], g["path"], g["perm"], "path", True)
                    g["where"] = "the host (a container's)"
                if rule and rule not in in_files:
                    change = {"kind": "rule", "rule": rule, "line": "allow rule: %s" % rule}
                elif rule:
                    note = "already in %s: blocked before it was added, or fapolicyd has not loaded it" % in_files[rule]
            elif g["path"].startswith("/"):
                g["where"] = "the host"
                change, note = self.host_change(g["path"], trusted)
            else:
                g["where"] = "?"
                note = "the file's full path is not in the audit record: decide by hand"
            g["change"] = change["line"] if change else ""
            g["note"] = note
            if change and change["line"] not in seen and change["kind"] == "profile":
                seen.add(change["line"])
                r["changes"].append(change)
            elif change and change["kind"] == "profile":
                pass
            elif change and change["line"] not in seen:
                seen.add(change["line"])
                change["why"] = "%s %s %s x%d (%s%s)" % (g["kind"], g["program"] or "?", g["path"], g["count"], g["perm"],
                                                        ", rule %s" % g["rule_no"] if g["rule_no"] else "")
                change.setdefault("effect", "lets this through")
                if change["kind"] == "rule" and note:
                    change["why"] += " - " + note
                r["changes"].append(change)
            elif not change and note:
                r["by_hand"].append("%s %s -> %s: %s" % (g["kind"], g["program"] or "?", g["path"] or "?", note))
            r["blocks"].append(g)

        # 1.158.0: the container profile, when no block offered it - what runs here needs it
        if profile_change and profile_change["line"] not in seen:
            seen.add(profile_change["line"])
            r["changes"].append(profile_change)
        for note in found.get("notes") or []:
            r["by_hand"].append("containers: " + note)
        for x in profile["late"]:
            r["by_hand"].append("containers: a profile rule in a file fapolicyd reaches too late - %s: take it out there (SA-FAPO-03)" % x)

        # podman's storage before anything of it is blocked: its rule, as a container's block would get it
        if "podman" in p["offer"]:
            for s in podman_storage_rules(graph, rootless, self.users(), self.listdir):
                line = "allow rule: %s" % s["rule"]
                if s["rule"] in in_files or line in seen:
                    continue
                seen.add(line)
                r["changes"].append({"kind": "rule", "rule": s["rule"], "line": line, "effect": "lets the containers' files run",
                                     "why": "%s - %s" % (s["why"], s["note"])})

        # the rules files: their review, and the clean-up of the ones this job may edit
        names = set(n for n, _ in files)
        review = review_rules(files, self.rpm_owned)
        r["review"] = review
        # the users Ansible runs as here: the ones given, the one that connected (sudo's caller under become), this one
        here = []
        try:
            here.append(pwd.getpwuid(os.getuid()).pw_name)
        except KeyError:
            pass
        users = list(p.get("ansible_users") or []) + [x for x in [os.environ.get("SUDO_USER", "")] + here if x]
        dirs = ansible_dirs(users, p.get("ansible_tmp") or ["~/.ansible/tmp"], self.home_of)
        r["ansible_dirs"] = dirs
        r["kept"] = []
        for f in review:
            c = cleanup_of(f)
            name = f["file"]
            if not c:
                continue
            need = needed_by_ansible(f.get("rule"), dirs) if c[0] == "remove" else ""
            if need:                                   # 1.79.15: never proposed - Ansible's module files run from there
                k = "%s line %d: %s - needed by Ansible: kept (its module files run from %s)" % (name, f.get("line") or 0, f.get("rule"), need)
                if k not in r["kept"]:
                    r["kept"].append(k)
                continue
            if name in STOCK_RULES or name in p["never_edit"] or name in (p["own_rules"], RUNTIME_RULES, PROFILE_FILE):
                r["by_hand"].append("%s%s: %s - %s (not edited by this job%s)" % (
                    name, (" line %d" % f["line"]) if f["line"] else "", f["rule"] or "the file", f["what"],
                    ": the containers job's own file" if name in p["never_edit"] else ""))
                continue
            if c[0] == "rename":
                new = renamed(name, names)
                if not new:
                    continue
                line = "rename rules file: %s -> %s" % (name, new)
                ch = {"kind": "rename", "file": name, "to": new, "line": line}
                # its deny rules are reached earlier too: it blocks more as well
                if any(RULE.match(x) and x.startswith("deny") for x in (" ".join(y.split()) for y in dict(files)[name].splitlines())):
                    c = ("rename", RENAMED_DENY)
            else:
                line = "remove rule: %s: %s" % (name, f["rule"])
                ch = {"kind": "remove", "file": name, "rule": f["rule"], "line": line}
            if line in seen:
                continue
            seen.add(line)
            ch.update({"why": f["what"], "effect": c[1], "stricter": c[1] in (STRICTER, RENAMED_DENY)})
            r["changes"].append(ch)
            r["rules_files"][name] = dict(files)[name]

        # permissive
        would = sum(g["count"] for g in r["blocks"] if g["kind"] == "would deny")
        if permissive:
            r["changes"].append({"kind": "permissive", "from": "1", "to": "0", "effect": "blocks what it only logged until now",
                                 "why": "fapolicyd is permissive - it blocks nothing (a RHEL STIG requires permissive = 0). %d "
                                        "would-be block(s) since %s: approve their changes first, or they will be blocked"
                                        % (would, p["since"]), "line": "permissive: 1 -> 0"})
        elif r["active"] == "active" and any(g["kind"] == "denied" for g in r["blocks"]):
            r["changes"].append({"kind": "permissive", "from": "0", "to": "1", "effect": "blocks nothing until permissive: 1 -> 0",
                                 "why": "to see all it would block before approving changes, blocking nothing meanwhile - keep it "
                                        "short: a RHEL STIG requires permissive = 0", "line": "permissive: 0 -> 1"})
        r["would"] = would
        return r


def main():
    module = AnsibleModule(argument_spec=dict(
        since=dict(type="str", default="today"),
        dir=dict(type="str", default="/etc/fapolicyd"),
        own_rules=dict(type="str", default="36-site-approved.rules"),
        own_trust=dict(type="str", default="site-approved"),
        never_edit=dict(type="list", elements="str", default=["35-site-containers.rules"]),
        labels=dict(type="str", default=""),
        programs=dict(type="list", elements="str", default=[]),
        paths=dict(type="list", elements="str", default=[]),
        user_dirs=dict(type="list", elements="str", default=["/home/", "/run/user/", "/tmp/", "/var/tmp/", "/dev/shm/"]),
        hash_max_mb=dict(type="int", default=512),
        large_mb=dict(type="int", default=4096),
        offer=dict(type="list", elements="str", default=["update", "reload", "reinstall", "large", "podman"]),
        storage_conf=dict(type="str", default="/etc/containers/storage.conf"),
        max_groups=dict(type="int", default=200),
        timeout=dict(type="int", default=120),
        ansible_users=dict(type="list", elements="str", default=[]),
        ansible_tmp=dict(type="list", elements="str", default=["~/.ansible/tmp"]),
        ctr_profile=dict(type="bool", default=True),
        ctr_path=dict(type="str", default="/usr/bin:/usr/sbin:/usr/local/bin:/bin:/sbin"),
        ctr_since=dict(type="str", default="week-ago"),
        ctr_journal_days=dict(type="int", default=7),
        ctr_containers_conf=dict(type="list", elements="str", default=["/usr/share/containers/containers.conf", "/etc/containers/containers.conf",
                                                                       "/etc/containers/containers.conf.d"]),
        ctr_quadlet_dirs=dict(type="list", elements="str", default=["/etc/containers/systemd", "/usr/share/containers/systemd"]),
    ), supports_check_mode=True)
    try:
        result = Reader(module).read()
    except Exception as e:                      # noqa: BLE001 - a host that cannot be read is a row in the report
        result = {"state": "not read", "error": "%s: %s" % (e.__class__.__name__, e), "changes": [], "blocks": [], "by_hand": [],
                  "review": [], "rules_files": {}}
    module.exit_json(changed=False, **result)


if __name__ == "__main__":
    main()
