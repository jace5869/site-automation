#!/usr/bin/env bash
# 1.158.0 - playbooks/fapolicyd.yml, the container profile (roles/fapolicyd_rules): fake rpm / systemctl / journalctl /
# ausearch / fapolicyd-cli / fagenrules / selinuxenabled / restorecon, and per host fake podman / dockerd / containerd /
# crun / runc in a folder of its own (fapolicyd_rules_ctr_path). Each host told apart by its python (FAKE_FA_HOST) and its
# own fapolicyd folder. The fake ausearch is as the real one: its stdin a pipe and no --input-logs - "<no matches>"; a
# runtime run from memory (crun exe=/ comm=3, runc exe=/runc, items=0: no PATH record, as the lab's real records) is
# denied by the stock ld_so pattern rule unless compiled.rules allows it before that rule.
#   c01 rootful podman, crun, podman info says the default storage; crun denied today
#   c02 rootful podman, crun, storage moved (podman info: <work>/c02/data/containers/storage)
#   c03 rootful podman, runc (containers.conf), a quadlet unit; podman info fails
#   c04 docker as root (docker.service active): runc
#   c05 rootless podman only: nothing to add
#   c06 rootful podman with the 1.157.0 line by hand and a hand line in 05-site-container-runtime.rules (never touched)
#   c07 rootful podman, fapolicyd fails after the load: everything put back
#   c09 gate 3: a rules file someone left in rules.d without loading it - the profile refused (SA-FAPO-07)
#   c10 gate 4: fagenrules --load fails - put back, never "changed"
#   c11 re-gate: a set and a deny in 05-site-container-runtime.rules - never rewritten or reordered
#   c08 THE FIELD CASE: no container tool found, nothing denied in the job's window (today), crun denied this week only
#       (its storage.conf names root's storage under the work folder: that folder is the 9th line)
# Read, Check, approved, run again (in place), approved again (idempotent), the put-back, the workflow's plan.
# Runs nothing for real: every tool it touches is fake.     bash tests/fapolicyd/run_fapolicyd_ctr_test.sh
# (FAPOLICYD_TEST_KEEP=1 keeps the work folder)
set -u
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
ap="${ANSIBLE_PLAYBOOK:-ansible-playbook}"
py="${FAPOLICYD_TEST_PYTHON:-$(command -v python3)}"
work="$(mktemp -d -p /tmp fapolicyd-ctr-test.XXXXXX)"
trap '[ -n "${FAPOLICYD_TEST_KEEP:-}" ] && echo "kept: $work" || rm -rf "${work:?}"' EXIT
fails=0
ok() { echo "ok   - $1"; }
bad() { echo "FAIL - $1"; fails=$((fails + 1)); [ -n "${2:-}" ] && tail -n "$2" "$work/out.txt"; }
me="$(id -un)"; mygroup="$(id -gn)"
HOSTS="c01 c02 c03 c04 c05 c06 c07 c08 c09 c10 c11"
FIELD_RULE="allow perm=open uid=0 trust=0 comm=3 : ftype=application/x-sharedlib trust=1"
CRUN="allow perm=open uid=0 exe=/ comm=3 trust=0"
RUNC="allow perm=open uid=0 exe=/runc trust=0"

mkdir -p "$work/bin" "$work/state" "$work/calls" "$work/rootless/$me/overlay/abc"
for h in $HOSTS; do
    d="$work/$h/etc"; mkdir -p "$d/rules.d" "$d/trust.d" "$work/$h/ctr" "$work/$h/graph/storage/overlay"
    printf 'permissive = 0\nuid = fapolicyd\ngid = fapolicyd\n' > "$d/fapolicyd.conf"
    printf 'allow perm=any uid=0 trust=1 : all\n' > "$d/rules.d/10-languages.rules"
    printf 'deny_audit perm=any pattern=ld_so : all\n' > "$d/rules.d/30-patterns.rules"
    printf 'deny_audit perm=execute all : all\nallow perm=open all : all\n' > "$d/rules.d/90-deny-execute.rules"
    # podman's storage.conf: root's storage under the work folder; users' own (rootless) too
    printf '[storage]\ngraphroot = "%s/%s/graph/storage"\nrootless_storage_path = "%s/rootless/$USER"\n' "$work" "$h" "$work" > "$work/$h/storage.conf"
