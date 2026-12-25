#!/usr/bin/env bash
# playbooks/fapolicyd.yml, what fapolicyd blocks and its rules (roles/fapolicyd_rules), the workflow and ACT: fake rpm /
# systemctl / journalctl / ausearch / fapolicyd-cli / fagenrules / selinuxenabled / restorecon and the fake ACT, each host
# told apart by its python (FAKE_FA_HOST) and its own fapolicyd folder (fapolicyd_rules_dir) under the work folder. The
# fakes write what the real ones do (fapolicyd-cli --file add: "path size sha256" lines, root's 0600 file under umask
# 077; fagenrules: compiled.rules from rules.d's rules files, in their order; --check: "No change").
# An enforcing host with denials (a host file: its trust entry; a container's file: the storage rule; a file in a user
# folder and an RPM-owned file: for a person) and a rules file to clean up (a repeat, a wildcard, an RPM-owned file's
# rule, a rule that opens a system folder, a file that sorts after the stock deny rules); a permissive host with
# would-be blocks (and an allow_audit allow, not a block); fapolicyd not installed; a host that cannot be reached. Read
# only; Check; the changes made (the stricter clean-up refused while enforcing); permissive: 1 -> 0; fapolicyd failing
# after a rules change (every file put back); a line the job never gives. 0.52.0: what was for a person before - an RPM
# file that no longer matches its package (reinstall), a trusted file that changed (trust update), a file trusted but
# not loaded (reload), a large file (its trust entry) - and fapolicyd_rules_offer: [] (for a person, as before).
# 1.79.15 (ra05): the connecting user's ~/.ansible/tmp rule kept, never proposed; a change after which Ansible cannot
# run a module (its python refuses while the /var/tmp/ rule is out): every file put back over raw.
# Runs nothing for real: every tool it touches is fake.      bash tests/fapolicyd/run_fapolicyd_rules_test.sh
# (FAPOLICYD_TEST_KEEP=1 keeps the work folder)
set -u
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
ap="${ANSIBLE_PLAYBOOK:-ansible-playbook}"
py="${FAPOLICYD_TEST_PYTHON:-$(command -v python3)}"
# the work folder outside the folders users can write (fapolicyd_rules_user_dirs below leaves /tmp/ out on purpose):
# under /home/ (a TMPDIR in $HOME) every blocked file here would be for a person, never its trust entry
work="$(mktemp -d -p /tmp fapolicyd-rules-test.XXXXXX)"
trap '[ -n "${FAPOLICYD_TEST_KEEP:-}" ] && echo "kept: $work" || rm -rf "$work"' EXIT
fails=0
ok() { echo "ok   - $1"; }
bad() { echo "FAIL - $1"; fails=$((fails + 1)); [ -n "${2:-}" ] && tail -n "$2" "$work/out.txt"; }
me="$(id -un)"; mygroup="$(id -gn)"

# ---- the fake hosts: their fapolicyd folders --------------------------------------------------------------------
mkdir -p "$work/bin" "$work/state" "$work/calls" "$work/opt/app" "$work/act"
printf '{"summary": "### Blocked\\n1. **tool** is not trusted: add it to the trust database\\n### Risk\\n- it may then run"}' > "$work/act.json"
printf '#!/bin/sh\necho tool\n' > "$work/opt/app/tool"; chmod 755 "$work/opt/app/tool"
printf '#!/bin/sh\necho tool2\n' > "$work/opt/app/tool2"; chmod 755 "$work/opt/app/tool2"
printf '#!/bin/sh\necho tool3 v2\n' > "$work/opt/app/tool3"; chmod 755 "$work/opt/app/tool3"
printf '#!/bin/sh\necho tool4\n' > "$work/opt/app/tool4"; chmod 755 "$work/opt/app/tool4"
for h in ra01 ra02 ra04; do
    d="$work/$h/etc"; mkdir -p "$d/rules.d" "$d/trust.d"
    printf 'permissive = %s\nuid = fapolicyd\ngid = fapolicyd\ndb_max_size = 100\n' "$([ $h = ra02 ] && echo 1 || echo 0)" > "$d/fapolicyd.conf"
    # 13 rules first: the deny rule's number is 16 - 0x10 as the kernel writes it, 10 if read as decimal (an allow rule)
    { printf 'allow perm=any uid=0 trust=1 : all\n'; for n in $(seq 1 12); do printf 'allow perm=open uid=0 : dir=/srv/filler%s/\n' "$n"; done; } \
        > "$d/rules.d/10-languages.rules"
    printf 'deny_audit perm=any all : ftype=application/x-sharedlib trust=0\n' > "$d/rules.d/41-shared-obj.rules"
    printf 'deny_audit perm=execute all : all\nallow perm=open all : all\n' > "$d/rules.d/90-deny-execute.rules"
    printf '# the containers job'"'"'s own\nallow perm=execute exe=/usr/bin/crun : path=/srv/app/server\nallow perm=execute all : dir=/srv/*/bin/\n' \
        > "$d/rules.d/35-site-containers.rules"
