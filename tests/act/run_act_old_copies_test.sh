#!/usr/bin/env bash
# Old copies of ACT (1.53.0): playbooks/act_old_copies.yml and fapolicyd_denials.yml (ACT off) on UBI containers over the
# podman connection. web01 (UBI 9): an old act at /usr/local/bin/act and jdoe's saved model gemini-4-argon (with a
# made-up key); db01: /usr/local/bin/act a link to /opt/act/act already; with ansible-core 2.16 also old01 (UBI 8: only
# Python 3.6, no python3) - the module runs there, the old act is not linked (typing act would fail).
#   bash tests/act/run_act_old_copies_test.sh
# Needs: podman (CONTAINER_ENGINE for a wrapper), registry.access.redhat.com/ubi9/ubi and ubi8/ubi, the containers.podman
# collection (ACT_TEST_COLLECTIONS, else installed into a temporary folder from tests/patch/requirements.yml).
set -u
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
ap="${ANSIBLE_PLAYBOOK:-ansible-playbook}"
engine="${CONTAINER_ENGINE:-$(command -v podman)}"
web="sa-act-web-$$" db="sa-act-db-$$" old="sa-act-old-$$"
current="sa-act-current-$$" linked="sa-act-link-$$" extra="sa-act-extra-$$"
key="sk-test-made-up-4f1c9a7e2b"
work="$(mktemp -d)"
cleanup() { "$engine" rm -f -t 0 "$web" "$db" "$old" "$current" "$linked" "$extra" >/dev/null 2>&1; [ -n "${ACT_TEST_KEEP:-}" ] && cp "$work/out.txt" "$ACT_TEST_KEEP"; rm -rf "$work"; }
trap cleanup EXIT
fails=0

with36=0
"$ap" --version | head -1 | grep -q 'core 2\.16\.' && with36=1
cols="${ACT_TEST_COLLECTIONS:-}"
if [ -z "$cols" ]; then
    cols="$work/collections"
    ansible-galaxy collection install -r "$repo/tests/patch/requirements.yml" -p "$cols" >/dev/null || { echo "ABORT - could not install containers.podman"; exit 1; }
fi
start() { "$engine" run -d --name "$1" "$2" sleep infinity >/dev/null || { echo "ABORT - could not start $2"; exit 1; }; }
start "$web" registry.access.redhat.com/ubi9/ubi:latest
start "$db" registry.access.redhat.com/ubi9/ubi:latest
for name in "$current" "$linked" "$extra"; do
    start "$name" registry.access.redhat.com/ubi9/ubi:latest
done
[ $with36 = 1 ] && start "$old" registry.access.redhat.com/ubi8/ubi:8.10
# an old act, as someone put it there by hand
oldact='#!/usr/bin/env python3
ACT_VERSION = "0.4.2"  # the old one
import sys; print("act 0.4.2 (old)")'
put_old() { "$engine" exec -i "$1" sh -c 'mkdir -p /usr/local/bin; rm -f /usr/local/bin/act; cat > /usr/local/bin/act; chmod 755 /usr/local/bin/act' <<< "$oldact"; }
put_old "$web"
"$engine" exec -i "$web" sh -c "useradd -m jdoe && mkdir -p /home/jdoe/.config/act && cat > /home/jdoe/.config/act/config.json \
    && chown -R jdoe: /home/jdoe/.config && chmod 600 /home/jdoe/.config/act/config.json" \
    <<< "{\"provider\": \"genai\", \"genai\": {\"key\": \"$key\", \"model\": \"gemini-4-argon\"}}"
"$engine" exec -i "$db" sh -c 'mkdir -p /opt/act /usr/local/bin && cat > /opt/act/act && chmod 755 /opt/act/act && ln -s /opt/act/act /usr/local/bin/act' < "$repo/vendor/act/act"
"$engine" exec -i "$current" sh -c 'mkdir -p /opt/act && cat > /opt/act/act && chmod 755 /opt/act/act' < "$repo/vendor/act/act"
"$engine" exec -i "$linked" sh -c 'mkdir -p /opt/act && cat > /opt/act/local && ln -s local /opt/act/act' <<< "$oldact"
"$engine" exec -i "$extra" sh -c 'cat > /usr/bin/act && chmod 755 /usr/bin/act' <<< "$oldact"
[ $with36 = 1 ] && put_old "$old"