done
for h in c01 c02 c03 c06 c07 c09 c10 c11; do mkdir -p "$work/$h/graph/storage/overlay/layer1"; done          # root's images
mkdir -p "$work/c03/quadlet" && : > "$work/c03/quadlet/db.container"
printf '[engine]\nruntime = "runc"\n' > "$work/c03/containers.conf"
printf '# by hand\n%s\nallow perm=open uid=0 : path=/srv/keep.conf\n' "$FIELD_RULE" > "$work/c06/etc/rules.d/05-site-container-runtime.rules"
cat > "$work/hosts.json" <<EOJ
{"c01": {"tools": ["podman", "crun"], "info": {"store": {"graphRoot": "/var/lib/containers/storage", "runRoot": "/run/containers/storage"}, "host": {"ociRuntime": {"name": "crun"}}},
         "selinux": true, "today": ["crun", "crun"]},
 "c02": {"tools": ["podman", "crun"], "info": {"store": {"graphRoot": "$work/c02/data/containers/storage", "runRoot": "/run/containers/storage"}, "host": {"ociRuntime": {"name": "crun"}}}},
 "c03": {"tools": ["podman", "runc"]},
 "c04": {"tools": ["dockerd", "containerd", "runc"], "units": {"docker": "active"}, "today": ["runc"]},
 "c05": {"tools": ["podman", "crun"]},
 "c06": {"tools": ["podman", "crun"], "info": {"store": {"graphRoot": "/var/lib/containers/storage"}, "host": {"ociRuntime": {"name": "crun"}}}},
 "c07": {"tools": ["podman", "crun"], "info": {"store": {"graphRoot": "/var/lib/containers/storage"}, "host": {"ociRuntime": {"name": "crun"}}},
         "break_on_load": true},
 "c08": {"tools": [], "week": ["crun", "crun", "crun"]},
 "c09": {"tools": ["podman", "crun"], "info": {"store": {"graphRoot": "/var/lib/containers/storage"}, "host": {"ociRuntime": {"name": "crun"}}}},
 "c10": {"tools": ["podman", "crun"], "info": {"store": {"graphRoot": "/var/lib/containers/storage"}, "host": {"ociRuntime": {"name": "crun"}}},
         "load_fails": true},
 "c11": {"tools": ["podman", "crun"], "info": {"store": {"graphRoot": "/var/lib/containers/storage"}, "host": {"ociRuntime": {"name": "crun"}}}}}
EOJ
cat > "$work/bin/fake.py" <<'EOP'
import glob, json, os, re, stat, sys
tool, args = os.path.basename(sys.argv[1]), sys.argv[2:]
work = os.environ["FAKE_FA_WORK"]
name = os.environ.get("FAKE_FA_HOST", "")
h = json.load(open(work + "/hosts.json")).get(name, {})
if args == ["--is-fake"]:
    print("FAKE " + tool); sys.exit(0)
with open(os.path.join(work, "calls", name or "none"), "a") as f:
    f.write(tool + " " + " ".join(args) + "\n")
d = os.path.join(work, name, "etc")
state_file = os.path.join(work, "state", name + ".active")
def state():
    return open(state_file).read().strip() if os.path.exists(state_file) else "active"
def nat(x):
    return [int(c) if c.isdigit() else c for c in re.split(r"(\d+)", os.path.basename(x))]
def built():
    out = ["## This file is automatically generated from %s/rules.d" % d]
    for f in sorted(glob.glob(d + "/rules.d/*.rules"), key=nat):
        out += [" ".join(l.split()) for l in open(f) if l.strip() and not re.match(r"^\s*#", l)]
    return "\n".join(out) + "\n"
def compiled():
    try:
        return [l.strip() for l in open(d + "/compiled.rules") if l.strip() and not l.startswith("#")]
    except IOError:
        return []