done
cat > "$work/ra01/etc/rules.d/50-local.rules" <<'EOR'
# site rules
allow perm=execute exe=/usr/bin/crun : path=/srv/app/server
allow  perm=open all : dir=/srv/data/
allow perm=open all : dir=/srv/data/
allow perm=execute all : dir=/home/*/bin/
allow perm=execute uid=0 trust=1 : path=/usr/bin/ls
allow perm=any all : dir=/usr/lib/
EOR
cp "$work/ra01/etc/rules.d/50-local.rules" "$work/ra04/etc/rules.d/50-local.rules"
# a vendor's trust file on ra01: tool3 trusted before it changed (its old size and hash), tool4 trusted as it is
{ printf '%s 20 %s\n' "$work/opt/app/tool3" "$(printf '%064d' 0)"
  printf '%s %s %s\n' "$work/opt/app/tool4" "$(stat -c %s "$work/opt/app/tool4")" "$(sha256sum "$work/opt/app/tool4" | cut -d' ' -f1)"; } > "$work/ra01/etc/trust.d/vendor"
printf 'allow_audit perm=open all : dir=/srv/audited/\n' > "$work/ra02/etc/rules.d/36-audited.rules"
cat > "$work/hosts.json" <<EOJ
{"ra01": {"installed": true, "active": "active",
          "events": [["/usr/bin/bash", "$work/opt/app/tool", "execve", "deny", "deny"], ["/usr/bin/bash", "$work/opt/app/tool", "execve", "deny", "deny"],
                     ["/usr/bin/crun", "/app/server", "execve", "deny", "deny"],
                     ["/usr/bin/bash", "/home/u/bin/x", "execve", "deny", "deny"], ["/usr/bin/bash", "/usr/bin/ls", "execve", "deny", "deny"],
                     ["/usr/bin/bash", "$work/opt/app/tool3", "execve", "deny", "deny"], ["/usr/bin/bash", "$work/opt/app/tool4", "execve", "deny", "deny"]]},
 "ra02": {"installed": true, "active": "active", "restarts": ["active"],
          "events": [["/usr/bin/bash", "$work/opt/app/tool2", "execve", "allow", "deny"], ["/usr/bin/cat", "/srv/audited/x", "openat", "allow", "allow_audit"]]},
 "ra04": {"installed": true, "active": "active", "restarts": ["active"], "break_on_load": true,
          "events": [["/usr/bin/bash", "$work/opt/app/tool", "execve", "deny", "deny"]]},
 "ra03": {"installed": false}}
EOJ
cat > "$work/bin/fake.py" <<'EOP'
import glob, hashlib, json, os, re, sys, time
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
    return open(state_file).read().strip() if os.path.exists(state_file) else h.get("active", "inactive")
def nat(x):
    return [int(c) if c.isdigit() else c for c in re.split(r"(\d+)", os.path.basename(x))]
def built():
    out = ["## This file is automatically generated from %s/rules.d" % d]
    for f in sorted(glob.glob(d + "/rules.d/*.rules"), key=nat):
        out += [l.rstrip("\n") for l in open(f) if l.strip() and not re.match(r"^\s*#", l)]
    return "\n".join(out) + "\n"
def compiled_rules():
    try:
        return [l.strip() for l in open(d + "/compiled.rules") if l.strip() and not l.startswith("#")]
    except IOError:
        return []
if tool == "rpm":
    if args == ["-q", "fapolicyd"]:
        print("fapolicyd-1.4.5-1.el9.x86_64" if h.get("installed") else "package fapolicyd is not installed"); sys.exit(0 if h.get("installed") else 1)
    if args[:1] == ["-q"] and args[-1] == "fapolicyd":
        u, g = os.environ["FAKE_FA_USER"], os.environ["FAKE_FA_GROUP"]
        print("-rw-r--r-- %s %s /etc/fapolicyd/fapolicyd.trust\ndrwxr-x--- %s %s /etc/fapolicyd/trust.d" % (u, g, u, g)); sys.exit(0)
    if args[:1] == ["-qf"]:
        if args[1] in ("/usr/bin/ls", os.path.realpath("/usr/bin/ls")):  # a link on some runners (Rust coreutils)
            print("coreutils-8.32-35.el9.x86_64"); sys.exit(0)
        print("file %s is not owned by any package" % args[1]); sys.exit(1)
    if args[:1] == ["-V"]:
        # coreutils' ls changed since it was installed - until dnf reinstall puts it back
        if args[1].startswith("coreutils") and not os.path.exists(os.path.join(work, "state", name + ".reinstalled")):
            print("S.5....T.    " + os.path.realpath("/usr/bin/ls")); sys.exit(1)
        sys.exit(0)
    sys.exit(1)
if tool == "dnf":
    if args[:2] == ["-y", "reinstall"]:
        open(os.path.join(work, "state", name + ".reinstalled"), "w").write(" ".join(args[2:])); sys.exit(0)
    sys.exit(1)
if tool == "systemctl":
    unit = args[-1]
    if args[0] == "is-active":
        s = state() if unit == "fapolicyd" else "active"
        "--quiet" in args or print(s); sys.exit(0 if s == "active" else 3)
    if args[0] == "restart":
        seq = h.get("restarts", ["active"])
        n = len([l for l in open(os.path.join(work, "calls", name)) if l.startswith("systemctl restart")])
        s = seq[min(n, len(seq)) - 1]; open(state_file, "w").write(s); sys.exit(0 if s == "active" else 1)
    if args[0] == "stop":
        open(state_file, "w").write("inactive"); sys.exit(0)
    sys.exit(0)
if tool == "journalctl":
    print("Loading rule file\nRuleset identity: 0f00\nUpdating trust database\nUpdated"); sys.exit(0)
if tool == "ausearch":
    rules = compiled_rules()
    num = {}
    for i, r in enumerate(rules, 1):
        num.setdefault(r.split()[0], i)
    if not h.get("events"):
        print("<no matches>", file=sys.stderr); sys.exit(1)
    now = time.strftime("%m/%d/%Y %H:%M:%S", time.localtime(time.time() + 5))
    for n, ev in enumerate(h["events"]):
        exe, path, sc, resp, by = ev[:5]
        x = ev[5] if len(ev) > 5 else {}       # 1.157.0: the record's other fields (proctitle, comm, subj, obj, trust)
        print("----")
        if x.get("proctitle"):
            print("type=PROCTITLE msg=audit(%s.000:1%d) : proctitle=%s" % (now, n, x["proctitle"]))
        print("type=PATH msg=audit(%s.000:1%d) : item=0 name=%s inode=1 mode=file,755%s" % (now, n, path, (" obj=" + x["obj"]) if x.get("obj") else ""))
        print("type=SYSCALL msg=audit(%s.000:1%d) : arch=x86_64 syscall=%s success=%s ppid=%s pid=%s exe=%s uid=root%s%s" % (
            now, n, sc, "no" if resp == "deny" else "yes", x.get("ppid", "1"), x.get("pid", "2"), exe,
            (" comm=" + x["comm"]) if x.get("comm") else "", (" subj=" + x["subj"]) if x.get("subj") else ""))
        no = num.get("deny_audit" if by == "deny" else by, 0)
        # the first event as an old ausearch prints it: fan_type=1, fan_info in hex (as the kernel writes it)
        ft, fi = ("1", "%X" % no) if n == 0 else ("rule_info", str(no))
        print("type=FANOTIFY msg=audit(%s.000:1%d) : resp=%s fan_type=%s fan_info=%s%s" % (now, n, resp, ft, fi,
              "".join(" %s=%s" % (k, x[k]) for k in ("subj_trust", "obj_trust") if k in x)))
    sys.exit(0)
if tool == "fapolicyd-cli":
    if "--list" in args:
        for i, r in enumerate(compiled_rules(), 1):
            print("%d. %s" % (i, r))
        sys.exit(0)
    if args[:2] == ["--file", "add"]:
        path, tf = args[2], os.path.join(d, "trust.d", args[args.index("--trust-file") + 1])
        line = "%s %d %s" % (path, os.path.getsize(path), hashlib.sha256(open(path, "rb").read()).hexdigest())
        have = open(tf).read() if os.path.exists(tf) else "# AUTOGENERATED FILE VERSION 3\n"
        if line in have.splitlines():
            print("After removing duplicates, there is nothing to add"); sys.exit(9)
        old = os.umask(0o077); open(tf, "w").write(have + line + "\n"); os.umask(old); sys.exit(0)
    if "--check-config" in args:
        print("Daemon config is OK"); sys.exit(0)
    sys.exit(0)
if tool == "selinuxenabled":
    sys.exit(1)
if tool == "fagenrules":
    b = built()
    have = open(d + "/compiled.rules").read() if os.path.exists(d + "/compiled.rules") else ""
    if "--check" in args:
        print("/usr/sbin/fagenrules: No change" if b == have else "/usr/sbin/fagenrules: Rules have changed and should be updated"); sys.exit(0)
    open(d + "/compiled.rules", "w").write(b)
    if "--load" in args and h.get("break_on_load") and any("# removed by" in open(f).read() for f in glob.glob(d + "/rules.d/*.rules")):
        open(state_file, "w").write("failed")
    sys.exit(0)
sys.exit(0)
EOP
for t in rpm dnf systemctl journalctl ausearch fapolicyd-cli fagenrules selinuxenabled restorecon; do
    printf '#!/bin/sh\nexec "%s" "%s" "$0" "$@"\n' "$py" "$work/bin/fake.py" > "$work/bin/$t"; chmod 755 "$work/bin/$t"
    if [ "$(PATH="$work/bin:$PATH" FAKE_FA_WORK="$work" "$t" --is-fake 2>&1)" != "FAKE $t" ]; then
        echo "ABORT - $t is not the fake; not running anything"; exit 1
    fi
done
for h in ra01 ra02 ra04; do PATH="$work/bin:$PATH" FAKE_FA_WORK="$work" FAKE_FA_HOST=$h fagenrules >/dev/null; done
inv() {
    echo "all:"; echo "  hosts:"
    for h in ra01 ra02 ra03 ra04; do
        printf '#!/bin/sh\nFAKE_FA_HOST=%s exec "%s" "$@"\n' "$h" "$py" > "$work/py-$h"; chmod 755 "$work/py-$h"
        echo "    $h.example.mil: {ansible_connection: local, ansible_become: false, ansible_python_interpreter: $work/py-$h, fapolicyd_dir: $work/$h/etc}"
    done
    echo "    gone01.example.mil: {ansible_host: 127.0.0.1, ansible_port: 1, ansible_connection: ssh}"
}
inv > "$work/inv.yml"
# podman's storage.conf: users' own storage under the work folder (not this machine's), root's as podman's default
printf 'rootless_storage_path = "%s/rootless/$USER"\n' "$work" > "$work/storage.conf"
cat > "$work/vars.json" <<EOJ
{"report_web_dest": "$work/site", "site_syslog": false, "fapolicyd_wait": 2, "fapolicyd_rules_storage_conf": "$work/storage.conf",
 "fapolicyd_rules_ctr_path": "$work/no-container-tools",
 "act_triage_script_src": "$repo/tests/containers/fake_act.py", "act_triage_dest_dir": "$work/act", "act_triage_poll": 1,
 "act_triage_python_candidates": ["$py"],
 "fapolicyd_rules_user_dirs": ["/home/", "/run/user/", "/var/tmp/", "/dev/shm/"], "fapolicyd_rules_guard_seconds": 617}
EOJ
for u in /home/ /run/user/ /var/tmp/ /dev/shm/; do
    case "$work/" in "$u"*) echo "FAIL - the work folder $work is in $u, a folder users can write: no trust entries"; exit 1;; esac
done

run() {  # run HOST|all [ansible-playbook args...] -> $work/out.txt, $rc
    local h="$1"; shift
    rm -rf "$work/site"; mkdir -p "$work/site"
    (cd "$repo" && PATH="$work/bin:$PATH" FAKE_FA_WORK="$work" FAKE_FA_USER="$me" FAKE_FA_GROUP="$mygroup" \
        FAKE_ACT_OUT="$work/act" FAKE_ACT_CONFIG="$work/act.json" \
        FAKE_FA_HOST="$([ "$h" = all ] || echo "$h")" \
        ANSIBLE_STDOUT_CALLBACK=default ANSIBLE_NOCOLOR=1 ANSIBLE_LOCALHOST_WARNING=False ANSIBLE_DEPRECATION_WARNINGS=False \
        ANSIBLE_HOST_KEY_CHECKING=False ANSIBLE_TIMEOUT=3 \
        "$ap" -i "${INV:-$work/inv.yml}" playbooks/fapolicyd.yml -e "@$work/vars.json" \
        $([ "$h" = all ] || echo "-l $h.example.mil") "$@") > "$work/out.txt" 2>&1
    rc=$?
}
report() {
    "$py" -c 'import json, glob, sys; f = sorted(glob.glob(sys.argv[1] + "/*/latest.json")); print(json.dumps(json.load(open(f[-1])))) if f else print("{}")' "$work/site"
}
check() {  # check "label" PYTHON-EXPRESSION-ON-r (the report), s (its sections by title) and fa_report.py's helpers
    report > "$work/report.json"
    if "$py" "$here/fa_report.py" "$work/report.json" check "$2"; then ok "$1"; else bad "$1: $(head -c 3000 "$work/report.json")"; fi
}
same() { [ "$(cat "$1")" = "$(cat "$2")" ]; }   # cmp -s without diffutils (not in every test image)
lines_of() {  # lines_of FILE: the lines the report gives to approve (changes, then held back for a person), one per line
    report > "$work/report.json"
    "$py" "$here/fa_report.py" "$work/report.json" lines > "$1" || bad "the report's lines cannot be read: $(head -c 1000 "$work/report.json")"
}