c="ansible_connection: containers.podman.podman, ansible_podman_executable: $engine, ansible_become: false"
{
    echo "all:"
    echo "  children:"
    echo "    linux:"
    echo "      hosts:"
    echo "        web01.example.mil: {ansible_host: $web, ansible_python_interpreter: /usr/bin/python3, $c}"
    echo "        db01.example.mil: {ansible_host: $db, ansible_python_interpreter: /usr/bin/python3, $c}"
    echo "        app01.example.mil: {ansible_host: $current, ansible_python_interpreter: /usr/bin/python3, $c}"
    echo "        app02.example.mil: {ansible_host: $linked, ansible_python_interpreter: /usr/bin/python3, $c}"
    echo "        app03.example.mil: {ansible_host: $extra, ansible_python_interpreter: /usr/bin/python3, $c}"
    [ $with36 = 1 ] && echo "        old01.example.mil: {ansible_host: $old, ansible_python_interpreter: /usr/libexec/platform-python, $c}"
} > "$work/inv.yml"
mkdir -p "$work/web"

# run NAME PLAYBOOK [args...] -- TEXT... (a TEXT starting with ! must NOT be in the output); the job must pass; -v, so a
# key in any result would show
run() {
    local tname="$1" pb="$2"; shift 2
    local args=() texts=() seen=0
    for a in "$@"; do if [ "$a" = "--" ]; then seen=1; elif [ $seen -eq 0 ]; then args+=("$a"); else texts+=("$a"); fi; done
    (cd "$repo" && ANSIBLE_COLLECTIONS_PATH="$cols" ANSIBLE_STDOUT_CALLBACK=default ANSIBLE_NOCOLOR=1 ANSIBLE_DEPRECATION_WARNINGS=False \
        "$ap" -v -i "$work/inv.yml" "playbooks/$pb" -e report_web_dest="$work/web" "${args[@]}") > "$work/out.txt" 2>&1
    local rc=$?
    if [ $rc -ne 0 ]; then
        echo "FAIL - $tname: exit $rc"; grep -E '"msg"|ERROR|fatal' "$work/out.txt" | head -8 | cut -c1-300; fails=$((fails + 1)); return 1
    fi
    if grep -qF -- "$key" "$work/out.txt" "$work"/web/*/*.json 2>/dev/null; then
        echo "FAIL - $tname: the key is in the output"; fails=$((fails + 1)); return 1
    fi
    local t
    for t in "${texts[@]}"; do
        if [ "${t:0:1}" = "!" ]; then
            ! grep -qF -- "${t:1}" "$work/out.txt" || { echo "FAIL - $tname: output has: ${t:1}"; fails=$((fails + 1)); return 1; }
        else
            grep -qF -- "$t" "$work/out.txt" || { echo "FAIL - $tname: output lacks: $t"; grep -E '"msg"|ERROR|fatal' "$work/out.txt" | head -8 | cut -c1-300; fails=$((fails + 1)); return 1; }
        fi
    done
    echo "ok   - $tname"
}
actv=$(cat "$(dirname "$0")/../../vendor/act/VERSION" | tr -d '[:space:]')   # the vendored ACT, not a number in this file
check() { if [ "$2" = "$3" ]; then echo "ok   - $1"; else echo "FAIL - $1: got [$2], expected [$3]"; fails=$((fails + 1)); fi; }
on() { "$engine" exec "$1" sh -c "$2" 2>&1; }

# Deliberately inconsistent project, isolated from the real release.
mkdir -p "$work/project/roles" "$work/project/vendor/act"
cp -R "$repo/roles/site_act" "$work/project/roles/"
cp "$repo/vendor/CHECKSUMS" "$work/project/vendor/"
printf '%s\n' "$oldact" > "$work/project/vendor/act/act"
printf '%s\n' "$actv" > "$work/project/vendor/act/VERSION"
(cd "$repo" && ANSIBLE_ROLES_PATH="$work/project/roles:$repo/roles" ANSIBLE_COLLECTIONS_PATH="$cols" ANSIBLE_NOCOLOR=1 \
    "$ap" -i "$work/inv.yml" playbooks/act_old_copies.yml) > "$work/out.txt" 2>&1
rc=$?
check "mismatched project stops the job" "$([ "$rc" -ne 0 ] && grep -q 'SA-ACT-01:' "$work/out.txt" && echo stopped)" stopped
check "  ...no server inspected" "$(grep -c 'what is there' "$work/out.txt")" 0
check "  ...no link made" "$(on "$web" 'test ! -L /usr/local/bin/act && test ! -e /opt/act && echo untouched')" untouched

run "Check: says what it would do" act_old_copies.yml --check \
    -- "The project carries ACT $actv. Check run: nothing was changed" "2 servers are on ACT $actv" \
       "/usr/local/bin/act was an old copy (ACT 0.4.2): would be linked to /opt/act/act" \
       "user jdoe's saved model is gemini-4-argon: \`act\` uses it when typed; the jobs pass their own." \
       '!db01.example.mil: /usr/local/bin/act'
check "  ...nothing changed (still a file, no /opt/act)" "$(on "$web" 'test -L /usr/local/bin/act && echo link || echo file; test -e /opt/act && echo opt || echo no-opt')" "file
no-opt"

run "Run: linked, the old one kept, the saved model reported" act_old_copies.yml \
    -- "2 servers are on ACT $actv" "/opt/act/act is a link to local (left alone)" \
       "another act at /usr/bin/act (ACT 0.4.2): add it to site_act_old_bins to have it replaced" \
       "/usr/local/bin/act was an old copy (ACT 0.4.2): linked to /opt/act/act (ACT $actv), the old one kept at /opt/act/old/act." \
       "user jdoe's saved model is gemini-4-argon" '!db01.example.mil: /usr/local/bin/act'
check "  ...the install link stays" "$(on "$linked" 'readlink /opt/act/act')" local
check "  ...the extra copy stays" "$(on "$extra" 'cat /usr/bin/act')" "$oldact"
check "  ...the link" "$(on "$web" 'readlink /usr/local/bin/act')" "/opt/act/act"
check "  ...act --version is the new one" "$(on "$web" 'HOME=/nonexistent act --version | head -1')" "act $actv"
check "  ...the backup: one file, root's 0700 folder" "$(on "$web" 'stat -c %a /opt/act/old; ls /opt/act/old | wc -l; grep -c "0.4.2" /opt/act/old/act.*')" "700
1
2"
check "  ...jdoe's settings never written" "$(on "$web" 'grep -c gemini-4-argon\" /home/jdoe/.config/act/config.json; stat -c %a /home/jdoe/.config/act/config.json')" "1
600"
check "  ...db01 left alone" "$(on "$db" 'readlink /usr/local/bin/act; test -e /opt/act/old && echo old || echo no-old')" "/opt/act/act
no-old"
check "  ...the report's ACT old copies section, web01's line in it" \
    "$(python3 -c 'import glob, json, sys
r = json.load(open(glob.glob(sys.argv[1] + "/*/latest.json")[0]))
r = r.get("report", r)
s = [x for x in r["sections"] if x.get("title") == "ACT old copies"]
print(len(s), any(row[0] == "web01.example.mil" and "was an old copy (ACT 0.4.2)" in row[1] for row in s[0]["rows"]))' "$work/web")" "1 True"

run "Again: nothing to do (old01 is said again: its copy stays)" act_old_copies.yml -l web01.example.mil,db01.example.mil \
    -- '!was an old copy' "user jdoe's saved model"

# ACT off in a job that can run ACT: the check still runs (here fapolicyd denials, which then reads and asks nothing)
put_old "$web"
run "ACT off (fapolicyd denials): the old copy still linked" fapolicyd_denials.yml -l web01.example.mil -e site_act_enabled=false \
    -- "ACT is off (site_act_enabled false)" "was an old copy (ACT 0.4.2): linked to /opt/act/act"
check "  ...linked, two backups" "$(on "$web" 'readlink /usr/local/bin/act; ls /opt/act/old | wc -l')" "/opt/act/act
2"

put_old "$web"
run "report: only said" act_old_copies.yml -l web01.example.mil -e site_act_old_bin=report \
    -- "left as it is (site_act_old_bin: report)"
check "  ...still the old file" "$(on "$web" 'test -L /usr/local/bin/act && echo link || echo file')" "file"
run "delete: kept, then removed" act_old_copies.yml -l web01.example.mil -e site_act_old_bin=delete \
    -- "deleted, the old one kept at /opt/act/old/act."
check "  ...gone" "$(on "$web" 'test -e /usr/local/bin/act && echo there || echo gone')" "gone"

run "the saved model rewritten when asked" act_old_copies.yml -l web01.example.mil -e site_act_fix_user_model=true \
    -- "user jdoe's saved model was gemini-4-argon: now gemini-4-argon-withtools"
check "  ...only that key, mode and owner kept, a backup beside it" \
    "$(on "$web" "python3 -c 'import json; d=json.load(open(\"/home/jdoe/.config/act/config.json\")); print(d[\"genai\"][\"model\"], d[\"genai\"][\"key\"] == \"$key\")'; stat -c '%a %U' /home/jdoe/.config/act/config.json; ls /home/jdoe/.config/act | grep -c '\.bak$'")" \
    "gemini-4-argon-withtools True
600 jdoe
1"

# the installed ACT itself is older than the jobs' one (1.70.1): kept in /opt/act/old, the jobs' one put in its place
vsha=$(sha256sum "$repo/vendor/act/act" | cut -d' ' -f1)
sed 's/^ACT_VERSION = .*/ACT_VERSION = "0.6.25"/' "$repo/vendor/act/act" | "$engine" exec -i "$db" sh -c 'cat > /opt/act/act && chmod 755 /opt/act/act'
osha=$(on "$db" 'sha256sum /opt/act/act' | cut -d' ' -f1)
run "installed ACT older, check: says it would update" act_old_copies.yml --check -l db01.example.mil \
    -- "would update /opt/act/act 0.6.25 -> $actv (the old one kept in /opt/act/old)."
check "  ...nothing changed" "$(on "$db" 'sha256sum /opt/act/act | cut -d" " -f1; test -e /opt/act/old && echo old || echo no-old')" "$osha
no-old"
run "installed ACT older, run: updated, the old one kept" act_old_copies.yml -l db01.example.mil \
    -- "updated /opt/act/act 0.6.25 -> $actv, the old one kept at /opt/act/old/act."
check "  ...now the jobs' ACT, 0755" "$(on "$db" 'sha256sum /opt/act/act | cut -d" " -f1; stat -c %a /opt/act/act; ls -A /opt/act')" "$vsha
755
act
old"
check "  ...the old one kept, root's 0700 folder" "$(on "$db" 'stat -c %a /opt/act/old; ls /opt/act/old | wc -l; grep -c "^ACT_VERSION = .0.6.25" /opt/act/old/act.*')" "700
1
1"
check "  ...act --version" "$(on "$db" 'HOME=/nonexistent act --version | head -1')" "act $actv"
run "same version again: untouched" act_old_copies.yml -l db01.example.mil -- '!updated /opt/act/act' '!would update'
check "  ...still one backup" "$(on "$db" 'ls /opt/act/old | wc -l')" "1"

# sa-1701b: report mode says only; a linked /opt/act/old is refused (nothing written through it)
age() { sed 's/^ACT_VERSION = .*/ACT_VERSION = "0.6.24"/' "$repo/vendor/act/act" | "$engine" exec -i "$db" sh -c 'cat > /opt/act/act && chmod 755 /opt/act/act'; }
age
osha=$(on "$db" 'sha256sum /opt/act/act' | cut -d' ' -f1)
run "installed ACT older, report: said only" act_old_copies.yml -l db01.example.mil -e site_act_old_bin=report \
    -- "ACT 0.6.24 not updated. site_act_old_bin is report."
check "  ...unchanged, nothing staged, still one backup" "$(on "$db" 'sha256sum /opt/act/act | cut -d" " -f1; ls -A /opt/act | tr "\n" " "; ls /opt/act/old | wc -l')" "$osha
act old 1"
on "$db" 'mv /opt/act/old /opt/act/old.d && mkdir /tmp/elsewhere && ln -s /tmp/elsewhere /opt/act/old' >/dev/null
run "installed ACT older, /opt/act/old a link: refused" act_old_copies.yml -l db01.example.mil \
    -- "/opt/act/old is a link: nothing was changed there"
check "  ...unchanged, nothing written through the link" "$(on "$db" 'sha256sum /opt/act/act | cut -d" " -f1; ls -A /tmp/elsewhere | wc -l; ls -A /opt/act | tr "\n" " "')" "$osha
0
act old old.d "
on "$db" 'rm /opt/act/old && mv /opt/act/old.d /opt/act/old' >/dev/null

# sa-1701f: the stage is the job's own private folder. A stage that fails (/dev/mqueue takes no new folder) is the host's
# "failed:" line: the dedicated job ends failed after its report, and another job that includes the check finishes its work
age
osha=$(on "$db" 'sha256sum /opt/act/act' | cut -d' ' -f1)
rm -rf "$work/web"; mkdir -p "$work/web"
(cd "$repo" && ANSIBLE_COLLECTIONS_PATH="$cols" ANSIBLE_STDOUT_CALLBACK=default ANSIBLE_NOCOLOR=1 ANSIBLE_DEPRECATION_WARNINGS=False \
    "$ap" -v -i "$work/inv.yml" playbooks/act_old_copies.yml -l db01.example.mil -e report_web_dest="$work/web" \
    -e site_act_stage_dir=/dev/mqueue) > "$work/out.txt" 2>&1
rc=$?
check "stage fails: the dedicated job ends failed" "$([ $rc -ne 0 ] && echo failed || echo "passed (rc $rc)")" "failed"
check "  ...the report line says the new ACT was not put on the host" \
    "$(python3 -c 'import glob, json, sys
r = json.load(open(glob.glob(sys.argv[1] + "/*/latest.json")[0]))
r = r.get("report", r)
s = [x for x in r["sections"] if x.get("title") == "ACT old copies"]
print(s[0]["status"], any(row[0] == "db01.example.mil" and row[1].startswith("failed: the new ACT was not put on the host") for row in s[0]["rows"]))' "$work/web")" "critical True"
check "  ...the installed ACT is untouched, nothing in /opt/act but act and old" "$(on "$db" 'sha256sum /opt/act/act | cut -d" " -f1; ls -A /opt/act | tr "\n" " "')" "$osha
act old "
run "stage fails in another job (fapolicyd denials): it finishes, the line is in its report" fapolicyd_denials.yml -l db01.example.mil \
    -e site_act_enabled=false -e site_act_stage_dir=/dev/mqueue \
    -- "ACT is off (site_act_enabled false)" "failed: the new ACT was not put on the host"
run "stage fine: updated, and no private folder left in /tmp" act_old_copies.yml -l db01.example.mil \
    -- "updated /opt/act/act 0.6.24 -> $actv"
check "  ...no private folder left" "$(on "$db" 'ls -A /tmp | grep -c site-act-stage')" "0"
# an ancestor of the install folder is a link: nothing is written anywhere
age
on "$db" 'mkdir -p /opt/real/act/old && cp /opt/act/act /opt/real/act/act && ln -s /opt/real /opt/lnk' >/dev/null
rsha=$(on "$db" 'sha256sum /opt/real/act/act' | cut -d' ' -f1)
run "a link as an ancestor of the install folder: refused" act_old_copies.yml -l db01.example.mil -e act_triage_dest_dir=/opt/lnk/act \
    -- "not updated" "is a link or not a folder"
check "  ...nothing written anywhere" "$(on "$db" 'sha256sum /opt/real/act/act | cut -d" " -f1; ls -A /opt/real/act | tr "\n" " "; ls -A /opt/real/act/old | wc -l; ls -A /tmp | grep -c site-act')" "$rsha
act old 0
0"
on "$db" 'rm -rf /opt/real /opt/lnk' >/dev/null

# sa-1701e: a real module failure (the backup cannot be made: /dev/mqueue takes no new folder) is "failed: ..." in the report and the job
# ends failed after the report is written; the old copy stays
put_old "$web"
rm -rf "$work/web"; mkdir -p "$work/web"
(cd "$repo" && ANSIBLE_COLLECTIONS_PATH="$cols" ANSIBLE_STDOUT_CALLBACK=default ANSIBLE_NOCOLOR=1 ANSIBLE_DEPRECATION_WARNINGS=False \
    "$ap" -v -i "$work/inv.yml" playbooks/act_old_copies.yml -l web01.example.mil -e report_web_dest="$work/web" \
    -e site_act_old_bin=delete -e act_triage_dest_dir=/dev/mqueue) > "$work/out.txt" 2>&1
rc=$?
check "a real module failure: the job ends failed" "$([ $rc -ne 0 ] && echo failed || echo "passed (rc $rc)")" "failed"
check "  ...the job says which host" "$(grep -c 'ACT old copies: 1 host(s) had an error (web01.example.mil)' "$work/out.txt" | sed 's/^[1-9][0-9]*$/yes/')" "yes"
check "  ...the report has the line (and is critical)" \
    "$(python3 -c 'import glob, json, sys
r = json.load(open(glob.glob(sys.argv[1] + "/*/latest.json")[0]))
r = r.get("report", r)
s = [x for x in r["sections"] if x.get("title") == "ACT old copies"]
print(s[0]["status"], any(row[0] == "web01.example.mil" and row[1].startswith("failed: ") for row in s[0]["rows"]))' "$work/web")" "critical True"
folderline="$(grep -oE 'failed: old copies of ACT: [^"]*' "$work/out.txt" | head -1)"
check "  ...the line says which folder (whatever errno the host gives)" "$(printf '%s' "$folderline" | grep -cE 'failed: old copies of ACT: \[Errno [0-9]+\] cannot (make|open) the folder /dev/mqueue(/old)?: ' | sed 's/^[1-9][0-9]*$/yes/')" "yes" || true
[ -n "$folderline" ] && [ "$(printf '%s' "$folderline" | grep -c '/dev/mqueue')" = 0 ] && echo "      the line was: $folderline"
check "  ...the old copy is still there" "$(on "$web" 'test -f /usr/local/bin/act && echo there || echo gone')" "there"