if tool == "rpm":
    if args == ["-q", "fapolicyd"]:
        print("fapolicyd-2.0.1-1.el9.x86_64"); sys.exit(0)
    if args[:1] == ["-q"] and args[-1] == "fapolicyd":
        u, g = os.environ["FAKE_FA_USER"], os.environ["FAKE_FA_GROUP"]
        print("-rw-r--r-- %s %s /etc/fapolicyd/fapolicyd.trust\ndrwxr-x--- %s %s /etc/fapolicyd/trust.d" % (u, g, u, g)); sys.exit(0)
    if args[:1] == ["-qf"] and args[-1] in ("/etc/passwd", "/etc/nsswitch.conf", "/etc/ld.so.cache"):
        print("setup-2.13.7-10.el9.noarch"); sys.exit(0)        # as on EL: the profile's path= files are RPM-owned
    print("file %s is not owned by any package" % args[-1]); sys.exit(1)
if tool == "systemctl":
    unit = args[-1]
    if unit in ("docker", "docker.socket", "containerd"):
        st = h.get("units", {}).get(unit, "inactive")
        if args[0] == "is-active":
            print(st if st == "active" else "inactive"); sys.exit(0 if st == "active" else 3)
        print("enabled" if st in ("active", "enabled") else "disabled"); sys.exit(0)
    if args[0] == "is-active":
        s = state() if unit == "fapolicyd" else "active"
        "--quiet" in args or print(s); sys.exit(0 if s == "active" else 3)
    if args[0] == "restart":
        s = "failed" if h.get("break_on_load") and any("exe=/ comm=3" in r for r in compiled()) else "active"
        open(state_file, "w").write(s); sys.exit(0 if s == "active" else 1)
    if args[0] == "stop":
        open(state_file, "w").write("inactive"); sys.exit(0)
    sys.exit(0)
if tool == "journalctl":
    if "-g" in args:
        sys.exit(1)
    print("Ruleset identity: 0f00\nUpdated"); sys.exit(0)
if tool == "ausearch":
    if "--input-logs" not in args and stat.S_ISFIFO(os.fstat(0).st_mode):
        print("<no matches>", file=sys.stderr); sys.exit(1)        # as the real one: it read its stdin, not the log
    ts = args[args.index("-ts") + 1] if "-ts" in args else ""
    rules = compiled()
    deny = next((i for i, r in enumerate(rules, 1) if "pattern=ld_so" in r), 0)
    def allowed(rt):
        mark = "exe=/ comm=3 " if rt == "crun" else "exe=/runc "
        return any(mark in r and "x-sharedlib" in r for r in rules[:deny - 1])
    evs = [rt for rt in h.get("today", []) + (h.get("week", []) if ts == "week-ago" else []) if not allowed(rt)]
    if not evs:
        print("<no matches>", file=sys.stderr); sys.exit(1)
    for n, rt in enumerate(evs):
        t = "12/05/2026 07:%02d:00" % (n % 60) if n < len(h.get("today", [])) else "12/01/2026 07:%02d:00" % (n % 60)
        exe, comm = ("/", "3") if rt == "crun" else ("/runc", "6")
        print("----")
        print("type=PROCTITLE msg=audit(%s.000:1%d) : proctitle=/usr/bin/%s --root /run/%s" % (t, n, rt, rt))
        print("type=SYSCALL msg=audit(%s.000:1%d) : arch=x86_64 syscall=openat success=no exit=EPERM items=0 ppid=9 pid=1%d "
              "auid=unset uid=root gid=root comm=%s exe=%s subj=system_u:system_r:container_runtime_t:s0" % (t, n, n, comm, exe))
        print("type=FANOTIFY msg=audit(%s.000:1%d) : resp=deny fan_type=rule_info fan_info=%d subj_trust=no obj_trust=yes" % (t, n, deny))
    sys.exit(0)
if tool == "fapolicyd-cli":
    if "--list" in args:
        for i, r in enumerate(compiled(), 1):
            print("%d. %s" % (i, r))
        sys.exit(0)
    if "--check-config" in args:
        print("Daemon config is OK")
    sys.exit(0)
if tool == "fagenrules":
    b = built()
    have = open(d + "/compiled.rules").read() if os.path.exists(d + "/compiled.rules") else ""
    if "--check" in args:
        print("/usr/sbin/fagenrules: No change" if b == have else "/usr/sbin/fagenrules: Rules have changed and should be updated"); sys.exit(0)
    open(d + "/compiled.rules", "w").write(b)
    if "--load" in args and h.get("break_on_load") and "exe=/ comm=3" in b:
        open(state_file, "w").write("failed")              # fapolicyd dies on the new rules
    if "--load" in args and h.get("load_fails"):
        print("fapolicyd-cli: cannot signal the daemon", file=sys.stderr); sys.exit(1)
    sys.exit(0)