# ---- read only: every host -------------------------------------------------------------------------------------
run all
[ "$rc" = 0 ] || [ "$rc" = 4 ] && ok "read only: the job runs (rc $rc: gone01 cannot be reached)" || bad "read only: rc $rc" 40
lines_of "$work/lines.txt"
sha="$(sha256sum "$work/opt/app/tool" | cut -d' ' -f1)"; size="$(stat -c %s "$work/opt/app/tool")"
T1="trust file: $work/opt/app/tool size $size sha256 $sha"
grep -qxF "$T1" "$work/lines.txt" && ok "ra01: the host file blocked gets its trust entry, pinned to its size and sha256" || bad "no trust line: $(cat "$work/lines.txt")"
grep -qxF "allow rule: allow perm=any all : dir=/var/lib/containers/storage/overlay/" "$work/lines.txt" && ok "  ... the container's file inside an image: container storage's rule" || bad "no storage rule"
grep -qxF "remove rule: 50-local.rules: allow perm=open all : dir=/srv/data/" "$work/lines.txt" \
    && grep -qxF "remove rule: 50-local.rules: allow perm=execute all : dir=/home/*/bin/" "$work/lines.txt" \
    && grep -qxF "remove rule: 50-local.rules: allow perm=execute uid=0 trust=1 : path=/usr/bin/ls" "$work/lines.txt" \
    && grep -qxF "remove rule: 50-local.rules: allow perm=execute exe=/usr/bin/crun : path=/srv/app/server" "$work/lines.txt" \
    && ok "  ... the clean-up: a repeat (in the file, and of the containers job's file), a wildcard, an RPM-owned file's rule" || bad "clean-up: $(cat "$work/lines.txt")"
grep -qxF "remove rule: 50-local.rules: allow perm=any all : dir=/usr/lib/" "$work/lines.txt" && grep -qxF "rename rules file: 50-local.rules -> 39-local.rules" "$work/lines.txt" \
    && ok "  ... a rule that opens a system folder; the file renamed before the stock deny rules" || bad "broad/rename: $(cat "$work/lines.txt")"
check "permissive: 0 -> 1 offered (ra01 blocks while enforcing); 1 -> 0 (ra02 is permissive) - both held back for a person" \
      '("ra01.example.mil", "permissive: 0 -> 1") in [x[:2] for x in held(r)] and ("ra02.example.mil", "permissive: 1 -> 0") in [x[:2] for x in held(r)] and not any(x.startswith("permissive") for x in changes(r))'