if [ $with36 = 1 ]; then
    run "old01, Python 3.6 only: looked at, not linked" act_old_copies.yml -l old01.example.mil \
        -- "old01.example.mil" "not linked (the new ACT needs Python 3.6 or newer)"
    check "  ...still the old file" "$(on "$old" 'test -L /usr/local/bin/act && echo link || echo file')" "file"
fi

# site_act_install (survey pick-list texts): link missing + ACT there; /opt/act missing + dangling link; both missing
on "$current" 'rm -f /usr/local/bin/act' >/dev/null
on "$db" 'rm -rf /opt/act' >/dev/null
on "$web" 'rm -rf /opt/act /usr/local/bin/act' >/dev/null
run "install off (survey No): missing link and /opt/act left alone" act_old_copies.yml \
    -l web01.example.mil,db01.example.mil,app01.example.mil \
    -e '{"site_act_install": "No - only replace what is there"}' \
    -- '!installed in /opt/act' '!linked to /opt/act/act'
check "  ...still missing" "$(on "$current" 'test -e /usr/local/bin/act && echo yes || echo no') $(on "$db" 'test -e /opt/act && echo yes || echo no') $(on "$web" 'test -e /opt/act && echo yes || echo no')" "no no no"

run "install on (survey Yes), check: says what it would do" act_old_copies.yml --check \
    -l web01.example.mil,db01.example.mil,app01.example.mil \
    -e '{"site_act_install": "Yes - install and link it"}' \
    -- "ACT $actv would be installed in /opt/act" "/usr/local/bin/act would be linked to /opt/act/act"