if tool == "selinuxenabled":
    sys.exit(0 if h.get("selinux") else 1)
if tool == "restorecon":
    sys.exit(0)
if tool == "podman":
    if args[:1] == ["info"] and h.get("info"):
        print(json.dumps(h["info"])); sys.exit(0)
    print("Error: cannot set up namespace", file=sys.stderr); sys.exit(125)
sys.exit(0)
EOP
for t in rpm systemctl journalctl ausearch fapolicyd-cli fagenrules selinuxenabled restorecon; do
    printf '#!/bin/sh\nexec "%s" "%s" "$0" "$@"\n' "$py" "$work/bin/fake.py" > "$work/bin/$t"; chmod 755 "$work/bin/$t"
    if [ "$(PATH="$work/bin:$PATH" FAKE_FA_WORK="$work" "$t" --is-fake 2>&1)" != "FAKE $t" ]; then
        echo "ABORT - $t is not the fake; not running anything"; exit 1
    fi
done
inv="$work/inv.yml"
{ echo "all:"; echo "  hosts:"
  for h in $HOSTS; do
      for t in $("$py" -c 'import json, sys; print(" ".join(json.load(open(sys.argv[1]))[sys.argv[2]].get("tools", [])))' "$work/hosts.json" "$h"); do
          printf '#!/bin/sh\nexec "%s" "%s" "$0" "$@"\n' "$py" "$work/bin/fake.py" > "$work/$h/ctr/$t"; chmod 755 "$work/$h/ctr/$t"
      done
      PATH="$work/bin:$PATH" FAKE_FA_WORK="$work" FAKE_FA_HOST=$h fagenrules >/dev/null
      printf '#!/bin/sh\nFAKE_FA_HOST=%s exec "%s" "$@"\n' "$h" "$py" > "$work/py-$h"; chmod 755 "$work/py-$h"
      echo "    $h.example.mil: {ansible_connection: local, ansible_become: false, ansible_python_interpreter: $work/py-$h, fapolicyd_dir: $work/$h/etc,"
      echo "      fapolicyd_rules_ctr_path: $work/$h/ctr, fapolicyd_rules_storage_conf: $work/$h/storage.conf,"
      echo "      fapolicyd_rules_ctr_containers_conf: [$work/$h/containers.conf], fapolicyd_rules_ctr_quadlet_dirs: [$work/$h/quadlet]}"
  done; } > "$inv"
cat > "$work/vars.json" <<EOJ
{"report_web_dest": "$work/site", "site_syslog": false, "fapolicyd_wait": 2, "fapolicyd_rules_offer": [],
 "fapolicyd_rules_user_dirs": ["/home/", "/run/user/", "/var/tmp/", "/dev/shm/"], "fapolicyd_rules_guard_seconds": 617}
EOJ

run() {  # run HOSTS(comma) [ansible-playbook args...] -> $work/out.txt, $rc
    local l="$1"; shift
    rm -rf "$work/site"; mkdir -p "$work/site"
    (cd "$repo" && PATH="$work/bin:$PATH" FAKE_FA_WORK="$work" FAKE_FA_USER="$me" FAKE_FA_GROUP="$mygroup" \
        ANSIBLE_STDOUT_CALLBACK=default ANSIBLE_NOCOLOR=1 ANSIBLE_LOCALHOST_WARNING=False ANSIBLE_DEPRECATION_WARNINGS=False \
        "$ap" -i "$inv" playbooks/fapolicyd.yml -e "@$work/vars.json" -l "$l" "$@") > "$work/out.txt" 2>&1
    rc=$?
}
report() {
    "$py" -c 'import json, glob, sys; f = sorted(glob.glob(sys.argv[1] + "/*/latest.json")); print(json.dumps(json.load(open(f[-1])))) if f else print("{}")' "$work/site"
}
check() {  # check "label" PYTHON-EXPRESSION-ON-r (the report), s (its sections by title), ctr (the Container runtimes rows by host)
    report > "$work/report.json"
    if "$py" - "$work/report.json" "$2" <<'EOPY'; then ok "$1"; else bad "$1: $(head -c 2500 "$work/report.json")"; fi
import json, sys
r = json.load(open(sys.argv[1])); r = r.get("report", r)
s = dict((x["title"], x) for x in r.get("sections", []))
ctr = dict((row[0], row) for row in (s.get("Container runtimes") or {}).get("rows", []))
sys.exit(0 if eval(sys.argv[2]) else 1)
EOPY
}
line_of() {  # line_of HOST: the container profile line the job's output gives that host ('' = none)
    command grep -o "\"CHANGE: container profile: [^\"]*\"" "$work/out.txt" | head -1 | sed 's/^"CHANGE: //; s/"$//'
}
nrules() { command grep -cvE '^(#|$)' "$1" 2>/dev/null; }