grep -q "35-site-containers.rules" "$work/lines.txt" && bad "a line for the containers job's own file" || ok "  ... nothing for the containers job's own file (its wildcard: for a person)"
check "the report: blocked, would be blocked (permissive), permissive on 1 - critical" \
      '[(x["label"], x["value"]) for x in r["summary"]][:2] == [("Blocked", 8), ("Would be blocked (permissive)", 1)] and "permissive on 1" in r["title"] and r["status"] == "critical"'
check "ra02's would-be block gets its trust entry; its allow_audit allow is not a block" \
      'any(row[0] == "ra02.example.mil" and row[1] == "Low - would be (permissive)" and row[3].endswith("/opt/app/tool2") for row in s["What fapolicyd blocked"]["rows"]) and not any("/srv/audited/" in row[3] for row in s["What fapolicyd blocked"]["rows"])'
check "for a person: the file in a user folder, the containers job's wildcard" \
      'any("/home/u/bin/x is in a folder users can write" in x for x in person(r)) and any("35-site-containers.rules" in x and "the containers job" in x for x in person(r)) and not any("/usr/bin/ls" in x or "tool3" in x or "tool4" in x for x in person(r))'
sha3="$(sha256sum "$work/opt/app/tool3" | cut -d' ' -f1)"; size3="$(stat -c %s "$work/opt/app/tool3")"
R="reinstall package: coreutils-8.32-35.el9.x86_64 ($(readlink -f /usr/bin/ls) does not match it)"
U="trust update: $work/opt/app/tool3 size $size3 sha256 $sha3"
L="reload trust database (fapolicyd-cli --update)"
grep -qxF "$R" "$work/lines.txt" && grep -qxF "$U" "$work/lines.txt" && grep -qxF "$L" "$work/lines.txt" \
    && ok "0.52.0: lines for what was for a person - the RPM file that changed (reinstall), the trusted file that changed (trust update), the file trusted but not loaded (reload)" \
    || bad "new lines: $(cat "$work/lines.txt")"
check "  ... what each does, in the report" \
      'any(row[1].startswith("reinstall package:") and "dnf reinstall" in row[3] for row in why_rows(r)) and any(row[1].startswith("trust update:") and "vendor" in row[3] for row in why_rows(r))'
check "what each change does: the system folder's rule blocks more (held back: in the summary and in ra01's row)" \
      'any(row[1].endswith("dir=/usr/lib/") and row[3].startswith("blocks more") for row in why_rows(r)) and any(i["code"].endswith("dir=/usr/lib/") and i.get("fix", "").startswith("blocks more") for i in server_items(r, "ra01.example.mil", "Held back for a person"))'
check "ra03 not installed, gone01 not read" 'not_installed(r) == ["ra03.example.mil"] and not_read(r) == ["gone01.example.mil"]'

# ---- ACT's analysis (fapolicyd_act): in the report, by its headings, for a host with blocks -------------------------
run ra01 -e '{"fapolicyd_act": true}'
check "ACT without a key (no ACT model key credential): not run, said in the report" \
      'any("ACT did not run: the template has no" in x for x in person(r)) and "ra01.example.mil: ACT\x27s analysis" not in s'
GENAI_KEY=test-key run ra01 -e '{"fapolicyd_act": true}'
check "ACT's analysis of ra01's blocks in the report, by its own headings" \
      '"ra01.example.mil: ACT\x27s analysis" in s and s["ra01.example.mil: Blocked"]["lines"] == ["1. tool is not trusted: add it to the trust database"] and "ra01.example.mil: Risk" in s'
grep -q 'trust file: ' "$work/act/fake-act-stdin.txt" 2>/dev/null && grep -q '"ACT_TOOLS": "0"' "$work/act/fake-act-env.json" \
    && ok "  ... ACT got the job's own reading (the proposed changes) and was asked for a plain answer" || bad "ACT evidence: $(head -c 300 "$work/act/fake-act-stdin.txt" 2>&1)"
calls0="$(cat "$work/act/fake-act-calls.log" 2>/dev/null | wc -l)"
GENAI_KEY=test-key run ra01 -e '{"fapolicyd_act": true, "site_act_enabled": false}'
check "ACT off (site_act_enabled false): not asked, said in the report in one line" \
      'any("ACT is off (site_act_enabled false)." in x for x in person(r)) and "ra01.example.mil: ACT\x27s analysis" not in s'
[ "$(cat "$work/act/fake-act-calls.log" 2>/dev/null | wc -l)" = "$calls0" ] && ok "  ... ACT was not called" || bad "ACT off: ACT was called"

# ---- the workflow's check: each host's changes handed on, NEEDS APPROVAL, nothing changed ------------------------
run all -e '{"fapolicyd_workflow": true}'
[ "$rc" = 2 ] && grep -q 'NEEDS APPROVAL - ' "$work/out.txt" && ! [ -e "$work/ra01/etc/trust.d/site-approved" ] \
    && ok "the workflow's check: NEEDS APPROVAL (exit 2), nothing changed" || bad "workflow check: rc $rc" 40
grep 'NEEDS APPROVAL' "$work/out.txt" > "$work/needs.txt"
grep -q "ra01.example.mil: trust file: $work/opt/app/tool size" "$work/needs.txt" && grep -q "ra02.example.mil: trust file: .*tool2" "$work/needs.txt" \
    && ok "  ... each host with its own lines (ra01's trust entry, ra02's would-be block's)" || bad "workflow plan: $(cat "$work/needs.txt")"
grep -q 'permissive: 0 -> 1' "$work/needs.txt" && bad "permissive: 0 -> 1 in the workflow's plan" || ok "  ... permissive: 0 -> 1 held back for a person"
grep -q 'dir=/usr/lib/' "$work/needs.txt" && bad "a stricter clean-up on an enforcing host in the plan" || ok "  ... the clean-up that blocks more, on an enforcing host, held back"
grep -q 'ra02.example.mil: [^|]*permissive: 1 -> 0' "$work/needs.txt" && bad "permissive: 1 -> 0 with would-be blocks in the window" \
    || { grep -q 'ra02.example.mil: permissive: 1 -> 0: 1 would-be block' "$work/out.txt" && ok "  ... permissive: 1 -> 0 held while ra02 has a would-be block" || bad "held line not said"; }
# the approved job, as the workflow hands it the plan: each host its own lines only
T2="$(grep '^trust file: .*tool2' "$work/lines.txt")"
run all -e "{\"fapolicyd_workflow_plan\": {\"ra02.example.mil\": [\"$T2\"]}, \"fapolicyd_workflow_plan_workflow\": \"71\", \"awx_workflow_job_id\": 71}"
grep -q "/opt/app/tool2 " "$work/ra02/etc/trust.d/site-approved" && ! [ -e "$work/ra01/etc/trust.d/site-approved" ] && grep -q '^permissive = 1$' "$work/ra02/etc/fapolicyd.conf" \
    && ok "the approved job: ra02's plan made on ra02 only (ra01 has none)" || bad "workflow approved: rc $rc" 40