check "  ...check changed nothing" "$(on "$current" 'test -e /usr/local/bin/act && echo yes || echo no') $(on "$db" 'test -e /opt/act && echo yes || echo no') $(on "$web" 'test -e /opt/act && echo yes || echo no')" "no no no"

run "install on (survey Yes), run: restores links and /opt/act" act_old_copies.yml \
    -l web01.example.mil,db01.example.mil,app01.example.mil \
    -e '{"site_act_install": "Yes - install and link it"}' \
    -- "ACT $actv installed in /opt/act" "/usr/local/bin/act linked to /opt/act/act"
check "  ...app01 link restored" "$(on "$current" 'readlink /usr/local/bin/act')" "/opt/act/act"
check "  ...db01 /opt/act restored and dangling link works" "$(on "$db" 'stat -c %a /opt/act/act; HOME=/nonexistent act --version | head -1')" "755
act $actv"
check "  ...web01 both restored" "$(on "$web" 'stat -c %a /opt/act/act; readlink /usr/local/bin/act; HOME=/nonexistent act --version | head -1')" "755
/opt/act/act
act $actv"

run "install on (survey Yes), second run: idempotent" act_old_copies.yml \
    -l web01.example.mil,db01.example.mil,app01.example.mil \
    -e '{"site_act_install": "Yes - install and link it"}' \
    -- '!installed in /opt/act' '!linked to /opt/act/act'

[ $fails -eq 0 ] && echo "all ACT old copies scenarios passed" || { echo "$fails failed"; exit 1; }