# ---- read every host: what runs containers, the profile line where it is missing --------------------------------
all="$(echo $HOSTS | sed 's/ /.example.mil,/g').example.mil"
run "$all"
[ "$rc" = 0 ] && ok "read every host (rc 0)" || bad "read: rc $rc" 40
declare -A L
for h in $HOSTS; do run "$h.example.mil"; L[$h]="$(line_of)"; done
[ "${L[c01]}" = "container profile: 04-site-container-profile.rules - podman crun - 8 rules" ] \
    && ok "c01 rootful podman (crun, podman info's storage): the 8 crun lines, one line to approve" || bad "c01: '${L[c01]}'"
[ "${L[c02]}" = "container profile: 04-site-container-profile.rules - podman crun - folders $work/c02/data/containers/ - 9 rules" ] \
    && ok "c02 storage moved (podman info): its folder added - 9 lines" || bad "c02: '${L[c02]}'"
[ "${L[c03]}" = "container profile: 04-site-container-profile.rules - podman runc - folders $work/c03/graph/ - 9 rules" ] \
    && ok "c03 podman with runc (containers.conf; podman info failed: storage.conf's): the runc lines with podman's state" || bad "c03: '${L[c03]}'"
[ "${L[c04]}" = "container profile: 04-site-container-profile.rules - docker runc - 2 rules" ] \
    && ok "c04 docker as root: the 2 runc lines" || bad "c04: '${L[c04]}'"
[ -z "${L[c05]}" ] && ok "c05 rootless podman only: no line" || bad "c05: '${L[c05]}'"
[ "${L[c08]}" = "container profile: 04-site-container-profile.rules - crun seen denied - folders $work/c08/graph/ - 9 rules" ] \
    && ok "c08 THE FIELD CASE: nothing in the job's window, no tool found - crun's denials this week still give the profile" || bad "c08: '${L[c08]}'"
run "$all"
check "the report: Container runtimes - each host, what runs, the profile's state; rootless only said" \
      'ctr["c01.example.mil"][1].startswith("as root: crun, storage /var/lib/containers/storage") and "missing 8 of 8 rules" in ctr["c01.example.mil"][5] and "2 since week-ago (crun 2, runc 0)" in ctr["c01.example.mil"][4] and ctr["c04.example.mil"][2].startswith("as root: runc - docker active") and "rootless only (" + "'"$me"'" + ")" in ctr["c05.example.mil"][1] and ctr["c05.example.mil"][5] == "not needed (rootless only)" and "3 since week-ago (crun 3" in ctr["c08.example.mil"][4]'
check "  ... c01's crun denial (no path in the record) is the profile's, never an exe=/ allow rule" \
      'not [g for g in s["Changes to approve"]["grouped_items"] if g["code"].startswith("allow rule:") and "exe=/" in g["code"]] and any(g["code"].startswith("container profile:") for g in s["Changes to approve"]["grouped_items"])'

# ---- Check: nothing written ------------------------------------------------------------------------------------
run c01.example.mil --check -e "{\"fapolicyd_approved\": [\"${L[c01]}\"]}"
[ ! -e "$work/c01/etc/rules.d/04-site-container-profile.rules" ] && ok "Check: nothing written (rc $rc)" || bad "Check wrote the profile" 30