# ---- the changes, approved: Check, then for real --------------------------------------------------------------
"$py" - "$work/lines.txt" "$work/ok1.json" <<'EOP'
import json, sys
lines = [l.strip() for l in open(sys.argv[1]) if l.strip()]
want = [l for l in lines if l.startswith(("trust file: ", "allow rule: ")) and "tool2" not in l] + \
       [l for l in lines if l.startswith(("remove rule: 50-local", "rename rules file: 50-local"))]
json.dump({"fapolicyd_approved": want}, open(sys.argv[2], "w"))
EOP
run ra01 -e "@$work/ok1.json" --check
[ "$rc" = 0 ] && ! [ -e "$work/ra01/etc/trust.d/site-approved" ] && [ -e "$work/ra01/etc/rules.d/50-local.rules" ] && grep -q "would change - made: " "$work/out.txt" \
    && ok "Check with the changes approved: would change, nothing changed" || bad "Check: rc $rc" 40
run ra01 -e "@$work/ok1.json"
[ "$rc" = 0 ] && ok "the changes approved: the job ends well (the stricter one refused while enforcing, said)" || bad "changes: rc $rc" 40
grep -qxF "$work/opt/app/tool $size $sha" "$work/ra01/etc/trust.d/site-approved" && [ "$(stat -c %a "$work/ra01/etc/trust.d/site-approved")" = 644 ] \
    && ok "  ... the trust entry in site-approved, the file readable to fapolicyd (0644, not fapolicyd-cli's 0600)" || bad "trust file: $(stat -c %a "$work/ra01/etc/trust.d/site-approved" 2>&1)"
grep -qxF "allow perm=any all : dir=/var/lib/containers/storage/overlay/" "$work/ra01/etc/rules.d/36-site-approved.rules" && ok "  ... the storage rule in 36-site-approved.rules" || bad "own rules file"
f="$work/ra01/etc/rules.d/39-local.rules"
[ -e "$f" ] && [ ! -e "$work/ra01/etc/rules.d/50-local.rules" ] && [ "$(grep -c '^# removed by site-automation (fapolicyd rules job, approved ' "$f")" = 4 ] \
    && [ "$(grep -c '^allow perm=open all : dir=/srv/data/' "$f")$(grep -c '^allow  perm=open all : dir=/srv/data/' "$f")" = 01 ] \
    && grep -q '^allow perm=any all : dir=/usr/lib/$' "$f" \
    && ok "  ... 50-local renamed 39-local; 4 rules commented out, marked (the later repeat); the stricter one still there" || bad "rules file: $(cat "$f" 2>&1)"
[ "$(PATH="$work/bin:$PATH" FAKE_FA_WORK="$work" FAKE_FA_HOST=ra01 fagenrules --check)" = "/usr/sbin/fagenrules: No change" ] && grep -q 'fagenrules --load' "$work/calls/ra01" \
    && ok "  ... the rules loaded (fagenrules --load), compiled.rules as the files say" || bad "compiled.rules not rebuilt"
check "  ... the report: changed, the stricter one refused - it blocks more while enforcing" \
      's["Trust and rules: what this run did"]["rows"][0][1] == "changed" and "it blocks more, and fapolicyd is enforcing" in s["Trust and rules: what this run did"]["rows"][0][5]'

# ---- 0.52.0: the reinstall, the trust update and the reload, approved ---------------------------------------------
run ra01 -e "{\"fapolicyd_approved\": [\"$R\", \"$U\", \"$L\"]}" --check
[ "$rc" = 0 ] && ! [ -e "$work/state/ra01.reinstalled" ] && grep -q "^$work/opt/app/tool3 20 " "$work/ra01/etc/trust.d/vendor" \
    && ok "Check with them approved: nothing reinstalled, the vendor's trust file as it was" || bad "Check new lines: rc $rc" 40
run ra01 -e "{\"fapolicyd_approved\": [\"$R\", \"$U\", \"$L\"]}"
[ "$rc" = 0 ] && [ "$(cat "$work/state/ra01.reinstalled" 2>/dev/null)" = "coreutils-8.32-35.el9.x86_64" ] \
    && ok "  ... the package reinstalled, the same version (dnf -y reinstall), and rpm -V clean after" || bad "reinstall: rc $rc" 40
grep -qxF "$work/opt/app/tool3 $size3 $sha3" "$work/ra01/etc/trust.d/vendor" && [ "$(grep -c 'tool3' "$work/ra01/etc/trust.d/vendor")" = 1 ] \
    && grep -q "/opt/app/tool4 " "$work/ra01/etc/trust.d/vendor" \
    && ok "  ... tool3's entry updated in the vendor's trust file (its size and sha256 now), tool4's left as it was" || bad "trust update: $(cat "$work/ra01/etc/trust.d/vendor")"
[ "$(grep -c '^fapolicyd-cli --update' "$work/calls/ra01")" -ge 1 ] && ok "  ... the trust database reloaded (fapolicyd-cli --update)" || bad "no reload"
run ra01
lines_of "$work/lines2.txt"
grep -q '^reinstall package: \|^trust update: ' "$work/lines2.txt" && bad "offered again after it was made: $(cat "$work/lines2.txt")" || ok "  ... not offered again on the next run"

# ---- 0.52.0: a large file gets its trust entry; fapolicyd_rules_offer: [] leaves all of it for a person -------------
# ---- podman's storage before anything of it is blocked (fapolicyd_rules_offer: podman) ---------------------------
# ra04 has no container's block: its podman lines come from the storage alone
mkdir -p "$work/podgraph/overlay/l" "$work/podgraph/overlay/0a1b2c" "$work/rootless/$me/overlay/l" "$work/rootless/$me/overlay/9f8e7d"
printf 'graphroot = "%s/podgraph"\nrootless_storage_path = "%s/rootless/$USER"\n' "$work" "$work" > "$work/storage2.conf"
P1="allow rule: allow perm=any all : dir=$work/podgraph/overlay/"
P2="allow rule: allow perm=any all : dir=$work/rootless/$me/overlay/"
run ra04 -e "{\"fapolicyd_rules_storage_conf\": \"$work/storage2.conf\"}"
lines_of "$work/plines.txt"
grep -qxF "$P1" "$work/plines.txt" && ok "podman: root's storage with an image gets its rule before anything of it is blocked" || bad "no podman line: $(cat "$work/plines.txt")"
check "  ... why: the storage and its image layers" \
      'any(row[1] == "'"$P1"'" and "root\x27s storage '"$work"'/podgraph has 1 image layer(s)" in row[2] for row in why_rows(r))'
if [ "$(id -u)" -ge 1000 ]; then
    grep -qxF "$P2" "$work/plines.txt" && ok "  ... and $me's own storage (rootless_storage_path), said to be theirs" || bad "no rootless podman line"
    check "  ... the user's own storage: anything they put there may then run" \
          'any(row[1] == "'"$P2"'" and "own storage: anything they put there may then run" in row[2] for row in why_rows(r))'
fi
run ra04 -e "{\"fapolicyd_rules_storage_conf\": \"$work/storage2.conf\", \"fapolicyd_rules_offer\": [\"update\"]}"
lines_of "$work/plines.txt"
grep -qF "/overlay/" "$work/plines.txt" && bad "a podman line without podman in fapolicyd_rules_offer" || ok "  ... none without podman in fapolicyd_rules_offer"
run ra01 -e "{\"fapolicyd_rules_storage_conf\": \"$work/storage2.conf\", \"fapolicyd_approved\": [\"$P1\"]}"
[ "$rc" = 0 ] && grep -qxF "${P1#allow rule: }" "$work/ra01/etc/rules.d/36-site-approved.rules" && ok "  ... approved (ra01): the rule in 36-site-approved.rules" || bad "podman rule not written: rc $rc" 30
run ra01 -e "{\"fapolicyd_rules_storage_conf\": \"$work/storage2.conf\"}"
lines_of "$work/plines.txt"
grep -qxF "$P1" "$work/plines.txt" && bad "the podman line offered again once in a rules file" || ok "  ... not offered again once a rules file has it"
rm -rf "$work/rootless/$me/overlay"

run ra04 -e '{"fapolicyd_rules_hash_max_mb": 0}'
check "a file over fapolicyd_rules_hash_max_mb: hashed (up to fapolicyd_rules_large_mb), its trust entry, said to be large" \
      'any(row[1].startswith("trust file: ") and row[1].split()[2].endswith("/opt/app/tool") and "a large file" in row[3] for row in why_rows(r))'
run ra04 -e '{"fapolicyd_rules_hash_max_mb": 0, "fapolicyd_rules_offer": []}'
check "  ... with fapolicyd_rules_offer: [] it is for a person, as before" 'any("/opt/app/tool is 0 MB: not hashed here" in x for x in person(r))'

# ---- permissive: 1 -> 0, and its would-be block's trust entry ----------------------------------------------------
T2="$(grep '^trust file: .*tool2' "$work/lines.txt")"
run ra02 -e "{\"fapolicyd_approved\": [\"$T2\", \"permissive: 1 -> 0\"]}"
[ "$rc" = 0 ] && grep -q '^permissive = 0$' "$work/ra02/etc/fapolicyd.conf" && grep -q 'systemctl restart fapolicyd' "$work/calls/ra02" \
    && grep -q "/opt/app/tool2 " "$work/ra02/etc/trust.d/site-approved" \
    && ok "ra02: permissive = 0, fapolicyd restarted, the would-be block trusted first" || bad "ra02: rc $rc" 40
check "  ... the report: permissive no longer counted" '"permissive on" not in r["title"]'

# ---- fapolicyd fails after a rules change on a host where it ran: every file put back ----------------------------
cp "$work/ra04/etc/rules.d/50-local.rules" "$work/ra04-before.rules"
run ra04 -e '{"fapolicyd_approved": ["remove rule: 50-local.rules: allow perm=execute all : dir=/home/*/bin/"]}'
[ "$rc" = 2 ] && same "$work/ra04-before.rules" "$work/ra04/etc/rules.d/50-local.rules" && [ "$(cat "$work/state/ra04.active")" = active ] \
    && ok "ra04: fapolicyd failed after the rules change - the file put back, the rules rebuilt, fapolicyd running (exit 2)" || bad "ra04: rc $rc, $(cat "$work/ra04/etc/rules.d/50-local.rules")" 40
check "  ... the report: rolled back, why" 's["Trust and rules: what this run did"]["rows"][0][1] == "rolled back" and "every file put back" in s["Trust and rules: what this run did"]["rows"][0][5]'

# ---- a line the job never gives: nothing changed ------------------------------------------------------------------
cp "$work/ra04/etc/rules.d/50-local.rules" "$work/ra04-before.rules"
run ra04 -e '{"fapolicyd_approved": ["remove rule: 50-local.rules: allow perm=execute all : dir=/home/*/bin/ (ra04)", "rm -rf /"]}'
[ "$rc" = 2 ] && same "$work/ra04-before.rules" "$work/ra04/etc/rules.d/50-local.rules" && grep -q 'refused: a line approved is not one this job gives' "$work/out.txt" \
    && ok "a line the job never gives (and one copied with a host name): nothing changed (exit 2)" || bad "refused: rc $rc" 30