# ---- approved: the whole file, root:fapolicyd 0644, restorecon, fagenrules --check before --load ----------------
: > "$work/calls/c01"
run c01.example.mil -e "{\"fapolicyd_approved\": [\"${L[c01]}\"]}"
f="$work/c01/etc/rules.d/04-site-container-profile.rules"
[ "$rc" = 0 ] && [ "$(nrules "$f")" = 8 ] && [ "$(stat -c '%a %U %G' "$f")" = "644 $me $mygroup" ] \
    && ok "c01 approved: 04-site-container-profile.rules written, 8 rules, 0644 and the package's owner and group" || bad "c01 approved: rc $rc, $(cat "$f" 2>&1)" 40
command grep -q "^restorecon -F $f$" "$work/calls/c01" && ok "  ... its SELinux label (restorecon -F)" || bad "no restorecon: $(cat "$work/calls/c01")"
[ "$(command grep -nE '^fagenrules( |$)' "$work/calls/c01" | head -3 | cut -d: -f2 | tr '\n' '|')" = "fagenrules --check|fagenrules --check|fagenrules --load|" ] \
    && ok "  ... fagenrules --check (rules.d as loaded), the write, --check again, then --load" || bad "fagenrules order: $(command grep -n fagenrules "$work/calls/c01")"
[ "$(command grep -vE '^#' "$work/c01/etc/compiled.rules" | sed -n 1p)" = "$CRUN : ftype=application/x-sharedlib trust=1" ] \
    && ok "  ... loaded, before the stock rules" || bad "compiled: $(head -4 "$work/c01/etc/compiled.rules")"
cp "$f" "$work/c01-after.rules"
run c01.example.mil
[ -z "$(line_of)" ] && command grep -q "in place (8 rules)" "$work/out.txt" && ! command grep -qE 'CHANGE: |FOR A PERSON: .*RPM-owned' "$work/out.txt" \
    && ok "c01 run again: in place, nothing offered - no clean-up of the profile's RPM-owned path= lines" || bad "c01 rerun" 30
run c01.example.mil -e "{\"fapolicyd_approved\": [\"${L[c01]}\"]}"
[ "$rc" = 0 ] && [ "$(cat "$f")" = "$(cat "$work/c01-after.rules")" ] && command grep -q "not proposed here" "$work/out.txt" \
    && ok "c01 approved again: idempotent - nothing changed, the line not proposed here" || bad "c01 idempotent: rc $rc" 30

# ---- the rest approved -------------------------------------------------------------------------------------------
for h in c02 c03 c04 c08; do
    run $h.example.mil -e "{\"fapolicyd_approved\": [\"${L[$h]}\"]}"
    n="$(echo "${L[$h]}" | sed -E 's/.* - ([0-9]+) rules?$/\1/')"
    [ "$rc" = 0 ] && [ "$(nrules "$work/$h/etc/rules.d/04-site-container-profile.rules")" = "$n" ] && ok "$h approved: $n rules written and loaded" || bad "$h approved: rc $rc" 30
done
command grep -qxF "$CRUN : dir=$work/c02/data/containers/" "$work/c02/etc/rules.d/04-site-container-profile.rules" && ok "  ... c02's own storage folder in its file" || bad "c02 storage line"
command grep -qxF "$RUNC : dir=/run/runc/" "$work/c03/etc/rules.d/04-site-container-profile.rules" && ! command grep -v '^#' "$work/c03/etc/rules.d/04-site-container-profile.rules" | command grep -q 'exe=/ ' \
    && ok "  ... c03: runc's lines only, with podman's state" || bad "c03 file"
run c08.example.mil
command grep -q "none since week-ago" "$work/out.txt" && [ -z "$(line_of)" ] && ok "c08 run again: no denial since, nothing offered" || bad "c08 rerun" 30

# ---- c06: the 1.157.0 line and the hand line stay where they are (05- never rewritten); the profile in its own file --
cp "$work/c06/etc/rules.d/05-site-container-runtime.rules" "$work/c06-05-before.rules"
run c06.example.mil
l6="$(line_of)"
check "c06: the report says the 05- lines are kept as they are" '"also in 05-site-container-runtime.rules (kept as it is)" in json.dumps(r)'
run c06.example.mil -e "{\"fapolicyd_approved\": [\"$l6\"]}"
[ "$rc" = 0 ] && [ "$(cat "$work/c06-05-before.rules")" = "$(cat "$work/c06/etc/rules.d/05-site-container-runtime.rules")" ] \
    && [ "$(nrules "$work/c06/etc/rules.d/04-site-container-profile.rules")" = 8 ] \
    && ok "c06: 05-site-container-runtime.rules byte for byte as it was (1.157.0 line kept), the profile in 04-site-container-profile.rules" \
    || bad "c06: rc $rc" 30