if ls -d /tmp/*.fapolicyd-rules "${TMPDIR:-/tmp}"/*.fapolicyd-rules >/dev/null 2>&1; then bad "a way-back folder was left behind"; else ok "no way-back folder left behind"; fi

# ---- 1.79.15: Ansible's own remote tmp rule - never proposed for removal; a change Ansible cannot run after: put back ----
# ra05 (its own inventory): 25-remote.rules allows text files in /var/tmp/ and in the connecting user's ~/.ansible/tmp/.
# Its python refuses to run a module while compiled.rules no longer has the /var/tmp/ rule - as fapolicyd blocks
# AnsiballZ when Ansible's tmp is there (a become to another user) - raw still runs.
myhome="$(getent passwd "$me" | cut -d: -f6)"
d="$work/ra05/etc"; mkdir -p "$d/rules.d" "$d/trust.d"
cp "$work/ra04/etc/fapolicyd.conf" "$d/fapolicyd.conf"
for f in 10-languages.rules 41-shared-obj.rules 90-deny-execute.rules 35-site-containers.rules; do cp "$work/ra01/etc/rules.d/$f" "$d/rules.d/$f"; done
VT="allow perm=any all : ftype=text/plain dir=/var/tmp/"
AT="allow perm=any all : ftype=text/plain dir=$myhome/.ansible/tmp/"
printf '%s\n%s\n' "$VT" "$AT" > "$d/rules.d/25-remote.rules"
"$py" - "$work/hosts.json" <<'EOPY'
import json, sys
h = json.load(open(sys.argv[1]))
h["ra05"] = {"installed": True, "active": "active", "restarts": ["active"], "events": []}
json.dump(h, open(sys.argv[1], "w"))
EOPY
PATH="$work/bin:$PATH" FAKE_FA_WORK="$work" FAKE_FA_HOST=ra05 fagenrules >/dev/null
printf '#!/bin/sh\nif ! grep -qF "dir=/var/tmp/" "%s/compiled.rules"; then echo "python3: AnsiballZ: Operation not permitted (fapolicyd)" >&2; exit 126; fi\nFAKE_FA_HOST=ra05 exec "%s" "$@"\n' "$d" "$py" > "$work/py-ra05"
chmod 755 "$work/py-ra05"
printf 'all:\n  hosts:\n    ra05.example.mil: {ansible_connection: local, ansible_become: false, ansible_python_interpreter: %s, fapolicyd_dir: %s}\n' "$work/py-ra05" "$d" > "$work/inv5.yml"
INV="$work/inv5.yml" run ra05
lines_of "$work/lines5.txt"
grep -qxF "remove rule: 25-remote.rules: $VT" "$work/lines5.txt" && ! grep -qF "/.ansible/tmp/" "$work/lines5.txt" \
    && ok "1.79.15: the connecting user's ~/.ansible/tmp rule is not proposed for removal (the /var/tmp/ one still is)" || bad "ansible tmp: $(cat "$work/lines5.txt")" 30
check "  ... the report: kept, needed by Ansible, pipelining named" \
      'any("25-remote.rules line 2" in x and "needed by Ansible: kept" in x and "/.ansible/tmp" in x for x in kept(r)) and "pipelining = True" in kept_text(r)'
cp "$d/rules.d/25-remote.rules" "$work/ra05-before.rules"
INV="$work/inv5.yml" run ra05 -e "{\"fapolicyd_rules_when_enforcing\": true, \"fapolicyd_approved\": [\"remove rule: 25-remote.rules: $VT\"]}"
[ "$rc" != 0 ] && same "$work/ra05-before.rules" "$d/rules.d/25-remote.rules" && grep -qF "dir=/var/tmp/" "$d/compiled.rules" \
    && ok "1.79.15: a change after which Ansible cannot run a module: every file put back over raw, the rules loaded again (rc $rc)" \
    || bad "ra05 rollback: rc $rc, $(cat "$d/rules.d/25-remote.rules")" 40
grep -q 'Ansible after the change - a module runs here' "$work/out.txt" && grep -q 'Ansible can no longer run here - every file put back (raw)' "$work/out.txt" \
    && ok "  ... a new connection ran a module, failed, put back with raw" || bad "the Ansible check did not run" 40
ls -d "${TMPDIR:-/tmp}"/*.fapolicyd-rules >/dev/null 2>&1 && bad "  ... the way back left behind" || ok "  ... the way back removed"
ps -eo args= | command grep -qx "sleep 617" && bad "  ... a guard still waits on the host" || ok "  ... the guard disarmed (nothing waits)"
check "  ... the report: rolled back, Ansible could not run, it runs there again" \
      'any(row[0] == "ra05.example.mil" and row[1] == "rolled back" and "Ansible could not run a module" in row[5] and "Ansible runs there again" in row[5] for row in s["Trust and rules: what this run did"]["rows"])'

# ---- 1.157.0 / 1.158.0 (ra06): a container runtime run from memory (exe=/, comm=3: podman exec) denied a trusted shared
# library - 1.158.0: the container profile offered (one line, its own 04-site-container-profile.rules, before the stock
# rules), never an exe=/ allow rule from the generic rule maker; approved: the file written and loaded; run again: in place
CRUN_LIBS="allow perm=open uid=0 exe=/ comm=3 trust=0 : ftype=application/x-sharedlib trust=1"
PROFILE_LINE="container profile: 04-site-container-profile.rules - crun seen denied - 8 rules"
d="$work/ra06/etc"; mkdir -p "$d/rules.d" "$d/trust.d"
cp "$work/ra04/etc/fapolicyd.conf" "$d/fapolicyd.conf"
for f in 10-languages.rules 41-shared-obj.rules 90-deny-execute.rules; do cp "$work/ra01/etc/rules.d/$f" "$d/rules.d/$f"; done
"$py" - "$work/hosts.json" <<'EOPY'
import json, sys
h = json.load(open(sys.argv[1]))
h["ra06"] = {"installed": True, "active": "active", "restarts": ["active"],
             "events": [["/", "/lib64/libsystemd.so.0", "openat", "deny", "deny",
                         {"proctitle": "/usr/bin/conmon --api-version 1 -c 0123456789ab", "comm": "3", "ppid": "99030", "pid": "99031",
                          "subj": "system_u:system_r:container_runtime_t:s0", "obj": "system_u:object_r:lib_t:s0",
                          "subj_trust": "no", "obj_trust": "yes"}]]}
json.dump(h, open(sys.argv[1], "w"))
EOPY
PATH="$work/bin:$PATH" FAKE_FA_WORK="$work" FAKE_FA_HOST=ra06 fagenrules >/dev/null
printf '#!/bin/sh\nFAKE_FA_HOST=ra06 exec "%s" "$@"\n' "$py" > "$work/py-ra06"; chmod 755 "$work/py-ra06"
printf 'all:\n  hosts:\n    ra06.example.mil: {ansible_connection: local, ansible_become: false, ansible_python_interpreter: %s, fapolicyd_dir: %s}\n' "$work/py-ra06" "$d" > "$work/inv6.yml"
INV="$work/inv6.yml" run ra06
# the job's own CHANGE: lines (its debug task), not the report's sections
grep -qF "CHANGE: $PROFILE_LINE" "$work/out.txt" && ! grep -qF "CHANGE: allow rule: allow perm=open exe=/ " "$work/out.txt" \
    && ok "1.158.0: a container runtime run from memory: the container profile offered, never an exe=/ allow rule" || bad "runtime: no offer" 30
check "  ... the report names it: run from memory (conmon), a container runtime's own rules file" \
      'any(row[2] == "/ (run from memory: /usr/bin/conmon)" and row[8] == "container runtime run from memory" for row in s["What fapolicyd blocked"]["rows"])'
INV="$work/inv6.yml" run ra06 -e "{\"fapolicyd_approved\": [\"$PROFILE_LINE\"]}"
[ "$rc" = 0 ] && grep -qxF "$CRUN_LIBS" "$d/rules.d/04-site-container-profile.rules" && ! [ -e "$d/rules.d/36-site-approved.rules" ] \
    && [ "$(command grep -v '^#' "$d/compiled.rules" | head -1)" = "$CRUN_LIBS" ] \
    && ok "  ... approved: in 04-site-container-profile.rules (not 36-site-approved.rules), loaded before the stock rules" \
    || bad "runtime approved: rc $rc, $(cat "$d/rules.d/04-site-container-profile.rules" 2>&1)" 40
INV="$work/inv6.yml" run ra06
! grep -qF "CHANGE: container profile" "$work/out.txt" && grep -q "in place (8 rules)" "$work/out.txt" \
    && ok "  ... run again: the profile in place, nothing offered" || bad "runtime rerun: offered again" 30

# ---- 1.67.0 part E: "fapolicyd - allow this" (playbooks/fapolicyd_allow.yml): one denial, the one change for it ---------------
# a stand-in AAP serves the report job's site_findings (the denial of /opt/app/tool by bash on ra04, as the fapolicyd job
# and the health check write it); the check hands on that one line, the approved job makes exactly it and reads again
fkey="$(PYTHONDONTWRITEBYTECODE=1 "$py" -c 'import sys; sys.path.insert(0, sys.argv[1] + "/plugins/filter"); import finding_filters as f; print(f.finding_id("fapolicyd_deny", sys.argv[2], sys.argv[3] + "\n" + sys.argv[4]))' "$repo" ra04.example.mil /usr/bin/bash "$work/opt/app/tool")"
fkey_other="$(PYTHONDONTWRITEBYTECODE=1 "$py" -c 'import sys; sys.path.insert(0, sys.argv[1] + "/plugins/filter"); import finding_filters as f; print(f.finding_id("fapolicyd_deny", sys.argv[2], sys.argv[3] + "\n" + sys.argv[4]))' "$repo" ra04.example.mil /usr/bin/bash /opt/app/nothing-here)"
"$py" - "$work" "$fkey" "$fkey_other" <<'EOPY'
import json, sys
work, fid, fid2 = sys.argv[1:4]
def e(i, prog, path):
    return {"id": i, "kind": "fapolicyd_deny", "host": "ra04.example.mil", "title": "fapolicyd denied %s opening %s" % (prog, path), "severity": "warning",
            "data": {"program": prog, "path": path, "count": 1}}
json.dump({"site_findings": {"ra04.example.mil": [e(fid, "/usr/bin/bash", work + "/opt/app/tool"), e(fid2, "/usr/bin/bash", "/opt/app/nothing-here"),
           {"id": "disk_full:ra04.example.mil:/", "kind": "disk_full", "host": "ra04.example.mil", "title": "/ is full", "severity": "critical", "data": {"mount": "/"}}]}},
          open(work + "/fa-artifacts.json", "w"))
EOPY
"$py" "$repo/tests/findings/aap_artifacts.py" 18696 "$work/fa-artifacts.json" 4711 & aap_pid=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/18696") 2>/dev/null && break; sleep 0.1; done
runa() {  # runa NAME ok|fail [args...] -- TEXT... -> $work/out.txt
    local name="$1" want="$2"; shift 2
    local args=() texts=() seen=0 a
    for a in "$@"; do if [ "$a" = "--" ]; then seen=1; elif [ $seen -eq 0 ]; then args+=("$a"); else texts+=("$a"); fi; done
    (cd "$repo" && PATH="$work/bin:$PATH" FAKE_FA_WORK="$work" FAKE_FA_USER="$me" FAKE_FA_GROUP="$mygroup" FAKE_FA_HOST=ra04 \
        ANSIBLE_ROLES_PATH="$repo/roles$([ -d "$repo/roles/portal_result" ] || echo ":$repo/tests/portal/stub_roles")" \
        CONTROLLER_HOST=http://127.0.0.1:18696 CONTROLLER_OAUTH_TOKEN=made-up-token ANSIBLE_SHOW_CUSTOM_STATS=1 \
        ANSIBLE_STDOUT_CALLBACK=default ANSIBLE_NOCOLOR=1 ANSIBLE_LOCALHOST_WARNING=False ANSIBLE_DEPRECATION_WARNINGS=False ANSIBLE_TIMEOUT=3 \
        "$ap" -i "$work/inv.yml" playbooks/fapolicyd_allow.yml -l ra04.example.mil -e target=ra04.example.mil -e report_job=4711 -e "@$work/vars.json" \
        -e '{"portal_requested_by": "CN=Pat Example"}' "${args[@]}") > "$work/out.txt" 2>&1
    rc=$?
    local okk=1 x
    [ "$want" = ok ] && [ $rc -ne 0 ] && okk=0
    [ "$want" = fail ] && [ $rc -eq 0 ] && okk=0
    for x in "${texts[@]}"; do
        if [ "${x:0:1}" = "!" ]; then grep -qF -- "${x:1}" "$work/out.txt" && { okk=0; echo "   unexpected: ${x:1}"; }
        else grep -qF -- "$x" "$work/out.txt" || { okk=0; echo "   missing: $x"; }; fi
    done
    [ $okk -eq 1 ] && ok "$name" || bad "$name (rc $rc)" 30
}
shaT="$(sha256sum "$work/opt/app/tool" | cut -d' ' -f1)"; sizeT="$(stat -c %s "$work/opt/app/tool")"
LT="trust file: $work/opt/app/tool size $sizeT sha256 $shaT"
runa "allow this, check: the one line for that program and path - no other change is offered" ok -e "finding_id=$fkey" -e portal_fapolicyd_phase=check -- \
    "ra04.example.mil: $LT" "fapolicyd_workflow_plan"
"$py" - "$work/out.txt" "$work" <<'EOPY' && ok "  ...the artifact fapolicyd_workflow_plan is that one line, for ra04 alone" || bad "the plan artifact"
import json, sys
text = open(sys.argv[1]).read()
i = text.find("RUN:", text.find("CUSTOM STATS"))
stats = json.JSONDecoder().raw_decode(text[i + 4:].lstrip())[0]
plan = stats["fapolicyd_workflow_plan"]
assert list(plan) == ["ra04.example.mil"] and len(plan["ra04.example.mil"]) == 1 and plan["ra04.example.mil"][0].startswith("trust file: "), plan
EOPY
[ -e "$work/ra04/etc/trust.d/site-approved" ] && bad "the check wrote a trust file" || ok "  ...the check changed nothing (no trust file)"
runa "allow this, approved with a plan that holds another line: refused, nothing changed" fail -e "finding_id=$fkey" -e portal_fapolicyd_phase=approved \
    -e "{\"fapolicyd_workflow_plan\": {\"ra04.example.mil\": [\"$LT\", \"permissive: 1 -> 0\"]}, \"fapolicyd_workflow_plan_workflow\": \"71\", \"awx_workflow_job_id\": 71}" -- "the approved line is not the one change this denial gets now"
runa "allow this, approved with another workflow run's plan: refused" fail -e "finding_id=$fkey" -e portal_fapolicyd_phase=approved \
    -e "{\"fapolicyd_workflow_plan\": {\"ra04.example.mil\": [\"$LT\"]}, \"fapolicyd_workflow_plan_workflow\": \"70\", \"awx_workflow_job_id\": 71}" -- "SA-PLAN-01"
runa "allow this, approved with a plan for another host: refused" fail -e "finding_id=$fkey" -e portal_fapolicyd_phase=approved \
    -e "{\"fapolicyd_workflow_plan\": {\"ra01.example.mil\": [\"$LT\"]}, \"fapolicyd_workflow_plan_workflow\": \"71\", \"awx_workflow_job_id\": 71}" -- "not this host's alone"
[ -e "$work/ra04/etc/trust.d/site-approved" ] && bad "a refused run wrote a trust file" || ok "  ...still no trust file"
runa "allow this, approved: exactly that line is made, then the blocks are read again: fixed" ok -e "finding_id=$fkey" -e portal_fapolicyd_phase=approved \
    -e "{\"fapolicyd_workflow_plan\": {\"ra04.example.mil\": [\"$LT\"]}, \"fapolicyd_workflow_plan_workflow\": \"71\", \"awx_workflow_job_id\": 71}" -- ": Fixed - before:" "the change is not proposed any more"
grep -q "$work/opt/app/tool " "$work/ra04/etc/trust.d/site-approved" && ok "  ...the trust entry is in the trust file, pinned to the file" || bad "no trust entry"
runa "allow this: a denial with no block now - nothing to allow, nothing changed" fail -e "finding_id=$fkey_other" -e portal_fapolicyd_phase=check -- "shows no block of /usr/bin/bash opening /opt/app/nothing-here now"
runa "allow this: a disk finding of the wrong kind is refused before anything is read" fail -e "finding_id=disk_full:ra04.example.mil:/" -e portal_fapolicyd_phase=check -- "is not in the expected form"
runa "allow this: another host's finding" fail -e "finding_id=fapolicyd_deny:ra01.example.mil:h0123456789abcdef" -e portal_fapolicyd_phase=check -- "has no finding"
kill "$aap_pid" 2>/dev/null

if [ "$fails" -gt 0 ]; then echo "FAILED: $fails"; exit 1; fi
echo "all fapolicyd rules scenarios passed"