# ---- c07: fapolicyd fails after the load - everything put back -------------------------------------------------------
run c07.example.mil
l7="$(line_of)"
run c07.example.mil -e "{\"fapolicyd_approved\": [\"$l7\"]}"
[ "$rc" != 0 ] && [ ! -e "$work/c07/etc/rules.d/04-site-container-profile.rules" ] && ! command grep -q 'exe=/ comm=3' "$work/c07/etc/compiled.rules" \
    && [ "$(cat "$work/state/c07.active")" = active ] \
    && ok "c07: fapolicyd failed after the load - the file taken out again, the rules as before, fapolicyd running (rc $rc)" \
    || bad "c07 put back: rc $rc, $(ls "$work/c07/etc/rules.d")" 40
check "  ... the report says rolled back" 'any(row[0] == "c07.example.mil" and row[1] == "rolled back" for row in s["Trust and rules: what this run did"]["rows"])'

# ---- gate 3, 4, 6 ---------------------------------------------------------------------------------------------------
P="container profile: 04-site-container-profile.rules - podman crun - 8 rules"
printf 'allow perm=execute all : path=/opt/worker\n' > "$work/c09/etc/rules.d/20-pending.rules"
run c09.example.mil -e "{\"fapolicyd_approved\": [\"$P\"]}"
[ "$rc" != 0 ] && command grep -q "SA-FAPO-07" "$work/out.txt" && [ ! -e "$work/c09/etc/rules.d/04-site-container-profile.rules" ] \
    && ! command grep -q 'opt/worker' "$work/c09/etc/compiled.rules" \
    && ok "gate 3 c09: an unloaded change in rules.d - the profile refused (SA-FAPO-07), nothing written or loaded" || bad "gate 3: rc $rc" 30
run c10.example.mil -e "{\"fapolicyd_approved\": [\"$P\"]}"
[ "$rc" != 0 ] && [ ! -e "$work/c10/etc/rules.d/04-site-container-profile.rules" ] && command grep -q "load-failed" "$work/out.txt" \
    && ! command grep -q 'exe=/ comm=3' "$work/c10/etc/compiled.rules" \
    && ok "gate 4 c10: fagenrules --load failed - rolled back, the file taken out again" || bad "gate 4: rc $rc" 30
printf '%%workers=1001\ndeny perm=open uid=%%workers : path=/srv/worker.dat\n' > "$work/c11/etc/rules.d/05-site-container-runtime.rules"
PATH="$work/bin:$PATH" FAKE_FA_WORK="$work" FAKE_FA_HOST=c11 fagenrules >/dev/null
cp "$work/c11/etc/rules.d/05-site-container-runtime.rules" "$work/c11-05-before.rules"
run c11.example.mil -e "{\"fapolicyd_approved\": [\"$P\"]}"
[ "$rc" = 0 ] && [ "$(cat "$work/c11-05-before.rules")" = "$(cat "$work/c11/etc/rules.d/05-site-container-runtime.rules")" ] \
    && [ "$(nrules "$work/c11/etc/rules.d/04-site-container-profile.rules")" = 8 ] \
    && ok "re-gate c11: a set and a deny in 05-site-container-runtime.rules never rewritten or reordered; the profile in its own file" \
    || bad "re-gate c11: rc $rc" 30

# ---- the workflow's check: the profile line in the plan for the approval ---------------------------------------------
run c05.example.mil,c07.example.mil -e fapolicyd_workflow=true -e '{"site_approval_summary_enabled": false}'
[ "$rc" = 2 ] && command grep -q "NEEDS APPROVAL - 1 change(s) on 1 host(s)" "$work/out.txt" && command grep -qF "c07.example.mil: $l7" "$work/out.txt" \
    && ! command grep -qF "c05.example.mil: container profile" "$work/out.txt" \
    && ok "the workflow's check: NEEDS APPROVAL with c07's profile line, none for rootless c05" || bad "workflow: rc $rc" 30

if [ "$fails" -gt 0 ]; then echo "FAILED: $fails"; exit 1; fi
echo "all fapolicyd container profile scenarios passed"
