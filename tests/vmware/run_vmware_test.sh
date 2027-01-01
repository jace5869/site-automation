#!/usr/bin/env bash
# The VMware playbooks (playbooks/vm_*.yml, roles/vmware_vm) against vcsim, VMware's vCenter
# simulator, in a container: restart / shut down (guest and hard, VMware Tools check), the AAP
# server and protected VMs refused, snapshots without memory (create, delete one, delete all),
# notes, VLAN (port group) change of one adapter leaving the others alone, the secure boot report,
# dry runs, duplicate and unknown names, no credential; the alarms report (posted events, a
# disconnected host, an alarm that fired and cleared) and its ACT analysis (a fake ACT:
# tests/containers/fake_act.py); the ESXi security settings; capacity planning (with and without
# GenAI's estimate); the health report (a third simulator with 2 datacenters; its network drops); the certificate renewal of vCenter
# and its hosts (the days raised, one host, incidents and CSRs in a fake ServiceNow, no second CSR, a refused attachment);
# the certificate install (the "PKI" signs the ordered CSR on its request; held for vpxd.certmgmt.mode, approved, installed on the host);
# the pick lists (the survey's choices written in a fake AAP, the picked snapshots deleted and VMs restarted, each checked again);
# the outage watch (hung VMs by heartbeat and ping, protected ones, HA and storage events, a disconnected host, its
# incidents opened and resolved in a fake ServiceNow; the outage review and its time line - a window, the tickets
# read from the fake ServiceNow (GET only), a refused login, the report a normal run sends);
# the vCenter log analysis (vcsim hands out no logs: the job says so); the VM inventory report (and its workbook by email;
# the VMs without encryption, EFI or vTPM, the website's columns); the VMware Tools inventory;
# the ESXi network check (esxcli through vCenter - vcsim has no network diag ping: its answer is said); the VM right-sizing
# report (a VM made too big, thresholds, its workbook by email, ACT's review); the VMware version report; VM - ask a question
# (GenAI's query run with joins, questions that ask for a change refused, the whitelist, the job's own reader without a key);
# the Horizon internal VMs report (cp-* VMs with cloneprep settings in vcsim, the pools in tests/horizon/hzmock.py).
# Horizon - golden image check, its vCenter side (an ISO, floppy, serial and parallel port, E1000, a deep snapshot chain,
# a name twice or not at all, no credential, the Limit's host with WinRM not answering).
#   bash tests/vmware/run_vmware_test.sh
# Needs: podman or docker; a python with pyVmomi and the vSphere Automation SDK (pip install pyvmomi
# vmware-vcenter; VMWARE_TEST_PYTHON=... to pick it); the vmware.vmware collection (installed into a
# temporary folder from tests/vmware/requirements.yml unless VMWARE_COLLECTIONS points at one).
# For CSR requests set VMWARE_TEST_CERT_ROOT to a writable persistent mount (or put TMPDIR on one).
# vcsim is pinned to v0.52.0: newer images send a runtime.faultToleranceState newer pyVmomi cannot
# read, older ones have no REST API (vm_info needs it).
set -u
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
ap="${ANSIBLE_PLAYBOOK:-ansible-playbook}"
py="${VMWARE_TEST_PYTHON:-$(command -v python3)}"
engine="${CONTAINER_ENGINE:-$(command -v podman || command -v docker)}"
port="${VCSIM_PORT:-18989}"
image="docker.io/vmware/vcsim:v0.52.0"
name="vcsim-site-test-$$"
vc_pw="Vk7mRw2Tq"              # the vCenter password the jobs get (vcsim takes any); distinctive, so no_log never masks a word
name2="vcsim-site-test2-$$"      # a second vCenter (several vCenters, one report)
name3="vcsim-site-test3-$$"      # a third: 2 datacenters (the health report)
port2=$((port + 7))
work="$(mktemp -d)" || exit 1
cert_work=""
smtp_pid=""
http_pid=""
pick_pid=""
cleanup() { "$engine" rm -f "$name" "$name2" "$name3" >/dev/null 2>&1; [ -n "$smtp_pid" ] && kill "$smtp_pid" 2>/dev/null; [ -n "$http_pid" ] && kill "$http_pid" 2>/dev/null
            [ -n "$pick_pid" ] && kill "$pick_pid" 2>/dev/null; [ -n "${hz_pid:-}" ] && kill "$hz_pid" 2>/dev/null
            [ -z "$cert_work" ] || rm -rf "$cert_work"
            rm -rf "$work"; }
trap cleanup EXIT
cert_work="$(mktemp -d "${VMWARE_TEST_CERT_ROOT:-$work}/vcsim.XXXXXXXX")" || exit 1
fails=0

"$py" -c 'import pyVmomi, vmware.vapi' 2>/dev/null || { echo "ABORT - $py has no pyVmomi / vSphere Automation SDK (pip install pyvmomi vmware-vcenter)"; exit 1; }
cols="${VMWARE_COLLECTIONS:-}"
if [ -z "$cols" ]; then
    cols="$work/collections"
    ansible-galaxy collection install -r "$here/requirements.yml" -p "$cols" >/dev/null || { echo "ABORT - could not install vmware.vmware"; exit 1; }
fi
cat > "$work/inv.yml" <<EOI
all:
  hosts:
    localhost: {ansible_connection: local, ansible_python_interpreter: $py}
  children:
    aap:
      hosts:
        aap01.example.mil: {ansible_host: 192.0.2.5}
EOI
printf 'all:\n  hosts:\n    localhost: {ansible_connection: local, ansible_python_interpreter: %s}\n' "$py" > "$work/inv-noaap.yml"
# the AAP host under another name (only its IP matches the VM), and by name only (no ansible_host)
sed 's/aap01.example.mil: {ansible_host: 192.0.2.5}/aapnode.example.mil: {ansible_host: 192.0.2.5}/' "$work/inv.yml" > "$work/inv-ip.yml"
sed 's/aap01.example.mil: {ansible_host: 192.0.2.5}/AAP01: {}/' "$work/inv.yml" > "$work/inv-name.yml"

fresh() {  # a new simulator with the test VMs (tests/vmware/vcsim.py setup)
    "$engine" rm -f "$name" >/dev/null 2>&1
    # the removed simulator's port is freed a moment later (rootless podman): wait for it, 60 s at most - else the new one
    # met "Address already in use" and the run stopped half way
    for _ in $(seq 1 60); do (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null || break; sleep 1; done
    "$engine" run -d --name "$name" -p "127.0.0.1:$port:8989" "$image" -l 0.0.0.0:8989 -api-version 8.0 -pg 2 -ds "${1:-1}" >/dev/null \
        || { echo "ABORT - could not start $image"; exit 1; }
    VMWARE_PORT=$port "$py" "$here/vcsim.py" setup || { echo "ABORT - vcsim setup"; exit 1; }
}
state() {  # state VM FIELD-EXPRESSION (python, v = the VM's first record); STATE_PORT=... for the second vCenter
    VMWARE_PORT=${STATE_PORT:-$port} "$py" "$here/vcsim.py" state | "$py" -c "import json,sys; d=json.load(sys.stdin); v=d['$1'][0]; print($2)"
}

# run NAME EXPECT(ok|fail) PLAYBOOK [args...] then TEXT... after '--'
run() {
    local tname="$1" want="$2" pb="$3"; shift 3
    rm -rf "$work/act/fake-act-stdin.d"     # what each ACT call of this run was given (several at once: site_act_ask)
    local args=() texts=() seen=0
    for a in "$@"; do if [ "$a" = "--" ]; then seen=1; elif [ $seen -eq 0 ]; then args+=("$a"); else texts+=("$a"); fi; done
    (cd "$repo" && VMWARE_HOST=127.0.0.1 VMWARE_PORT=${RUN_PORT:-$port} VMWARE_USER=user VMWARE_PASSWORD="$vc_pw" \
        ANSIBLE_COLLECTIONS_PATH="$cols" ANSIBLE_STDOUT_CALLBACK=default ANSIBLE_NOCOLOR=1 ANSIBLE_LOCALHOST_WARNING=False \
        ANSIBLE_DEPRECATION_WARNINGS=False ANSIBLE_SHOW_CUSTOM_STATS=True \
        "$ap" -i "${INV:-$work/inv.yml}" "playbooks/$pb" -e vmware_validate_certs=false -e '{"vmware_cert_request_san": ["host"]}' \
        -e '{"awx_job_id": 4711, "awx_user_name": "operator1"}' "${args[@]}") > "$work/out.txt" 2>&1
    local rc=$?
    if { [ "$want" = ok ] && [ $rc -ne 0 ]; } || { [ "$want" = fail ] && [ $rc -eq 0 ]; }; then
        echo "FAIL - $tname: exit $rc (wanted $want)"; grep -E '"msg"|ERROR' "$work/out.txt" | head -6 | cut -c1-300; fails=$((fails + 1)); return 1
    fi
    local t
    for t in "${texts[@]}"; do
        if [ "${t:0:1}" = "!" ]; then        # 1.79.12: !TEXT - the output must not have it
            if grep -qF -- "${t:1}" "$work/out.txt"; then echo "FAIL - $tname: output has: ${t:1}"; fails=$((fails + 1)); return 1; fi
            continue
        fi
        grep -qF -- "$t" "$work/out.txt" || { echo "FAIL - $tname: output lacks: $t"; grep -E '"msg"|ERROR' "$work/out.txt" | head -6 | cut -c1-300; fails=$((fails + 1)); return 1; }
    done
    echo "ok   - $tname"
}
check() {  # check NAME VM EXPR EXPECTED
    local got; got="$(state "$2" "$3")"
    if [ "$got" = "$4" ]; then echo "ok   - $1"; else echo "FAIL - $1: got [$got], expected [$4]"; fails=$((fails + 1)); fi
}

fresh
# ---- protection --------------------------------------------------------------------------------
run "AAP server refused (found by its guest host name / IP, VM name differs)" fail vm_reboot.yml -e vm_names=DC0_H0_VM0 \
    -- "Refused: DC0_H0_VM0 is the AAP server"
INV="$work/inv-ip.yml" run "AAP server refused when only its IP address matches (inventory name differs)" fail vm_reboot.yml \
    -e vm_names=DC0_H0_VM0 -- "Refused: DC0_H0_VM0 is the AAP server"
INV="$work/inv-name.yml" run "AAP server refused when only its guest host name matches (no ansible_host)" fail vm_reboot.yml \
    -e vm_names=DC0_H0_VM0 -- "Refused: DC0_H0_VM0 is the AAP server"
INV="$work/inv-ip.yml" run "...and a VM that matches neither is not refused" ok vm_reboot.yml --check -e vm_names=DC0_H0_VM1 -- "Would restart"
run "AAP server refused for hard power off too, even with the protected groups emptied" fail vm_shutdown.yml \
    -e vm_names=DC0_H0_VM0 -e vm_power_mode=hard -e '{"vmware_protected_groups": []}' -- "Refused: DC0_H0_VM0"
check "  ...and it is still on" DC0_H0_VM0 "v['power']" poweredOn
run "VLAN change on the AAP server refused" fail vm_vlan.yml -e vm_names=DC0_H0_VM0 -e vm_portgroup=DC0_DVPG1 -- "Refused: DC0_H0_VM0"
run "a VM in vmware_protected_vms refused" fail vm_reboot.yml -e vm_names=DC0_H0_VM1 -e '{"vmware_protected_vms": ["dc0_h0_vm1"]}' \
    -- "Refused: DC0_H0_VM1"
run "two VMs, one of them AAP: nothing is done to either" fail vm_reboot.yml -e '{"vm_names": ["DC0_H0_VM1", "DC0_H0_VM0"]}' \
    -- "Refused: DC0_H0_VM0"
INV="$work/inv-noaap.yml" run "inventory without the aap group and no protected list: refused" fail vm_reboot.yml -e vm_names=DC0_H0_VM1 \
    -- "cannot tell which VM is the AAP server"
INV="$work/inv-noaap.yml" run "...but with the AAP VM named in vmware_protected_vms it runs" ok vm_reboot.yml -e vm_names=DC0_H0_VM1 \
    -e '{"vmware_protected_vms": ["DC0_H0_VM0"]}' -- "Restart requested for (operating system restart through VMware Tools): DC0_H0_VM1"
run "snapshots and notes are allowed on the AAP VM (they do not stop it)" ok vm_notes.yml -e vm_names=DC0_H0_VM0 -e vm_notes=x
# 1.42.0: a protected name that matches no VM is said (vmware_protected_check) - never a failure
run "a protected name with a typo: said as a warning, the restart goes on (Check)" ok vm_reboot.yml --check -e vm_names=DC0_H0_VM1 \
    -e '{"vmware_protected_vms": ["DC0_H0_VM0", "DC0_H0_VMX"]}' \
    -- "WARNING: Protected name matches no VM: DC0_H0_VMX - check the spelling" "Would restart"
grep -qF "matches no VM: DC0_H0_VM0" "$work/out.txt" && { echo "FAIL -   ...a correct name warned"; fails=$((fails + 1)); } \
    || echo "ok   -   ...the correct name is not said"
grep -qF '"WARNING: Protected name matches no VM: DC0_H0_VMX - check the spelling"' "$work/out.txt" \
    && echo "ok   -   ...in the job's artifacts (vm_report lines) too" || { echo "FAIL -   ...not in vm_report"; fails=$((fails + 1)); }
run "a pattern that matches nothing warns; one that matches does not (shut down, Check)" ok vm_shutdown.yml --check -e vm_names=DC0_H0_VM1 \
    -e '{"vmware_protected_vms": ["DC9_*", "DC0_C0_RP0_VM?"]}' -- "WARNING: Protected name matches no VM: DC9_* - check the spelling"
grep -qF "matches no VM: DC0_C0_RP0_VM?" "$work/out.txt" && { echo "FAIL -   ...a matching pattern warned"; fails=$((fails + 1)); } \
    || echo "ok   -   ...the matching pattern is not said"
run "a protected group not in the inventory warns (VLAN, Check)" ok vm_vlan.yml --check -e vm_names=DC0_H0_VM1 -e vm_portgroup=DC0_DVPG1 \
    -e '{"vmware_protected_groups": ["aap", "dcs"]}' -- "WARNING: Protected group not in this inventory: dcs (vmware_protected_groups) - check the spelling"
run "vmware_protected_check: false - not checked" ok vm_reboot.yml --check -e vm_names=DC0_H0_VM1 \
    -e '{"vmware_protected_vms": ["DC0_H0_VMX"], "vmware_protected_check": false}' -- "Would restart"
grep -qF "WARNING: Protected name matches no VM" "$work/out.txt" && { echo "FAIL -   ...checked anyway"; fails=$((fails + 1)); } || echo "ok   -   ...no warning"
run "the snapshot cleanup: an exclude with a typo warns too" ok vm_snapshot_cleanup.yml -e '{"vm_snapshot_cleanup_exclude_vms": ["NOPE01"]}' \
    -- "WARNING: Excluded name matches no VM (vm_snapshot_cleanup_exclude_vms): NOPE01 - check the spelling"

# ---- names, credential ---------------------------------------------------------------------------
run "unknown VM name" fail vm_reboot.yml -e vm_names=nope -- "No VM is named nope"
run "two VMs with the same name: refused" fail vm_snapshot.yml -e vm_names=dup -- "2 VMs are named dup"
run "wildcards refused" fail vm_reboot.yml -e "vm_names='DC0_*'" -- "Wildcards (* ?) are not accepted"
run "survey text, one per line" ok vm_snapshot.yml -e "{\"vm_names\": \"DC0_H0_VM1\\nDC0_C0_RP0_VM1\\n\", \"vm_snapshot_name\": \"multi\"}" \
    -- 'Took snapshot \"multi\" (no memory) of: DC0_H0_VM1, DC0_C0_RP0_VM1'
run "survey text, separated by commas (a dry run)" ok vm_snapshot.yml --check -e '{"vm_names": "DC0_H0_VM1, DC0_C0_RP0_VM1", "vm_snapshot_name": "commas"}' \
    -- 'Would take snapshot \"commas\" (no memory) of: DC0_H0_VM1, DC0_C0_RP0_VM1'
(unset VMWARE_HOST; cd "$repo" && ANSIBLE_COLLECTIONS_PATH="$cols" ANSIBLE_NOCOLOR=1 ANSIBLE_LOCALHOST_WARNING=False \
    env -u VMWARE_HOST "$ap" -i "$work/inv.yml" playbooks/vm_reboot.yml -e vm_names=x > "$work/out.txt" 2>&1)
grep -q 'attach a credential of type' "$work/out.txt" && echo "ok   - no vCenter credential: says so" \
    || { echo "FAIL - no credential message"; fails=$((fails + 1)); }
(cd "$repo" && ANSIBLE_COLLECTIONS_PATH="$cols" ANSIBLE_NOCOLOR=1 ANSIBLE_LOCALHOST_WARNING=False \
    env -u VMWARE_HOST "$ap" -i "$work/inv.yml" playbooks/vm_secure_boot_report.yml > "$work/out.txt" 2>&1)
grep -q 'attach a credential of type' "$work/out.txt" && echo "ok   - secure boot report (every VM) without a vCenter credential: says so" \
    || { echo "FAIL - report: no credential message"; grep -m2 -E 'ERROR|msg' "$work/out.txt"; fails=$((fails + 1)); }

# ---- restart / shut down -------------------------------------------------------------------------
run "dry run (check mode) restart: says what it would do" ok vm_reboot.yml --check -e vm_names=DC0_H0_VM1 -- "Would restart" '"vm_report"' '"dry_run": true' "No email: report_email_to is not set" 
run "restart through VMware Tools" ok vm_reboot.yml -e vm_names=DC0_H0_VM1 -- "Restart requested for (operating system restart through VMware Tools): DC0_H0_VM1"
run "no VMware Tools: guest restart refused, with the hard option explained" fail vm_reboot.yml -e vm_names=DC0_C0_RP0_VM0 \
    -- "VMware Tools is not running in it" "vm_power_mode: hard"
run "no VMware Tools: hard reset works" ok vm_reboot.yml -e vm_names=DC0_C0_RP0_VM0 -e vm_power_mode=hard -- "(hard reset): DC0_C0_RP0_VM0"
run "unknown power mode refused" fail vm_reboot.yml -e vm_names=DC0_H0_VM1 -e vm_power_mode=soft -- "use guest"
run "dry run shut down: still on" ok vm_shutdown.yml --check -e vm_names=DC0_C0_RP0_VM1 -- "Would shut down"
check "  ...and it is still on" DC0_C0_RP0_VM1 "v['power']" poweredOn
run "shut down through VMware Tools, waits until off" ok vm_shutdown.yml -e vm_names=DC0_C0_RP0_VM1 -- "Shut down (operating system shutdown through VMware Tools): DC0_C0_RP0_VM1"
check "  ...and it is off" DC0_C0_RP0_VM1 "v['power']" poweredOff
run "shut down again: already off" ok vm_shutdown.yml -e vm_names=DC0_C0_RP0_VM1 -- "none. Already off: DC0_C0_RP0_VM1"
run "restart of a VM that is off: refused" fail vm_reboot.yml -e vm_names=DC0_C0_RP0_VM1 -- "is poweredOff: there is nothing to restart"

# Workflow 55 uses real vcsim VM reads and reconfiguration, with fixture AAP and report responses.
VMWARE_PORT=$port VMWARE_USER=user VMWARE_PASSWORD="$vc_pw" ANSIBLE_PLAYBOOK="$ap" "$py" "$here/vcsim.py" resize \
    && echo "ok   - approved VM resize, a VM that is off and a running one: check mode, shutdown, size, start" \
    || { echo "FAIL - approved VM resize"; fails=$((fails + 1)); }

# ---- snapshots -----------------------------------------------------------------------------------
run "dry run snapshot" ok vm_snapshot.yml --check -e vm_names=DC0_H0_VM1 -e vm_snapshot_name=dry -- 'Would take snapshot \"dry\"'
check "  ...nothing taken" DC0_H0_VM1 "','.join(s['name'] for s in v['snapshots'])" "baseline,multi"
run "snapshot with a name and description: job and user recorded" ok vm_snapshot.yml -e vm_names=DC0_H0_VM1 \
    -e vm_snapshot_name=before-patch -e vm_snapshot_description=CHG123 -- 'Took snapshot \"before-patch\" (no memory) of: DC0_H0_VM1'
check "  ...description" DC0_H0_VM1 "[s['description'] for s in v['snapshots'] if s['name'] == 'before-patch'][0].split(' 20')[0]" \
    "CHG123 [AAP job 4711, operator1,"
run "snapshot with a name the VM already has: kept as it is, no second one" ok vm_snapshot.yml -e vm_names=DC0_H0_VM1 \
    -e vm_snapshot_name=before-patch -e vm_snapshot_description=CHG999 -- 'Took snapshot \"before-patch\" (no memory) of: none' \
    'Already had a snapshot with that name - kept as it is: DC0_H0_VM1'
check "  ...one before-patch, its description untouched" DC0_H0_VM1 \
    "[s['description'].split(' [')[0] for s in v['snapshots'] if s['name'] == 'before-patch']" "['CHG123']"
run "snapshot, default name aap-<date>-<time>" ok vm_snapshot.yml -e vm_names=DC0_H0_VM1 -- 'Took snapshot \"aap-20'
run "delete: neither a name nor delete-all is refused" fail vm_snapshot_delete.yml -e vm_names=DC0_H0_VM1 -- "not both, not neither"
run "delete: a name AND delete-all is refused" fail vm_snapshot_delete.yml -e vm_names=DC0_H0_VM1 -e vm_snapshot_name=x \
    -e vm_snapshot_delete_all=true -- "not both, not neither"
run "delete a name the VM does not have: says what it has" ok vm_snapshot_delete.yml -e vm_names=DC0_H0_VM1 -e vm_snapshot_name=nope \
    -- 'no snapshot named \"nope\" (it has: baseline, multi, before-patch, aap-'
run "delete one by name" ok vm_snapshot_delete.yml -e vm_names=DC0_H0_VM1 -e vm_snapshot_name=before-patch -- "DC0_H0_VM1: deleted before-patch"
check "  ...the others stay" DC0_H0_VM1 "','.join(s['name'][:5] for s in v['snapshots'])" "basel,multi,aap-2"
VMWARE_PORT=$port "$py" "$here/vcsim.py" snap DC0_H0_VM1 twice
VMWARE_PORT=$port "$py" "$here/vcsim.py" snap DC0_H0_VM1 twice
run "delete by name, two snapshots of that name: each deleted (by its ID)" ok vm_snapshot_delete.yml -e vm_names=DC0_H0_VM1 \
    -e vm_snapshot_name=twice -- "DC0_H0_VM1: deleted twice, twice"
check "  ...none of that name left, the others stay" DC0_H0_VM1 "','.join(s['name'][:5] for s in v['snapshots'])" "basel,multi,aap-2"
run "dry run delete all" ok vm_snapshot_delete.yml --check -e vm_names=DC0_H0_VM1 -e vm_snapshot_delete_all=true -- "would delete baseline, multi, aap-"
run "delete all" ok vm_snapshot_delete.yml -e vm_names=DC0_H0_VM1 -e vm_snapshot_delete_all=true -- "DC0_H0_VM1: deleted baseline, multi, aap-"
check "  ...none left" DC0_H0_VM1 "len(v['snapshots'])" 0

# ---- notes ---------------------------------------------------------------------------------------
devices="$(state DC0_H0_VM1 "v['devices']")"
run "notes: append (with date and user)" ok vm_notes.yml -e vm_names=DC0_H0_VM1 -e "vm_notes='Owner: ops'" -- "AFTER: Owner: ops ("
run "notes: append a second line, the old one is kept" ok vm_notes.yml -e vm_names=DC0_H0_VM1 -e vm_notes=Patched -- "BEFORE: Owner: ops ("
check "  ...two lines, by operator1" DC0_H0_VM1 "str((len(v['annotation'].splitlines()), v['annotation'].count('operator1')))" "(2, 2)"
run "notes: replace" ok vm_notes.yml -e vm_names=DC0_H0_VM1 -e vm_notes=Web -e vm_notes_mode=replace -- "AFTER: Web"
check "  ...replaced" DC0_H0_VM1 "v['annotation']" "Web"
run "notes: clear" ok vm_notes.yml -e vm_names=DC0_H0_VM1 -e vm_notes_mode=clear -- "AFTER: (empty)"
check "  ...hardware untouched by the notes changes" DC0_H0_VM1 "v['devices']" "$devices"

# ---- VLAN (port group) ---------------------------------------------------------------------------
run "VLAN: adapter that does not exist" fail vm_vlan.yml -e vm_names=DC0_H0_VM1 -e vm_nic=3 -e vm_portgroup=VLAN200 \
    -- "has 2 network adapter(s), there is no adapter 3"
run "VLAN: dry run" ok vm_vlan.yml --check -e vm_names=DC0_H0_VM1 -e vm_nic=2 -e vm_portgroup=VLAN200 -- "would move VLAN200"
check "  ...unchanged" DC0_H0_VM1 "[n['network'] for n in v['nics']]" "['DC0_DVPG0', 'VM Network']"
run "VLAN: adapter 2 to another standard port group" ok vm_vlan.yml -e vm_names=DC0_H0_VM1 -e vm_nic=2 -e vm_portgroup=VLAN200 -- "moved VLAN200"
check "  ...adapter 1 untouched, still 2 adapters" DC0_H0_VM1 "sorted((n['type'].split('Virtual')[-1], n['network']) for n in v['nics'])" \
    "[('E1000', 'DC0_DVPG0'), ('Vmxnet3', 'VLAN200')]"
run "VLAN: again - already on it" ok vm_vlan.yml -e vm_names=DC0_H0_VM1 -e vm_nic=2 -e vm_portgroup=VLAN200 -- "already on VLAN200"
run "VLAN: standard -> distributed explains the collection limit" fail vm_vlan.yml -e vm_names=DC0_H0_VM1 -e vm_nic=2 \
    -e vm_portgroup=DC0_DVPG1 -- "between a STANDARD switch port group and a DISTRIBUTED one" "Not changed: DC0_H0_VM1."
run "VLAN: adapter 1 to another distributed port group" ok vm_vlan.yml -e vm_names=DC0_H0_VM1 -e vm_nic=1 -e vm_portgroup=DC0_DVPG1 -- "moved DC0_DVPG1"
check "  ...adapter 2 untouched" DC0_H0_VM1 "sorted((n['type'].split('Virtual')[-1], n['network']) for n in v['nics'])" \
    "[('E1000', 'DC0_DVPG1'), ('Vmxnet3', 'VLAN200')]"

# ---- secure boot report --------------------------------------------------------------------------
# (vcsim cannot store secure boot ON; that case is in tests/test_filters.py)
run "secure boot report: EFI with secure boot off and BIOS listed apart, job stays green (report only by default)" ok vm_secure_boot_report.yml \
    -- "SECURE BOOT OFF (fix: power the VM off" "  DC0_C0_RP0_VM0  folder /DC0/vm  on DC0_C0_H" "BIOS FIRMWARE (fix:" \
       "  DC0_H0_VM0  folder /DC0/vm  on DC0_H0  guest aap01.example.mil 192.0.2.5  (poweredOn" "  dup  folder /DC0/vm/other" \
       "6 VM(s) (templates not counted): 0 EFI with secure boot, 2 EFI with secure boot OFF, 4 BIOS"
run "secure boot report with vm_secure_boot_fail: true: the job fails, for workflows" fail vm_secure_boot_report.yml -e vm_secure_boot_fail=true -- "EFI with secure boot OFF" "vm_secure_boot_fail: false makes this a report only"
grep -q '"secure_boot_off": \[' "$work/out.txt" && grep -A3 '"secure_boot_off"' "$work/out.txt" | grep -q '"name": "DC0_C0_RP0_VM0"' \
    && grep -q '"vms": 6\b' "$work/out.txt" && grep -q '"secure_boot_on": 0\b' "$work/out.txt" && grep -q '"folder": "/DC0/vm/other"' "$work/out.txt" \
    && grep -q '"vm_report"' "$work/out.txt" \
    && echo "ok   -   ...the lists are job artifacts (vm_secure_boot, vm_report)" \
    || { echo "FAIL -   ...artifacts"; sed -n '/CUSTOM STATS/,$p' "$work/out.txt" | head -30; fails=$((fails + 1)); }
run "secure boot report for named VMs only" ok vm_secure_boot_report.yml -e vm_names=DC0_H0_VM1 \
    -- "1 VM(s) (templates not counted): 0 EFI with secure boot, 1 EFI with secure boot OFF, 0 BIOS" "  DC0_H0_VM1  folder /DC0/vm  on DC0_H0  guest web01.example.mil 192.0.2.20"

# ---- snapshot report and cleanup (DC0_C0_RP0_VM1: baseline, multi; DC0_H0_VM0 = AAP: aap-snap; "later" = 7 days on) --
later=$(( $(date +%s) + 7 * 86400 ))
run "snapshot report: nothing old yet" ok vm_snapshot_report.yml -- "VMware snapshot report (older than 5 days): nothing to delete; 3 snapshot(s) on 2 VM(s)"
run "a snapshot to keep (its name says so)" ok vm_snapshot.yml -e vm_names=DC0_C0_RP0_VM1 -e vm_snapshot_name=keep-me -- "Took snapshot"
run "snapshot report seven days later: to delete apart, held back apart with the reason, sizes readable" ok vm_snapshot_report.yml -e _vm_now=$later \
    -- "VMware snapshot report (older than 5 days): 2 to delete (0 MB), 2 held back; 4 snapshot(s) on 2 VM(s)" \
       "HELD BACK (the VM is the AAP server or a protected VM (vmware_protected_groups)) DC0_H0_VM0" "HELD BACK (its name or description says keep) DC0_C0_RP0_VM1" \
       "OLD DC0_C0_RP0_VM1" "days old, 0 MB, taken" "jdoe" '"vm_snapshot_cleanup_candidates"' '"held_back"'
run "exclusion list (wildcards): the VM's snapshots are held back" ok vm_snapshot_report.yml -e _vm_now=$later \
    -e '{"vm_snapshot_cleanup_exclude_vms": ["dc0_c0_*"]}' -- "nothing to delete, 4 held back; 4 snapshot(s) on 2 VM(s)" \
       "HELD BACK (the VM is on the exclusion list) DC0_C0_RP0_VM1"
run "datacenter exclusion (any case): its VMs' snapshots are held back" ok vm_snapshot_report.yml -e _vm_now=$later \
    -e '{"vm_snapshot_cleanup_exclude_datacenters": ["dc0"]}' -- "nothing to delete, 4 held back" \
       "HELD BACK (its datacenter DC0 is on the exclusion list) DC0_C0_RP0_VM1"
run "cluster exclusion (survey text, wildcards): the snapshots of its VMs are held back" ok vm_snapshot_report.yml -e _vm_now=$later \
    -e '{"vm_snapshot_cleanup_exclude_clusters": "DC0_C*"}' -- "HELD BACK (its cluster DC0_C0 is on the exclusion list) DC0_C0_RP0_VM1"
run "vmware_protected_vms is honoured too" ok vm_snapshot_report.yml -e _vm_now=$later -e '{"vmware_protected_vms": ["DC0_C0_RP0_VM?"]}' \
    -- "HELD BACK (the VM is on the exclusion list) DC0_C0_RP0_VM1"
run "a 1-day limit two days on: the heading says 1 day, every snapshot is old" ok vm_snapshot_report.yml -e _vm_now=$(( $(date +%s) + 2 * 86400 )) \
    -e vm_snapshot_max_age_days=1 -- "VMware snapshot report (older than 1 day): 2 to delete (0 MB), 2 held back; 4 snapshot(s)" \
       "OLD = older than 1 day"
run "a limit that is not a number: refused before anything is read as old" fail vm_snapshot_report.yml -e vm_snapshot_max_age_days=three \
    -- "vm_snapshot_max_age_days must be a number of days"
run "size limit: bigger than vm_snapshot_cleanup_max_size_gb is held back" ok vm_snapshot_report.yml -e _vm_now=$later -e vm_snapshot_cleanup_max_size_gb=-1 \
    -- "HELD BACK (bigger than"
# vm_snapshot_cleanup_name_words (read-only here; the deleting run is after the cleanup checks below)
run "name words: only a name with one of them is to delete (any case), the others held back with the reason" ok vm_snapshot_report.yml \
    -e _vm_now=$later -e '{"vm_snapshot_cleanup_name_words": ["MULTI"]}' -- "1 to delete (0 MB), 3 held back; 4 snapshot(s) on 2 VM(s)" \
       "HELD BACK (its name has none of: MULTI) DC0_C0_RP0_VM1" "OLD DC0_C0_RP0_VM1" "OLD = older than 5 days whose name has MULTI"
run "name words as survey text (commas): the cleanup names them, lists, deletes nothing" ok vm_snapshot_cleanup.yml -e _vm_now=$later \
    -e '{"vm_snapshot_cleanup_name_words": "Patching, multi"}' \
    -- "would delete 1 snapshot(s) older than 5 days whose name has Patching or multi (nothing deleted)" 'WOULD DELETE DC0_C0_RP0_VM1: \"multi\"' \
       'HELD BACK DC0_C0_RP0_VM1: \"baseline\" 0 MB - its name has none of: Patching, multi'
run "name words, confirmed as a dry run (Check): deletes nothing" ok vm_snapshot_cleanup.yml --check -e _vm_now=$later \
    -e vm_snapshot_cleanup_confirm=true -e '{"vm_snapshot_cleanup_name_words": ["Patch"]}' \
    -- "would delete 0 snapshot(s) older than 5 days whose name has Patch (nothing deleted)" "Nothing deleted: a dry run (Check)." \
       'HELD BACK DC0_C0_RP0_VM1: \"multi\" 0 MB - its name has none of: Patch'
check "  ...still three" DC0_C0_RP0_VM1 "len(v['snapshots'])" 3
run "cleanup on its own, not confirmed: lists, deletes nothing, green" ok vm_snapshot_cleanup.yml -e _vm_now=$later \
    -- "would delete 2 snapshot(s) older than 5 days (nothing deleted)" "WOULD DELETE DC0_C0_RP0_VM1" "HELD BACK DC0_H0_VM0"
check "  ...all three still there" DC0_C0_RP0_VM1 "len(v['snapshots'])" 3
run "cleanup confirmed but more than vm_snapshot_cleanup_max: refused" fail vm_snapshot_cleanup.yml -e _vm_now=$later \
    -e vm_snapshot_cleanup_confirm=true -e vm_snapshot_cleanup_max=1 -- "Refused: 2 snapshots"
run "cleanup confirmed, as a dry run (Check): deletes nothing" ok vm_snapshot_cleanup.yml --check -e _vm_now=$later -e vm_snapshot_cleanup_confirm=true \
    -- "would delete 2 snapshot(s)"
check "  ...still three" DC0_C0_RP0_VM1 "len(v['snapshots'])" 3
run "cleanup confirmed, the VM excluded: deletes nothing" ok vm_snapshot_cleanup.yml -e _vm_now=$later -e vm_snapshot_cleanup_confirm=true \
    -e '{"vm_snapshot_cleanup_exclude_vms": "DC0_C0_RP0_VM1"}' -- "deleted 0 snapshot(s)"
check "  ...still three" DC0_C0_RP0_VM1 "len(v['snapshots'])" 3
snapmoid="$(state DC0_C0_RP0_VM1 "v['moid']")"; multi="$(state DC0_C0_RP0_VM1 "[s['id'] for s in v['snapshots'] if s['name'] == 'multi'][0]")"
aapmoid="$(state DC0_H0_VM0 "v['moid']")"; aapsnap="$(state DC0_H0_VM0 "v['snapshots'][0]['id']")"
approved="{\"vm_snapshot_cleanup_candidates\": [{\"vm\": \"DC0_C0_RP0_VM1\", \"moid\": \"$snapmoid\", \"id\": $multi, \"name\": \"multi\"},
           {\"vm\": \"gone01\", \"moid\": \"vm-999\", \"id\": 1, \"name\": \"old\"},
           {\"vm\": \"DC0_H0_VM0\", \"moid\": \"$aapmoid\", \"id\": $aapsnap, \"name\": \"aap-snap\"}], \"vm_snapshot_cleanup_candidates_workflow\": \"90\"}"
run "cleanup with the list of another workflow: refused, nothing deleted" fail vm_snapshot_cleanup.yml -e _vm_now=$later \
    -e "$approved" -e awx_workflow_job_id=91 -- "did not come from this workflow's own plan step" "Nothing was deleted"
run "cleanup with a list typed in, outside a workflow: refused" fail vm_snapshot_cleanup.yml -e _vm_now=$later \
    -e '{"vm_snapshot_cleanup_candidates": [{"vm": "DC0_C0_RP0_VM1", "moid": "x", "id": 1, "name": "multi"}]}' -- "this is no workflow"
run "cleanup after the approval: only the approved snapshot - never the AAP server's, even if listed" ok vm_snapshot_cleanup.yml -e _vm_now=$later \
    -e "$approved" -e awx_workflow_job_id=90 -- "deleted 1 snapshot(s) older than 5 days" 'DELETED DC0_C0_RP0_VM1: \"multi\"' "NOT DELETED gone01" "NOT DELETED DC0_H0_VM0"
check "  ...baseline (old, not approved) and keep-me remain" DC0_C0_RP0_VM1 "','.join(s['name'] for s in v['snapshots'])" "baseline,keep-me"
check "  ...the AAP server's snapshot remains" DC0_H0_VM0 "len(v['snapshots'])" 1
run "cleanup confirmed: deletes the old one, never keep-me or the AAP server's" ok vm_snapshot_cleanup.yml -e _vm_now=$later -e vm_snapshot_cleanup_confirm=true \
    -- "deleted 1 snapshot(s)" 'DELETED DC0_C0_RP0_VM1: \"baseline\"'
check "  ...only keep-me remains" DC0_C0_RP0_VM1 "','.join(s['name'] for s in v['snapshots'])" "keep-me"
check "  ...and aap-snap" DC0_H0_VM0 "len(v['snapshots'])" 1
run "a patching snapshot" ok vm_snapshot.yml -e vm_names=DC0_C0_RP0_VM1 -e vm_snapshot_name=Pre-Patching-Oct -- "Took snapshot"
run "and one that is not" ok vm_snapshot.yml -e vm_names=DC0_C0_RP0_VM1 -e vm_snapshot_name=app-upgrade -- "Took snapshot"
run "cleanup confirmed with name words: deletes the patching one only" ok vm_snapshot_cleanup.yml -e _vm_now=$later -e vm_snapshot_cleanup_confirm=true \
    -e '{"vm_snapshot_cleanup_name_words": ["Patching", "Patches", "Patch"]}' \
    -- "deleted 1 snapshot(s) older than 5 days whose name has Patching, Patches or Patch" 'DELETED DC0_C0_RP0_VM1: \"Pre-Patching-Oct\"' \
       'HELD BACK DC0_C0_RP0_VM1: \"app-upgrade\" 0 MB - its name has none of: Patching, Patches, Patch'
check "  ...keep-me and app-upgrade remain" DC0_C0_RP0_VM1 "','.join(s['name'] for s in v['snapshots'])" "keep-me,app-upgrade"
run "  (app-upgrade deleted again, for the checks below)" ok vm_snapshot_delete.yml -e vm_names=DC0_C0_RP0_VM1 -e vm_snapshot_name=app-upgrade \
    -- "DC0_C0_RP0_VM1: deleted app-upgrade"

# ---- pick lists: the survey lists what may be restarted / deleted, the pick is checked again live (a fake AAP:
# tests/servicenow/aapmock.py - job templates 51/52, workflow 61; DC0_H0_VM0 = AAP, keep-me is held back) ----------
pick_port=$((port + 45))
AAPMOCK_LOG="$work/pick-aap.jsonl" AAPMOCK_INV_LOG="$work/pick-inv.jsonl" AAPMOCK_SURVEY_LOG="$work/survey.jsonl" \
    "$py" "$repo/tests/servicenow/aapmock.py" "$pick_port" >/dev/null 2>&1 &
pick_pid=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$pick_port") 2>/dev/null && break; sleep 0.1; done
export CONTROLLER_HOST="http://127.0.0.1:$pick_port" CONTROLLER_USERNAME=admin CONTROLLER_PASSWORD=goodpw
nsurvey() { cat "$work/survey.jsonl" 2>/dev/null | wc -l; }
# choices KIND ID [N]: the choices of the last survey written for that template, one per line ([N] = only the Nth, from 0)
choices() {
    "$py" -c 'import json, sys
rows = [json.loads(x) for x in open(sys.argv[1])]
q = [r for r in rows if r["kind"] == sys.argv[2] and r["id"] == int(sys.argv[3])][-1]["spec"]["spec"][0]
c = q["choices"] if isinstance(q["choices"], list) else q["choices"].split("\n")
print("\n".join(c) if len(sys.argv) < 5 else c[int(sys.argv[4])])' "$work/survey.jsonl" "$@"
}
# (vm_pick_snapshot_offer_held false here: only what the cleanup could delete - the held ones offered: after the picks)
picklist='{"vm_pick_snapshot_templates": ["VM - delete picked snapshots", {"template": "61", "kind": "workflow"}],
           "vm_pick_reboot_templates": ["VM - restart picked VMs"], "vm_pick_snapshot_offer_held": false,
           "vm_pick_cert_request_templates": [], "vm_pick_capacity_templates": []}'
# (on DC0_C0_RP0_VM1, which keeps keep-me: vcsim cannot take a snapshot of a VM whose snapshots were all deleted)
run "pick lists: two snapshots of the same name, and a third" ok vm_snapshot.yml -e vm_names=DC0_C0_RP0_VM1 -e vm_snapshot_name=pick-a -- "Took snapshot"
VMWARE_PORT=$port "$py" "$here/vcsim.py" snap DC0_C0_RP0_VM1 pick-a
run "  (pick-b)" ok vm_snapshot.yml -e vm_names=DC0_C0_RP0_VM1 -e vm_snapshot_name=pick-b -- "Took snapshot"
run "pick lists, a dry run (Check): says what it would write, writes nothing" ok vm_pick_refresh.yml --check -e "$picklist" \
    -- "VMware pick lists (dry run): 3 snapshot(s) to delete, 2 VM(s) to restart" \
       "job template VM - delete picked snapshots, question vm_snapshot_picks: 3 choice(s) - would change: 3 choice(s), default cleared" \
       "workflow job template VM - delete picked snapshots (workflow), question vm_snapshot_picks: 3 choice(s)" \
       "job template VM - restart picked VMs, question vm_reboot_picks: 2 choice(s) - would change: made multiple select"
[ "$(nsurvey)" = 0 ] && echo "ok   -   ...no survey written" || { echo "FAIL -   ...the dry run wrote a survey"; fails=$((fails + 1)); }
run "pick lists: the snapshots that may be deleted and the VMs that may be restarted, written into the surveys" ok vm_pick_refresh.yml -e "$picklist" \
    -- "VMware pick lists: 3 snapshot(s) to delete, 2 VM(s) to restart" \
       "Snapshots: 3 offered, oldest first; 2 held back: 1 its name or description says keep, 1 the VM is the AAP server" \
       'DC0_C0_RP0_VM1: \"pick-a\" (0 MB, 0.0 days old, taken ' \
       "VMs: 2 offered; 1 held back: 1 the AAP server or a protected VM (vmware_protected_groups); 3 powered off or templates" \
       "DC0_H0_VM1 (VMware Tools running, DC0, guest web01.example.mil 192.0.2.20) [127.0.0.1/" \
       "DC0_C0_RP0_VM0 (no VMware Tools running, DC0 / DC0_C0) [127.0.0.1/" "No email: the pick list refresh never emails" '"vm_pick_lists"'
[ "$(nsurvey)" = 3 ] && [ "$(choices job 51 | grep -c '\[127.0.0.1/vm-[0-9]*/[0-9]*\]$')" = 3 ] && [ "$(choices workflow 61 | grep -c pick-)" = 3 ] \
    && [ "$(choices job 52 | grep -c '\[127.0.0.1/vm-[0-9]*\]$')" = 2 ] && ! choices job 52 | grep -q DC0_H0_VM0 \
    && echo "ok   -   ...3 surveys: each choice ends with its vCenter/VM/snapshot, the AAP server never offered" \
    || { echo "FAIL -   ...surveys"; cat "$work/survey.jsonl" | cut -c1-400; fails=$((fails + 1)); }
run "pick lists again, nothing new: no choice changed (at most the time of the list)" ok vm_pick_refresh.yml -e "$picklist" \
    -- "question vm_snapshot_picks: 3 choice(s) - " && ! grep -q "updated: 3 choice" "$work/out.txt" && echo "ok   -   ...the same choices" \
    || { echo "FAIL -   ...the choices were written again"; fails=$((fails + 1)); }
run "pick lists: a template that is not there - the others are still written, the job fails and says so" fail vm_pick_refresh.yml \
    -e '{"vm_pick_snapshot_templates": ["Nope", "VM - delete picked snapshots"], "vm_pick_snapshot_offer_held": false, "vm_pick_cert_request_templates": [], "vm_pick_capacity_templates": []}' \
    -- "NOT UPDATED template Nope (question vm_snapshot_picks): no job template or workflow job template Nope that the AAP user can see" \
       "job template VM - delete picked snapshots, question vm_snapshot_picks: 3 choice(s) - "
# 1.118.3: a survey another job made first (only report_email_also): the refresh adds the pick list's question
emq='{"vm_pick_snapshot_templates": [{"template": "Email question only", "kind": "workflow"}], "vm_pick_snapshot_offer_held": false, "vm_pick_cert_request_templates": [], "vm_pick_capacity_templates": []}'
run "pick lists, as Check: a survey with only the email question - says it would add the question" ok vm_pick_refresh.yml --check -e "$emq" \
    -- "would add the question vm_snapshot_picks to workflow job template Email question only"
run "pick lists: a survey with only the email question - the question added after it" ok vm_pick_refresh.yml -e "$emq" \
    -- "added the question vm_snapshot_picks to workflow job template Email question only"
"$py" -c 'import json, sys
rows = [json.loads(x) for x in open(sys.argv[1])]
s = [r for r in rows if r["kind"] == "workflow" and r["id"] == 63][-1]["spec"]["spec"]
assert [q["variable"] for q in s] == ["report_email_also", "vm_snapshot_picks"], s
assert (s[1]["type"], s[1]["required"], s[1]["question_name"]) == ("multiselect", True, "Which snapshots to delete?"), s[1]
assert len(s[1]["choices"]) == 3, s[1]' "$work/survey.jsonl" && echo "ok   -   ...the email question first and untouched, then Which snapshots to delete? (3 choices)" \
    || { echo "FAIL -   ...question added"; fails=$((fails + 1)); }
# 1.188.0: the clusters of the capacity report; an AAP without that template is no failure
capq='{"vm_pick_cert_request_templates": [], "vm_pick_capacity_templates": ["VM - capacity planning", "Not here"]}'
run "pick lists: the clusters for the capacity report" ok vm_pick_refresh.yml -e "$capq" \
    -- "VMware pick lists: 1 cluster(s)" "added the question vm_capacity_clusters to job template VM - capacity planning" \
       "Not here: not in this AAP, skipped"
"$py" -c 'import json, sys
rows = [json.loads(x) for x in open(sys.argv[1])]
s = [r for r in rows if r["kind"] == "job" and r["id"] == 59][-1]["spec"]["spec"]
assert [q["variable"] for q in s] == ["report_email_also", "vm_capacity_clusters"], s
assert (s[1]["type"], s[1]["required"], s[1]["choices"]) == ("multiselect", False, ["DC0_C0"]), s[1]' "$work/survey.jsonl" \
    && echo "ok   -   ...the question is optional and lists DC0_C0" || { echo "FAIL -   ...cluster question"; fails=$((fails + 1)); }
run "pick lists: no template named - says which settings" fail vm_pick_refresh.yml -e '{"vm_pick_cert_request_templates": [], "vm_pick_capacity_templates": []}' -- "Nothing to refresh: name the templates"
(unset CONTROLLER_HOST; run "pick lists: no AAP credential - says which credential" fail vm_pick_refresh.yml -e "$picklist" \
    -- 'No AAP connection: attach a credential of type \"Red Hat Ansible Automation Platform\"') || fails=$((fails + 1))
INV="$work/inv-noaap.yml" run "pick lists: the inventory cannot tell which VM is AAP - no VM is offered" fail vm_pick_refresh.yml -e "$picklist" \
    -- "cannot tell which VM is the AAP server"
hb0="$(VMWARE_PORT=$port "$py" -c 'from pyVim.connect import SmartConnect; from pyVmomi import vim
c = SmartConnect(host="127.0.0.1", port='"$port"', user="u", pwd="p", disableSslCertValidation=True).RetrieveContent()
v = [x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if x.name == "DC0_H0_VM1"][0]
print(v.guest.toolsStatus)')"
VMWARE_PORT=$port "$py" "$here/vcsim.py" guest DC0_H0_VM1 guestHeartbeatStatus=red guest.toolsStatus=toolsOk
run "pick lists, only the hung VMs: Tools installed but no heartbeat" ok vm_pick_refresh.yml -e "$picklist" -e vm_pick_reboot_only_hung=true \
    -- "1 hung VM(s)" "VMs: 1 offered (only the hung ones); 2 held back: 1 not hung, 1 the AAP server" "DC0_H0_VM1 (no heartbeat, DC0, guest "
[ "$(choices job 52)" != "" ] && [ "$(choices job 52 | wc -l)" = 1 ] && echo "ok   -   ...the restart list has the hung VM only" \
    || { echo "FAIL -   ...hung list"; choices job 52; fails=$((fails + 1)); }

# the snapshot picks: from the job template's list (3 choices); a typed line and a stale one too
sp="$work/snap-picks.json"
"$py" -c 'import json, sys; c = sys.stdin.read().splitlines(); json.dump({"vm_snapshot_picks": c + ["web01 typed by hand",
    "DC0_C0_RP0_VM1: \"gone\" (x) [127.0.0.1/vm-999/9]"]}, open(sys.argv[1], "w"))' "$sp" <<< "$(choices job 51)"
run "picked snapshots, on their own: the plan only - what would be deleted, the stale and typed ones skipped, nothing deleted" ok \
    vm_snapshot_delete_picked.yml -e "@$sp" \
    -- "VMware picked snapshots: would delete 3, 2 skipped (nothing deleted)" 'WOULD DELETE DC0_C0_RP0_VM1: \"pick-a\"' 'WOULD DELETE DC0_C0_RP0_VM1: \"pick-b\"' \
       "SKIPPED web01 typed by hand - not a choice of the pick list" 'SKIPPED DC0_C0_RP0_VM1: \"gone\" - no longer there' \
       "run again with vm_pick_confirm: true" '"vm_snapshot_pick_plan"'
check "  ...all three still there" DC0_C0_RP0_VM1 "','.join(s['name'] for s in v['snapshots'])" "keep-me,pick-a,pick-a,pick-b"
run "picked snapshots in a workflow, without a plan: vm_pick_confirm is not used - the plan for the approval" ok vm_snapshot_delete_picked.yml \
    -e "@$sp" -e vm_pick_confirm=true -e awx_workflow_job_id=77 -- "would delete 3 - waiting for the approval" "the plan for the approval"
check "  ...still there" DC0_C0_RP0_VM1 "len(v['snapshots'])" 4
run "picked snapshots: more than vm_pick_max - refused" fail vm_snapshot_delete_picked.yml -e "@$sp" -e vm_pick_confirm=true -e vm_pick_max=2 \
    -- "Refused: 3 snapshots picked - more than vm_pick_max (2)"
run "picked snapshots, confirmed as a dry run (Check): deletes nothing" ok vm_snapshot_delete_picked.yml --check -e "@$sp" -e vm_pick_confirm=true \
    -- "would delete 3" "Nothing deleted: a dry run (Check)."
check "  ...still there" DC0_C0_RP0_VM1 "len(v['snapshots'])" 4
run "picked snapshots: nothing picked - says so" fail vm_snapshot_delete_picked.yml -- "Nothing picked: pick the snapshots to delete in the survey"
run "picked snapshots: only the empty list's line - says the list had nothing" fail vm_snapshot_delete_picked.yml \
    -e '{"vm_snapshot_picks": ["(nothing to pick: no snapshot may be deleted - list of x)"]}' -- "The list had nothing to pick"
renamed="$(choices job 51 0 | sed 's/: "pick-[ab]"/: "renamed"/')"
run "picked snapshots: one renamed since the list was made - skipped, nothing to delete: failed" fail vm_snapshot_delete_picked.yml \
    -e "{\"vm_snapshot_picks\": [\"${renamed//\"/\\\"}\"]}" -e vm_pick_confirm=true -- "the snapshot was renamed since the list was made" \
       "None of the picks can be deleted now"
pa1="$(state DC0_C0_RP0_VM1 "[s['id'] for s in v['snapshots'] if s['name'] == 'pick-a'][0]")"
pa2="$(state DC0_C0_RP0_VM1 "[s['id'] for s in v['snapshots'] if s['name'] == 'pick-a'][1]")"; m1="$(state DC0_C0_RP0_VM1 "v['moid']")"
aapmoid="$(state DC0_H0_VM0 "v['moid']")"; aapsnap="$(state DC0_H0_VM0 "v['snapshots'][0]['id']")"
plan="{\"vm_snapshot_pick_plan\": [{\"vm\": \"DC0_C0_RP0_VM1\", \"name\": \"pick-a\", \"vcenter\": \"127.0.0.1\", \"moid\": \"$m1\", \"id\": $pa1},
       {\"vm\": \"DC0_H0_VM0\", \"name\": \"aap-snap\", \"vcenter\": \"127.0.0.1\", \"moid\": \"$aapmoid\", \"id\": $aapsnap}],
       \"vm_snapshot_pick_plan_workflow\": \"77\"}"
run "picked snapshots after the approval: exactly the plan - one pick-a (not its namesake), never the AAP server's" ok vm_snapshot_delete_picked.yml \
    -e "$plan" -e "@$sp" -e awx_workflow_job_id=77 \
    -- "VMware picked snapshots: deleted 1 (approved), 1 skipped" 'DELETED DC0_C0_RP0_VM1: \"pick-a\"' \
       "SKIPPED DC0_H0_VM0: \\\"aap-snap\\\" - Refused: the AAP server's own snapshot - never deleted by a job"
check "  ...the other pick-a is still there" DC0_C0_RP0_VM1 "[s['id'] for s in v['snapshots'] if s['name'] == 'pick-a'] == [$pa2]" "True"
check "  ...and aap-snap" DC0_H0_VM0 "len(v['snapshots'])" 1
run "picked snapshots, confirmed on their own: the rest deleted, the one already gone skipped" ok vm_snapshot_delete_picked.yml -e "@$sp" -e vm_pick_confirm=true \
    -- "VMware picked snapshots: deleted 2, 3 skipped" 'DELETED DC0_C0_RP0_VM1: \"pick-b\"' '"vm_snapshot_picked"'
check "  ...only keep-me left" DC0_C0_RP0_VM1 "','.join(s['name'] for s in v['snapshots'])" "keep-me"
# 1.118.3: the held snapshots offered too (vm_pick_snapshot_offer_held, the default), each saying why - never the AAP server's
run "pick lists, the held ones too: keep-me offered with why, the AAP server's aap-snap never" ok vm_pick_refresh.yml \
    -e '{"vm_pick_snapshot_templates": ["VM - delete picked snapshots"], "vm_pick_cert_request_templates": [], "vm_pick_capacity_templates": []}' \
    -- "VMware pick lists: 1 snapshot(s) to delete" "Snapshots: 1 offered (1 held from the automatic cleanup, offered with the reason)" \
       "1 held back: 1 the AAP server's own snapshot - never deleted by a job" '[held: name says keep] [127.0.0.1/vm-'
[ "$(choices job 51 | grep -c 'keep-me.*\[held: name says keep\] \[127.0.0.1/vm-[0-9]*/[0-9]*\]$')" = 1 ] && ! choices job 51 | grep -q aap-snap \
    && echo "ok   -   ...keep-me in the survey with [held: name says keep], aap-snap not" \
    || { echo "FAIL -   ...held choices"; choices job 51; fails=$((fails + 1)); }
hp="$work/held-picks.json"
"$py" -c 'import json, sys; json.dump({"vm_snapshot_picks": sys.stdin.read().splitlines() + ["DC0_H0_VM0: \"aap-snap\" (x) [127.0.0.1/'"$aapmoid/$aapsnap"']"]},
    open(sys.argv[1], "w"))' "$hp" <<< "$(choices job 51)"
run "picked held snapshot: the plan says it is held; the AAP server's, typed in, refused" ok vm_snapshot_delete_picked.yml -e "@$hp" \
    -- 'WOULD DELETE DC0_C0_RP0_VM1: \"keep-me\"' "- it is held: name says keep" \
       "SKIPPED DC0_H0_VM0: \\\"aap-snap\\\" - Refused: the AAP server's own snapshot - never deleted by a job" "would delete 1, 1 skipped (nothing deleted)"
check "  ...keep-me still there (a plan only)" DC0_C0_RP0_VM1 "','.join(s['name'] for s in v['snapshots'])" "keep-me"

# the restart picks (DC0_H0_VM1 is hung now: Tools installed, no heartbeat; DC0_C0_RP0_VM0 runs no Tools)
rp="$work/vm-picks.json"
run "  (the restart list, every powered-on VM)" ok vm_pick_refresh.yml -e "$picklist" -- "2 VM(s) to restart"
"$py" -c 'import json, sys; json.dump({"vm_reboot_picks": sys.stdin.read().splitlines()}, open(sys.argv[1], "w"))' "$rp" <<< "$(choices job 52 | grep -v DC0_C0_RP0_VM1)"
run "picked VMs, a guest restart: the ones without VMware Tools running skipped, saying to use hard" ok vm_reboot_picked.yml -e "@$rp" \
    -- "VM restart (picked): would restart 1 (guest), 1 skipped (nothing restarted)" "WOULD RESTART (operating system restart through VMware Tools) DC0_H0_VM1" \
       "SKIPPED DC0_C0_RP0_VM0 - VMware Tools is not running in it" "with vm_power_mode hard"
run "picked VMs: the AAP server's ID typed in - held back, nothing to restart: failed" fail vm_reboot_picked.yml -e vm_power_mode=hard -e vm_pick_confirm=true \
    -e "{\"vm_reboot_picks\": [\"DC0_H0_VM0 (x) [127.0.0.1/$aapmoid]\"]}" \
    -- "SKIPPED DC0_H0_VM0 - held back now: the AAP server or a protected VM" "None of the picks can be restarted now"
check "  ...the AAP server still on" DC0_H0_VM0 "v['power']" poweredOn
run "picked VMs, a hard reset, confirmed on their own" ok vm_reboot_picked.yml -e "@$rp" -e vm_power_mode=hard -e vm_pick_confirm=true \
    -- "VM restart (picked): 2 restarted (hard)" "RESTARTED (hard reset) DC0_H0_VM1" "RESTARTED (hard reset) DC0_C0_RP0_VM0" '"vm_reboot_picked"'
m0="$(state DC0_C0_RP0_VM0 "v['moid']")"
rplan="{\"vm_reboot_pick_plan\": [{\"vm\": \"DC0_C0_RP0_VM0\", \"vcenter\": \"127.0.0.1\", \"moid\": \"$m0\", \"power_mode\": \"hard\"}],
        \"vm_reboot_pick_plan_workflow\": \"78\"}"
run "picked VMs, a plan from another workflow: refused" fail vm_reboot_picked.yml -e "$rplan" -e vm_power_mode=hard -e awx_workflow_job_id=79 \
    -- "did not come from this workflow's own plan step" "Nothing was restarted"
run "picked VMs after the approval, but run with another power mode: refused" fail vm_reboot_picked.yml -e "$rplan" -e vm_power_mode=guest -e awx_workflow_job_id=78 \
    -- "Refused: the approved plan is for a hard restart, this run says vm_power_mode guest"
run "picked VMs after the approval: exactly the plan" ok vm_reboot_picked.yml -e "$rplan" -e vm_power_mode=hard -e awx_workflow_job_id=78 \
    -- "VM restart (picked): 1 restarted (hard) (approved)" "RESTARTED (hard reset) DC0_C0_RP0_VM0"
VMWARE_PORT=$port "$py" "$here/vcsim.py" guest DC0_H0_VM1 guestHeartbeatStatus=green guest.toolsStatus="$hb0" guest.toolsRunningStatus=guestToolsRunning
run "picked VMs, only the hung ones: DC0_H0_VM1 has its heartbeat back - skipped" fail vm_reboot_picked.yml -e "@$rp" -e vm_power_mode=hard \
    -e vm_pick_reboot_only_hung=true -e vm_pick_confirm=true -- "SKIPPED DC0_H0_VM1 - held back now: not hung: heartbeat green"
run "picked VMs: one that is off now - skipped" fail vm_reboot_picked.yml -e vm_pick_confirm=true -e vm_power_mode=hard \
    -e "{\"vm_reboot_picks\": [\"DC0_C0_RP0_VM1 (x) [127.0.0.1/$(state DC0_C0_RP0_VM1 "v['moid']")]\"]}" -- "not offered now: gone, powered off"
INV="$work/inv-noaap.yml" run "picked VMs: the inventory cannot tell which VM is AAP - refused" fail vm_reboot_picked.yml -e "@$rp" -e vm_pick_confirm=true \
    -- "cannot tell which VM is the AAP server"
kill "$pick_pid" 2>/dev/null
unset CONTROLLER_HOST CONTROLLER_USERNAME CONTROLLER_PASSWORD

# ---- datastore report (read-only; vcsim's LocalDS_0 is about 1% used) -------------------------------
run "datastore report, default thresholds: all below 80%, green" ok vm_datastore_report.yml \
    -- "VMware datastore report: all 1 below 85% used" "LocalDS_0 (DC0): " '"vm_datastores"'
run "datastore report over a (test) threshold: listed apart, still green" ok vm_datastore_report.yml -e vm_datastore_warn_pct=0.5 -e vm_datastore_crit_pct=50 \
    -- "VMware datastore report: 1 of 1 at 0.5%+ used" "WARNING LocalDS_0 (DC0)" '"warning": [' 
run "datastore report with vm_datastore_fail: true: the job fails, for workflows" fail vm_datastore_report.yml -e vm_datastore_warn_pct=0.5 \
    -e vm_datastore_fail=true -- "vm_datastore_fail: false makes this a report only"
run "datastore report for another datacenter: none" ok vm_datastore_report.yml -e vmware_datacenter=NOPE -- "VMware datastore report: all 0 below 85% used"

# ---- VM inventory report (read-only) ----------------------------------------------------------------------------------
run "VM inventory report: every VM by vCenter and folder, the count" ok vm_inventory_report.yml \
    -- "VM inventory: " "VMs in 1 vCenter" '"vm_inventory"' '"VMs": ' "Not encrypted: " "Without EFI: " "Without vTPM: "
check_inv() {  # the counts in the artifact against vcsim's own VMs (1.11.0: vcsim has no VM Encryption and no vTPM - the
               # vTPM read from the devices, vCenter giving no tpmPresent; web01 and DC0_C0_RP0_VM0 are EFI)
    "$py" - "$work/out.txt" <<'PY'
import re, sys
t = open(sys.argv[1]).read()
m = re.search(r"VM inventory: (\d+) VMs? in 1 vCenter", t)
assert m and int(m.group(1)) > 0, t[-2000:]
n = int(m.group(1))
assert re.search(r'"VMs": %s\b' % n, t), "the artifact's count"
c = dict((k, int(v)) for k, v in re.findall(r'"(Not encrypted|Without EFI|Without vTPM)": (\d+)', t))
assert c == {"Not encrypted": n, "Without EFI": n - 2, "Without vTPM": n}, c
PY
}
check_inv && echo "ok   -   ...the title and the artifact give the same count; none encrypted, two EFI, no vTPM" || { echo "FAIL -   ...inventory counts"; fails=$((fails + 1)); }
run "VM inventory report with vm_inventory_security false: encryption, Secure Boot and vTPM not read" ok vm_inventory_report.yml \
    -e vm_inventory_security=false -- "VM inventory: "
if grep -q "Not encrypted" "$work/out.txt"; then echo "FAIL -   ...security read anyway"; fails=$((fails + 1)); else echo "ok   -   ...no counts of them"; fi

# ---- VMware Tools inventory (read-only; vcsim's VMs: its own Tools status and hardware versions) ----------------------
run "VMware Tools inventory: every VM's Tools version and status, hardware version and guest OS, by vCenter and folder" ok \
    vm_tools_report.yml -- "VMware Tools: " " without Tools" '"vm_tools"' '"vmx-13": ' "Hardware vmx-13 (ESXi 6.5 and later): " \
    "VMware Tools (not installed): " '"Tools current": 0'
run "VMware Tools inventory, one table of every VM" ok vm_tools_report.yml -e vm_tools_by_folder=false -- "VMware Tools: "

# ---- VM right-sizing report (read-only; vcsim's statistics are generated: about 20% CPU, 40% active memory) -----------------
VMWARE_PORT=$port "$py" "$here/vcsim.py" size DC0_H0_VM1 16 65536 || { echo "FAIL - vcsim size"; fails=$((fails + 1)); }
# (the busiest day of the year left out here: vcsim's are random)
run "VM right-sizing report: a VM with 16 vCPUs is too big, at most half fewer at once" ok vm_rightsizing_report.yml -e vm_rightsize_year=false \
    -- "VM right-sizing: 1 too big, 0 too small of " '"vm_rightsize"' '"VMs checked": ' "DC0_H0_VM1: Too big (" ") - vCPUs 16 → 8, memory " \
       '"confidence": '
# 1.31.0: growth only when busy on vm_rightsize_grow_days separate days or more (vcsim's days are all alike)
run "VM right-sizing report: one VM, CPU busy from 1% (a test threshold): too small" ok vm_rightsizing_report.yml \
    -e '{"vm_rightsize_vms": ["DC0_H0_VM1"], "vm_rightsize_cpu_high_pct": 1}' -- "0 too big, 1 too small of 1 VM" \
       "DC0_H0_VM1: Too small (" ") - vCPUs 16 → 18, memory "
run "VM right-sizing report: growth asked on more busy days than vCenter keeps: watch, not grown" ok vm_rightsizing_report.yml \
    -e '{"vm_rightsize_vms": ["DC0_H0_VM1"], "vm_rightsize_cpu_high_pct": 1, "vm_rightsize_grow_days": 400}' \
    -- "0 too big, 0 too small of 1 VM" '"Watch": 1' '"changes": []'
run "VM right-sizing report: more days asked than vCenter has: not enough history, no suggestion" ok vm_rightsizing_report.yml \
    -e vm_rightsize_min_days=60 -- "0 too big, 0 too small of " '"Not enough history": ' '"changes": []'
run "VM right-sizing report: a VM left out, a cluster that matches nothing" ok vm_rightsizing_report.yml \
    -e '{"vm_rightsize_exclude": ["DC0_H0_VM1"], "vm_rightsize_clusters": ["nope"]}' -- "of 0 VMs" '"VMs checked": 0'

# ---- VMware hardware inventory (read-only; vcsim's hosts are VMware Virtual Platform, BIOS 6.00; vcsim has no image config
# manager - the VIBs and image profile not read, said per host, the rest in) -----------------------------------------------
run "VMware hardware inventory: model, serial, BIOS, CPUs, NICs, adapters per host; what vcsim cannot give, said" ok \
    vmware_hardware_report.yml -- "VMware hardware: 4 ESXi hosts, 1 model" "VMware, Inc. VMware Virtual Platform: 4 host(s); BIOS 6.00 (4)" \
    "With a serial number: 4 of 4" "VIBs not read" '"vm_hardware"' '"model": "VMware Virtual Platform"'
run "VMware hardware inventory with vm_hardware_vibs false: the VIBs not asked for" ok vmware_hardware_report.yml \
    -e vm_hardware_vibs=false -- "VMware hardware: 4 ESXi hosts" "image profile not read"

# ---- VMware version report (read-only; vcsim says vCenter 6.5.0, its hosts ESXi 8.0.2: newer than their vCenter) ----------
run "VMware version report: vCenter and every ESXi host with version and build; hosts newer than their vCenter: amber" ok \
    vmware_version_report.yml -- "VMware versions: 1 vCenter, " "newer than their vCenter" "127.0.0.1: vCenter 6.5.0 build " \
       "; ESXi 8.0.2 build " '"vm_versions"' '"esxi_builds": ' '"ESXi newer than its vCenter": ' \
       '"esxi_hosts": ' '"patch_age": ' "Patch age: " " not known yet; oldest " "% on time, 12 weeks: no history - "
run "VMware version report: one datacenter that is not there - no hosts, still a report" ok vmware_version_report.yml \
    -e vmware_datacenter=nope -- "VMware versions: 1 vCenter, 0 ESXi hosts on 0 builds" "; no ESXi hosts"

# ---- ESXi network check (read-only; vcsim's hosts have no vMotion adapter, and its esxcli has no network diag ping) -------
run "ESXi network check: the adapters read, a cluster without vMotion said, green" ok esxi_network_check.yml \
    -- "ESXi network check: 1 problem(s)" "no host has a VMkernel adapter with vMotion on" '"esxi_network"' '"Hosts checked": '
run "ESXi network check on management, a target: esxcli reached through vCenter, its answer said" ok esxi_network_check.yml \
    -e '{"vm_hostnet_services": ["management"], "vm_hostnet_targets": [{"name": "NFS array", "host": "192.0.2.50"}], "vm_hostnet_clusters": ["DC0_C0"]}' \
    -- "could not ping: NotFound: The object or item referred to could not be found." '"service": "management"' '"to": "NFS array"' \
    '"size": 1472' '"df": true'
run "ESXi network check with vm_hostnet_fail: the job fails, for workflows" fail esxi_network_check.yml -e vm_hostnet_fail=true \
    -- "vm_hostnet_fail: false makes this a report only"
run "ESXi network check, no pings (vm_hostnet_ping false)" ok esxi_network_check.yml -e vm_hostnet_ping=false -- '"Pings": 0'

# ---- email the result (roles/site_email; a fake mail relay without encryption) ---------------------
smtp_port=$((port + 37))
mkdir -p "$work/mail"
"$py" "$repo/tests/email/fake_smtp.py" "$smtp_port" "$work/mail" 2>/dev/null &
smtp_pid=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$smtp_port") 2>/dev/null && break; sleep 0.1; done
mail="{\"report_email_to\": \"ops@example.mil, vmteam@example.mil\", \"report_email_from\": \"aap@example.mil\",
       \"report_email_smtp_host\": \"127.0.0.1\", \"report_email_smtp_port\": $smtp_port, \"report_email_security\": \"none\"}"
run "secure boot report emailed (and still sent when the job is marked failed)" fail vm_secure_boot_report.yml -e "$mail" -e vm_secure_boot_fail=true -- "emailed"
eml="$(ls "$work/mail"/*.eml 2>/dev/null | head -1)"
# the body as a mail client shows it (decoded), one line per line
body="$work/body.txt"
getpart() {  # getpart plain|html EML; html without 1.55.0's column labels and long-word spans, so a cell reads as before
    "$py" -c 'import email, email.policy, re, sys
m = email.message_from_binary_file(open(sys.argv[2], "rb"), policy=email.policy.default)
b = m.get_body(preferencelist=(sys.argv[1],))
t = b.get_content() if b is not None and b.get_content_subtype() == sys.argv[1] else ""
t = re.sub(r"<span class=\"(?:sa|g)-lab\"[^>]*>[^<]*</span>", "", t)
print(re.sub(r"<span class=\"(?:sa|g)-brk\">([^<]*)</span>", r"\1", t))' "$1" "$2"
}
subject() {  # the decoded Subject of an email (a long one is folded over two lines in the file)
    "$py" -c 'import email, email.policy, sys; print(email.message_from_binary_file(open(sys.argv[1], "rb"), policy=email.policy.default)["Subject"])' "$1"
}
[ -n "$eml" ] && getpart plain "$eml" > "$body" && getpart html "$eml" > "$work/body.html"
if [ -n "$eml" ] && subject "$eml" | grep -qx "\[AAP\] VMware secure boot: 6 VMs to fix" \
   && grep -q "^Secure boot OFF (EFI firmware) (2)" "$body" && grep -q "^BIOS firmware (4)" "$body" \
   && grep -Eq "^DC0_H0_VM0 +/DC0/vm +DC0_H0 +aap01.example.mil +192.0.2.5 +poweredOn +otherGuest$" "$body" \
   && grep -Eq "^dup +/DC0/vm/other " "$body" \
   && grep -q "^AAP job 4711, started by operator1" "$body" && ! grep -qF '\n' "$body" && grep -q "X-Envelope-To: ops@example.mil,vmteam@example.mil" "$eml" \
   && grep -q "BIOS firmware" "$work/body.html" && grep -q ">DC0_C0_RP0_VM1<" "$work/body.html" && grep -q ">/DC0/vm/other<" "$work/body.html"; then
    echo "ok   -   ...the email: HTML with both tables, a text copy with aligned columns, who ran it, both recipients"
else
    echo "FAIL -   ...email content"; [ -n "$eml" ] && head -20 "$body"; fails=$((fails + 1))
fi
run "an action job emails its result too (snapshot)" ok vm_snapshot.yml -e vm_names=DC0_C0_RP0_VM1 -e vm_snapshot_name=mailed -e "$mail" -- "emailed"
grep -l 'Subject: \[AAP\] VM snapshot mailed: DC0_C0_RP0_VM1' "$work/mail"/*.eml >/dev/null && echo "ok   -   ...subject names the snapshot and the VM" \
    || { echo "FAIL -   ...snapshot email"; fails=$((fails + 1)); }
run "dry run: says it would email, sends nothing" ok vm_reboot.yml --check -e vm_names=DC0_H0_VM1 -e "$mail" -- "DRY RUN: would email"
n="$(ls "$work/mail" | grep -c 'eml$')"; [ "$n" = 2 ] && echo "ok   -   ...still 2 emails" || { echo "FAIL - dry run emailed ($n)"; fails=$((fails + 1)); }
# (the snapshot "mailed" taken above is old by "later": the first run deletes it and emails, the second finds nothing)
run "cleanup, email only if deleted: deleted one, emailed" ok vm_snapshot_cleanup.yml -e _vm_now=$later -e vm_snapshot_cleanup_confirm=true \
    -e "$mail" -e vm_snapshot_cleanup_email_only_if_deleted=true -- "deleted 1 snapshot(s)" "emailed"
run "cleanup again, nothing left to delete: no email" ok vm_snapshot_cleanup.yml -e _vm_now=$later -e vm_snapshot_cleanup_confirm=true \
    -e "$mail" -e vm_snapshot_cleanup_email_only_if_deleted=true -- "No email: nothing was deleted"
mkdir -p "$work/invweb"
run "VM inventory report emailed, every VM attached as a workbook, and on the website" ok vm_inventory_report.yml -e "$mail" \
    -e "{\"report_web_dest\": \"$work/invweb\", \"report_web_theme\": \"brief\"}" -- "emailed"
emlinv="$(grep -l 'Subject: \[AAP\] VM inventory: ' "$work/mail"/*.eml | head -1)"
if [ -n "$emlinv" ] && "$py" - "$emlinv" "$work/invweb" <<'PY'
import email, email.policy, glob, html, io, re, sys, zipfile
m = email.message_from_binary_file(open(sys.argv[1], "rb"), policy=email.policy.default)
n = int(re.search(r"VM inventory: (\d+) VM", m["Subject"]).group(1))
att = [p for p in m.walk() if re.match(r"vm-inventory-report_\d{4}-\d{2}-\d{2}\.xlsx$", p.get_filename() or "")]
assert len(att) == 1, [p.get_filename() for p in m.walk()]
z = zipfile.ZipFile(io.BytesIO(att[0].get_content()))
sheet = z.read("xl/worksheets/sheet1.xml").decode()
assert '<sheet name="VMs"' in z.read("xl/workbook.xml").decode()
assert sheet.count("<row ") == n + 1, (sheet.count("<row "), n)          # the header and every VM
cells = re.findall(r"<t[^>]*>([^<]*)</t>", sheet)
for col in ("Encrypted", "Encrypted vMotion", "Firmware", "Secure Boot", "vTPM", "Hardware version", "VMware Tools", "Tools version"):
    assert col in cells, col
assert "required" in cells                                                # web01's encrypted vMotion (vcsim.py setup)
# the email: the lean VM tables, the new fields in their sections (1.11.0)
body = [p for p in m.walk() if p.get_content_type() == "text/html"][0].get_content()
assert "VMs without encryption, EFI or vTPM" in body and "Hardware versions and Tools" in body, "the sections"
assert ">Enc<" not in body and ">vCPUs<" in body, "the email's VM tables"
# the website: the VM tables with the short headers, their full names, two columns that start hidden
page = [p for p in glob.glob(sys.argv[2] + "/*/*.html") if not p.endswith("latest.html")][0]
h = open(page).read()
assert 'title="Encrypted"><button type="button">Enc<' in h, "the short header and its name"
assert '<input type="checkbox" class="c11">Secure Boot</label>' in h, "Secure Boot starts hidden"
assert '<table class="cc">' in h and "site-report-cols:" in h
PY
then echo "ok   -   ...the workbook: one sheet, a line per VM, the new columns; the email lean; the website's columns"; else echo "FAIL -   ...the inventory workbook, email or website"; fails=$((fails + 1)); fi
run "VM right-sizing report emailed, every VM attached as a workbook" ok vm_rightsizing_report.yml -e "$mail" -e vm_rightsize_year=false -- "emailed"
emlrs="$(grep -l 'Subject: \[AAP\] VM right-sizing: ' "$work/mail"/*.eml | head -1)"
if [ -n "$emlrs" ] && "$py" - "$emlrs" <<'PY'
import email, email.policy, io, re, sys, zipfile
m = email.message_from_binary_file(open(sys.argv[1], "rb"), policy=email.policy.default)
assert m["Subject"] == "[AAP] VM right-sizing: 1 too big", m["Subject"]        # 1.82.0: the head's subject, the VM count is in the body
n = int(re.search(r"^VMs checked: (\d+)$", m.get_body(preferencelist=("plain",)).get_content(), re.M).group(1))
html = [p for p in m.walk() if p.get_content_type() == "text/html"][0].get_content()
for text in ("Too big", "How the suggestions are worked out", "16\u00a0→\u00a08"):
    assert text in html, "missing from the tables: " + repr(text)
att = [p for p in m.walk() if re.match(r"vm-right-sizing-report_\d{4}-\d{2}-\d{2}\.xlsx$", p.get_filename() or "")]
assert len(att) == 1, [p.get_filename() for p in m.walk()]
z = zipfile.ZipFile(io.BytesIO(att[0].get_content()))
wb = z.read("xl/workbook.xml").decode()
assert '<sheet name="Right-sizing"' in wb and '<sheet name="Guest disks"' in wb, wb
assert z.read("xl/worksheets/sheet1.xml").decode().count("<row ") == n + 1, "the header and every VM"
PY
then echo "ok   -   ...the tables in the email; the workbook: a line per VM, and the guest disks"; else echo "FAIL -   ...the right-sizing email"; fails=$((fails + 1)); fi
run "snapshot report emailed" ok vm_snapshot_report.yml -e _vm_now=$later -e "$mail" -- "emailed"
eml4="$(ls "$work/mail"/*.eml | sort -V | tail -1)"
getpart html "$eml4" | grep -q ">keep-me<" && grep -q "Subject: \[AAP\] VMware snapshot report (older than 5 days): " "$eml4" \
    && getpart html "$eml4" | grep -q "VMware snapshot report (older than 5 days): " && getpart html "$eml4" | grep -q "Older than 5 days, held back" \
    && echo "ok   -   ...the snapshot table in the email, the age limit in the subject and headings" || { echo "FAIL -   ...snapshot email"; fails=$((fails + 1)); }
run "datastore report emailed" ok vm_datastore_report.yml -e vm_datastore_warn_pct=0.5 -e "$mail" -- "emailed"
eml3="$(ls "$work/mail"/*.eml | sort -V | tail -1)"
getpart plain "$eml3" | grep -Eq "^LocalDS_0 +DC0 +.* ok$" && subject "$eml3" | grep -qx "\[AAP\] VMware datastore: 1 of 1 at 0.5%+ used" \
    && echo "ok   -   ...subject with the count, a row per datastore" || { echo "FAIL -   ...datastore email"; getpart plain "$eml3" | head; fails=$((fails + 1)); }
run "datastore report emailed, default thresholds" ok vm_datastore_report.yml -e "$mail" -- "emailed"
eml5="$(ls "$work/mail"/*.eml | sort -V | tail -1)"
grep -q "Subject: \[AAP\] VMware datastore report: all 1 below 85% used" "$eml5" && getpart html "$eml5" | grep -q "all 1 below 85% used" \
    && getpart html "$eml5" | grep -q "warning at 85% used, critical at 90%" \
    && echo "ok   -   ...85% (the default) in the subject and the heading" || { echo "FAIL -   ...datastore 85%"; getpart plain "$eml5" | head; fails=$((fails + 1)); }

# ---- ESXi security settings (vcsim has no service system and no lockdown: tests/test_vmware_modules.py
# covers those with a fake host; here an advanced setting vcsim has, the report, email, failures) -------
only='{"esxi_security_ssh": "", "esxi_security_shell": "", "esxi_security_lockdown": "", "esxi_security_settings": {"Config.HostAgent.log.level": "warning"}}'
n0="$(ls "$work/mail" | grep -c 'eml$')"
run "ESXi security, dry run: says what it would change, changes nothing, no email" ok esxi_security.yml --check -e "$only" -e "$mail" \
    -- "ESXi security settings (dry run): 4 of 4 host(s) would change" "Config.HostAgent.log.level info -> warning" "DRY RUN: would email"
run "ESXi security: sets it on every host but the excluded one, emails what it changed" ok esxi_security.yml -e "$only" -e "$mail" \
    -e '{"esxi_security_exclude_hosts": ["dc0_h0"]}' -- "ESXi security settings: 3 of 3 host(s) changed" "on the exclusion list" "emailed"
eml="$(ls "$work/mail"/*.eml | sort -V | tail -1)"
[ "$(ls "$work/mail" | grep -c 'eml$')" = $((n0 + 1)) ] && getpart html "$eml" | grep -q 'bgcolor="#b45309"[^>]*>CHANGED<' \
    && getpart html "$eml" | grep -q "Config.HostAgent.log.level info -&gt; warning" \
    && echo "ok   -   ...one email, the changed hosts in amber" || { echo "FAIL -   ...ESXi security email"; fails=$((fails + 1)); }
run "ESXi security again: nothing to change, no email (only when something changed)" ok esxi_security.yml -e "$only" -e "$mail" \
    -e '{"esxi_security_exclude_hosts": ["dc0_h0"]}' -- "ESXi security settings: all 3 host(s) already set" "No email: no host was changed or failed"
run "ESXi security with the defaults where the host cannot do it: the host fails, named, the job fails" fail esxi_security.yml \
    -e esxi_security_hosts=DC0_H0 -- "ESXi security settings: 0 of 1 host(s) changed, 1 failed" "DC0_H0: services:" "the host has no such setting"
run "ESXi security: strict lockdown is refused" fail esxi_security.yml -e esxi_security_lockdown=strict -- "lockdown strict is refused"
run "ESXi security: a host name that matches nothing is an error, not a silent no-op" fail esxi_security.yml -e esxi_security_hosts=nope \
    -- "No host matches (hosts: nope; clusters: all; datacenter: all)"
# 0.68.0: the vCenter appliance's access (tests/test_vmware_modules.py sets it on a fake appliance API); vcsim has none:
# asked for, it is said for the vCenter and the job fails - the hosts are still done
run "ESXi security with the vCenter appliance's SSH Login: vcsim has no appliance API - said, the job fails" fail esxi_security.yml \
    -e "$only" -e '{"esxi_security_vcsa_ssh": "disabled"}' -- "vCenter appliance: 0 changed, 1 failed" "vCenter appliance 127.0.0.1" \
    "SSH Login: reading ssh: HTTP 404"

# ---- alarms report and its ACT analysis (vcsim triggers no alarms: tests/test_filters.py covers them) --
http_port=$((port + 38))
mkdir -p "$work/www" "$work/act"
"$py" -m http.server "$http_port" --bind 127.0.0.1 --directory "$work/www" >/dev/null 2>&1 &
http_pid=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$http_port") 2>/dev/null && break; sleep 0.1; done
# the model's URL is the local web server (any HTTP answer = reachable); ACT is the fake
actvars="{\"act_triage_script_src\": \"$repo/tests/containers/fake_act.py\", \"act_triage_poll\": 1,
          \"site_act_url\": \"http://127.0.0.1:$http_port/v1/chat/completions\"}"
export FAKE_ACT_OUT="$work/act" FAKE_ACT_CONFIG="$work/act/act.json"
lastmail() { ls "$work/mail"/*.eml | sort -V | tail -1; }
nmail() { ls "$work/mail" | grep -c 'eml$'; }
run "ACT analysis with nothing to analyze (no alarm, no events read): ACT not called, no email" ok vm_alarm_act_analysis.yml \
    -e vm_alarm_hours=0 -e "$mail" -e "$actvars" -- "VMware alarms ACT analysis: nothing to analyze" "No email: nothing to analyze"
VMWARE_PORT=$port "$py" "$here/vcsim.py" events || { echo "ABORT - vcsim events"; exit 1; }
n0="$(nmail)"
run "alarms report: host not connected, connection lost, failed logins grouped, VM and other events, an alarm that fired and cleared; green" \
    ok vm_alarm_report.yml -e "$mail" \
    -- "VMware alarms report: no triggered alarms, 1 host(s) not connected, 1 host(s) lost the connection, 3 failed login(s), 1 alarm(s) fired and cleared (events: last 24 h)" \
       "Host DC0_C0_H1 lost its connection to vCenter" "Guest OS shut down for DC0_H0_VM1" "Datastore LocalDS_0 latency is high" \
       '"hosts_not_connected": [   "DC0_C0_H2"' '"failed_logins"' "emailed" "Alarms that fired in the last 24 h (1)" '"alarms_fired"'
eml="$(lastmail)"; getpart html "$eml" > "$work/al.html"; getpart plain "$eml" > "$work/al.txt"
if [ "$(nmail)" = $((n0 + 1)) ] && subject "$eml" | grep -qx "\[AAP\] VMware alarms: 1 host not connected" \
   && grep -q 'bgcolor="#fee2e2"' "$work/al.html" && grep -q 'bgcolor="#b91c1c"[^>]*>CRITICAL<' "$work/al.html" \
   && grep -q 'bgcolor="#fef3c7"' "$work/al.html" && grep -q 'bgcolor="#b45309"[^>]*>WARNING<' "$work/al.html" \
   && grep -q ">DC0_C0_H2<" "$work/al.html" && grep -q ">disconnected<" "$work/al.html" \
   && grep -Eq "^CRITICAL +DC0_C0_H2 +disconnected" "$work/al.txt" && grep -Eq "^WARNING +user +192.0.2.99 +DC0_C0_H0 +3 " "$work/al.txt" \
   && grep -Eq "^LOW +Host +DC0_C0_H0 +Host error +1 +0 .* cleared +DC0_C0 +DC0" "$work/al.txt" && grep -q 'bgcolor="#f5e8f6"' "$work/al.html"; then
    # 1.56.0: an alarm that fired and cleared since is Low (was Info, blue)
    echo "ok   -   ...the email: red and amber rows, the severity cells filled, a text copy"
else
    echo "FAIL -   ...alarms email"; head -40 "$work/al.txt"; fails=$((fails + 1))
fi
# report_time_zone: the times in that zone, then UTC (America/Phoenix: no summer time), the columns without "(UTC)"
run "alarms report with report_time_zone: times in that zone and UTC" ok vm_alarm_report.yml -e report_time_zone=America/Phoenix \
    -- "VMware alarms report: no triggered alarms, 1 host(s) not connected" " MST ("
if grep -q "(UTC)" "$work/out.txt"; then echo "FAIL -   ...a column still says (UTC)"; fails=$((fails + 1)); else echo "ok   -   ...no column says (UTC)"; fi
run "alarms report with vm_alarm_fail: true: a host not connected fails the job, for workflows" fail vm_alarm_report.yml -e vm_alarm_fail=true \
    -- "1 host(s) not connected (the report is above)"
run "alarms report: an unknown object type is refused" fail vm_alarm_report.yml -e '{"vm_alarm_types": ["host", "hosst"]}' -- "unknown object type(s) hosst"
"$py" - "$work/act/act.json" <<'EOPY'
import json, sys
items = [{"id": "P1", "cause": "The host was disconnected in vCenter.", "evidence": "connection disconnected",
          "fix": "Right-click the host, Connection, Connect.", "confidence": 92},
         {"id": "P2", "cause": "A short management network outage.", "evidence": "HostConnectionLostEvent",
          "fix": "Check the vmk0 uplinks.", "confidence": "55%"},
         {"id": "P3", "cause": "A service account with an old password.", "evidence": "3 failed logins from 192.0.2.99",
          "fix": "Update its password.", "confidence": "low"}]
answer = json.dumps({"overall": "Reconnect DC0_C0_H2 first.", "items": items}, indent=1)
json.dump({"summary": "Analysis below.\nBEGIN_ACT_ANALYSIS\n" + answer + "\nEND_ACT_ANALYSIS"}, open(sys.argv[1], "w"))
EOPY
export GENAI_KEY=test-key
n0="$(nmail)"
run "ACT analysis: problems numbered, the evidence piped to ACT (it runs nothing), causes, fixes and confidence emailed" ok vm_alarm_act_analysis.yml \
    -e "$mail" -e "$actvars" -- "VMware alarms ACT analysis: likely causes and fixes for 4 problem(s)" "92% high" "55% medium" "30% low" \
       "ACT gave no answer for this one" "Reconnect DC0_C0_H2 first." '"vm_alarm_act"' "emailed"
eml="$(lastmail)"; getpart html "$eml" > "$work/act.html"
if [ "$(nmail)" = $((n0 + 1)) ] && grep -q "P1 \[CRITICAL\] Host DC0_C0_H2 (DC0_C0 / DC0) - host is disconnected" "$work/act/fake-act-stdin.txt" \
   && grep -q "^\[DC0_C0_H0\]" "$work/act/fake-act-stdin.txt" && grep -q "DC0_C0_H1: cluster DC0_C0, datacenter DC0, connection connected" "$work/act/fake-act-stdin.txt" \
   && grep -q "BEGIN_ACT_ANALYSIS" "$work/act/fake-act-task.txt" && grep -q "You cannot run any commands" "$work/act/fake-act-task.txt" \
   && grep -q 'bgcolor="#15803d"[^>]*>92% high<' "$work/act.html" && grep -q 'bgcolor="#b45309"[^>]*>55% medium<' "$work/act.html" \
   && grep -q 'bgcolor="#b91c1c"[^>]*>30% low<' "$work/act.html" && grep -q "Likely causes and fixes" "$work/act.html" \
   && subject "$eml" | grep -qx "\[AAP\] VMware alarms ACT analysis: likely causes and fixes for 4 problems"; then
    echo "ok   -   ...ACT got the evidence on stdin and the JSON contract; the email colours the confidence"
else
    echo "FAIL -   ...ACT evidence / email"; head -c 800 "$work/act/fake-act-stdin.txt"; fails=$((fails + 1))
fi
run "ACT analysis 2 problems at a time (vm_alarm_act_batch): two questions, each with its own evidence, one report" ok vm_alarm_act_analysis.yml \
    -e "$actvars" -e vm_alarm_act_batch=2 -- "ACT analyzes the 4 problem(s), 2 at a time" "P1, P2: Reconnect DC0_C0_H2 first." \
       "P3, P4: Reconnect DC0_C0_H2 first." "92% high" "30% low" "ACT gave no answer for this one"
# the questions run at the same time (site_act_concurrency): each call's own evidence, from fake-act-stdin.d
if "$py" - "$work/act/fake-act-stdin.d" > "$work/batches.txt" <<'EOPY'
import os, re, sys
d = sys.argv[1]
seen = [set(re.findall(r"^(P\d+) ", open(os.path.join(d, f)).read(), re.M)) for f in sorted(os.listdir(d))] if os.path.isdir(d) else []
every = set().union(*seen) if seen else set()
print("questions: %s" % "; ".join(",".join(sorted(s)) for s in seen))
sys.exit(0 if len(seen) >= 2 and all(0 < len(s) <= 2 for s in seen) and sum(len(s) for s in seen) == len(every) else 1)
EOPY
then echo "ok   -   ...each question had only its own problems' evidence"
else echo "FAIL -   ...batch evidence: $(cat "$work/batches.txt")"; fails=$((fails + 1)); fi
echo '{"summary": "ROOT CAUSE: the host is disconnected. CONFIDENCE: high"}' > "$work/act/act.json"
run "ACT analysis: an answer without the JSON block is shown as text, the job stays green" ok vm_alarm_act_analysis.yml -e "$actvars" \
    -- "ACT's answer is below as text" "ROOT CAUSE: the host is disconnected."
run "ACT analysis as a dry run (Check): ACT not called, green" ok vm_alarm_act_analysis.yml --check -e "$actvars" \
    -- "A dry run (Check): ACT was not called. It would analyze the 4 item(s) below."
INV="$work/inv.yml" run "ACT analysis when the model's URL cannot be reached: says so, emails the problems, fails" fail vm_alarm_act_analysis.yml \
    -e "$mail" -e "$actvars" -e "site_act_url=http://127.0.0.1:$((port + 39))/v1/chat/completions" \
    -- "This AAP node cannot reach the model at http://127.0.0.1:$((port + 39))/v1/chat/completions" "or set a proxy" "emailed"
unset GENAI_KEY
n0="$(nmail)"
run "ACT analysis without an API key: says which credential, still emails the problems, fails" fail vm_alarm_act_analysis.yml -e "$mail" -e "$actvars" \
    -- "This job has no API key for provider genai" "ACT model key" "emailed"
[ "$(nmail)" = $((n0 + 1)) ] && subject "$(lastmail)" | grep -qx "\[AAP\] VMware alarms ACT analysis: ACT did not run - 4 problems not analyzed" \
    && echo "ok   -   ...the email says ACT did not run, and lists the problems" || { echo "FAIL -   ...no-key email"; fails=$((fails + 1)); }

# ---- capacity planning (vcsim's statistics are generated: the checks are about the report, not its numbers) ----
run "capacity planning: overall and per cluster, the disconnected host not counted, emailed" ok vm_capacity_report.yml -e "$mail" \
    -e report_email_xlsx=true \
    -- "vSphere capacity planning: " "Overall" "Clusters: CPU and memory" "Clusters: storage" "Datastores: runway" "Hosts per cluster" \
       "DISCONNECTED" "2 of 3" "Memory after host failure" "LocalDS_0" '"vm_capacity"' "emailed"
eml="$(lastmail)"
# 1.62.0: the workbook's runway sheets with the board's lines as Excel sparklines, each from its own row's points
"$py" - "$eml" <<'EOPY' && echo "ok   -   ...the workbook: the runway sheets with their trend columns, each line from its own row" \
    || { echo "FAIL -   ...the capacity workbook's trend lines"; fails=$((fails + 1)); }
import email, email.policy, io, re, sys, zipfile
m = email.message_from_binary_file(open(sys.argv[1], "rb"), policy=email.policy.default)
x = [p for p in m.iter_attachments() if (p.get_filename() or "").endswith(".xlsx")]
z = zipfile.ZipFile(io.BytesIO(x[0].get_content()))
names = re.findall(r'<sheet name="([^"]+)"', z.read("xl/workbook.xml").decode())
sheet = lambda n: z.read("xl/worksheets/sheet%d.xml" % (names.index(n) + 1)).decode()   # noqa: E731
heads = {"Runway- the first limit per clu": ["CPU trend", "Memory trend", "Storage trend"], "Runway- datastores": ["Trend"],
         "The numbers behind the lines": ["Trend"]}
n = 0
for name, want in heads.items():
    s = sheet(name)
    for h in want:
        assert "<t>%s</t>" % h in s, (name, h)
    for f, at in re.findall(r"<xm:f>[^!]+!([A-Z]+\d+:[A-Z]+\d+)</xm:f><xm:sqref>([A-Z]+\d+)</xm:sqref>", s):
        a, b = f.split(":")
        assert re.sub("[A-Z]", "", a) == re.sub("[A-Z]", "", b) == re.sub("[A-Z]", "", at), (name, f, at)
        n += 1
print("    %d trend lines in the capacity workbook" % n)
EOPY
subject "$eml" | grep -q "^\[AAP\] vSphere capacity planning: " && getpart html "$eml" | grep -q ">Math vs GenAI" && { echo "FAIL -   ...no GenAI section without vm_capacity_act"; fails=$((fails + 1)); } \
    || echo "ok   -   ...the email, without a GenAI section unless asked"
"$py" - "$work/act/act.json" <<'EOPY'
import json, sys
items = [{"id": "P%d" % i, "estimate": "in about %d months" % i, "estimate_days": 30 * i, "recommendation": "add a host",
          "reasoning": "memory grows", "confidence": 70} for i in range(1, 6)]
json.dump({"summary": "BEGIN_ACT_ANALYSIS\n" + json.dumps({"overall": "Plan one more host.", "items": items}) + "\nEND_ACT_ANALYSIS"},
          open(sys.argv[1], "w"))
EOPY
export GENAI_KEY=test-key FAKE_ACT_OUT="$work/act" FAKE_ACT_CONFIG="$work/act/act.json"
run "capacity planning with GenAI: the math and ACT's estimate side by side" ok vm_capacity_report.yml -e "$mail" -e "$actvars" \
    -e vm_capacity_act=true -- "Math vs GenAI: runway estimates side by side" "GenAI (ACT): what to do first" "Plan one more host." \
       "in about 1 months" "emailed"
grep -q "estimate_days" "$work/act/fake-act-task.txt" && grep -q "^P1 OVERALL" "$work/act/fake-act-stdin.txt" \
    && grep -q "cluster DC0_C0" "$work/act/fake-act-stdin.txt" && getpart html "$(lastmail)" | grep -q "Math vs GenAI" \
    && grep -q '"ACT_STREAM": "1"' "$work/act/fake-act-env.json" && grep -q '"GENAI_TIMEOUT": "600"' "$work/act/fake-act-env.json" \
    && grep -q '"GENAI_MODEL": "gemini-4-argon-withtools"' "$work/act/fake-act-env.json" \
    && grep -q '"ACT_TOOLS": "0"' "$work/act/fake-act-env.json" && grep -q '"ACT_JSON_MODE": "0"' "$work/act/fake-act-env.json" \
    && grep -q '"ACT_PREFILL": "0"' "$work/act/fake-act-env.json" \
    && echo "ok   -   ...ACT got the numbers and the days format, streams, 600 s per answer, gemini-4-argon-withtools, a plain answer asked; the email has both estimates" \
    || { echo "FAIL -   ...capacity ACT"; head -5 "$work/act/fake-act-stdin.txt"; fails=$((fails + 1)); }
"$py" - "$work/act/act.json" <<'EOPY'
import json, sys
items = [{"id": "P1", "recommendation": "Adjust: 12 vCPUs, it is a build server.", "reasoning": "peaks at 50%", "confidence": 65}]
json.dump({"summary": "BEGIN_ACT_ANALYSIS\n" + json.dumps({"overall": "Shrink the build VM first.", "items": items}) + "\nEND_ACT_ANALYSIS"},
          open(sys.argv[1], "w"))
EOPY
run "VM right-sizing with GenAI: ACT reviews the suggestion, the review in the email" ok vm_rightsizing_report.yml -e "$mail" -e "$actvars" \
    -e '{"vm_rightsize_act": true, "vm_rightsize_vms": ["DC0_H0_VM1"], "vm_rightsize_year": false}' -- "ACT: Shrink the build VM first." "emailed"
grep -q "^P1 VM DC0_H0_VM1" "$work/act/fake-act-stdin.txt" && grep -q "For each item (P1)" "$work/act/fake-act-task.txt" \
    && getpart html "$(lastmail)" | grep -q "review of each suggestion" && getpart html "$(lastmail)" | grep -q "Adjust: 12 vCPUs" \
    && echo "ok   -   ...ACT got the VM's numbers and the job's suggestion; the email has its review" \
    || { echo "FAIL -   ...right-sizing ACT"; head -3 "$work/act/fake-act-stdin.txt"; fails=$((fails + 1)); }
run "capacity planning with GenAI as a dry run (Check): ACT not called, the math still shown" ok vm_capacity_report.yml --check \
    -e "$actvars" -e vm_capacity_act=true -- "ACT did not run: A dry run (Check)" "Clusters: CPU and memory"
run "capacity planning for one cluster" ok vm_capacity_report.yml -e '{"vm_capacity_clusters": ["dc0_c0"]}' \
    -- "clusters dc0_c0" "Clusters: 1"
run "capacity planning: a cluster name that matches nothing is an error" fail vm_capacity_report.yml -e vm_capacity_clusters=nope \
    -- "No cluster matches nope"
unset GENAI_KEY FAKE_ACT_OUT FAKE_ACT_CONFIG

# ---- several vCenters, one report: a second simulator with the SAME inventory (same VM names, same
# moids) - nothing may be mixed up, above all the snapshot cleanup ------------------------------------
"$engine" run -d --name "$name2" -p "127.0.0.1:$port2:8989" "$image" -l 0.0.0.0:8989 -api-version 8.0 -pg 2 >/dev/null \
    || { echo "ABORT - could not start the second $image"; exit 1; }
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$port2") 2>/dev/null && break; sleep 0.2; done
vc2="127.0.0.1:$port2"
two="{\"vmware_vcenters\": [\"$vc2\"]}"
run "vCenter 1: a snapshot old-a on DC0_C0_RP0_VM1" ok vm_snapshot.yml -e vm_names=DC0_C0_RP0_VM1 -e vm_snapshot_name=old-a -- "Took snapshot"
# (a VM that never had a snapshot trips vmware.vmware.vm_snapshot on a fresh vcsim: take it with pyVmomi, as vcsim.py setup does)
VMWARE_PORT=$port2 "$py" - <<'EOPY' || { echo "ABORT - snapshot on the second vCenter"; exit 1; }
import os, time
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
vm = [v for v in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if v.name == "DC0_C0_RP0_VM1"][0]
t = vm.CreateSnapshot_Task(name="old-b", description="", memory=False, quiesce=False)
while t.info.state not in ("success", "error"):
    time.sleep(0.1)
assert t.info.state == "success", t.info.error
EOPY
echo "ok   - vCenter 2: a snapshot old-b on its own DC0_C0_RP0_VM1"
# 1.42.0: a protected VM that is only on the second vCenter matches when the job reads both
VMWARE_PORT=$port2 "$py" - <<'EOPY' || { echo "ABORT - rename on the second vCenter"; exit 1; }
import os, time
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
vm = [v for v in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if v.name == "DC0_C0_RP0_VM0"][0]
t = vm.Rename_Task("VC2ONLY01")
while t.info.state not in ("success", "error"):
    time.sleep(0.1)
assert t.info.state == "success", t.info.error
EOPY
run "a protected VM on the second vCenter only: not said when the job reads both" ok vm_reboot.yml --check -e vm_names=DC0_H0_VM1 -e "$two" \
    -e '{"vmware_protected_vms": ["VC2ONLY01"]}' -- "Would restart"
grep -qF "WARNING: Protected name matches no VM" "$work/out.txt" && { echo "FAIL -   ...said although vCenter 2 has it"; fails=$((fails + 1)); } || echo "ok   -   ...no warning"
run "...and said when the job reads vCenter 1 only" ok vm_reboot.yml --check -e vm_names=DC0_H0_VM1 \
    -e '{"vmware_protected_vms": ["VC2ONLY01"]}' -- "WARNING: Protected name matches no VM: VC2ONLY01 - check the spelling"
VMWARE_PORT=$port2 "$py" - <<'EOPY' || { echo "ABORT - rename back on the second vCenter"; exit 1; }
import os, time
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
vm = [v for v in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if v.name == "VC2ONLY01"][0]
t = vm.Rename_Task("DC0_C0_RP0_VM0")       # as it was, for the tests after
while t.info.state not in ("success", "error"):
    time.sleep(0.1)
assert t.info.state == "success", t.info.error
EOPY
m1="$(state DC0_C0_RP0_VM1 "v['moid']")"; m2="$(STATE_PORT=$port2 state DC0_C0_RP0_VM1 "v['moid']")"
id2="$(STATE_PORT=$port2 state DC0_C0_RP0_VM1 "[s['id'] for s in v['snapshots'] if s['name'] == 'old-b'][0]")"
id1="$(state DC0_C0_RP0_VM1 "[s['id'] for s in v['snapshots'] if s['name'] == 'old-a'][0]")"
[ "$m1" = "$m2" ] && echo "ok   -   ...the two VMs have the same ID ($m1): the case to get right" || echo "ok   -   ...(moids differ here: $m1 / $m2)"
run "snapshot old-b of vCenter 1's VM: vCenter 2's VM (same ID) has one of that name - taken all the same" ok vm_snapshot.yml \
    -e vm_names=DC0_C0_RP0_VM1 -e vm_snapshot_name=old-b -e "$two" -- 'Took snapshot \"old-b\" (no memory) of: DC0_C0_RP0_VM1'
run "  (old-b deleted again on vCenter 1)" ok vm_snapshot_delete.yml -e vm_names=DC0_C0_RP0_VM1 -e vm_snapshot_name=old-b -- "deleted old-b"
run "...a vCenter in vmware_vcenters that cannot be reached does not stop a snapshot (dry run)" ok vm_snapshot.yml --check \
    -e vm_names=DC0_C0_RP0_VM1 -e vm_snapshot_name=never -e '{"vmware_vcenters": ["127.0.0.1:1"]}' -- 'Would take snapshot \"never\"'
run "snapshot report of both vCenters: one report, each snapshot with its vCenter" ok vm_snapshot_report.yml -e _vm_now=$later -e "$two" \
    -- 'OLD DC0_C0_RP0_VM1 (127.0.0.1): \"old-a\"' 'OLD DC0_C0_RP0_VM1 ('"$vc2"'): \"old-b\"' "\"vcenter\": \"$vc2\""
approved2="{\"vm_snapshot_cleanup_candidates\": [{\"vm\": \"DC0_C0_RP0_VM1\", \"vcenter\": \"$vc2\", \"moid\": \"$m2\", \"id\": $id2, \"name\": \"old-b\"}],
           \"vm_snapshot_cleanup_candidates_workflow\": \"92\", \"awx_workflow_job_id\": 92}"
run "cleanup after the approval of vCenter 2's snapshot: deleted there, and only there" ok vm_snapshot_cleanup.yml -e _vm_now=$later -e "$two" \
    -e "$approved2" -- "deleted 1 snapshot(s)" 'DELETED DC0_C0_RP0_VM1 ('"$vc2"'): \"old-b\"'
check "  ...vCenter 1's VM (same ID) keeps old-a" DC0_C0_RP0_VM1 "','.join(s['name'] for s in v['snapshots'])" "keep-me,old-a"
got="$(STATE_PORT=$port2 state DC0_C0_RP0_VM1 "','.join(s['name'] for s in v['snapshots'])")"
[ -z "$got" ] && echo "ok   -   ...vCenter 2's old-b is gone" || { echo "FAIL -   ...vCenter 2 still has [$got]"; fails=$((fails + 1)); }
approved1="{\"vm_snapshot_cleanup_candidates\": [{\"vm\": \"DC0_C0_RP0_VM1\", \"moid\": \"$m1\", \"id\": $id1, \"name\": \"old-a\"}],
           \"vm_snapshot_cleanup_candidates_workflow\": \"93\", \"awx_workflow_job_id\": 93}"
run "an approval from an older report (no vCenter on it) means the credential's vCenter only" ok vm_snapshot_cleanup.yml --check -e _vm_now=$later \
    -e "$two" -e "$approved1" -- "would delete 1 snapshot(s)" 'WOULD DELETE DC0_C0_RP0_VM1 (127.0.0.1): \"old-a\"'
run "datastore report of both: each datastore with its vCenter" ok vm_datastore_report.yml -e "$two" -e "$mail" \
    -- "VMware datastore report: all 2 below 85% used" "LocalDS_0 (127.0.0.1 / DC0)" "LocalDS_0 ($vc2 / DC0)" "emailed"
getpart html "$(lastmail)" | grep -q "vCenters 127.0.0.1, $vc2" && echo "ok   -   ...the email names both vCenters" \
    || { echo "FAIL -   ...the email's vCenters"; fails=$((fails + 1)); }
run "the same vCenter under a second name is read once" ok vm_datastore_report.yml -e "{\"vmware_vcenters\": [\"localhost:$port\"]}" \
    -- "all 1 below 85% used" "the same vCenter as 127.0.0.1: read once"
run "alarms report of both vCenters" ok vm_alarm_report.yml -e "$two" -e vm_alarm_hours=0 -- "vCenters 127.0.0.1, $vc2"
run "version report of both vCenters: a line per vCenter, every host of each" ok vmware_version_report.yml -e "$two" \
    -- "VMware versions: 2 vCenters, " "127.0.0.1: vCenter " "$vc2: vCenter "
run "capacity planning of both: the same cluster name in each, never merged" ok vm_capacity_report.yml -e "$two" \
    -- "DC0_C0 (127.0.0.1 / DC0)" "DC0_C0 ($vc2 / DC0)" "vCenters 127.0.0.1, $vc2"
run "ESXi security settings (dry run) on both vCenters' hosts" ok esxi_security.yml --check -e "$two" \
    -e '{"esxi_security_ssh": "", "esxi_security_shell": "", "esxi_security_lockdown": "", "esxi_security_settings": {"Config.HostAgent.log.level": "info"}}' \
    -- "$vc2 / DC0"
run "a vCenter that cannot be reached: the others are reported, it is listed, the report completes green" ok vm_datastore_report.yml \
    -e "{\"vmware_vcenters\": [\"$vc2\", \"127.0.0.1:1\"]}" -e "$mail" \
    -- "NOT READ: Could not connect to vCenter 127.0.0.1:1" "all 2 below 85% used" "emailed"
subject "$(lastmail)" | grep -qx "\[AAP\] VMware datastore report: all 2 below 85% used - 1 vCenter not read" && getpart html "$(lastmail)" | grep -q ">vCenters not read <span" \
    && echo "ok   -   ...the email says so, in red on top" || { echo "FAIL -   ...unreachable vCenter email"; subject "$(lastmail)"; fails=$((fails + 1)); }
run "...vmware_vcenter_fail_unread: true makes the job fail at its end (for a workflow)" fail vm_datastore_report.yml \
    -e "{\"vmware_vcenters\": [\"127.0.0.1:1\"]}" -e vmware_vcenter_fail_unread=true \
    -- "NOT READ: Could not connect to vCenter 127.0.0.1:1" "Not read: Could not connect to vCenter 127.0.0.1:1"

# ---- deploy a VM from a ServiceNow ticket (a fake ServiceNow, tests/servicenow/snmock.py) -----------------
sn_port=$((port + 41))
SNMOCK_LOG="$work/sn.jsonl" "$py" "$repo/tests/servicenow/snmock.py" "$sn_port" >/dev/null 2>&1 &
sn_pid=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$sn_port") 2>/dev/null && break; sleep 0.1; done
make_deploy_template() {
    VMWARE_PORT=$1 "$py" - <<'EOPY' || { echo "ABORT - template"; exit 1; }
import os, time
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
vms = c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view
src = [v for v in vms if v.name == "DC0_C0_RP0_VM0"][0]
t = src.CloneVM_Task(folder=src.parent, name="rhel9-gold", spec=vim.vm.CloneSpec(location=vim.vm.RelocateSpec(), powerOn=False, template=True))
while t.info.state not in ("success", "error"):
    time.sleep(0.1)
assert t.info.state == "success", t.info.error
EOPY
}
make_deploy_template "$port"
newticket() {  # newticket DESCRIPTION [COMMENT] -> the incident number
    "$py" - "$sn_port" "$1" "${2:-}" <<'EOPY'
import base64, json, sys, urllib.request
body = {"short_description": "New VM", "description": sys.argv[2], "assignment_group": "Linux Operations"}
import os
if os.environ.get("NEWTICKET_NUMBER"):          # a site's own number prefix (INCN...)
    body["number"] = os.environ["NEWTICKET_NUMBER"]
if sys.argv[3]:
    body["comments"] = sys.argv[3]
r = urllib.request.Request("http://127.0.0.1:%s/api/now/table/incident" % sys.argv[1], data=json.dumps(body).encode(), method="POST",
                           headers={"Content-Type": "application/json", "Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode()})
print(json.load(urllib.request.urlopen(r))["result"]["number"])
EOPY
}
export SN_HOST="http://127.0.0.1:$sn_port" SN_USERNAME=api SN_PASSWORD=goodpw
rules='{"vm_deploy_templates": ["rhel9-*"], "vm_deploy_assignment_group": "Linux Operations", "vm_deploy_max_cpu": 8, "vm_deploy_wait_ip": 3, "vm_deploy_wait_customization": 60}'
inc="$(newticket $'Please build a server.\nvm_name: app01\ntemplate: rhel9-gold\ncpu: 2\nmemory_gb: 4\nName: Jane Doe' $'more power please\ncpu: 4\nmemory_gb: 8')"
n0=$(wc -l < "$work/sn.jsonl")
run "deploy from a ticket, dry run: the request with where each value came from, where it would go; nothing built or written" ok \
    vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$inc" -e "$rules" \
    -- "vm_name: app01   (from description)" "cpu: 4   (from comment" "ready to build in DC0_C0 - dry run"
[ "$(sed -n "$((n0 + 1)),\$p" "$work/sn.jsonl" | grep -c '"PATCH"')" = 0 ] && ! VMWARE_PORT=$port "$py" "$here/vcsim.py" state | grep -q '"app01"' \
    && echo "ok   -   ...no VM built, nothing written on the ticket" || { echo "FAIL -   ...the dry run built or wrote something"; fails=$((fails + 1)); }
run "deploy from a ticket: a template not allowed is refused, and the ticket says why" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$inc" -e "$rules" -e '{"vm_deploy_templates": ["win*"]}' -- "REFUSED: template 'rhel9-gold' is not in vm_deploy_templates"
tail -1 "$work/sn.jsonl" | "$py" -c '
import json, sys
n = json.loads(sys.stdin.read())["body"]["work_notes"].splitlines()
sys.exit(0 if n[0].startswith("[AAP] VM not deployed (") and n[1].startswith("- template ") and n[-1].startswith("To fix it:") else 1)' \
    && echo "ok   -   ...the work note says why: a header, one problem per line, what to do" || { echo "FAIL -   ...refusal note"; fails=$((fails + 1)); }
incd="$(newticket $'vm_name: app94\ntemplate: rhel9-gold\ndisks_gb: 120, 30, 40')"
run "three disks: disk 1 grown, two new disks added in one change (each its own device key)" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incd" -e "$rules" -- "app94 deployed" "2 disk(s) added (thin): 30, 40 GB"
VMWARE_PORT=$port "$py" - <<'EOPY' && echo "ok   -   ...app94 has disks 120 + 30 + 40 GB" || { echo "FAIL -   ...three disks"; fails=$((fails + 1)); }
import os, sys
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
v = [x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if x.name == "app94"][0]
disks = sorted((d.unitNumber, d.capacityInKB // 1048576) for d in v.config.hardware.device if isinstance(d, vim.vm.device.VirtualDisk))
print(disks)
sys.exit(0 if [gb for _, gb in disks] == [120, 30, 40] else 1)
EOPY
incc="$(newticket $'vm_name: app91\ntemplate: rhel9-gold\ncluster: 127.0.0.1')"
run "a cluster that is the vCenter's name: refused, saying so and naming the clusters there" fail vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$incc" -e "$rules" \
    -- "no cluster named 127.0.0.1 in datacenter DC0: 127.0.0.1 is a vCenter, not a cluster - the clusters there: DC0_C0" "(from ...)"
incc="$(newticket $'vm_name: app92\ntemplate: rhel9-gold\ncluster: dc0_c0')"
run "a cluster written in other case: found, with a note" ok vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$incc" -e "$rules" \
    -- "cluster dc0_c0 is written 'DC0_C0' in vCenter" "ready to build in DC0_C0 - dry run"
# vm_deploy_template_folders (0.73.0): templates only from the staging folder - rhel9-gold is in the VM folder itself
run "templates only from Staging (vm_deploy_template_folders): rhel9-gold is not there - refused, nothing built" fail \
    vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$incc" -e "$rules" -e '{"vm_deploy_template_folders": ["Staging"]}' \
    -- "template rhel9-gold is not in vm_deploy_template_folders (Staging) - only there: 127.0.0.1 / /DC0/vm"
stagetpl() {  # stagetpl add|remove - a copy of rhel9-gold in a folder Staging, and an empty folder Other
    VMWARE_PORT=$port "$py" - "$1" <<'EOPY'
import os, sys, time
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
dc = [d for d in c.rootFolder.childEntity if d.name == "DC0"][0]
def wait(t):
    while t.info.state not in ("success", "error"):
        time.sleep(0.1)
    assert t.info.state == "success", t.info.error
st = [f for f in dc.vmFolder.childEntity if isinstance(f, vim.Folder) and f.name in ("Staging", "Other")]
if sys.argv[1] == "add":
    dc.vmFolder.CreateFolder("Other")
    f = dc.vmFolder.CreateFolder("Staging")
    src = [v for v in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if v.name == "DC0_C0_RP0_VM0"][0]
    wait(src.CloneVM_Task(folder=f, name="rhel9-gold", spec=vim.vm.CloneSpec(location=vim.vm.RelocateSpec(), powerOn=False, template=True)))
else:
    pool = [v for v in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if v.name == "DC0_C0_RP0_VM0"][0]
    for f in st:
        for v in f.childEntity:
            if v.config.template:   # vcsim keeps a destroyed template in its views (ManagedObjectNotFound later): a VM first
                v.MarkAsVirtualMachine(pool=pool.resourcePool, host=pool.runtime.host)
            wait(v.Destroy_Task())
        wait(f.Destroy_Task())
EOPY
}
stagetpl add || { echo "ABORT - the staging template"; exit 1; }
run "...a copy in Staging: that one is used, the other said - and with vm_deploy_folders [Staging] the VM goes in the template's folder" ok \
    vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$incc" -e "$rules" \
    -e '{"vm_deploy_template_folders": ["Staging"], "vm_deploy_folders": ["Staging"]}' \
    -- "template rhel9-gold also in 127.0.0.1 / /DC0/vm: not used (not in vm_deploy_template_folders)" "folder /DC0/vm/Staging" \
       "ready to build in DC0_C0 - dry run"
run "...the same, the ticket asking for another folder: refused (vm_deploy_folders)" fail vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$(newticket $'vm_name: app88\ntemplate: rhel9-gold\nfolder: Other')" -e "$rules" \
    -e '{"vm_deploy_template_folders": ["Staging"], "vm_deploy_folders": ["Staging"]}' -- "Not deployed: folder 'Other' is not in vm_deploy_folders (Staging)"
run "...without vm_deploy_template_folders: two templates of that name - refused, as before" fail vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$incc" -e "$rules" -- "template rhel9-gold is in 127.0.0.1 / DC0, 127.0.0.1 / DC0"
stagetpl remove || { echo "ABORT - removing the staging template"; exit 1; }
run "deploy from a ticket: built - 4 vCPU and 8 GB (the comment wins), host name by customization, the result on the ticket" ok \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$inc" -e "$rules" -e "$mail" \
    -- "VM deploy $inc: app01 deployed, no IP yet" "Customization" "succeeded" "no IPv4 address within 3 s" "emailed"
VMWARE_PORT=$port "$py" - <<'EOPY' && echo "ok   -   ...app01 exists: 4 vCPU, 8192 MB, notes name the ticket, guest host name app01" || { echo "FAIL -   ...the VM"; fails=$((fails + 1)); }
import os, sys
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
v = [x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if x.name == "app01"][0]
ok = v.config.hardware.numCPU == 4 and v.config.hardware.memoryMB == 8192 and "INC" in (v.config.annotation or "") and v.guest.hostName == "app01"
print(v.config.hardware.numCPU, v.config.hardware.memoryMB, v.config.annotation, v.guest.hostName)
sys.exit(0 if ok else 1)
EOPY
"$py" - "$work/sn.jsonl" <<'EOPY' && echo "ok   -   ...the ticket got 'Deploying' (with the request) before the build, then 'deployed'" || { echo "FAIL -   ...ticket notes"; fails=$((fails + 1)); }
import json, sys
notes = [json.loads(l)["body"].get("work_notes", "") for l in open(sys.argv[1]) if '"PATCH"' in l]
i = [k for k, n in enumerate(notes) if n.startswith("[AAP] Deploying this VM")]
j = [k for k, n in enumerate(notes) if n.startswith("[AAP] VM app01 deployed")]
sys.exit(0 if i and j and i[-1] < j[-1] and "cpu: 4" in notes[i[-1]] and "Customization: succeeded" in notes[j[-1]]
         and "\nIP address: " in notes[j[-1]] else 1)
EOPY
run "deploy from the same ticket again: the VM it built is left as it is (its note and the VM's notes say so)" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$inc" -e "$rules" -- "VM deploy $inc: app01 deployed" "NOTE: built by an earlier run for this ticket"
tail -1 "$work/sn.jsonl" | grep -q 'Built by an earlier run for this ticket: left as it is' && echo "ok   -   ...noted on the ticket" \
    || { echo "FAIL -   ...left-as-it-is note"; fails=$((fails + 1)); }
incd="$(newticket $'vm_name: app01\ntemplate: rhel9-gold')"
run "another ticket for the same name: the name exists - refused, nothing built, the ticket says so" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incd" -e "$rules" -- "a VM named app01 already exists in vCenter 127.0.0.1"
tail -1 "$work/sn.jsonl" | grep -q 'NOT deployed' && echo "ok   -   ...noted on the ticket" || { echo "FAIL -   ...duplicate note"; fails=$((fails + 1)); }
inc2="$(newticket $'vm_name: app02\ntemplate: rhel9-gold')"
"$py" - "$sn_port" "$inc2" <<'EOPY'
import base64, json, sys, urllib.request
h = {"Content-Type": "application/json", "Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode()}
u = "http://127.0.0.1:%s/api/now/table/incident" % sys.argv[1]
sid = json.load(urllib.request.urlopen(urllib.request.Request(u + "?sysparm_query=number=" + sys.argv[2], headers=h)))["result"][0]["sys_id"]
urllib.request.urlopen(urllib.request.Request(u + "/" + sid, data=b'{"state": "7"}', method="PATCH", headers=h))
EOPY
run "deploy from a closed ticket: refused" fail vm_deploy_from_ticket.yml -e vm_deploy_ticket="$inc2" -e "$rules" -- "the ticket is closed"
# ---- a task whose change holds the request (vm_deploy_parent_*); only the task is closed (vm_deploy_done_fields_by_table)
newrec() {  # newrec TABLE JSON-BODY -> the new record's number
    "$py" - "$sn_port" "$1" "$2" <<'EOPY'
import base64, json, sys, urllib.request
r = urllib.request.Request("http://127.0.0.1:%s/api/now/table/%s" % (sys.argv[1], sys.argv[2]), data=sys.argv[3].encode(), method="POST",
                           headers={"Content-Type": "application/json", "Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode()})
print(json.load(urllib.request.urlopen(r))["result"]["number"])
EOPY
}
chg="$(newrec change_request '{"short_description": "Build chgapp01", "description": "Approved.\nvm_name: chgapp01\ntemplate: rhel9-gold\ncpu: 2\nmemory_gb: 4", "state": "-1", "approval": "approved", "assignment_group": "Change Board"}')"
sct="$(newrec sc_task "{\"short_description\": \"VM request for $chg\", \"description\": \"memory_gb: 8\", \"parent\": \"$chg\", \"assignment_group\": \"Linux Operations\"}")"
close='{"vm_deploy_done_fields_by_table": {"sc_task": {"state": "3", "close_notes": "VM deployed by AAP"}}}'
run "a task whose change holds the request, dry run: the change's lines under the task's own" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$sct" -e "$rules" -e "$close" \
    -- "Parent: parent $chg (change_request, field parent) - read: description" "vm_name: chgapp01   (from parent $chg description)" \
       "cpu: 2   (from parent $chg description)" "memory_gb: 8   (from description)" "ready to build in DC0_C0 - dry run"
n1=$(wc -l < "$work/sn.jsonl")
run "the task built: closed by vm_deploy_done_fields_by_table" ok vm_deploy_from_ticket.yml -e vm_deploy_ticket="$sct" -e "$rules" -e "$close" \
    -- "VM deploy $sct: chgapp01 deployed" "Ticket closed: close_notes = VM deployed by AAP, state = 3"
"$py" - "$work/sn.jsonl" "$n1" "$sn_port" "$sct" "$chg" <<'EOPY' && echo "ok   -   ...only the task was written and closed (state 3); the change has no note and is still in Implement" || { echo "FAIL -   ...the task / change after the build"; fails=$((fails + 1)); }
import base64, json, sys, urllib.request
lines = [json.loads(l) for l in open(sys.argv[1]).readlines()[int(sys.argv[2]):]]
writes = [l for l in lines if l["method"] in ("PATCH", "POST")]
h = {"Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode()}
get = lambda t, n: json.load(urllib.request.urlopen(urllib.request.Request(
    "http://127.0.0.1:%s/api/now/table/%s?sysparm_query=number=%s" % (sys.argv[3], t, n), headers=h)))["result"][0]
task, change = get("sc_task", sys.argv[4]), get("change_request", sys.argv[5])
ok = (writes and all(l["path"].startswith("/api/now/table/sc_task/") for l in writes)
      and [l["body"] for l in writes if "state" in l["body"]] == [{"state": "3", "close_notes": "VM deployed by AAP"}]
      and "deployed" in [l["body"].get("work_notes", "") for l in writes if "work_notes" in l["body"]][-1]
      and task["state"] == "3" and change["state"] == "-1" and not change.get("work_notes_list"))
print(task["state"], change["state"], [l["path"] for l in writes])
sys.exit(0 if ok else 1)
EOPY
run "the same task again: closed now - refused" fail vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$sct" -e "$rules" -- "the ticket is closed"
sct2="$(newrec sc_task '{"short_description": "VM request [mock:keep-state]", "description": "vm_name: chgapp02\ntemplate: rhel9-gold", "assignment_group": "Linux Operations"}')"
run "a business rule keeps the task open: VM built, job green, it says the ticket is NOT closed - and so does the ticket" ok \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$sct2" -e "$rules" -e "$close" \
    -- "Parent: no parent ticket (looked at the fields change_request, parent)" \
       "WARNING: the ticket was NOT closed: ServiceNow answered OK but kept state = '1' (sent '3')"
tail -1 "$work/sn.jsonl" | grep -q 'this ticket could not be closed' && echo "ok   -   ...a work note says to close it by hand" || { echo "FAIL -   ...not-closed note"; fails=$((fails + 1)); }
chg2="$(newrec change_request '{"short_description": "Old change", "description": "vm_name: chgapp03\ntemplate: rhel9-gold", "state": "3"}')"
sct3="$(newrec sc_task "{\"short_description\": \"VM request\", \"parent\": \"$chg2\", \"assignment_group\": \"Linux Operations\"}")"
run "a task whose change is closed: refused, nothing built" fail vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$sct3" -e "$rules" \
    -- "the parent ticket $chg2 is closed"
sct4="$(newrec sc_task "{\"short_description\": \"VM request\", \"description\": \"vm_name: chgapp04\ntemplate: rhel9-gold\", \"parent\": \"$inc\", \"assignment_group\": \"Linux Operations\"}")"
run "a parent that is not a change (an incident): not read" ok vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$sct4" -e "$rules" \
    -- "Parent: parent $inc (incident, field parent): not read - only a parent in change_request (vm_deploy_parent_tables)" "vm_name: chgapp04   (from description)"
# ---- the change wins over its task's description (vm_deploy_parent_wins); the notes on both (vm_deploy_notes_also)
both='{"vm_deploy_parent_wins": true, "vm_deploy_notes_also": ["parent", "tasks"], "vm_deploy_notes_tasks_query": "short_descriptionLIKEto deploy",
       "vm_deploy_done_fields_by_table": {"change_task": {"state": "3", "close_notes": "VM deployed by AAP"}}}'
chg7="$(newrec change_request '{"short_description": "Staging servers", "description": "vm_name: cwapp01\ntemplate: rhel9-gold\ncpu: 2\nmemory_gb: 4", "state": "-1", "approval": "approved", "assignment_group": "Linux Operations"}')"
ct7="$(newrec change_task "{\"short_description\": \"Task to deploy a staging VM\", \"description\": \"vm_name: wrong01\ncpu: 1\", \"change_request\": \"$chg7\", \"assignment_group\": \"Linux Operations\"}")"
run "vm_deploy_parent_wins: the change's lines over its task's description (dry run); the notes would go on both" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$ct7" -e "$rules" -e "$both" \
    -- "vm_name: cwapp01   (from parent $chg7 description)" "cpu: 2   (from parent $chg7 description)" "Notes on $ct7 and $chg7. $ct7 is closed when every VM is built."
n1=$(wc -l < "$work/sn.jsonl")
run "built from the task: every note on the task and on its change, only the task closed" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$ct7" -e "$rules" -e "$both" -- "VM deploy $ct7: cwapp01 deployed"
"$py" - "$work/sn.jsonl" "$n1" "$sn_port" "$ct7" "$chg7" <<'EOPY' && echo "ok   -   ...the change has the Deploying and the deployed notes, no state change; the task is closed" || { echo "FAIL -   ...notes on the change"; fails=$((fails + 1)); }
import base64, json, sys, urllib.request
lines = [json.loads(l) for l in open(sys.argv[1]).readlines()[int(sys.argv[2]):]]
h = {"Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode()}
get = lambda t, n: json.load(urllib.request.urlopen(urllib.request.Request(
    "http://127.0.0.1:%s/api/now/table/%s?sysparm_query=number=%s" % (sys.argv[3], t, n), headers=h)))["result"][0]
task, change = get("change_task", sys.argv[4]), get("change_request", sys.argv[5])
on_chg = [l["body"] for l in lines if l["method"] == "PATCH" and l["path"].startswith("/api/now/table/change_request/" + change["sys_id"])]
notes = [b.get("work_notes", "") for b in on_chg]
ok = (on_chg and all(set(b) <= {"work_notes", "comments"} for b in on_chg)
      and any(n.startswith("[AAP] Deploying this VM") for n in notes) and any(n.startswith("[AAP] VM cwapp01 deployed") for n in notes)
      and task["state"] == "3" and change["state"] == "-1")
print(task["state"], change["state"], [n.splitlines()[0] for n in notes])
sys.exit(0 if ok else 1)
EOPY
chg8="$(newrec change_request '{"short_description": "Staging server two", "description": "vm_name: cwapp02\ntemplate: rhel9-gold\ncpu: 2\nmemory_gb: 4", "state": "-1", "approval": "approved", "assignment_group": "Linux Operations"}')"
ct8="$(newrec change_task "{\"short_description\": \"Task to deploy a staging VM\", \"change_request\": \"$chg8\", \"assignment_group\": \"Linux Operations\"}")"
ct8b="$(newrec change_task "{\"short_description\": \"Open the firewall\", \"change_request\": \"$chg8\", \"assignment_group\": \"Linux Operations\"}")"
n1=$(wc -l < "$work/sn.jsonl")
run "launched with the change (a web front end): its deploy task gets every note too, not closed" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$chg8" -e "$rules" -e "$both" -- "Notes on $chg8 and $ct8. $chg8 is never closed (no close values for change_request); its tasks found are left open (vm_deploy_close_tasks: false)." "VM deploy $chg8: cwapp02 deployed"
"$py" - "$work/sn.jsonl" "$n1" "$sn_port" "$ct8" "$ct8b" <<'EOPY' && echo "ok   -   ...the deploy task has the notes; the other task none; neither closed" || { echo "FAIL -   ...notes on the change's task"; fails=$((fails + 1)); }
import base64, json, sys, urllib.request
lines = [json.loads(l) for l in open(sys.argv[1]).readlines()[int(sys.argv[2]):]]
h = {"Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode()}
get = lambda t, n: json.load(urllib.request.urlopen(urllib.request.Request(
    "http://127.0.0.1:%s/api/now/table/%s?sysparm_query=number=%s" % (sys.argv[3], t, n), headers=h)))["result"][0]
vi, other = get("change_task", sys.argv[4]), get("change_task", sys.argv[5])
on = lambda r: [l["body"] for l in lines if l["method"] == "PATCH" and l["path"].startswith("/api/now/table/change_task/" + r["sys_id"])]
notes = [b.get("work_notes", "") for b in on(vi)]
ok = (any(n.startswith("[AAP] VM cwapp02 deployed") for n in notes) and all(set(b) <= {"work_notes", "comments"} for b in on(vi))
      and not on(other) and vi["state"] == "1" and other["state"] == "1")
print(vi["state"], [n.splitlines()[0] for n in notes], len(on(other)))
sys.exit(0 if ok else 1)
EOPY
chg10="$(newrec change_request '{"short_description": "Staging server three", "description": "vm_name: cwapp04\ntemplate: rhel9-gold\ncpu: 2\nmemory_gb: 4", "state": "-1", "approval": "approved", "assignment_group": "Linux Operations"}')"
ct10="$(newrec change_task "{\"short_description\": \"Task to deploy a staging VM\", \"change_request\": \"$chg10\", \"assignment_group\": \"Linux Operations\"}")"
ct10b="$(newrec change_task "{\"short_description\": \"Open the firewall\", \"change_request\": \"$chg10\", \"assignment_group\": \"Linux Operations\"}")"
run "vm_deploy_close_tasks: launched with the change, its deploy task closed the way a change task is - not the change" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$chg10" -e "$rules" -e "$both" -e vm_deploy_close_tasks=true \
    -- "VM deploy $chg10: cwapp04 deployed" "Task $ct10 closed: close_notes = VM deployed by AAP, state = 3"
"$py" - "$sn_port" "$ct10" "$ct10b" "$chg10" <<'EOPY' && echo "ok   -   ...the deploy task closed (3), the other task and the change still open" || { echo "FAIL -   ...closing the change's task"; fails=$((fails + 1)); }
import base64, json, sys, urllib.request
h = {"Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode()}
get = lambda t, n: json.load(urllib.request.urlopen(urllib.request.Request(
    "http://127.0.0.1:%s/api/now/table/%s?sysparm_query=number=%s" % (sys.argv[1], t, n), headers=h)))["result"][0]
vi, other, change = get("change_task", sys.argv[2]), get("change_task", sys.argv[3]), get("change_request", sys.argv[4])
print(vi["state"], other["state"], change["state"])
sys.exit(0 if (vi["state"], other["state"], change["state"]) == ("3", "1", "-1") else 1)
EOPY
chg9="$(newrec change_request '{"short_description": "No task", "description": "vm_name: cwapp03\ntemplate: rhel9-gold", "state": "-1", "approval": "approved", "assignment_group": "Linux Operations"}')"
run "launched with a change that has no deploy task: the notes on the change only, and it says so" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$chg9" -e "$rules" -e "$both" -- "No open task of $chg9 matches group Linux Operations and short_descriptionLIKEto deploy: the notes are on the change only."
# ---- launched with a change of another group (vm_deploy_assignment_group_by_table): any group on the change;
# its task of vm_deploy_assignment_group gets every note and is closed, another group's task is left alone
anyg='{"vm_deploy_notes_also": ["parent", "tasks"], "vm_deploy_close_tasks": true,
       "vm_deploy_done_fields_by_table": {"change_task": {"state": "3", "close_notes": "VM deployed by AAP"}}}'
chg11="$(newrec change_request '{"short_description": "Staging server five", "description": "vm_name: cwapp05\ntemplate: rhel9-gold\ncpu: 2\nmemory_gb: 4", "state": "-1", "approval": "approved", "assignment_group": "Change Board"}')"
ct11="$(newrec change_task "{\"short_description\": \"Deploy the VM\", \"change_request\": \"$chg11\", \"assignment_group\": \"Linux Operations\"}")"
ct11b="$(newrec change_task "{\"short_description\": \"Deploy the VM\", \"change_request\": \"$chg11\", \"assignment_group\": \"Change Board\"}")"
run "launched with a change of another group: refused, the setting named (dry run)" fail vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$chg11" -e "$rules" -e "$anyg" \
    -- "the ticket is assigned to 'Change Board', not to 'Linux Operations' (vm_deploy_assignment_group)"
run "...vm_deploy_assignment_group_by_table {change: ''}: a change of any group (dry run); the notes would go on its task of the group" ok \
    vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$chg11" -e "$rules" -e "$anyg" -e '{"vm_deploy_assignment_group_by_table": {"change": ""}}' \
    -- "Notes on $chg11 and $ct11. $chg11 is never closed (no close values for change_request); its tasks found are closed too (vm_deploy_close_tasks)." "vm_name: cwapp05   (from description)"
n1=$(wc -l < "$work/sn.jsonl")
run "...built: every note on the change and on its task of the group, that task closed" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$chg11" -e "$rules" -e "$anyg" -e '{"vm_deploy_assignment_group_by_table": {"change_request": ""}}' \
    -- "VM deploy $chg11: cwapp05 deployed" "Task $ct11 closed: close_notes = VM deployed by AAP, state = 3"
"$py" - "$work/sn.jsonl" "$n1" "$sn_port" "$chg11" "$ct11" "$ct11b" <<'EOPY' && echo "ok   -   ...the change: the notes, still open; its task of the group: the notes, closed (3); the other group's task: nothing" || { echo "FAIL -   ...a change of any group"; fails=$((fails + 1)); }
import base64, json, sys, urllib.request
lines = [json.loads(l) for l in open(sys.argv[1]).readlines()[int(sys.argv[2]):]]
h = {"Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode()}
get = lambda t, n: json.load(urllib.request.urlopen(urllib.request.Request(
    "http://127.0.0.1:%s/api/now/table/%s?sysparm_query=number=%s" % (sys.argv[3], t, n), headers=h)))["result"][0]
change, task, other = get("change_request", sys.argv[4]), get("change_task", sys.argv[5]), get("change_task", sys.argv[6])
on = lambda t, r: [l["body"] for l in lines if l["method"] == "PATCH" and l["path"].startswith("/api/now/table/%s/%s" % (t, r["sys_id"]))]
first = lambda t, r: [b.get("work_notes", "").splitlines()[0] for b in on(t, r) if b.get("work_notes")]
ok = (all(set(b) <= {"work_notes", "comments"} for b in on("change_request", change))
      and "[AAP] Deploying this VM (AAP job 4711 by operator1):" in first("change_request", change)
      and "[AAP] VM cwapp05 deployed (AAP job 4711 by operator1)." in first("change_request", change)
      and "[AAP] VM cwapp05 deployed (AAP job 4711 by operator1)." in first("change_task", task)
      and not on("change_task", other) and (change["state"], task["state"], other["state"]) == ("-1", "3", "1"))
print(change["state"], task["state"], other["state"], first("change_request", change), first("change_task", task), len(on("change_task", other)))
sys.exit(0 if ok else 1)
EOPY
run "...a change task of another group is still refused: the setting is for changes only (dry run)" fail vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$ct11b" -e "$rules" -e "$anyg" -e '{"vm_deploy_assignment_group_by_table": {"change_request": ""}}' \
    -- "the ticket is assigned to 'Change Board', not to 'Linux Operations' (vm_deploy_assignment_group)"
# ---- the standard setup (docs/VM_DEPLOY_GUIDE.md): launched with the change of any group, its task found by its
# words alone (no vm_deploy_assignment_group), the notes on both; the task left open - or closed with the one switch
std='{"vm_deploy_templates": ["rhel9-*"], "vm_deploy_assignment_group": "", "vm_deploy_wait_ip": 3, "vm_deploy_wait_customization": 60,
      "vm_deploy_notes_also": ["parent", "tasks"], "vm_deploy_notes_tasks_query": "short_descriptionLIKEwill deploy the VM",
      "vm_deploy_done_fields_by_table": {"change_task": {"state": "3", "close_code": "successful", "close_notes": "VM deployed by AAP"}}}'
chg13="$(newrec change_request '{"short_description": "Two staging servers", "description": "vm_name: cwapp13\ntemplate: rhel9-gold\ncpu: 2\nmemory_gb: 4", "state": "-1", "approval": "approved", "assignment_group": "Change Board"}')"
ct13="$(newrec change_task "{\"short_description\": \"The server team will deploy the VM\", \"change_request\": \"$chg13\", \"assignment_group\": \"Linux Operations\"}")"
ct13b="$(newrec change_task "{\"short_description\": \"Open the firewall\", \"change_request\": \"$chg13\", \"assignment_group\": \"Linux Operations\"}")"
run "the standard setup: a change of any group, its task found by its words; the change never closed, the task left open" ok \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$chg13" -e "$std" \
    -- "Notes on $chg13 and $ct13. $chg13 is never closed (no close values for change_request); its tasks found are left open (vm_deploy_close_tasks: false)." \
       "VM deploy $chg13: cwapp13 deployed"
chg14="$(newrec change_request '{"short_description": "One more staging server", "description": "vm_name: cwapp14\ntemplate: rhel9-gold\ncpu: 2\nmemory_gb: 4", "state": "-1", "approval": "approved", "assignment_group": "Change Board"}')"
ct14="$(newrec change_task "{\"short_description\": \"The server team will deploy the VM\", \"change_request\": \"$chg14\", \"assignment_group\": \"Linux Operations\"}")"
run "...vm_deploy_close_tasks: true - the same, and the task closed when the VM is built" ok \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$chg14" -e "$std" -e vm_deploy_close_tasks=true \
    -- "its tasks found are closed too (vm_deploy_close_tasks)." "Task $ct14 closed:"
"$py" - "$sn_port" "$chg13" "$ct13" "$ct13b" "$chg14" "$ct14" <<'EOPY' && echo "ok   -   ...the changes still open; the first task open with the notes, the other task untouched; the second task closed" || { echo "FAIL -   ...the standard setup"; fails=$((fails + 1)); }
import base64, json, sys, urllib.request
h = {"Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode()}
get = lambda t, n: json.load(urllib.request.urlopen(urllib.request.Request(
    "http://127.0.0.1:%s/api/now/table/%s?sysparm_query=number=%s&sysparm_display_value=false" % (sys.argv[1], t, n), headers=h)))["result"][0]
c13, t13, o13, c14, t14 = (get("change_request", sys.argv[2]), get("change_task", sys.argv[3]), get("change_task", sys.argv[4]),
                           get("change_request", sys.argv[5]), get("change_task", sys.argv[6]))
states = (c13["state"], t13["state"], o13["state"], c14["state"], t14["state"])
print(states, t14.get("close_code"))
sys.exit(0 if states == ("-1", "1", "1", "-1", "3") and t14.get("close_code") == "successful" else 1)
EOPY
# ---- a change task: built only while its change is approved and in Implement (vm_deploy_ready_by_table),
# the change's plain words read under the task's own, the task closed 'successful with issues' when something did not finish
setrec() {  # setrec TABLE NUMBER JSON-BODY
    "$py" - "$sn_port" "$1" "$2" "$3" <<'EOPY'
import base64, json, sys, urllib.request
h = {"Content-Type": "application/json", "Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode()}
u = "http://127.0.0.1:%s/api/now/table/%s" % (sys.argv[1], sys.argv[2])
sid = json.load(urllib.request.urlopen(urllib.request.Request(u + "?sysparm_query=number=" + sys.argv[3], headers=h)))["result"][0]["sys_id"]
urllib.request.urlopen(urllib.request.Request(u + "/" + sid, data=sys.argv[4].encode(), method="PATCH", headers=h))
EOPY
}
ctw='{"vm_deploy_plain_words": true, "vm_deploy_templates": ["rhel9-gold"],
      "vm_deploy_done_fields_by_table": {"change_task": {"state": "3", "close_code": "successful", "close_notes": "VMs deployed by AAP"}},
      "vm_deploy_done_fields_issues_by_table": {"change_task": {"close_code": "successful_issues"}}}'
chg6="$(newrec change_request '{"short_description": "New servers", "description": "I need 2 vms created named ctapp01 and ctapp02\nboth servers need:\nRHEL 9\n2 cpus\n4gb of memory", "state": "-4", "approval": "requested"}')"
ct6="$(newrec change_task "{\"short_description\": \"Platform team to deploy VM with access, (CPU, Storage, Memory, OS image details and location) for the service owner to install\", \"change_request\": \"$chg6\", \"assignment_group\": \"Linux Operations\"}")"
run "a change task whose change is not approved, in Assess: refused, nothing built - the task says why" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$ct6" -e "$rules" -e "$ctw" \
    -- "the change $chg6 (this ticket's parent) is not ready to build: approval is 'Requested', not Approved; state is 'Assess', not Implement"
tail -1 "$work/sn.jsonl" | grep -q "run the job again once it is" && echo "ok   -   ...noted on the change task" || { echo "FAIL -   ...not-ready note"; fails=$((fails + 1)); }
setrec change_request "$chg6" '{"approval": "approved", "state": "-1"}'
run "...approved, in Implement: the propose step reads the change's plain words - two VMs, checked, nothing built" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$ct6" -e "$rules" -e "$ctw" -e vm_deploy_phase=propose \
    -- "vm_name: ctapp01, ctapp02   (from the words 'named ctapp01 and ctapp02' in the parent $chg6 description)" \
       "template: rhel9-gold   (from the words 'rhel 9' in the parent $chg6 description)" "waiting for the approval"
setrec change_request "$chg6" '{"state": "-4"}'
run "...sent back to Assess while the approval waited: the build step refuses" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$ct6" -e "$rules" -e "$ctw" -e vm_deploy_phase=build -- "state is 'Assess', not Implement"
VMWARE_PORT=$port "$py" "$here/vcsim.py" state | grep -q '"ctapp01"' && { echo "FAIL -   ...built while the change was not ready"; fails=$((fails + 1)); } \
    || echo "ok   -   ...no VM built"
setrec change_request "$chg6" '{"state": "-1"}'
n3=$(wc -l < "$work/sn.jsonl")
run "...in Implement again: both built; the task closed 'successful with issues' (no IP in time); the change untouched" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$ct6" -e "$rules" -e "$ctw" -e vm_deploy_phase=build \
    -- "2 VMs (ctapp01, ctapp02) deployed" "Ticket closed: close_code = successful_issues, close_notes = VMs deployed by AAP, state = 3"
"$py" - "$work/sn.jsonl" "$n3" <<'EOPY' && echo "ok   -   ...only the change task was written" || { echo "FAIL -   ...wrote to the change"; fails=$((fails + 1)); }
import json, sys
writes = [json.loads(l) for l in open(sys.argv[1]).readlines()[int(sys.argv[2]):]]
writes = [l for l in writes if l["method"] in ("PATCH", "POST")]
sys.exit(0 if writes and all(l["path"].startswith("/api/now/table/change_task/") for l in writes) else 1)
EOPY
chg7="$(newrec change_request '{"short_description": "VM request", "description": "vm_name: chgapp07\ntemplate: rhel9-gold", "state": "-1", "approval": "requested", "assignment_group": "Linux Operations"}')"
run "a change as the ticket itself, not approved: refused (dry run)" fail vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$chg7" -e "$rules" \
    -- "this ticket ($chg7) is not ready to build: approval is 'Requested', not Approved"
run "...vm_deploy_ready_by_table: {} - no such check (dry run)" ok vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$chg7" -e "$rules" \
    -e '{"vm_deploy_ready_by_table": {}}' -- "chgapp07 ready to build in DC0_C0 - dry run"
# the table named as people say it: "change" is no ServiceNow table (HTTP 400 "Invalid table change" before);
# a site's own prefix (CHGN...) goes to vm_deploy_ticket_table, a known one (CTASK...) keeps its table
chgn="$(newrec change_request '{"number": "CHGN0007001", "short_description": "VM request", "description": "vm_name: chgnapp01\ntemplate: rhel9-gold", "state": "-1", "approval": "approved", "assignment_group": "Linux Operations"}')"
run "vm_deploy_ticket_table: change - read as change_request (a CHGN... number, dry run)" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$chgn" -e "$rules" -e '{"vm_deploy_ticket_table": "change"}' -- "chgnapp01 ready to build in DC0_C0 - dry run"
run "vm_deploy_ticket_prefixes: {CHGN: Change Request} - read as change_request (dry run)" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$chgn" -e "$rules" -e '{"vm_deploy_ticket_prefixes": {"CHGN": "Change Request"}}' -- "chgnapp01 ready to build in DC0_C0 - dry run"
run "a table ServiceNow does not have: said plainly, where it comes from" fail vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$chgn" -e "$rules" \
    -e '{"vm_deploy_ticket_table": "nosuchtable"}' -- 'ServiceNow has no table \"nosuchtable\" (Invalid table nosuchtable). It comes from vm_deploy_ticket_table: leave it empty'
ct8="$(newrec change_task "{\"short_description\": \"Platform team to deploy VM\", \"description\": \"vm_name: ctapp08\\ntemplate: rhel9-gold\", \"change_request\": \"$chgn\", \"assignment_group\": \"Linux Operations\"}")"
run "a change task with vm_deploy_ticket_table: change - its CTASK prefix wins: read as a change task, its change as the parent (dry run)" ok \
    vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$ct8" -e "$rules" -e '{"vm_deploy_ticket_table": "change"}' \
    -- "Parent: parent $chgn (change_request, field change_request)" "ctapp08 ready to build in DC0_C0 - dry run"
run "deploy from a ticket: not a ticket number" fail vm_deploy_from_ticket.yml -e vm_deploy_ticket=app01 -e "$rules" -- "Give the ticket number"
# a site's own number prefix (INCN...): the job asks ServiceNow's task table which table the ticket is in
incn="$(NEWTICKET_NUMBER=INCN0012345 newticket $'vm_name: appincn01\ntemplate: rhel9-gold')"
inc10="$(newticket $'VM request\r\nvm_name: wordsdisk01\r\ntemplate: rhel9-gold\r\n2 cpus\r\n4gb of memory\r\nstorage 120gb and 50gb')"
run "plain words read the disks: 'storage 120gb and 50gb' = disk 1 of 120 GB and an added 50 GB disk (dry run)" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inc10" -e "$rules" -e '{"vm_deploy_plain_words": true}' \
    -- "disks_gb: 120, 50   (from the words 'storage 120gb and 50gb' in the description)" "memory_gb: 4   (from the words '4gb of memory'" \
       "ready to build in DC0_C0 - dry run"
inc12="$(newticket $'VM request\r\nHostname: wordsfold01\r\ntemplate: rhel9-gold\r\nCores: 2\r\nMemory: 4096 MB\r\nDisk 1: 120 GB\r\nDisk 2: 50 GB\r\nput it in the other folder')"
run "the names people write: Hostname:, Cores:, Memory in MB, Disk 1 / Disk 2, 'the other folder' (dry run)" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inc12" -e "$rules" -e '{"vm_deploy_plain_words": true}' \
    -- "vm_name: wordsfold01   (from description)" "cpu: 2   (from description)" "memory_gb: 4   (from description)" \
       "disks_gb: 120, 50   (from the words 'Disk 1: 120 GB', 'Disk 2: 50 GB' in the description)" "folder: other   (from the words" \
       "ready to build in DC0_C0 - dry run"
# ---- several VMs on one ticket: one per name, the same size; closed when all are built ------------
words='{"vm_deploy_plain_words": true, "vm_deploy_templates": ["rhel9-gold"]}'
incm="$(newticket $'I need 2 vms created named multi01 and multi02\r\nboth servers need:\r\nRHEL 9\r\n2 cpus\r\n4gb of memory')"
run "two VMs on one ticket, dry run: both names, one size, nothing built" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$incm" -e "$rules" -e "$words" \
    -- "vm_name: multi01, multi02   (from the words 'named multi01 and multi02' in the description)" \
       "2 VMs (multi01, multi02) ready to build - dry run" "multi01: ready to build" "multi02: ready to build"
n2=$(wc -l < "$work/sn.jsonl")
run "two VMs on one ticket: both built, one note each, the ticket closed once" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incm" -e "$rules" -e "$words" -e '{"vm_deploy_done_fields": {"state": "6", "close_notes": "VMs deployed by AAP"}}' \
    -- "2 VMs (multi01, multi02) deployed" "multi01: deployed" "multi02: deployed" "Ticket closed: close_notes = VMs deployed by AAP, state = 6"
VMWARE_PORT=$port "$py" - <<'EOPY' && echo "ok   -   ...multi01 and multi02 exist: 2 vCPU, 4096 MB each, their notes name the ticket" || { echo "FAIL -   ...the two VMs"; fails=$((fails + 1)); }
import os, sys
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
vs = dict((x.name, x) for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view)
sys.exit(0 if all(n in vs and vs[n].config.hardware.numCPU == 2 and vs[n].config.hardware.memoryMB == 4096
                  and "INC" in (vs[n].config.annotation or "") for n in ("multi01", "multi02")) else 1)
EOPY
"$py" - "$work/sn.jsonl" "$n2" <<'EOPY' && echo "ok   -   ...the ticket: 'Deploying 2 VMs', then 'VM multi01 deployed - 1 of 2' and '- 2 of 2', then closed" || { echo "FAIL -   ...two-VM notes"; fails=$((fails + 1)); }
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]).readlines()[int(sys.argv[2]):] if '"PATCH"' in l]
notes = [r["body"].get("work_notes", "") for r in rows]
closes = [r for r in rows if r["body"].get("state") == "6"]
a = [k for k, n in enumerate(notes) if n.startswith("[AAP] Deploying 2 VMs, one after the other")]
b = [k for k, n in enumerate(notes) if n.startswith("[AAP] VM multi01 deployed (") and n.splitlines()[0].endswith(" - 1 of 2.")]
c = [k for k, n in enumerate(notes) if n.startswith("[AAP] VM multi02 deployed (") and n.splitlines()[0].endswith(" - 2 of 2.")]
sys.exit(0 if a and b and c and a[0] < b[0] < c[0] and len(closes) == 1 and "vm_name: multi01, multi02" in notes[a[0]] else 1)
EOPY
# one of two fails (its name is taken by a VM that is not the ticket's): the other is built, the ticket stays open;
# the name freed, the job run again builds only the missing one and closes the ticket
VMWARE_PORT=$port "$py" - <<'EOPY' || { echo "ABORT - multi04"; exit 1; }
import os, time
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
src = [v for v in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if v.name == "DC0_C0_RP0_VM1"][0]
t = src.CloneVM_Task(folder=src.parent, name="multi04", spec=vim.vm.CloneSpec(location=vim.vm.RelocateSpec(), powerOn=False))
while t.info.state not in ("success", "error"):
    time.sleep(0.1)
assert t.info.state == "success", t.info.error
EOPY
incp="$(newticket $'Server names:\r\n- multi03\r\n- multi04\r\nRHEL 9, 2 cpus, 4gb ram')"
close6='{"vm_deploy_done_fields": {"state": "6", "close_notes": "VMs deployed by AAP"}}'
n3=$(wc -l < "$work/sn.jsonl")
run "two VMs, one name taken: every VM checked in vCenter first - none built, the ticket says why" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incp" -e "$rules" -e "$words" -e "$close6" \
    -- "Nothing was built: multi04: a VM named multi04 already exists"
vstate="VMWARE_PORT=$port $py $here/vcsim.py state"
"$py" - "$work/sn.jsonl" "$n3" "$vstate" <<'EOPY' && echo "ok   -   ...one note: nothing built, multi04 and why; multi03 not in vCenter; not closed" || { echo "FAIL -   ...nothing built note"; fails=$((fails + 1)); }
import json, subprocess, sys
rows = [json.loads(l) for l in open(sys.argv[1]).readlines()[int(sys.argv[2]):] if '"PATCH"' in l]
notes = [r["body"].get("work_notes", "") for r in rows]
s = [n for n in notes if n.startswith("[AAP] Nothing was built (")]
names = list(json.loads(subprocess.check_output(sys.argv[3], shell=True)))
sys.exit(0 if s and "1 of 2 cannot be:\n- multi04: a VM named multi04 already exists" in s[0] and "multi03" not in names
         and not any(n.startswith("[AAP] Deploying") for n in notes) and not any(r["body"].get("state") == "6" for r in rows) else 1)
EOPY
VMWARE_PORT=$port "$py" - <<'EOPY' || { echo "ABORT - multi04 delete"; exit 1; }
import os, time
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
v = [v for v in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if v.name == "multi04"][0]
t = v.Destroy_Task()
while t.info.state not in ("success", "error"):
    time.sleep(0.1)
assert t.info.state == "success", t.info.error
EOPY
run "...the name freed, run again: both built, the ticket closed" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incp" -e "$rules" -e "$words" -e "$close6" \
    -- "2 VMs (multi03, multi04) deployed" "multi03: deployed" "multi04: deployed" "Ticket closed: close_notes = VMs deployed by AAP"
VMWARE_PORT=$port "$py" "$here/vcsim.py" state | "$py" -c "import json,re,sys; v=json.load(sys.stdin)['multi04'][0]; sys.exit(0 if re.match(r'$incp - built \d{4}-\d{2}-\d{2}\nTemplate: ', v['annotation']) else 1)" \
    && echo "ok   -   ...each VM marked for its ticket on the first line of its notes (built)" || { echo "FAIL -   ...the ticket mark"; fails=$((fails + 1)); }
# a job of three VMs that stopped after the first two: one built (no result note), one cloned and not finished
incs="$(newticket $'Server names:\r\n- rsm01\r\n- rsm02\r\n- rsm03\r\nRHEL 9, 2 cpus, 4gb ram')"
VMWARE_PORT=$port "$py" - "$incs" <<'EOPY' || { echo "ABORT - the earlier run's VMs"; exit 1; }
import os, sys, time
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
wait = lambda t: [time.sleep(0.1) for _ in iter(lambda: t.info.state in ("success", "error"), True)] and None or t.info.result
src = [v for v in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if v.name == "DC0_C0_RP0_VM1"][0]
for name, state in (("rsm01", "built"), ("rsm02", "building")):
    note = "Deployed from rhel9-gold for %s by an earlier job.\n[site-automation ticket=%s state=%s]" % (sys.argv[1], sys.argv[1], state)
    new = wait(src.CloneVM_Task(folder=src.parent, name=name, spec=vim.vm.CloneSpec(location=vim.vm.RelocateSpec(), powerOn=False)))
    wait(new.ReconfigVM_Task(spec=vim.vm.ConfigSpec(annotation=note)))
    if state == "built":
        wait(new.PowerOnVM_Task())
    elif new.runtime.powerState == "poweredOn":
        wait(new.PowerOffVM_Task())
EOPY
nr=$(wc -l < "$work/sn.jsonl")
run "three VMs, run again after a job stopped: the one built left, the one started finished, the third built - the ticket closed" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incs" -e "$rules" -e "$words" -e "$close6" \
    -- "3 VMs (rsm01, rsm02, rsm03) deployed" "rsm01: already built (left as it is)" "rsm02: deployed" "rsm03: deployed" \
       "picked up rsm02 where an earlier run of this ticket stopped" "Ticket closed: close_notes = VMs deployed by AAP"
"$py" - "$work/sn.jsonl" "$nr" "$vstate" "$incs" <<'EOPY' && echo "ok   -   ...the work notes say where it picked up; rsm02 (an older release's mark) powered on, its notes in the new layout" || { echo "FAIL -   ...resume notes"; fails=$((fails + 1)); }
import json, subprocess, sys
rows = [json.loads(l) for l in open(sys.argv[1]).readlines()[int(sys.argv[2]):] if '"PATCH"' in l]
notes = [r["body"].get("work_notes", "") for r in rows]
dep = [n for n in notes if n.startswith("[AAP] Deploying 3 VMs")]
vms = dict((k, v[0]) for k, v in json.loads(subprocess.check_output(sys.argv[3], shell=True)).items())
ok = (dep and "Picking up where an earlier run for this ticket stopped:\n- rsm01: built already - left as it is\n"
              "- rsm02: started, not finished - finished in place\n- rsm03: to build" in dep[0]
      and any(n.startswith("[AAP] VM rsm01 deployed (") and "Built by an earlier run for this ticket: left as it is." in n for n in notes)
      and any(n.startswith("[AAP] VM rsm02 deployed (") and "Picked up where an earlier run for this ticket stopped" in n for n in notes)
      and any(n.startswith("[AAP] VM rsm03 deployed (") for n in notes)
      and vms["rsm02"]["power"] == "poweredOn" and vms["rsm02"]["annotation"].startswith("%s - built " % sys.argv[4])
      and "[site-automation" not in vms["rsm02"]["annotation"] and "Deployed from" not in vms["rsm02"]["annotation"])
print([(n.splitlines() or [""])[0] for n in notes], vms["rsm02"]["power"])
sys.exit(0 if ok else 1)
EOPY
# vm_deploy_resume: false - the VM's mark is not enough (only the ticket's own note, as before 0.15.5)
inct="$(newticket $'vm_name: rsm09\ntemplate: rhel9-gold')"
VMWARE_PORT=$port "$py" - "$inct" <<'EOPY' || { echo "ABORT - rsm09"; exit 1; }
import os, sys, time
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
wait = lambda t: [time.sleep(0.1) for _ in iter(lambda: t.info.state in ("success", "error"), True)] and None or t.info.result
src = [v for v in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if v.name == "DC0_C0_RP0_VM1"][0]
new = wait(src.CloneVM_Task(folder=src.parent, name="rsm09", spec=vim.vm.CloneSpec(location=vim.vm.RelocateSpec(), powerOn=False)))
wait(new.ReconfigVM_Task(spec=vim.vm.ConfigSpec(annotation="x\n[site-automation ticket=%s state=built]" % sys.argv[1])))
EOPY
run "vm_deploy_resume: false - a VM marked for the ticket, no note on it: refused" fail vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inct" -e "$rules" -e vm_deploy_resume=false -- "a VM named rsm09 already exists"
run "...on (the default): the same VM left as it is" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inct" -e "$rules" -- "built by an earlier run for this ticket (the VM's notes say so): left as it is"
# datastores by the VM's name (vm_deploy_datastore_rules): SQL servers on theirs, the others never there (dry runs)
incq1="$(newticket $'vm_name: ab01sql01\ntemplate: rhel9-gold')"
run "a SQL server goes on a datastore its rule names - chosen among them, the least used first" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$incq1" -e "$rules" -e '{"vm_deploy_datastore_rules": [{"match": ["*SQL*", "*DBV*"], "datastores": ["LocalDS_*"]}]}' \
    -- "datastores: LocalDS_*   (from datastore rule *SQL*, *DBV*)" "datastore chosen: LocalDS_0"
run "...and none of them on its cluster: not built anywhere else" fail vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$incq1" -e "$rules" -e '{"vm_deploy_datastore_rules": [{"match": "*SQL*", "datastores": "*SQL*"}]}' \
    -- "no datastore among *SQL* of"
incq2="$(newticket $'vm_name: ab01app07\ntemplate: rhel9-gold')"
run "a VM no rule matches never goes on a datastore kept for the rule's VMs" fail vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$incq2" -e "$rules" -e '{"vm_deploy_datastore_rules": [{"match": "*SQL*", "datastores": ["LocalDS_*"]}]}' \
    -- "the template's datastore LocalDS_0 is kept for other VMs" "(not LocalDS_*)"
run "vm_deploy_datastore_balance: a VM nothing places goes on the least used of its cluster's datastores" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$incq2" -e "$rules" -e vm_deploy_datastore_balance=true \
    -- "datastores: *   (from vm_deploy_datastore_balance (the cluster's least used))" "datastore chosen: LocalDS_0"
incq="$(newticket $'2 vms named multi05, RHEL 9, 2 cpus, 4gb ram')"
run "two VMs asked, one name given: a question to the requester, nothing built" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incq" -e "$rules" -e "$words" -- "REFUSED: the ticket asks for 2 VMs ('2 vms', in the description) but names 1 (multi05)"
tail -1 "$work/sn.jsonl" | grep -q '"comments"' && echo "ok   -   ...asked on the ticket (a comment)" || { echo "FAIL -   ...count question"; fails=$((fails + 1)); }
incr="$(newticket $'named mx01, mx02 and mx03 - RHEL 9, 2 cpus, 4gb ram')"
run "more VMs than vm_deploy_max_vms: refused, nothing built" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incr" -e "$rules" -e "$words" -e vm_deploy_max_vms=2 -- "the ticket asks for 3 VMs (mx01, mx02, mx03): more than 2 (vm_deploy_max_vms)"
# the workflow with two VMs: step 1 (propose) checks and writes where each would go, step 3 (after the approval) builds both
incw="$(newticket $'Please build 2 servers named wfl01 and wfl02, RHEL 9, 2 cpus, 4gb ram')"
nw=$(wc -l < "$work/sn.jsonl")
run "two VMs, workflow step 1 (propose): each checked and placed, a note each, nothing built, the approver emailed" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incw" -e "$rules" -e "$words" -e vm_deploy_phase=propose -e "$mail" \
    -- "2 VMs (wfl01, wfl02) ready to build - waiting for the approval" "wfl01: ready to build" "wfl02: ready to build" "emailed"
"$py" - "$work/sn.jsonl" "$nw" <<'EOPY' && ! VMWARE_PORT=$port "$py" "$here/vcsim.py" state | grep -q '"wfl01"' \
    && echo "ok   -   ...'Checked - VM wfl01 - 1 of 2' and '- 2 of 2' (with their plan rows) on the ticket; nothing built" \
    || { echo "FAIL -   ...two-VM propose notes"; fails=$((fails + 1)); }
import json, sys
notes = [json.loads(l)["body"].get("work_notes", "") for l in open(sys.argv[1]).readlines()[int(sys.argv[2]):] if '"PATCH"' in l]
a = [n for n in notes if n.startswith("[AAP] Checked - VM wfl01 - 1 of 2 - ready to build after the approval (")]
b = [n for n in notes if n.startswith("[AAP] Checked - VM wfl02 - 2 of 2 - ready to build after the approval (")]
sys.exit(0 if a and b and "\nvm_name: wfl01   (from the ticket:" in a[0] and all("\n- Network: " in n for n in (a[0], b[0])) else 1)
EOPY
getpart html "$(lastmail)" | grep -q "Checked: nothing is built yet. Approve the workflow to build them" \
    && echo "ok   -   ...the approver's email: both VMs, nothing built yet" || { echo "FAIL -   ...two-VM approval email"; fails=$((fails + 1)); }
nw=$(wc -l < "$work/sn.jsonl")
run "...workflow step 3 (build, after the approval): both built, the ticket closed once" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incw" -e "$rules" -e "$words" -e vm_deploy_phase=build -e "$close6" \
    -- "2 VMs (wfl01, wfl02) deployed" "wfl01: deployed" "wfl02: deployed" "Ticket closed: close_notes = VMs deployed by AAP"
"$py" -c 'import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]).readlines()[int(sys.argv[2]):] if "\"PATCH\"" in l]
sys.exit(0 if len([r for r in rows if r["body"].get("state") == "6"]) == 1 else 1)' "$work/sn.jsonl" "$nw" \
    && echo "ok   -   ...closed with one PATCH" || { echo "FAIL -   ...two-VM workflow close"; fails=$((fails + 1)); }
# ---- the VMs created report (e.g. Fridays at noon): the week's VMs, by whom, the AAP ones with their ticket, the deleted ones
run "VMs created report: the week's VMs, the deploy's with their ticket, the one deleted since; emailed" ok vm_created_report.yml -e "$mail" \
    -- "VMs created in the last 7 days (" "by AAP from tickets" "deleted since)" "multi01 by user - cloned from rhel9-gold - ticket $incm" \
       "multi02 by user - cloned from rhel9-gold - ticket $incm" " multi04 by user - cloned from DC0_C0_RP0_VM1" "By whom: " "emailed"
grep -F "DELETED " "$work/out.txt" | grep -qF "multi04" && echo "ok   -   ...the multi04 deleted earlier is listed as DELETED" \
    || { echo "FAIL -   ...deleted multi04"; fails=$((fails + 1)); }
getpart html "$(lastmail)" | grep -q ">Created and deleted since <span" && getpart html "$(lastmail)" | grep -q ">By whom <span" \
    && echo "ok   -   ...the email: the VMs, by whom, by day, created and deleted since" || { echo "FAIL -   ...created report email"; fails=$((fails + 1)); }
run "VMs created report: a week with none says so" ok vm_created_report.yml -e _vm_now=1000000000 -- "VMware: no VMs created in the last 7 days"
run "VMs created report: vm_created_days not a number - refused" fail vm_created_report.yml -e vm_created_days=week -- "vm_created_days must be a number of days"
inc15="$(newticket $'VM request\r\nRed Hat Enterprise Linux 9 server named osword01\r\n2 cpus, 4gb ram')"
run "the OS as people write it finds the template (no vm_deploy_plain_templates; dry run)" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inc15" -e "$rules" -e '{"vm_deploy_plain_words": true, "vm_deploy_templates": ["rhel9-gold"]}' \
    -- "template: rhel9-gold   (from the words 'red hat enterprise linux 9' in the description)" "ready to build in DC0_C0 - dry run"
run "vm_deploy_plain_templates written as a list of words: the job says how it is written (nothing read or built)" fail \
    vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$inc15" -e "$rules" \
    -e '{"vm_deploy_plain_words": true, "vm_deploy_templates": ["rhel9-gold"], "vm_deploy_plain_templates": ["Server", "2022", "Windows"]}' \
    -- "vm_deploy_plain_templates maps words to a template - e.g. {" "rhel9-gold" "not a list of words"
run "deploy from a ticket with a site's own prefix (INCN...): its table found through the task table (dry run)" ok \
    vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$incn" -e "$rules" -- "appincn01 ready to build in"
run "deploy from an unknown prefix that is in no table: says which setting names it" fail vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket=VMR0001234 -e "$rules" -- "Which table is VMR0001234 in? ServiceNow has no ticket VMR0001234" \
    "vm_deploy_ticket_prefixes"
# a request in plain words, without GenAI (vm_deploy_plain_words): the words for the template and a size word
words='{"vm_deploy_plain_words": true, "vm_deploy_plain_templates": {"red hat 9": "rhel9-gold"},
        "vm_deploy_plain_sizes": {"small": {"cpu": 1, "memory_gb": 1}, "medium": {"cpu": 2, "memory_gb": 2}}}'
incw="$(newticket 'Hi, please build a Red Hat 9 server named lnxwords01, medium size, for the portal. Thanks, Jane')"
run "plain words: the workflow's propose step reads the words, checks and places - nothing built" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incw" -e "$rules" -e "$words" -e vm_deploy_phase=propose \
    -- "lnxwords01 ready to build in" "(from the words 'red hat 9' in the description)" "(from size 'medium'"
run "plain words: the build step builds the same VM (template from 'red hat 9', 2 vCPU and 2 GB from 'medium')" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incw" -e "$rules" -e "$words" -e vm_deploy_phase=build -- "lnxwords01 deployed" \
       "cpu: 2   (from size 'medium'" "memory_gb: 2   (from size 'medium'" "template: rhel9-gold   (from the words 'red hat 9'"
# the approval is for the ticket as the propose step checked it: changed after it, the build step builds nothing
incx="$(newticket 'Hi, please build a Red Hat 9 server named lnxwords03, medium size. Thanks, Jane')"
run "plain words: propose step for lnxwords03" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incx" -e "$rules" -e "$words" -e vm_deploy_phase=propose -- "lnxwords03 ready to build in"
setrec incident "$incx" '{"comments": "vm_name: lnxother03\ntemplate: rhel9-gold\ncpu: 4"}'
run "...a comment added after the approval: the build step builds nothing, says the ticket changed" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incx" -e "$rules" -e "$words" -e vm_deploy_phase=build -- "was changed after the approval"
VMWARE_PORT=$port "$py" "$here/vcsim.py" state | grep -q -e '"lnxother03"' -e '"lnxwords03"' \
    && { echo "FAIL -   ...built after a change"; fails=$((fails + 1)); } || echo "ok   -   ...nothing built"
incq="$(newticket 'Red Hat 9, small or medium, named lnxwords02')"
run "plain words: two sizes - never a guess: a question, nothing built" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$incq" -e "$rules" -e "$words" -- "the ticket names more than one size ('small', 'medium'"
tail -1 "$work/sn.jsonl" | grep -q '"comments": "\[AAP\] We cannot build this VM yet' \
    && ! VMWARE_PORT=$port "$py" "$here/vcsim.py" state | grep -q '"lnxwords02"' \
    && echo "ok   -   ...asked as a comment (requesters see comments), lnxwords02 not built" || { echo "FAIL -   ...plain words question"; tail -1 "$work/sn.jsonl" | cut -c1-300; fails=$((fails + 1)); }
run "deploy from a ticket: no ticket number at all (no survey): says how to add the survey" fail vm_deploy_from_ticket.yml -e "$rules" \
    -- "Give the ticket number: the job got none" "answer variable name vm_deploy_ticket"
SN_HOST= run "deploy from a ticket without the ServiceNow credential: says which to attach" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$inc" -e "$rules" -- 'attach the \"ServiceNow API\" credential'
VMWARE_PORT=$port "$py" - <<'EOPY' || { echo "ABORT - PXE template"; exit 1; }
import os, time
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
src = [v for v in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if v.name == "DC0_C0_RP0_VM1"][0]
t = src.CloneVM_Task(folder=src.parent, name="win2022-pxe", spec=vim.vm.CloneSpec(location=vim.vm.RelocateSpec(), powerOn=False, template=False))
while t.info.state not in ("success", "error"):
    time.sleep(0.1)
assert t.info.state == "success", t.info.error
# a Windows guest OS, as the real template has: the 15-character name limit is for Windows only
v = t.info.result
t = v.ReconfigVM_Task(spec=vim.vm.ConfigSpec(guestId="windows2019srv_64Guest"))
while t.info.state not in ("success", "error"):
    time.sleep(0.1)
assert t.info.state == "success", t.info.error
v.MarkAsTemplate()
assert v.config.template and v.config.guestId.startswith("win"), (v.config.template, v.config.guestId)
EOPY
sites='{"vm_deploy_templates": ["rhel9-*", "win2022-*"], "vm_deploy_pxe_templates": ["*-pxe"], "vm_deploy_wait_ip": 3,
        "vm_deploy_sites": {"SiteA": {"cluster": "DC0_C0"}, "SiteB": {"cluster": "DC0_H0"}}}'
inc3="$(newticket $'vm_name: winapp01\ntemplate: win2022-pxe\nsite: siteb')"
mkdir -p "$work/pxeweb"
run "deploy from a ticket: a network-boot (PXE / MECM) Windows template, its site picks the cluster; the ticket gets the MAC" ok \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$inc3" -e "$sites" -e "{\"report_web_dest\": \"$work/pxeweb\"}" \
    -- "cluster: DC0_H0   (from site SiteB)" "winapp01 deployed - installs its OS, MAC 00:" "none: the template installs its operating system"
# no operating system yet is what a network-boot template is for: a note to know (Info), not a warning
"$py" - "$work/pxeweb" <<'EOPY' && echo "ok   -   ...its report: the notes (no operating system yet) Info, the report not a warning" || { echo "FAIL -   ...PXE report status"; fails=$((fails + 1)); }
import glob, json, os, sys
docs = [json.load(open(f))["report"] for f in glob.glob(os.path.join(sys.argv[1], "**", "*.json"), recursive=True)
        if os.path.basename(f) != "index.json"]
r = [d for d in docs if "winapp01" in d.get("title", "")][0]
notes = [s for s in r["sections"] if s["title"] == "Notes"][0]
print(r["status"], notes["status"], notes["lines"])
sys.exit(0 if r["status"] == "ok" and notes["status"] == "info" and any("no operating system yet" in l for l in notes["lines"]) else 1)
EOPY
VMWARE_PORT=$port "$py" - <<'EOPY' && echo "ok   -   ...winapp01 is on SiteB's host DC0_H0, powered on, not customized, its name in guestinfo.hostname" || { echo "FAIL -   ...the PXE VM"; fails=$((fails + 1)); }
import os, sys
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
v = [x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if x.name == "winapp01"][0]
evs = [type(e).__name__ for e in c.eventManager.QueryEvents(vim.event.EventFilterSpec(entity=vim.event.EventFilterSpec.ByEntity(entity=v, recursion="self")))]
gi = {o.key: o.value for o in (v.config.extraConfig or [])}
sys.exit(0 if v.resourcePool.parent.name == "DC0_H0" and v.runtime.host.name == "DC0_H0" and str(v.runtime.powerState) == "poweredOn"
         and not any("Customization" in e for e in evs) and gi.get("guestinfo.hostname") == "winapp01" else 1)
EOPY
tail -1 "$work/sn.jsonl" | grep -q 'MAC address: 00:' && echo "ok   -   ...the ticket has the MAC address for MECM" || { echo "FAIL -   ...MAC note"; fails=$((fails + 1)); }
inc4="$(newticket $'vm_name: winapp02\ntemplate: win2022-pxe')"
run "deploy from a ticket: sites set up, the ticket names none - refused" fail vm_deploy_from_ticket.yml -e vm_deploy_ticket="$inc4" -e "$sites" \
    -- "the ticket does not say which site"
# the 15-character limit is for Windows only: a Linux template that boots from its CD takes a longer name
inc4b="$(newticket $'vm_name: winapp-0123456789\ntemplate: win2022-pxe\nsite: siteb')"
run "a Windows network-boot VM with a 17-character name: refused by the dry run (the propose step)" fail vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inc4b" -e "$sites" -- "Windows computer names (and MECM's) have 15 characters at most"
# the same Windows template NOT listed as network boot: the message names both fixes (vm_deploy_pxe_templates, a Sysprep spec)
inc4d="$(newticket $'vm_name: winapp03\ntemplate: win2022-pxe\nsite: siteb')"
run "a Windows template not in vm_deploy_pxe_templates and no specification: the dry run names both fixes" fail vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inc4d" -e "$sites" -e '{"vm_deploy_pxe_templates": []}' \
    -- "is Windows and has no customization specification" "list it in vm_deploy_pxe_templates" \
       "vm_deploy_template_specs on the deploy template" "Windows specification"
inc4c="$(newticket $'vm_name: lnxcdboot-0123456\ntemplate: rhel9-gold\nsite: siteb')"
run "a Linux template that boots from its CD, 17-character name: the dry run passes" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inc4c" -e "$sites" -e '{"vm_deploy_pxe_templates": ["*-pxe", "rhel9-*"]}' -- "lnxcdboot-0123456 ready to build in"
run "...and the build: no customization, its name in guestinfo.hostname" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$inc4c" -e "$sites" -e '{"vm_deploy_pxe_templates": ["*-pxe", "rhel9-*"]}' \
    -- "lnxcdboot-0123456 deployed - installs its OS, MAC 00:" "none: the template installs its operating system"
VMWARE_PORT=$port "$py" - <<'EOPY' && echo "ok   -   ...lnxcdboot-0123456 has guestinfo.hostname and guestinfo.ticket" || { echo "FAIL -   ...the CD-boot VM's guestinfo"; fails=$((fails + 1)); }
import os, sys
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
v = [x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if x.name == "lnxcdboot-0123456"][0]
gi = {o.key: o.value for o in (v.config.extraConfig or [])}
sys.exit(0 if gi.get("guestinfo.hostname") == "lnxcdboot-0123456" and gi.get("guestinfo.ticket", "").startswith("INC") else 1)
EOPY
tail -1 "$work/sn.jsonl" | grep -q 'also in the VM setting guestinfo.hostname' && echo "ok   -   ...the ticket says the name is in guestinfo" || { echo "FAIL -   ...guestinfo note"; fails=$((fails + 1)); }
# ---- GenAI reads a request written in plain words (vm_deploy_genai; ACT is the fake, scripted) ---------------
export GENAI_KEY=test-key FAKE_ACT_OUT="$work/act" FAKE_ACT_CONFIG="$work/act/act.json"
genai='{"vm_deploy_genai": true, "vm_deploy_template_catalog": {"win2022-pxe": "Windows Server 2022 (MECM)", "rhel9-gold": "RHEL 9"},
        "vm_deploy_templates": ["rhel9-*", "win2022-*"], "vm_deploy_pxe_templates": ["*-pxe"], "vm_deploy_mem_target_pct": 95,
        "vm_deploy_sites": {"SiteA": {"clusters": ["DC0_C0", "DC0_H0"]}}, "vm_deploy_datastores": ["LocalDS_*"], "vm_deploy_max_disk_gb": 500}'
act_says() {  # act_says JSON-OF-THE-ANSWER: what the fake ACT answers next
    "$py" - "$work/act/act.json" "$1" <<'EOPY'
import json, sys
json.dump({"summary": "Here is the request.\nBEGIN_ACT_ANALYSIS\n" + sys.argv[2] + "\nEND_ACT_ANALYSIS"}, open(sys.argv[1], "w"))
EOPY
}
good='{"vm_name": {"value": "winapp05", "evidence": "called winapp05"}, "template": {"value": "win2022-pxe", "evidence": "Windows Server 2022"},
       "cpu": {"value": 2, "evidence": "2 CPUs"}, "memory_gb": {"value": 2, "evidence": "2 GB of RAM"},
       "disks_gb": {"value": [120, 200], "evidence": "a 120 GB system disk plus a 200 GB data disk"}, "site": {"value": "SiteA", "evidence": "for SiteA"},
       "questions": []}'
chg5="$(newrec change_request '{"short_description": "Build", "description": "vm_name: chgapp05\ntemplate: rhel9-gold", "state": "-1", "approval": "approved"}')"
sct5="$(newrec sc_task "{\"short_description\": \"Please build the server of the change\", \"parent\": \"$chg5\", \"assignment_group\": \"Linux Operations\"}")"
run "GenAI on, a task whose change gives the name and template: no GenAI needed (the propose step goes on)" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$sct5" -e "$genai" -e "$actvars" -e '{"vm_deploy_sites": {}, "vm_deploy_phase": "propose"}' \
    -- "vm_name: chgapp05   (from parent $chg5 description)" "template: rhel9-gold   (from parent $chg5 description)"
inc5="$(newticket 'Hi team, we need a new Windows Server 2022 box called winapp05 for SiteA with 2 GB of RAM, 2 CPUs and a 120 GB system disk plus a 200 GB data disk. Thanks, Jane')"
act_says "$good"
run "GenAI reads a request in plain words: a proposal on the ticket, checked and placed, waiting for a person - nothing built" ok \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$inc5" -e "$genai" -e "$actvars" \
    -- "winapp05 ready to build in DC0_" "waiting for the approval" "vm_name: winapp05   (from GenAI proposal (this run))" "disks_gb: 120, 200"
grep -q '\[AAP\] GenAI proposal (ticket text sha256:' "$work/sn.jsonl" && tail -1 "$work/sn.jsonl" | grep -q '\[AAP\] Checked - ready to build' \
    && ! VMWARE_PORT=$port "$py" "$here/vcsim.py" state | grep -q '"winapp05"' \
    && echo "ok   -   ...the proposal and where it would go are work notes; no VM yet" || { echo "FAIL -   ...proposal"; fails=$((fails + 1)); }
rm -f "$work/act/fake-act-stdin.txt"
act_says '{"vm_name": {"value": "evil01", "evidence": "x"}, "questions": []}'          # must not be asked again
run "the next run builds the proposal - GenAI not asked again - placed by the rules among the site's clusters" ok \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$inc5" -e "$genai" -e "$actvars" \
    -- "winapp05 deployed - installs its OS" "cluster chosen: DC0_" "datastore chosen: LocalDS_0" "vm_name: winapp05   (from GenAI proposal"
[ ! -e "$work/act/fake-act-stdin.txt" ] && echo "ok   -   ...ACT was not called by the build run" || { echo "FAIL -   ...the build asked GenAI"; fails=$((fails + 1)); }
VMWARE_PORT=$port "$py" - <<'EOPY' && echo "ok   -   ...winapp05: 2 vCPU, 2048 MB, disks 120 + 200 GB (thin), on one of the site's clusters" || { echo "FAIL -   ...the GenAI-requested VM"; fails=$((fails + 1)); }
import os, sys
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
v = [x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if x.name == "winapp05"][0]
disks = sorted(d.capacityInKB // 1048576 for d in v.config.hardware.device if isinstance(d, vim.vm.device.VirtualDisk))
# the simulator's numbers are its own: only that the choice is one of the candidates is checked here (tests/test_vm_deploy.py: the math)
sys.exit(0 if v.config.hardware.numCPU == 2 and v.config.hardware.memoryMB == 2048 and disks == [120, 200]
         and v.resourcePool.parent.name in ("DC0_C0", "DC0_H0") else 1)
EOPY
inc6="$(newticket 'please build me a RHEL 9 server with 4 CPUs')"
act_says '{"vm_name": {"value": "rhelsrv01", "evidence": "a RHEL 9 server"}, "template": {"value": "rhel9-gold", "evidence": "RHEL 9"},
           "cpu": {"value": 4, "evidence": "4 CPUs"}, "questions": ["Which site: SiteA?"]}'
run "GenAI makes up a name: dropped; the questions go to the requester as a comment; nothing built (red: a workflow stops)" fail \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$inc6" -e "$genai" -e "$actvars" \
    -- "questions for the requester (nothing built)" "DROPPED: vm_name 'rhelsrv01'" "GENAI NOTE (not sent to the requester): Which site: SiteA?" \
       "the requester has to answer"
tail -1 "$work/sn.jsonl" | grep -q '"comments": "\[AAP\] To build this VM' && ! tail -1 "$work/sn.jsonl" | grep -q 'Which site' \
    && echo "ok   -   ...a comment the requester sees - the job's question, not GenAI's" || { echo "FAIL -   ...questions comment"; fails=$((fails + 1)); }
inc7="$(newticket 'New RHEL 9 server called lnxapp07 for SiteA please, 2 CPUs and 2 GB of RAM')"
act_says '{"vm_name": {"value": "lnxapp07", "evidence": "called lnxapp07"}, "template": {"value": "rhel9-gold", "evidence": "RHEL 9"},
           "cpu": {"value": 2, "evidence": "2 CPUs"}, "memory_gb": {"value": 2, "evidence": "2 GB of RAM"}, "site": {"value": "SiteA", "evidence": "for SiteA"}}'
run "GenAI proposal for lnxapp07" ok vm_deploy_from_ticket.yml -e vm_deploy_ticket="$inc7" -e "$genai" -e "$actvars" -- "lnxapp07 ready to build"
"$py" - "$sn_port" "$inc7" <<'EOPY'
import base64, json, sys, urllib.request
h = {"Content-Type": "application/json", "Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode()}
u = "http://127.0.0.1:%s/api/now/table/incident" % sys.argv[1]
sid = json.load(urllib.request.urlopen(urllib.request.Request(u + "?sysparm_query=number=" + sys.argv[2], headers=h)))["result"][0]["sys_id"]
urllib.request.urlopen(urllib.request.Request(u + "/" + sid, data=b'{"comments": "actually make it 4 CPUs"}', method="PATCH", headers=h))
EOPY
rm -f "$work/act/fake-act-stdin.txt"
run "the ticket changed after the proposal: void - GenAI reads it again, nothing built" ok vm_deploy_from_ticket.yml -e vm_deploy_ticket="$inc7" \
    -e "$genai" -e "$actvars" -- "lnxapp07 ready to build" "waiting for the approval"
[ -e "$work/act/fake-act-stdin.txt" ] && ! VMWARE_PORT=$port "$py" "$here/vcsim.py" state | grep -q '"lnxapp07"' \
    && echo "ok   -   ...asked again, not built" || { echo "FAIL -   ...stale proposal"; fails=$((fails + 1)); }
# the workflow: one launch - propose, the approval, build (the steps as AAP's workflow runs them)
inc8="$(newticket 'Please build a RHEL 9 server called lnxapp08 for SiteA, 2 CPUs, 2 GB of RAM')"
act_says '{"vm_name": {"value": "lnxapp08", "evidence": "called lnxapp08"}, "template": {"value": "rhel9-gold", "evidence": "RHEL 9"},
           "cpu": {"value": 2, "evidence": "2 CPUs"}, "memory_gb": {"value": 2, "evidence": "2 GB of RAM"}, "site": {"value": "SiteA", "evidence": "for SiteA"}}'
run "workflow step 1 (vm_deploy_phase: propose): GenAI proposes, checked and placed - nothing built" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$inc8" -e "$genai" -e "$actvars" -e vm_deploy_phase=propose -- "lnxapp08 ready to build in DC0_" "waiting for the approval"
rm -f "$work/act/fake-act-stdin.txt"
run "workflow step 3, after the approval (vm_deploy_phase: build): built from the posted proposal, GenAI not asked" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$inc8" -e "$genai" -e "$actvars" -e vm_deploy_phase=build -- "lnxapp08 deployed"
[ ! -e "$work/act/fake-act-stdin.txt" ] && VMWARE_PORT=$port "$py" "$here/vcsim.py" state | grep -q '"lnxapp08"' \
    && echo "ok   -   ...lnxapp08 exists; ACT was not called by the build step" || { echo "FAIL -   ...workflow build"; fails=$((fails + 1)); }
act_says_raw() {  # act_says_raw TEXT: the fake ACT answers exactly this text
    "$py" - "$work/act/act.json" "$1" <<'EOPY'
import json, sys
json.dump({"summary": sys.argv[2]}, open(sys.argv[1], "w"))
EOPY
}
inc13="$(newticket 'Please build a RHEL 9 server called lnxapp13 for SiteA, 2 CPUs, 2 GB of RAM')"
act_says_raw 'Sure. Here is what the ticket asks for:
```json
{"vm_name": {"value": "lnxapp13", "evidence": "called lnxapp13"}, "template": {"value": "rhel9-gold", "evidence": "RHEL 9"},
 "cpu": {"value": 2, "evidence": "2 CPUs"}, "memory_gb": {"value": 2, "evidence": "2 GB of RAM"}, "site": {"value": "SiteA", "evidence": "for SiteA"},
 "questions": [],}
```'
run "GenAI answers in a code block with a trailing comma (no markers): read all the same" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$inc13" -e "$genai" -e "$actvars" -e vm_deploy_phase=propose \
    -- "vm_name: lnxapp13   (from GenAI proposal (this run))" "lnxapp13 ready to build in DC0_"
inc14="$(newticket 'Please build a RHEL 9 server called lnxapp14 for SiteA')"
act_says_raw 'I am ready. What task would you like me to do?'
run "GenAI answers like a chat: nothing built, and the job shows what it answered" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$inc14" -e "$genai" -e "$actvars" -e vm_deploy_phase=propose \
    -- "GenAI did not read the ticket" "WHAT GENAI ANSWERED (the job could not read it): I am ready. What task would you like me to do?"
# a dry run (Check) asks GenAI only with vm_deploy_genai_in_check - and writes nothing on the ticket
inc15="$(newticket 'Please build a RHEL 9 server called lnxapp15 for SiteA, 2 CPUs, 2 GB of RAM')"
act_says '{"vm_name": {"value": "lnxapp15", "evidence": "called lnxapp15"}, "template": {"value": "rhel9-gold", "evidence": "RHEL 9"},
           "cpu": {"value": 2, "evidence": "2 CPUs"}, "memory_gb": {"value": 2, "evidence": "2 GB of RAM"}, "site": {"value": "SiteA", "evidence": "for SiteA"}}'
rm -f "$work/act/fake-act-stdin.txt"
run "GenAI on, a dry run (Check): GenAI not asked (vm_deploy_genai_in_check off)" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inc15" -e "$genai" -e "$actvars" -- "GenAI would read the ticket (dry run: not asked)"
[ ! -e "$work/act/fake-act-stdin.txt" ] && echo "ok   -   ...ACT was not called" || { echo "FAIL -   ...ACT called in Check"; fails=$((fails + 1)); }
n0=$(wc -l < "$work/sn.jsonl")
run "vm_deploy_genai_in_check: a dry run asks GenAI, shows the proposal and where it would go" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inc15" -e "$genai" -e "$actvars" -e vm_deploy_genai_in_check=true \
    -- "vm_name: lnxapp15   (from GenAI proposal (this run))" "lnxapp15 ready to build in DC0_" "dry run"
[ -e "$work/act/fake-act-stdin.txt" ] && [ "$(sed -n "$((n0 + 1)),\$p" "$work/sn.jsonl" | grep -c '"PATCH"')" = 0 ] \
    && ! VMWARE_PORT=$port "$py" "$here/vcsim.py" state | grep -q '"lnxapp15"' \
    && echo "ok   -   ...ACT was asked; nothing written on the ticket, no VM" || { echo "FAIL -   ...GenAI in Check"; fails=$((fails + 1)); }
inc16="$(newticket 'please build me a RHEL 9 server with 4 CPUs')"
act_says '{"vm_name": {"value": "rhelsrv16", "evidence": "a RHEL 9 server"}, "template": {"value": "rhel9-gold", "evidence": "RHEL 9"},
           "cpu": {"value": 4, "evidence": "4 CPUs"}, "questions": []}'
n0=$(wc -l < "$work/sn.jsonl")
run "vm_deploy_genai_in_check, questions: shown, not sent" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inc16" -e "$genai" -e "$actvars" -e vm_deploy_genai_in_check=true \
    -- "dry run: GenAI read the ticket - questions for the requester (not sent)" "DROPPED: vm_name 'rhelsrv16'" "nothing was written on the ticket"
[ "$(sed -n "$((n0 + 1)),\$p" "$work/sn.jsonl" | grep -c '"PATCH"')" = 0 ] \
    && echo "ok   -   ...no comment to the requester" || { echo "FAIL -   ...a dry run wrote on the ticket"; fails=$((fails + 1)); }
# lines give the name and template, plain words the rest - and the disks in words: GenAI is asked for what is open
inc9="$(newticket $'VM request\r\nvm_name: lnxapp09\r\ntemplate: rhel9-gold\r\nsite: SiteA\r\n2 cpus\r\n2gb of memory\r\n120gb disk\r\n50gb disk')"
act_says '{"vm_name": {"value": "lnxapp09", "evidence": "vm_name: lnxapp09"}, "template": {"value": "rhel9-gold", "evidence": "template: rhel9-gold"},
           "disks_gb": {"value": [120, 50], "evidence": "120gb disk 50gb disk"}, "questions": []}'
rm -f "$work/act/fake-act-stdin.txt"
run "lines plus plain words, two sizes for disk 1: GenAI asked for the disks (memory not read across a line break)" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$inc9" -e "$genai" -e "$actvars" -e '{"vm_deploy_plain_words": true}' -e vm_deploy_phase=propose \
    -- "disks_gb: 120, 50   (from GenAI proposal (this run))" "memory_gb: 2   (from the words '2gb of memory'" "lnxapp09 ready to build in DC0_"
[ -e "$work/act/fake-act-stdin.txt" ] && ! grep -q "more than one memory size" "$work/out.txt" \
    && echo "ok   -   ...ACT was asked; one memory size" || { echo "FAIL -   ...GenAI for the words' questions"; fails=$((fails + 1)); }
inc9="$(newticket 'Need a RHEL 9 server called lnxapp09 for SiteA')"
run "workflow build step on a ticket with no proposal: refused, nothing built (GenAI is never asked in the build step)" fail \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$inc9" -e "$genai" -e "$actvars" -e vm_deploy_phase=build -- "has no GenAI proposal"
inc10="$(newticket 'Please build a RHEL 9 server called lnxapp10 for SiteA, 2 CPUs, 2 GB of RAM')"
act_says '{"vm_name": {"value": "lnxapp10", "evidence": "called lnxapp10"}, "template": {"value": "rhel9-gold", "evidence": "RHEL 9"},
           "cpu": {"value": 2, "evidence": "2 CPUs"}, "memory_gb": {"value": 2, "evidence": "2 GB of RAM"}, "site": {"value": "SiteA", "evidence": "for SiteA"}}'
run "one run, no approval (vm_deploy_genai_approval: false): GenAI reads, AAP checks and builds" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$inc10" -e "$genai" -e "$actvars" -e vm_deploy_genai_approval=false -- "lnxapp10 deployed"
grep -q 'Building it now (no approval step' "$work/sn.jsonl" && echo "ok   -   ...the proposal note says it is built now" || { echo "FAIL -   ...auto note"; fails=$((fails + 1)); }
inc11="$(newticket $'vm_name: lnxapp11\ntemplate: rhel9-gold\nsite: SiteA\ncpu: 2\nmemory_gb: 2')"
run "workflow step 1 with key: value lines (no GenAI needed): checked and placed, nothing built" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$inc11" -e "$genai" -e "$actvars" -e vm_deploy_phase=propose -- "lnxapp11 ready to build in DC0_"
! VMWARE_PORT=$port "$py" "$here/vcsim.py" state | grep -q '"lnxapp11"' && echo "ok   -   ...no VM before the approval" || { echo "FAIL -   ...built too early"; fails=$((fails + 1)); }
# a change laid out per server (the servers only in its description), its task to the platform team: names after
# "new ... VM /", "CPU : CORE.2", "HDD'S C: /120", Windows Server by its year alone - and no 2025 template
laybody="$("$py" - <<'EOPY'
import json
d = ("Approval is required. Steps for the new web tier.\n\n1.  Build new web tier :  ab01lay01 (front end)\n"
     "a.  Platform team : spin up new 2025 VM / ab01lay01 / CPU :  CORE.2  / RAM : 2 GB.  / HDD'S C: /120  Location: Site One\n\n"
     "1.  Build new web tier :  ab01lay02\n"
     "a.  Platform team : spin up new 2025 VM / ab01lay02 /  CPU :  CORE.2  / RAM : 2 GB.  / HDD'S C: /120 Location: Site Two")
print(json.dumps({"number": "CHGN0007101", "short_description": "Windows Server deployment - Server 2025", "description": d,
                  "state": "-1", "approval": "approved", "assignment_group": "Change Board"}))
EOPY
)"
chgl="$(newrec change_request "$laybody")"
ctl="$(newrec change_task "{\"short_description\": \"Platform team to deploy VM (CPU, Storage, Memory, OS image and location)\", \"change_request\": \"$chgl\", \"assignment_group\": \"Linux Operations\"}")"
layw='{"vm_deploy_plain_words": true, "vm_deploy_templates": ["rhel9-gold", "win2022-pxe"], "vm_deploy_pxe_templates": ["win2022-pxe"],
       "vm_deploy_name_rules": [{"match": "ab01*", "cluster": "DC0_C0", "datacenter": "DC0"}], "vm_deploy_sites": {}}'
run "a change laid out per server asking for Server 2025, only a 2022 template: a question naming Windows Server 2025, never the 2022 one (dry run)" \
    fail vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$ctl" -e "$rules" -e "$layw" \
    -- "the operating system Windows Server 2025" "no template here is for it"
run "...with vm_deploy_plain_templates {server 2025: win2022-pxe}: two VMs, 2 vCPU, 2 GB, C: 120 GB, placed by the name rule (dry run)" ok \
    vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$ctl" -e "$rules" -e "$layw" -e '{"vm_deploy_plain_templates": {"server 2025": "win2022-pxe"}}' \
    -- "vm_name: ab01lay01, ab01lay02   (from the words 'spin up new 2025 VM / ab01lay01'" "cpu: 2   (from the words 'CPU :  CORE.2'" \
       "disks_gb: 120   (from the words 'HDD'S C: /120'" "template: win2022-pxe   (from the words" \
       "2 VMs (ab01lay01, ab01lay02) ready to build - dry run" "ab01lay01: ready to build, cluster DC0_C0" "ab01lay02: ready to build, cluster DC0_C0"
act_says '{"vm_name": {"value": "ab01lay01, ab01lay02", "evidence": "spin up new 2025 VM / ab01lay01 ... spin up new 2025 VM / ab01lay02"},
           "os": {"value": "Windows Server 2025", "evidence": "new 2025 VM"}, "template": {"value": "win2022-pxe", "evidence": "new 2025 VM"},
           "cpu": {"value": 2, "evidence": "CPU :  CORE.2"}, "questions": ["Which vCenter?"]}'
n5=$(wc -l < "$work/sn.jsonl")
run "GenAI on, no approval: it names the 2022 template for a Server 2025 change - dropped, the job asks which template, nothing built" fail \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$ctl" -e "$rules" -e "$genai" -e "$actvars" -e "$layw" -e vm_deploy_genai_approval=false \
    -- "DROPPED: template 'win2022-pxe': it is for Windows Server 2022, the ticket asks for Windows Server 2025" \
       "GENAI NOTE (not sent to the requester): Which vCenter?" "QUESTION: the ticket asks for the operating system Windows Server 2025"
sed -n "$((n5 + 1)),\$p" "$work/sn.jsonl" | grep '"comments"' | grep -q 'Windows Server 2025' && ! sed -n "$((n5 + 1)),\$p" "$work/sn.jsonl" | grep -q 'Which vCenter' \
    && ! VMWARE_PORT=$port "$py" "$here/vcsim.py" state | grep -q '"ab01lay01"' \
    && echo "ok   -   ...the requester is asked which template; GenAI's note not sent; no VM" || { echo "FAIL -   ...2025 question / built"; fails=$((fails + 1)); }
# name rules: the VM's name picks the cluster (the template is on DC0_C0; DC0_H0 is a standalone host)
rules='{"vm_deploy_templates": ["rhel9-*"], "vm_deploy_wait_ip": 3, "vm_deploy_wait_customization": 60,
        "vm_deploy_name_rules": [{"match": "*AB01*", "cluster": "DC0_H0"}, {"match": "*CD02*", "cluster": "DC0_C0"}]}'
inc12="$(newticket $'vm_name: xyab01web\ntemplate: rhel9-gold')"
run "a name rule: a name with AB01 in it goes to its cluster (DC0_H0)" ok vm_deploy_from_ticket.yml -e vm_deploy_ticket="$inc12" \
    -e "$rules" -- "cluster: DC0_H0   (from name rule *AB01*)" "xyab01web deployed"
inc13="$(newticket $'vm_name: XYCD02WEB\ntemplate: rhel9-gold')"
run "...and a name with CD02 in it (upper case) to the other one (DC0_C0)" ok vm_deploy_from_ticket.yml -e vm_deploy_ticket="$inc13" \
    -e "$rules" -- "cluster: DC0_C0   (from name rule *CD02*)" "XYCD02WEB deployed"
VMWARE_PORT=$port "$py" - <<'EOPY' && echo "ok   -   ...each VM is on its rule's cluster" || { echo "FAIL -   ...name rule placement"; fails=$((fails + 1)); }
import os, sys
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
vms = {x.name: x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view}
sys.exit(0 if vms["xyab01web"].resourcePool.parent.name == "DC0_H0" and vms["XYCD02WEB"].resourcePool.parent.name == "DC0_C0" else 1)
EOPY
# template names as people write them: another case (vCenter's exact name is found), a short name
inc14="$(newticket $'vm_name: casetest01\ntemplate: RHEL9-GOLD')"
run "a template written in another case: found by vCenter's exact name (dry run)" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inc14" -e "$rules" -- "casetest01 ready to build in" "rhel9-gold"
inc15="$(newticket $'vm_name: aliastest01\ntemplate: Gold')"
run "a template by its short name (vm_deploy_template_aliases, dry run)" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$inc15" -e "$rules" -e '{"vm_deploy_template_aliases": {"gold": "rhel9-gold"}}' \
    -- "template: rhel9-gold" "short name 'Gold'" "aliastest01 ready to build in"
# ---- the deploy settings finder (read-only), over both vCenters: the second one has no template ----
run "deploy settings finder: clusters, templates, folders and the lines to paste, both vCenters" ok vm_deploy_inventory.yml \
    -e "{\"vmware_vcenters\": [\"$vc2\"]}" \
    -- "DATACENTER DC0   (vCenter 127.0.0.1)" "  CLUSTER DC0_C0: " "  STANDALONE HOST DC0_H0: " "  TEMPLATE rhel9-gold: " \
       "vm_deploy_templates: ['rhel9-gold'" "{match: '*CHANGE-ME*', cluster: 'DC0_C0', datacenter: 'DC0', vcenter: '127.0.0.1'}" \
       "LOOK AT: datacenter $vc2 / DC0 has no template" '"vm_deploy_inventory"'
before_vms="$(VMWARE_PORT=$port "$py" "$here/vcsim.py" state | "$py" -c "import json,sys; print(len(json.load(sys.stdin)))")"
run "deploy settings finder as a dry run (Check): the same, nothing changed" ok vm_deploy_inventory.yml --check -- "  TEMPLATE win2022-pxe: "
after_vms="$(VMWARE_PORT=$port "$py" "$here/vcsim.py" state | "$py" -c "import json,sys; print(len(json.load(sys.stdin)))")"
[ "$before_vms" = "$after_vms" ] && echo "ok   -   ...nothing created" || { echo "FAIL -   ...the finder changed vCenter"; fails=$((fails + 1)); }
"$py" - "$work/sn.jsonl" <<'EOPY' && echo "ok   - every note written on a ticket has real line breaks (no backslash-n as text)" || { echo "FAIL - a ticket note has a literal backslash-n"; fails=$((fails + 1)); }
import json, sys
bad, multi = [], 0
for l in open(sys.argv[1]):
    r = json.loads(l)
    for k, v in (r.get("body") or {}).items() if isinstance(r.get("body"), dict) else []:
        if isinstance(v, str):
            bad += [v[:120]] if "\\n" in v else []
            multi += "\n" in v
print("\n".join(bad))
sys.exit(0 if not bad and multi >= 5 else 1)
EOPY
# ---- a change laid out per server at two sites in two vCenters: each line its own CPU, memory and disks;
# its Location (a site's name, or its words in vm_deploy_plain_sites) its site - and so its vCenter ----
VMWARE_PORT=$port2 "$py" - <<'EOPY' || { echo "ABORT - template on the second vCenter"; exit 1; }
import os, time
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
src = [v for v in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if v.name == "DC0_C0_RP0_VM0"][0]
t = src.CloneVM_Task(folder=src.parent, name="rhel9-gold", spec=vim.vm.CloneSpec(location=vim.vm.RelocateSpec(), powerOn=False, template=True))
while t.info.state not in ("success", "error"):
    time.sleep(0.1)
assert t.info.state == "success", t.info.error
EOPY
twobody="$("$py" - <<'EOPY'
import json
d = ("Approval is required. Steps for the new app tier.\n\n"
     "a.  Platform team : spin up new RHEL 9 VM / ab01xy05a / CPU :  CORE.1  / RAM : 1 GB.  / HDD'S C: /40  Location: North Campus\n\n"
     "a.  Platform team : spin up new RHEL 9 VM / ab01xy05b / CPU :  CORE.2  / RAM : 2 GB.  / HDD'S C: /60, D: /10 Location: SiteTwo")
print(json.dumps({"number": "CHGN0007201", "short_description": "New app tier", "description": d,
                  "state": "-1", "approval": "approved", "assignment_group": "Change Board"}))
EOPY
)"
chgs="$(newrec change_request "$twobody")"
cts="$(newrec change_task "{\"short_description\": \"Platform team to deploy VM\", \"change_request\": \"$chgs\", \"assignment_group\": \"Linux Operations\"}")"
twosites="{\"vm_deploy_plain_words\": true, \"vm_deploy_templates\": [\"rhel9-gold\"], \"vm_deploy_assignment_group\": \"Linux Operations\",
           \"vm_deploy_wait_ip\": 3, \"vm_deploy_wait_customization\": 60, \"vmware_vcenters\": [\"$vc2\"],
           \"vm_deploy_sites\": {\"Site One\": {\"vcenter\": \"127.0.0.1\", \"cluster\": \"DC0_C0\"}, \"Site Two\": {\"vcenter\": \"$vc2\", \"cluster\": \"DC0_C0\"}},
           \"vm_deploy_plain_sites\": {\"north campus\": \"Site One\"},
           \"vm_deploy_name_rules\": [{\"match\": \"ab01xy05*\", \"sites\": [\"Site One\", \"Site Two\"]}]}"
run "a change laid out per server, a name rule for two sites: each VM its line's size, its Location's vCenter (dry run)" ok \
    vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$cts" -e "$twosites" \
    -- "cpu: ab01xy05a: 1; ab01xy05b: 2" "memory_gb: ab01xy05a: 1; ab01xy05b: 2" "disks_gb: ab01xy05a: 40; ab01xy05b: 60, 10" \
       "site: ab01xy05a: Site One; ab01xy05b: Site Two" "vcenter: ab01xy05a: 127.0.0.1; ab01xy05b: $vc2" \
       "2 VMs (ab01xy05a, ab01xy05b) ready to build - dry run"
run "...a Location no site has: a question naming the sites, nothing built (dry run)" fail \
    vm_deploy_from_ticket.yml --check -e vm_deploy_ticket="$cts" -e "$twosites" -e '{"vm_deploy_plain_sites": {}}' \
    -- "the ticket does not say where ab01xy05a goes - Site One or Site Two: write it on its line, e.g. 'Location: Site One'"
run "...built: each VM in its own vCenter" ok vm_deploy_from_ticket.yml -e vm_deploy_ticket="$cts" -e "$twosites" \
    -- "2 VMs (ab01xy05a, ab01xy05b) deployed" "ab01xy05a: deployed" "ab01xy05b: deployed"
"$py" - "$port" "$port2" <<'EOPY' && echo "ok   -   ...ab01xy05a: 1 vCPU, 1024 MB, 40 GB in the first vCenter; ab01xy05b: 2 vCPU, 2048 MB, 60 + 10 GB in the second" \
    || { echo "FAIL -   ...the two-site VMs"; fails=$((fails + 1)); }
import sys
from pyVim.connect import SmartConnect
from pyVmomi import vim


def vms(port):
    si = SmartConnect(host="127.0.0.1", port=int(port), user="user", pwd="pass", disableSslCertValidation=True)
    c = si.RetrieveContent()
    return {x.name: x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view}


def shape(v):
    return (v.config.hardware.numCPU, v.config.hardware.memoryMB,
            sorted((d.capacityInKB // 1048576 for d in v.config.hardware.device if isinstance(d, vim.vm.device.VirtualDisk)), reverse=True))


one, two = vms(sys.argv[1]), vms(sys.argv[2])
print(shape(one["ab01xy05a"]) if "ab01xy05a" in one else "-", shape(two["ab01xy05b"]) if "ab01xy05b" in two else "-")
sys.exit(0 if "ab01xy05b" not in one and "ab01xy05a" not in two and shape(one["ab01xy05a"]) == (1, 1024, [40])
         and shape(two["ab01xy05b"]) == (2, 2048, [60, 10]) else 1)
EOPY
unset GENAI_KEY FAKE_ACT_OUT FAKE_ACT_CONFIG
# ---- the service picked at launch (vm_deploy_service): words in the VM's notes, each VM built joins its AAP
# inventory and group (a fake AAP: tests/servicenow/aapmock.py - inventory "Linux servers" has a source with Overwrite on)
aap_port=$((port + 43)); aap_port2=$((port + 44))
AAPMOCK_LOG="$work/aap.jsonl" AAPMOCK_INV_LOG="$work/inv.jsonl" AAPMOCK_OVERWRITE=1 "$py" "$repo/tests/servicenow/aapmock.py" "$aap_port" >/dev/null 2>&1 &
aap_pid=$!
AAPMOCK_LOG="$work/aap2.jsonl" AAPMOCK_INV_LOG="$work/inv2.jsonl" AAPMOCK_INV_FAIL=1 "$py" "$repo/tests/servicenow/aapmock.py" "$aap_port2" >/dev/null 2>&1 &
aap_pid2=$!
for p_ in $aap_port $aap_port2; do for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$p_") 2>/dev/null && break; sleep 0.1; done; done
svcs='{"vm_deploy_services": {"web": {"inventory": "Linux servers", "group": "web", "note": "Web server for the test."},
       "nogrp": {"inventory": "Linux servers", "group": "nope"}, "test": {"note": "Test box."}}, "vm_deploy_inventory_name": "{name}.example.mil"}'
export CONTROLLER_HOST="http://127.0.0.1:$aap_port" CONTROLLER_USERNAME=admin CONTROLLER_PASSWORD=goodpw
nsn() { wc -l < "$work/sn.jsonl"; }
ninv() { cat "$work/inv.jsonl" 2>/dev/null | wc -l; }
patches_since() { tail -n +"$(($1 + 1))" "$work/sn.jsonl" | grep -c '"PATCH"'; }
svc1="$(newticket $'vm_name: svc01\ntemplate: rhel9-gold')"
n1=$(nsn)
run "service: one not in vm_deploy_services - refused before the ticket is read or written" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$svc1" -e "$rules" -e "$svcs" -e vm_deploy_service=webb \
    -- "Nothing was built or written on the ticket: service webb is not one of vm_deploy_services (nogrp, test, web)"
run "service: its group is not in the AAP inventory - refused before anything is built or written, saying what to create" fail \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$svc1" -e "$rules" -e "$svcs" -e vm_deploy_service=nogrp \
    -- "service nogrp (vm_deploy_services): inventory Linux servers has no group nope: create it in AAP"
(unset CONTROLLER_HOST; run "service with an inventory, no AAP credential: refused before anything is built" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$svc1" -e "$rules" -e "$svcs" -e vm_deploy_service=web \
    -- 'No AAP connection: attach a credential of type \"Red Hat Ansible Automation Platform\"') || fails=$((fails + 1))
[ "$(patches_since "$n1")" = 0 ] && echo "ok   -   ...nothing written on the ticket" || { echo "FAIL -   ...a refused service wrote on the ticket"; fails=$((fails + 1)); }
run "service, dry run: what it would do in AAP, the Overwrite warning; nothing added" ok vm_deploy_from_ticket.yml --check \
    -e vm_deploy_ticket="$svc1" -e "$rules" -e "$svcs" -e vm_deploy_service=WEB \
    -- "AAP inventory Linux servers, group web: would be added as svc01.example.mil" \
       "WARNING: inventory Linux servers is filled by source core file with Overwrite on" 'Service: web - in the VM notes: \"Web server for the test.\"'
[ "$(ninv)" = 0 ] && echo "ok   -   ...nothing added in AAP" || { echo "FAIL -   ...the dry run added to AAP"; fails=$((fails + 1)); }
n1=$(nsn)
run "service web: svc01 built, its notes say the service, it joins AAP inventory Linux servers, group web" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$svc1" -e "$rules" -e "$svcs" -e vm_deploy_service=web \
    -- "VM deploy $svc1: svc01 deployed" "AAP inventory Linux servers, group web: added as svc01.example.mil"
"$py" - "$work/inv.jsonl" "$svc1" <<'EOPY' && echo "ok   -   ...AAP: added with its ticket and service, then joined the group" || { echo "FAIL -   ...AAP inventory"; cat "$work/inv.jsonl"; fails=$((fails + 1)); }
import json, sys
log = [json.loads(l) for l in open(sys.argv[1])]
a = log[0]
sys.exit(0 if len(log) == 2 and a["added"] == "svc01.example.mil" and a["inventory"] == 7 and a["variables"]["deployed_ticket"] == sys.argv[2]
         and a["variables"]["deployed_service"] == "web" and "ansible_host" not in a["variables"] and a["description"].startswith("Built by AAP job 4711")
         and log[1]["joined"] == "web" else 1)
EOPY
VMWARE_PORT=$port "$py" - "$svc1" <<'EOPY' && echo "ok   -   ...the VM's notes: the ticket's line, then the template, the job and the service, one line each" || { echo "FAIL -   ...VM notes"; fails=$((fails + 1)); }
import os, re, sys
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
v = [x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if x.name == "svc01"][0]
a = v.config.annotation or ""
lines = a.split("\n")
print(lines)
sys.exit(0 if len(lines) == 4 and re.match(r"^%s - built \d{4}-\d{2}-\d{2}$" % re.escape(sys.argv[1]), lines[0])
         and lines[1:] == ["Template: rhel9-gold", "AAP job 4711 (operator1)", "Service: Web server for the test."] else 1)
EOPY
"$py" - "$work/sn.jsonl" "$n1" <<'EOPY' && echo "ok   -   ...the ticket's result note says the service and the AAP inventory" || { echo "FAIL -   ...result note"; fails=$((fails + 1)); }
import json, sys
notes = [json.loads(l)["body"].get("work_notes", "") for l in list(open(sys.argv[1]))[int(sys.argv[2]):] if '"PATCH"' in l]
r = [n for n in notes if n.startswith("[AAP] VM svc01 deployed")]
sys.exit(0 if r and "\nService: web\nAAP inventory Linux servers, group web: added as svc01.example.mil" in r[-1] else 1)
EOPY
n2=$(ninv)
run "service web, the same ticket again: svc01 left as it is, already in AAP - nothing added twice" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$svc1" -e "$rules" -e "$svcs" -e vm_deploy_service=web \
    -- "AAP inventory Linux servers, group web: svc01.example.mil is in it already"
[ "$(ninv)" = "$n2" ] && echo "ok   -   ...nothing added in AAP" || { echo "FAIL -   ...added twice"; fails=$((fails + 1)); }
svc2="$(newticket $'vm_name: svc02, app01\ntemplate: rhel9-gold')"
n2=$(ninv)
run "service, two VMs, vCenter refuses one (its name exists): nothing built, nothing added in AAP" fail vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$svc2" -e "$rules" -e "$svcs" -e vm_deploy_service=web \
    -- "Nothing was built: app01: a VM named app01 already exists"
[ "$(ninv)" = "$n2" ] && echo "ok   -   ...nothing added in AAP" || { echo "FAIL -   ...added though nothing was built"; fails=$((fails + 1)); }
svc5="$(newticket $'vm_name: svc02, svc05\ntemplate: rhel9-gold')"
n1=$(nsn)
run "service, two VMs: each joins AAP right after its build, each note says so" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$svc5" -e "$rules" -e "$svcs" -e vm_deploy_service=web \
    -- "svc02 - AAP inventory Linux servers, group web: added as svc02.example.mil" "svc05 - AAP inventory Linux servers, group web: added as svc05.example.mil"
"$py" - "$work/sn.jsonl" "$n1" <<'EOPY' && echo "ok   -   ...each VM's note has its own AAP line" || { echo "FAIL -   ...per-VM notes"; fails=$((fails + 1)); }
import json, sys
notes = [json.loads(l)["body"].get("work_notes", "") for l in list(open(sys.argv[1]))[int(sys.argv[2]):] if '"PATCH"' in l]
ok = all(any(n.startswith("[AAP] VM %s deployed" % v) and "\nAAP inventory Linux servers, group web: added as %s.example.mil" % v in n for n in notes)
         for v in ("svc02", "svc05"))
sys.exit(0 if ok else 1)
EOPY
svc6="$(newticket $'vm_name: svc06\ntemplate: rhel9-gold')"
n1=$(nsn); n2=$(ninv)
run "service, the workflow's propose step: the plan note says where it would go in AAP; nothing built, nothing added" ok \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$svc6" -e "$rules" -e "$svcs" -e vm_deploy_service=web -e vm_deploy_phase=propose \
    -- "would be added as svc06.example.mil"
"$py" - "$work/sn.jsonl" "$n1" <<'EOPY' && echo "ok   -   ...the plan note" || { echo "FAIL -   ...plan note"; fails=$((fails + 1)); }
import json, sys
notes = [json.loads(l)["body"].get("work_notes", "") for l in list(open(sys.argv[1]))[int(sys.argv[2]):] if '"PATCH"' in l]
sys.exit(0 if any(n.startswith("[AAP] Checked") and "\n- Service: web\n- AAP inventory Linux servers, group web: would be added as svc06.example.mil" in n
                  for n in notes) else 1)
EOPY
if [ "$(ninv)" = "$n2" ] && ! state svc06 "1" >/dev/null 2>&1; then echo "ok   -   ...nothing built or added"; else echo "FAIL -   ...the propose step built or added"; fails=$((fails + 1)); fi
svc3="$(newticket $'vm_name: svc03\ntemplate: rhel9-gold')"
CONTROLLER_HOST="http://127.0.0.1:$aap_port2" run "service, AAP refuses the host (HTTP 403): the VM is built, the ticket closed, a WARNING says add it by hand" ok \
    vm_deploy_from_ticket.yml -e vm_deploy_ticket="$svc3" -e "$rules" -e "$svcs" -e vm_deploy_service=web \
    -e '{"vm_deploy_done_fields": {"state": "6", "close_notes": "VM deployed"}}' \
    -- "VM deploy $svc3: svc03 deployed" "WARNING: AAP inventory Linux servers, group web: NOT added - AAP refused to add it to inventory Linux servers (HTTP 403)" \
       "Add svc03.example.mil by hand" "Ticket closed: close_notes = VM deployed, state = 6"
"$py" - "$work/sn.jsonl" "$svc3" <<'EOPY' && echo "ok   -   ...said on the ticket, and the ticket closed after it" || { echo "FAIL -   ...403 note / close"; fails=$((fails + 1)); }
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if '"PATCH"' in l]
rows = rows[-3:]
note = [r for r in rows if "NOT added - AAP refused" in r["body"].get("work_notes", "")]
close = [r for r in rows if r["body"].get("state") == "6"]
sys.exit(0 if note and close and rows.index(note[0]) < rows.index(close[0]) else 1)
EOPY
svc4="$(newticket $'vm_name: svc04\ntemplate: rhel9-gold')"
(unset CONTROLLER_HOST; run "service with the notes only (no inventory): no AAP credential needed" ok vm_deploy_from_ticket.yml \
    -e vm_deploy_ticket="$svc4" -e "$rules" -e "$svcs" -e vm_deploy_service=test -- "VM deploy $svc4: svc04 deployed" 'Service: test - in the VM notes: \"Test box.\"') \
    || fails=$((fails + 1))
check "  ...its notes have the service's words on their own line, last" svc04 "v['annotation'].split('\\n')[1:]" "['Template: rhel9-gold', 'AAP job 4711 (operator1)', 'Service: Test box.']"
kill "$aap_pid2" 2>/dev/null
unset CONTROLLER_HOST CONTROLLER_USERNAME CONTROLLER_PASSWORD

# A second datastore lets the standalone and approved builds choose different destinations.
plan_port=$((port + 8))
name="$name3" port="$plan_port" fresh 2
make_deploy_template "$plan_port"
plan_chg="$(newrec change_request '{"number":"CHG0030001","description":"named vm-app01, RHEL 9 or Windows Server 2022","state":"-1","approval":"approved","u_owner_group":"APP-TEAM-1"}')"
plan_ct="$(newrec change_task "{\"number\":\"CTASK0030002\",\"change_request\":\"$plan_chg\",\"short_description\":\"to deploy\"}")"
plan_opts='{"vm_deploy_plain_words":true,"vm_deploy_templates":["rhel9-gold","Windows Server 2022"],
            "vm_deploy_owner_field":"u_owner_group","vm_deploy_notes_also":["tasks"],"vm_deploy_notes_tasks_query":"short_descriptionLIKEto deploy",
            "vm_deploy_mem_target_pct":0,"vm_deploy_datastores":["LocalDS_0","LocalDS_1"],"vm_deploy_customize":false,"vm_deploy_wait_ip":0}'
plan_run() { RUN_PORT=$plan_port run "$1" "$2" vm_deploy_from_ticket.yml -e vm_deploy_ticket="$plan_chg" -e "$plan_opts" "${@:3}"; }
plan_run "two OS answers stop the change before approval" fail -e vm_deploy_phase=propose -- "more than one operating system"
"$py" - "$work/out.txt" "$work/sn.jsonl" <<'EOPY' || { echo "FAIL - stopped change plan"; fails=$((fails + 1)); }
import json, sys
plan = next(json.loads(l.strip()[5:])["vm_deploy_plan"] for l in open(sys.argv[1]) if l.strip().startswith("RUN: {"))
assert plan["state"] == "stopped" and plan["counts"]["stops"] > 0 and plan["phase"] == "propose"
assert any(r["key"] == "template" and r["kind"] == "stop" for r in plan["vms"][0]["rows"])
assert plan["comment"].startswith("[AAP] We cannot build this VM yet")
assert any(json.loads(l).get("body", {}).get("comments", "").startswith(plan["comment"]) for l in open(sys.argv[2]) if '"PATCH"' in l)
EOPY
setrec change_request "$plan_chg" '{"description":"vm_name: vm-app01\ntemplate: rhel9-gold\ncluster: DC0_C0\nmemory_gb: 16"}'
plan_run "no approved placement means no build" fail -e vm_deploy_phase=build -- "the approved plan has no placement for VM vm-app01"
STATE_PORT=$plan_port state vm-app01 "1" >/dev/null 2>&1 && { echo "FAIL - built without placement"; fails=$((fails + 1)); }
nplan=$(wc -l < "$work/sn.jsonl")
plan_run "publish the checked change with its memory warning" ok -e vm_deploy_phase=propose \
    -e '{"vm_deploy_datastores":["LocalDS_0"]}' -- "WARNING:" "IP by DHCP" "from the ticket: description"
"$py" - "$work/out.txt" "$work/sn.jsonl" "$nplan" "$plan_ct" <<'EOPY' || { echo "FAIL - checked change plan"; fails=$((fails + 1)); }
import json, sys
stats = next(json.loads(l.strip()[5:]) for l in open(sys.argv[1]) if l.strip().startswith("RUN: {"))
p = stats["vm_deploy_plan"]
assert p["state"] == "ready" and p["ticket"] == "CHG0030001" and p["tasks"] == [sys.argv[4]]
assert p["counts"]["warnings"] == stats["site_approval_summary"]["counts"]["warning"] == 1
rows = {r["key"]: r for r in p["vms"][0]["rows"]}
assert rows["cluster"]["level"] == "warning" and rows["datastore"]["kind"] == "job"
assert rows["datastore"]["value"] == "LocalDS_0" and rows["owner"]["value"] == "APP-TEAM-1"
notes = [json.loads(l)["body"].get("work_notes", "") for l in open(sys.argv[2]).readlines()[int(sys.argv[3]):] if '"PATCH"' in l]
assert len(notes) == 2 and notes[0] == notes[1] and notes[0].startswith("[AAP] Checked - ready to build")
assert " - WARNING: " in notes[0] and "- Datastore: LocalDS_0   (chosen by the job:" in notes[0]
assert any("IP by DHCP" in line for line in stats["vm_report"]["lines"])
EOPY
other_ds='{"vm_deploy_defaults":{"datastore":"LocalDS_1"}}'
plan_run "a standalone dry run would now use the other datastore" ok --check -e "$other_ds" -- "- Datastore: LocalDS_1"
plan_run "build in the approved place with the approved warning" ok -e vm_deploy_phase=build -e "$other_ds" -- "vm-app01 deployed"
VMWARE_PORT=$plan_port "$py" - <<'EOPY' || { echo "FAIL - approved VM placement or owner"; fails=$((fails + 1)); }
import os
from pyVim.connect import SmartConnect
from pyVmomi import vim
vc = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
content = vc.RetrieveContent()
vm = next(v for v in content.viewManager.CreateContainerView(content.rootFolder, [vim.VirtualMachine], True).view if v.name == "vm-app01")
assert [ds.name for ds in vm.datastore] == ["LocalDS_0"]
assert vm.config.annotation.splitlines()[1:3] == ["Template: rhel9-gold", "Owner: APP-TEAM-1"]
EOPY
# Reuse the change and its CTASK with a fresh inventory. The earlier build already owns this VM name.
name="$name3" port="$plan_port" fresh 2
make_deploy_template "$plan_port"
setrec change_request "$plan_chg" '{"description":"vm_name: vm-app01\ntemplate: rhel9-gold\ncluster: DC0_C0\ndatastore: LocalDS_0\nmemory_gb: 1"}'
plan_run "propose with both mounted datastores in the shortlist" ok -e vm_deploy_phase=propose -e awx_job_id=4813 \
    -e vm_deploy_mem_target_pct=80 -- '"vm_deploy_shortlist"'
"$py" - "$work/out.txt" "$work/placement.json" <<'EOPY' || { echo "FAIL - placement shortlist"; fails=$((fails + 1)); }
import json, sys
stats = next(json.loads(l.strip()[5:]) for l in open(sys.argv[1]) if l.strip().startswith("RUN: {"))
short = stats["vm_deploy_shortlist"]
assert short["version"] == 1 and str(short["job"]) == "4813" and short["ticket"] == "CHG0030001"
assert short["digest"] == stats["vm_deploy_plan"]["digest"]
vm = short["vms"]["vm-app01"]
cluster = next(c for c in vm["clusters"] if c["group"] == "plan" and c["name"] == "DC0_C0")
key = "|".join(cluster[k] for k in ("vcenter", "datacenter", "name"))
assert {d["name"] for d in vm["datastores"][key] if d["fits"]} == {"LocalDS_0", "LocalDS_1"}
folder = next(r["value"] for r in stats["vm_deploy_plan"]["vms"][0]["rows"] if r["key"] == "folder")
change = dict(vm_name="vm-app01", vcenter=cluster["vcenter"], cluster=cluster["name"], datastore="LocalDS_1", folder=folder)
with open(sys.argv[2], "w") as f:
    json.dump(dict(vm_deploy_placement=[change], vm_deploy_placement_by="DOE.JANE.Q.1234567890", vm_deploy_checked_job="4813"), f)
EOPY
placement_run() {
    RUN_PORT=$plan_port run "$1" "$2" vm_deploy_placement.yml -e vm_deploy_ticket="$plan_chg" -e "$plan_opts" \
        -e vm_deploy_mem_target_pct=80 -e awx_job_id=4820 -e "@$work/placement.json" "${@:3}"
}
nplan=$(nsn)
"$py" - "$work/placement.json" "$work/two-placements.json" <<'EOPY'
import json, sys
with open(sys.argv[1]) as f:
    first, = json.load(f)["vm_deploy_placement"]
with open(sys.argv[2], "w") as f:
    json.dump({"vm_deploy_placement": [first, dict(first, vm_name="vm-app02")]}, f)
EOPY
placement_run "refuse two VMs in one placement job" fail -e "@$work/two-placements.json" -- "Save one VM at a time"
[ "$(patches_since "$nplan")" = 0 ] || { echo "FAIL - two-VM placement wrote a note"; fails=$((fails + 1)); }
placement_run "refuse LocalDS_1 outside the datastore allow-list" fail -e '{"vm_deploy_datastores":["LocalDS_0"]}' -- "not in vm_deploy_datastores"
[ "$(patches_since "$nplan")" = 0 ] || { echo "FAIL - refused placement wrote a note"; fails=$((fails + 1)); }
"$py" - "$work/out.txt" <<'EOPY' || { echo "FAIL - refused placement artifact"; fails=$((fails + 1)); }
import json, sys
result = next(json.loads(l.strip()[5:]) for l in open(sys.argv[1]) if l.strip().startswith("RUN: {"))["vm_deploy_placement_change"]
assert result["ok"] is False and result["launch_note"] == "not written" and "vm_deploy_datastores" in result["error"]
EOPY
nplan=$(nsn)
placement_run "change to LocalDS_1 before approval" ok -- '"vm_deploy_placement_change"'
"$py" - "$work/sn.jsonl" "$nplan" "$work/out.txt" <<'EOPY' || { echo "FAIL - changed placement notes or artifact"; fails=$((fails + 1)); }
import json, sys
writes = [json.loads(l) for l in open(sys.argv[1]).readlines()[int(sys.argv[2]):] if '"PATCH"' in l]
assert [w["path"].split("/")[-2] for w in writes] == ["change_request", "change_task"]
notes = [w["body"]["work_notes"] for w in writes]
assert notes[0] == notes[1] and notes[0].startswith("[AAP] Placement changed - VM vm-app01")
assert "for AAP job 4813" in notes[0] and "- Datastore: LocalDS_1   (changed by the approver:" in notes[0]
result = next(json.loads(l.strip()[5:]) for l in open(sys.argv[3]) if l.strip().startswith("RUN: {"))["vm_deploy_placement_change"]
assert result["ok"] is True and result["launch_note"] == "written" and result["vms"][0]["datastore"] == "LocalDS_1"
EOPY
plan_run "build on the datastore recorded by the placement change" ok -e vm_deploy_phase=build -e vm_deploy_checked_job=4813 \
    -e vm_deploy_mem_target_pct=80 -- "vm-app01 deployed"
VMWARE_PORT=$plan_port "$py" - <<'EOPY' || { echo "FAIL - VM built on the wrong datastore"; fails=$((fails + 1)); }
import os
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
vm = next(v for v in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if v.name == "vm-app01")
assert [d.name for d in vm.datastore] == ["LocalDS_1"]
EOPY
# Check the same approved change against an empty destination again.
name="$name3" port="$plan_port" fresh 2
make_deploy_template "$plan_port"
no_touch() { plan_run "$1" "$2" -e vm_deploy_phase=no_touch "${@:3}"; }
nplan=$(nsn)
no_touch "preview the clean change" ok --check -e vm_deploy_mem_target_pct=80 -- "would build"
no_touch "preview the change above the target" ok --check -- "would send to approval:"
[ "$(patches_since "$nplan")" = 0 ] || { echo "FAIL - preview wrote to ServiceNow"; fails=$((fails + 1)); }

no_touch "the warning needs approval but the deploy has no AAP connection" fail -- "vm_deploy_approval_workflow"
"$py" - "$work/out.txt" "$work/sn.jsonl" "$nplan" <<'EOPY' || { echo "FAIL - missing credential was not recorded"; fails=$((fails + 1)); }
import json, sys
stats = next(json.loads(l.strip()[5:]) for l in open(sys.argv[1]) if l.strip().startswith("RUN: {"))
result = stats["vm_deploy_plan"]["no_touch"]
assert result["outcome"] == "failed" and result["workflow_job"] is None
writes = [json.loads(l) for l in open(sys.argv[2]).readlines()[int(sys.argv[3]):] if '"PATCH"' in l]
assert any("/change_request/" in w["path"] and "vm_deploy_approval_workflow" in w["body"]["work_notes"] for w in writes)
EOPY
STATE_PORT=$plan_port state vm-app01 "1" >/dev/null 2>&1 && { echo "FAIL - built without the fallback credential"; fails=$((fails + 1)); }

nplan=$(nsn)
CONTROLLER_HOST="http://127.0.0.1:$aap_port" CONTROLLER_OAUTH_TOKEN=goodtoken no_touch "send the warning to approval" ok -e awx_workflow_job_id=4813 -- "Sent to approval"
"$py" - "$work/out.txt" "$work/sn.jsonl" "$nplan" "$work/aap.jsonl" <<'EOPY' || { echo "FAIL - approval handoff"; fails=$((fails + 1)); }
import json, sys
stats = next(json.loads(l.strip()[5:]) for l in open(sys.argv[1]) if l.strip().startswith("RUN: {"))
plan = stats["vm_deploy_plan"]
result = plan["no_touch"]
assert plan["phase"] == "no_touch" and result["outcome"] == "sent_to_approval"
assert result["why"] == plan["warnings"] and "target 0%" in result["why"][0]
launch, = [json.loads(l) for l in open(sys.argv[4])]
assert launch["workflow"] == 42 and launch["extra_vars"] == {"vm_deploy_ticket": "CHG0030001", "vm_deploy_handoff_from": "4813"}
assert result["workflow_job"] == launch["job"]
writes = [json.loads(l) for l in open(sys.argv[2]).readlines()[int(sys.argv[3]):] if '"PATCH"' in l]
assert sorted(w["path"].split("/")[-2] for w in writes) == ["change_request", "change_task"]
note = writes[0]["body"]["work_notes"]
assert note == writes[1]["body"]["work_notes"] and note.startswith("[AAP] Not built without a person (AAP job 4711):")
assert result["why"][0] in note and note.endswith("The approval workflow was started: AAP job %d." % launch["job"])
assert result["why"][0] in stats["vm_report"]["lines"] and "Sent to approval" in stats["vm_report"]["subject"]
EOPY
STATE_PORT=$plan_port state vm-app01 "1" >/dev/null 2>&1 && { echo "FAIL - built a VM sent to approval"; fails=$((fails + 1)); }

# its own fake AAP: one that starts the workflow but ignores vm_deploy_handoff_from (the second one stopped after the service cases)
aap_port3=$((port + 48))
AAPMOCK_IGNORE_ORIGIN=1 AAPMOCK_LOG="$work/aap3.jsonl" "$py" "$repo/tests/servicenow/aapmock.py" "$aap_port3" >/dev/null 2>&1 &
aap_pid3=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$aap_port3") 2>/dev/null && break; sleep 0.1; done
CONTROLLER_HOST="http://127.0.0.1:$aap_port3" CONTROLLER_OAUTH_TOKEN=goodtoken no_touch "cancel a child started without its origin" fail \
    -e awx_workflow_job_id=4813 -- "was started without its origin and was canceled"
kill "$aap_pid3" 2>/dev/null
"$py" - "$work/aap3.jsonl" <<'EOPY' || { echo "FAIL - handoff cancellation"; fails=$((fails + 1)); }
import json, sys
launch, cancel = [json.loads(line) for line in open(sys.argv[1])][-2:]
assert launch["extra_vars"] == {"vm_deploy_ticket": "CHG0030001"}
assert cancel == {"canceled": launch["job"]}
EOPY

nplan=$(nsn)
no_touch "build a clean change without approval" ok -e vm_deploy_mem_target_pct=80 -- "vm-app01 deployed"
STATE_PORT=$plan_port state vm-app01 "1" >/dev/null || { echo "FAIL - no VM after clean no-touch run"; fails=$((fails + 1)); }
"$py" - "$work/out.txt" "$work/sn.jsonl" "$nplan" <<'EOPY' || { echo "FAIL - clean build plan or notes"; fails=$((fails + 1)); }
import json, sys
stats = next(json.loads(l.strip()[5:]) for l in open(sys.argv[1]) if l.strip().startswith("RUN: {"))
plan = stats["vm_deploy_plan"]
assert plan["no_touch"] == {"outcome": "built", "why": [], "workflow_job": None} and stats["vm_deploy"]["built"]
writes = [json.loads(l) for l in open(sys.argv[2]).readlines()[int(sys.argv[3]):] if '"PATCH"' in l]
for table in ("change_request", "change_task"):
    notes = [w["body"]["work_notes"] for w in writes if "/" + table + "/" in w["path"] and "work_notes" in w["body"]]
    assert notes[0].startswith("[AAP] Checked - building without an approval (AAP job 4711, ticket text %s): the plan is clean" % plan["digest"])
    assert "vm_name: vm-app01" in notes[0] and notes[1].startswith("[AAP] VM vm-app01 deployed")
EOPY
kill "$aap_pid" 2>/dev/null
"$engine" rm -f "$name3" >/dev/null

unset SN_HOST SN_USERNAME SN_PASSWORD
kill "$sn_pid" 2>/dev/null

# ---- health report: a third simulator with 2 datacenters, 2 clusters each and a standalone host each;
# HA on for DC0_C0 (admission control off), DC1_C0 in vCLS retreat mode, host DC0_C1_H1 disconnected (and vCenter's
# event of it); vcsim cannot say a host's clock or NTP setting: "?", and no clock problem ----
port3=$((port + 9))
"$engine" run -d --name "$name3" -p "127.0.0.1:$port3:8989" "$image" -l 0.0.0.0:8989 -api-version 8.0 \
    -dc 2 -cluster 2 -host 2 -standalone-host 1 -vm 1 >/dev/null || { echo "ABORT - could not start the third $image"; exit 1; }
VMWARE_PORT=$port3 "$py" "$here/vcsim.py" health || { echo "ABORT - vcsim health"; exit 1; }
n0="$(nmail)"
RUN_PORT=$port3 run "health report: every datacenter, cluster and host; retreat mode and a disconnected host critical, HA off a warning" \
    ok vm_health_report.yml -e "$mail" \
    -- "VMware health report: 2 critical, 3 warning(s) - 2 datacenter(s), 4 cluster(s), 10 host(s)" \
       "vSphere Cluster Services (vCLS) in retreat mode: DRS is not working" "config.vcls.clusters.domain-c" \
       "Disconnected from vCenter since 20" "UTC (vCenter's event)" "vSphere HA is off: the VMs of a failed host are not restarted" \
       "HA admission control is off" '"vm_health"' '"problems"' "emailed"
eml="$(lastmail)"; getpart html "$eml" > "$work/hl.html"; getpart plain "$eml" > "$work/hl.txt"
if [ "$(nmail)" = $((n0 + 1)) ] && subject "$eml" | grep -qx "\[AAP\] VMware health: 2 critical, 3 warnings" \
   && grep -Eq "^CRITICAL +DC1_C0 +DC1 +2 of 2 +OFF +on +RETREAT MODE" "$work/hl.txt" \
   && grep -Eq "^CRITICAL +DC0_C1 +DC0 +1 of 2 \(1 not connected\) +OFF" "$work/hl.txt" \
   && grep -Eq "^OK +DC0_C0 +DC0 +2 of 2 +on, admission control off +on +normal" "$work/hl.txt" \
   && grep -Eq "^CRITICAL +DC0_C1_H1 +DC0_C1 +DC0 +disconnected" "$work/hl.txt" && grep -Eq "^OK +DC1_H0 +\(standalone\) +DC1 +connected" "$work/hl.txt" \
   && grep -Eq "^Status +Host +.* +Up \(days\) +Clock +ESXi +Alarms" "$work/hl.txt" \
   && grep -Eq "^OK +DC1_H0 +\(standalone\) +DC1 +connected +no +- +green +[-0-9%]+ +[-0-9%]+ +[-0-9.]+ +\? +8\." "$work/hl.txt" \
   && ! grep -q "Clock .* against vCenter's:" "$work/hl.txt" \
   && grep -q 'bgcolor="#b91c1c"[^>]*>RETREAT MODE<' "$work/hl.html" && grep -q 'bgcolor="#b45309"[^>]*>OFF<' "$work/hl.html" \
   && grep -q 'bgcolor="#fee2e2"' "$work/hl.html" && grep -q '>Needs attention' "$work/hl.html"; then
    echo "ok   -   ...the email: clusters with HA, DRS, vCLS coloured, every host by datacenter and cluster, a text copy"
else
    echo "FAIL -   ...health email"; head -60 "$work/hl.txt"; fails=$((fails + 1))
fi
# network drops: vcsim's 5-minute statistics are at level 1 and its counters have no samples - the last hour is read,
# every host and powered-on VM, nothing dropped, and the note says how to get the past day
if grep -q "^Network drops and errors" "$work/hl.txt" && grep -q "[0-9]* host(s) and [0-9]* powered-on VM(s) read" "$work/hl.txt" \
   && grep -q "the last hour (the hosts' real-time statistics)" "$work/hl.txt" && grep -q "the 5-minute interval to level 2" "$work/hl.txt" \
   && grep -q "^- No dropped packets and no network errors." "$work/hl.txt" && ! grep -q "network: [0-9]* warning" "$work/hl.txt"; then
    echo "ok   -   ...the network drops and errors: every host and VM read from vCenter's statistics, the level-1 note"
else
    echo "FAIL -   ...network drops section"; sed -n '/^Network drops/,/^$/p' "$work/hl.txt" | head -20; fails=$((fails + 1))
fi
# 1.65.0: the cluster heat grid - on the website (atlas) a row per cluster and per datacenter's standalone hosts, a card
# per host; the email the numbers and the Hosts not OK box, no grid; the workbook Clusters by day; the artifact vm_heat
mkdir -p "$work/heatweb"
RUN_PORT=$port3 run "health report: the cluster heat grid on the website, the numbers in the email and the workbook" ok vm_health_report.yml \
    -e "$mail" -e "{\"report_web_dest\": \"$work/heatweb\", \"report_email_xlsx\": true}" \
    -- '"vm_heat": {' "10 host(s): " "No run about a week ago: nothing marked new yet." "emailed"
page="$(find "$work/heatweb" -name latest.html | head -1)"
eml="$(lastmail)"
if [ -n "$page" ] && [ "$(grep -o '<div class="hg-row">' "$page" | wc -l)" = 6 ] && [ "$(grep -o 'class="hg-h s-' "$page" | wc -l)" = 10 ] \
   && grep -q 'class="hg-h s-critical" role="listitem" data-tip="DC0_C1_H1' "$page" \
   && getpart plain "$eml" | grep -q "^Clusters: CPU and memory over 30 days" && getpart plain "$eml" | grep -q "^Hosts not OK: [0-9]" \
   && ! getpart html "$eml" | grep -q 'class="hg-' \
   && "$py" - "$eml" <<'PY'
import email, io, sys, zipfile
m = email.message_from_binary_file(open(sys.argv[1], "rb"))
att = [p for p in m.walk() if (p.get_filename() or "").endswith(".xlsx")]
sys.exit(0 if att and 'name="Clusters by day"' in zipfile.ZipFile(io.BytesIO(att[0].get_payload(decode=True))).read("xl/workbook.xml").decode() else 1)
PY
then
    echo "ok   -   ...the grid on the website (6 rows, 10 cards), the numbers and the box in the email, Clusters by day in the workbook"
else
    echo "FAIL -   ...heat grid: page $page"; getpart plain "$eml" | grep -n "Hosts not OK\|Clusters: CPU" | head; fails=$((fails + 1))
fi
# the trust store report: vcsim has neither the certificate-management REST API nor ListCACertificates, so every
# store is "not read" and the job fails saying so (a real vCenter answers both); no credential refused
run "trust store report: nothing readable on vcsim - every store not read, the job fails and says so" fail vmware_trust_report.yml \
    -- "VMware trust store report: nothing could be read - 0 vCenters, 0 ESXi hosts read" "not read" \
       "no certificate API on vCenter" "does not implement: ListCACertificates"
run "trust store report, Check mode with the removal asked: the same, nothing changed" fail vmware_trust_report.yml --check \
    -e check_trust_remove=true -- "nothing could be read" "changed=0"
# report_time_zone: each time in that zone (America/Phoenix: no summer time, so always MST), then UTC's
RUN_PORT=$port3 run "health report with report_time_zone: the read time and the disconnection in that zone and UTC" ok vm_health_report.yml \
    -e report_time_zone=America/Phoenix -e vm_net_drops=false \
    -- "VMware health report: 2 critical, 3 warning(s)" " MST (" "UTC) (vCenter's event)" "Disconnected from vCenter since 20"
RUN_PORT=$port3 run "health report with a report_time_zone the EE does not know: UTC, and says so" ok vm_health_report.yml \
    -e report_time_zone=Mars/Olympus -e vm_net_drops=false \
    -- "VMware health report: 2 critical, 3 warning(s)" "report_time_zone Mars/Olympus is not a time zone this execution environment knows"
RUN_PORT=$port3 run "health report with vm_health_require_ha: false - HA off is not a warning" ok vm_health_report.yml \
    -e vm_health_require_ha=false -- "VMware health report: 2 critical - 2 datacenter(s), 4 cluster(s), 10 host(s)"
RUN_PORT=$port3 run "health report of one datacenter (vmware_datacenter)" ok vm_health_report.yml -e vmware_datacenter=DC1 \
    -- "VMware health report: 1 critical, 2 warning(s) - 1 datacenter(s), 2 cluster(s), 5 host(s)" "of datacenter DC1"
RUN_PORT=$port3 run "health report with vm_health_fail: true: a critical problem fails the job, for workflows" fail vm_health_report.yml \
    -e vm_health_fail=true -- "2 critical problem(s): DC0_C1_H1, DC1_C0" "vm_health_fail: false makes this a report only"
RUN_PORT=$port3 run "health report as a dry run (Check): the same report" ok vm_health_report.yml --check \
    -- "VMware health report: 2 critical, 3 warning(s)"
RUN_PORT=$port3 run "health report of two vCenters with the same datacenter names: nothing mixed up" ok vm_health_report.yml \
    -e "{\"vmware_vcenters\": [\"$vc2\"]}" \
    -- "VMware health report: 2 critical, 4 warning(s) - 3 datacenter(s), 5 cluster(s), 14 host(s)" "$vc2 / DC0" "127.0.0.1 / DC1"
# 1.33.0 read speed: each stage's time in the job's output; a host slow to give its clock (DC0_C0_H0) and one slow to give
# its events (DC0_C1_H1, disconnected) are given up on after vm_health_host_timeout, said as not read, the rest read -
# the slowness is a test-only stand-in (test_slow, refused without SITE_AUTOMATION_TEST_SLOW=1: never in a real run)
RUN_PORT=$port3 run "health report: each stage's read time in the job's output" ok vm_health_report.yml -e vm_net_drops=false \
    -- "read in " " s: hosts " " s, clocks " " s, events " " s, alarms " "How it was read"
t0=$(date +%s)
RUN_PORT=$port3 SITE_AUTOMATION_TEST_SLOW=1 run "health report: a host 60 s slow for its clock and one for its events: not read after 3 s, the rest read" ok \
    vm_health_report.yml -e vm_net_drops=false -e '{"_vm_test_slow": {"DC0_C0_H0": 60, "DC0_C1_H1": 60}, "vm_health_host_timeout": 3}' \
    -- "clocks: 1 host(s) gave no answer in 3 s, not read: DC0_C0_H0" "down times: 1 host(s) gave no answer in 3 s, not read: DC0_C1_H1" \
       "not everything was read in time" "Disconnected from vCenter (down time not read (no answer in 3 s))" \
       "VMware health report: 2 critical, 3 warning(s) - 2 datacenter(s), 4 cluster(s), 10 host(s)"
if [ $(( $(date +%s) - t0 )) -lt 50 ]; then echo "ok   -   ...in $(( $(date +%s) - t0 )) s, not the 60 s a slow host would take"
else echo "FAIL -   ...took $(( $(date +%s) - t0 )) s: the limit did not hold"; fails=$((fails + 1)); fi
RUN_PORT=$port3 run "health report: the test-only slow hosts refused without SITE_AUTOMATION_TEST_SLOW" fail vm_health_report.yml \
    -e vm_net_drops=false -e '{"_vm_test_slow": {"DC0_C0_H0": 60}}' -- "test_slow is for tests only: refused unless SITE_AUTOMATION_TEST_SLOW=1"
# several threads on one connection, as the module asks the hosts: each call gets its own host's answer
VMWARE_PORT=$port3 "$py" - <<'EOPY' && echo "ok   - 8 threads on one vCenter connection: every host's own answer" || { echo "FAIL - parallel answers mixed"; fails=$((fails + 1)); }
import os, threading
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
hosts = list(c.viewManager.CreateContainerView(c.rootFolder, [vim.HostSystem], True).view)
want, bad = {h._moId: h.name for h in hosts}, []
def work(chunk):
    for _ in range(20):
        for h in chunk:
            if h.name != want[h._moId]:
                bad.append(h._moId)
ts = [threading.Thread(target=work, args=(hosts[i::8],)) for i in range(8)]
[t.start() for t in ts]
[t.join() for t in ts]
assert not bad, bad
EOPY

# ---- VMware certificate renewal: vCenter's and the hosts' certificates (vcsim's expire in 2084 - the days
# to expiry raised to make them due, as a site tries the job), the incidents and the CSRs in a fake ServiceNow.
# DC0_C0_H2 may be disconnected by now (the alarms report's events): the hosts used are DC0_H0, DC0_C0_H0, DC0_C0_H1 ----
csn_port=$((port + 45)); csn_port2=$((port + 46))
SNMOCK_LOG="$work/csn.jsonl" "$py" "$repo/tests/servicenow/snmock.py" "$csn_port" >/dev/null 2>&1 &
csn_pid=$!
SNMOCK_NO_ATTACH=1 SNMOCK_LOG="$work/csn2.jsonl" "$py" "$repo/tests/servicenow/snmock.py" "$csn_port2" >/dev/null 2>&1 &
csn_pid2=$!
for p_ in $csn_port $csn_port2; do for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$p_") 2>/dev/null && break; sleep 0.1; done; done
touch "$work/csn.jsonl" "$work/csn2.jsonl"
cn() { wc -l < "$work/${1:-csn}.jsonl"; }
sent_since() {  # sent_since LOG LINE METHOD PATH-START: how many such requests after that line
    tail -n +"$(($2 + 1))" "$work/$1.jsonl" | "$py" -c "import json,sys; print(sum(1 for l in sys.stdin if json.loads(l)['method'] == '$3' and json.loads(l)['path'].startswith('$4')))"
}
run "VMware certificates, no ServiceNow credential, 30 days: every certificate read, none due" ok vmware_cert_renew.yml \
    -- "VMware certificates: 0 due within 30 days, of " "ESXi host DC0_C0_H0 (vCenter 127.0.0.1)" "vCenter 127.0.0.1 (Machine SSL certificate, https://127.0.0.1:$port)"
export SN_HOST="http://127.0.0.1:$csn_port" SN_USERNAME=api SN_PASSWORD=goodpw
n1=$(cn)
run "the certificate REPORT, every host, the days raised, the ServiceNow credential there: what the renewal would do, nothing sent" ok \
    vmware_cert_report.yml -e vmware_cert_warn_days=30000 \
    -- "VMware certificate report: " "due within 30000 days, of " "Due within 30000 days - what the renewal would do" \
       "open an incident, and make a CSR on the host" "open an incident, and make a CSR on vCenter" "The report only: nothing was sent to ServiceNow"
[ "$(sent_since csn "$n1" GET /)$(sent_since csn "$n1" POST /)$(sent_since csn "$n1" PATCH /)" = 000 ] && ! grep -q "make the CSRs" "$work/out.txt" \
    && echo "ok   -   ...not one request to ServiceNow, no CSR" || { echo "FAIL -   ...the report talked to ServiceNow"; fails=$((fails + 1)); }
run "...its timeline (cert_timeline_days raised to reach the simulator's certificates): vCenter and each cluster a row" ok vmware_cert_report.yml \
    -e vmware_cert_warn_days=30000 -e cert_timeline_days=30000 \
    -- "Certificate timeline, the next 30000 days: " "vCenter: 1 certificate, Warning" "  DC0_C0: " "ESXi hosts: 1 certificate, Warning"
# DC0_C0_H2 may be disconnected by now (the alarms report's events): 2 or 3 certificates in the cluster's row
grep -Eq '"  DC0_C0: [23] certificates, Warning"' "$work/out.txt" && echo "ok   -   ...the cluster's row: its certificates, Warning" \
    || { echo "FAIL -   ...the cluster's row"; grep -F "DC0_C0: " "$work/out.txt" | head -3; fails=$((fails + 1)); }
run "...cert_timeline: false: the report as before" ok vmware_cert_report.yml -e vmware_cert_warn_days=30000 -e cert_timeline=false -- "VMware certificate report: "
grep -q "Certificate timeline" "$work/out.txt" && { echo "FAIL -   ...cert_timeline: false still made the timeline"; fails=$((fails + 1)); } || echo "ok   -   ...no timeline line"
run "...the report of one host, 30 days" ok vmware_cert_report.yml -e vmware_cert_only=DC0_H0 -- "VMware certificate report: 0 due within 30 days, of 1"
run "...the certificate inventory files (cert_inventory_files): vCenter and every host, with fingerprints and tier" ok vmware_cert_report.yml \
    -e cert_inventory_files=true -e "cert_inventory_dir=$work/inventory" -- "certificates (vmware) in $work/inventory/vmware-certificates.csv"
"$py" - "$work/inventory/vmware-certificates.json" <<'EOPY' && echo "ok   -   ...each record: host, location, issuer, key, sha1, sha256, tier, in use" || { echo "FAIL -   ...the inventory records"; fails=$((fails + 1)); }
import json, sys
recs = json.load(open(sys.argv[1]))
errs = []
if not any(r["location"].startswith("vCenter Machine SSL") for r in recs): errs.append("no vCenter record")
if not any(r["location"].startswith("ESXi host (vCenter") for r in recs): errs.append("no ESXi record")
for r in recs:
    if r["source"] != "vmware" or not r["host"] or len(r["sha1"]) != 40 or len(r["sha256"]) != 64 or not r["public_key"] \
       or r["tier"] not in ("root", "intermediate", "ca-signed", "self-signed") or r["in_use"] is not True or not r["sans"] == [x for x in r["sans"] if ":" in x]:
        errs.append("record: %s" % r); break
print("\n".join("       " + e for e in errs))
sys.exit(1 if errs else 0)
EOPY
run "...with ServiceNow, 30 days: no incident" ok vmware_cert_renew.yml -- "No findings at or above warning."
[ "$(sent_since csn "$n1" POST /)" = 0 ] && echo "ok   -   ...nothing opened" || { echo "FAIL -   ...opened at 30 days"; fails=$((fails + 1)); }
cdays='{"vmware_cert_warn_days": 30000, "vmware_cert_only": "dc0_h0"}'
run "VMware certificates, dry run with the days raised (every one due) and one host: what it would do, nothing sent" ok vmware_cert_renew.yml --check \
    -e "$cdays" -- "would open: DC0_H0: ESXi host certificate" "DC0_H0 | DC0_H0.csr | would make the CSR, and would open a ticket and attach it" \
    "VMware certificates (dry run): 1 due within 30000 days, of 1" "Left out (vmware_cert_only)"
[ "$(sent_since csn "$n1" POST /)$(sent_since csn "$n1" PATCH /)" = 00 ] && echo "ok   -   ...nothing sent" || { echo "FAIL -   ...the dry run sent"; fails=$((fails + 1)); }
run "...the incident only (vmware_cert_make_csr: false): opened, no CSR made" ok vmware_cert_renew.yml -e "$cdays" -e vmware_cert_make_csr=false \
    -- "opened: INC" "SKIPPED | DC0_H0 | ESXi host DC0_H0 (vCenter 127.0.0.1) | vmware_cert_make_csr: false - the incident only"
"$py" - "$work/csn.jsonl" "$n1" <<'EOPY' && echo "ok   -   ...one incident: the host, check vmware_certs, the days used, where to look" || { echo "FAIL -   ...the incident"; fails=$((fails + 1)); }
import json, sys
rows = [json.loads(l) for l in list(open(sys.argv[1]))[int(sys.argv[2]):]]
new = [r["body"] for r in rows if r["method"] == "POST" and r["path"] == "/api/now/table/incident"]
d = new[0]["description"] if len(new) == 1 else ""
sys.exit(0 if new[0]["short_description"].startswith("[site-health] DC0_H0: ESXi host certificate") and "Check: vmware_certs" in d
         and "vmware_cert_warn_days (30000 days)" in d and "Configure > System > Certificate" in d and ":vmware_certs:" in new[0]["correlation_id"]
         and not [r for r in rows if r["path"].startswith("/api/now/attachment/file")] else 1)
EOPY
n1=$(cn)
run "...then with the CSR: the host makes it, it is attached to the same incident with what to do next" ok vmware_cert_renew.yml -e "$cdays" \
    -- "updated: INC" "| DC0_H0 | DC0_H0-" ".csr | attached" "CSR made"
"$py" - "$work/csn.jsonl" "$n1" <<'EOPY' && echo "ok   -   ...the CSR attached, the work note: the host keeps the key, ESXi's install steps" || { echo "FAIL -   ...CSR attachment / note"; fails=$((fails + 1)); }
import json, re, sys
rows = [json.loads(l) for l in list(open(sys.argv[1]))[int(sys.argv[2]):]]
att = [r for r in rows if r["method"] == "POST" and r["path"] == "/api/now/attachment/file"]
notes = [r["body"].get("work_notes", "") for r in rows if r["method"] == "PATCH"]
note = [n for n in notes if n.startswith("Certificate renewal")]
sys.exit(0 if len(att) == 1 and re.match(r"^DC0_H0-[0-9a-f]{8}\.csr$", att[0]["query"]["file_name"]) and "BEGIN CERTIFICATE REQUEST" in att[0]["body"]["raw"]
         and not [r for r in rows if r["method"] == "POST" and r["path"] == "/api/now/table/incident"]
         and note and "New key: made by the host and kept on it" in note[0] and "CSR is generated by ESXi (Private key embedded)" in note[0]
         and "vpxd.certmgmt.mode to custom" in note[0] else 1)
EOPY
n1=$(cn)
run "...again: its CSR is on the incident - no second CSR (it would replace the key that waits)" ok vmware_cert_renew.yml -e "$cdays" \
    -- "already attached" "CSR on the ticket already"
grep -q "make the CSRs.*\]" "$work/out.txt" && grep -A1 "make the CSRs" "$work/out.txt" | grep -q skipping && [ "$(sent_since csn "$n1" POST /api/now/attachment)" = 0 ] \
    && echo "ok   -   ...no CSR made, nothing attached" || { echo "FAIL -   ...a second CSR"; fails=$((fails + 1)); }
n1=$(cn)
run "...back to 30 days: the test incident is noted as cleared" ok vmware_cert_renew.yml -- "noted as cleared: INC"
[ "$(sent_since csn "$n1" POST /)" = 0 ] && echo "ok   -   ...nothing opened" || { echo "FAIL -   ...opened at 30 days"; fails=$((fails + 1)); }
run "VMCA-signed (vmware_cert_vmca_issuers): an incident that says renew it in vCenter, no CSR" ok vmware_cert_renew.yml \
    -e '{"vmware_cert_warn_days": 30000, "vmware_cert_only": "DC0_C0_H1", "vmware_cert_vmca_issuers": ["*acme co*"]}' \
    -- "opened: INC" "SKIPPED | DC0_C0_H1 | ESXi host DC0_C0_H1 (vCenter 127.0.0.1) | signed by vCenter's own CA (VMCA): renew it in" "VMCA (vCenter's own CA)"
run "vCenter's own certificate: the simulator has no certificate API - the job fails, saying so (its incident is open)" fail vmware_cert_renew.yml \
    -e '{"vmware_cert_warn_days": 30000, "vmware_cert_only": "127.0.0.1"}' \
    -- "opened: INC" "vCenter 127.0.0.1 has no certificate API" "Machine SSL Certificate > Generate Certificate Signing Request"
SN_HOST="http://127.0.0.1:$csn_port2" run "the attachment refused (as .csr and as .txt): the CSR goes in the work note, the job fails" fail \
    vmware_cert_renew.yml -e '{"vmware_cert_warn_days": 30000, "vmware_cert_only": "DC0_C0_H0"}' -- "the attachment was refused (HTTP 403), as a .txt file too"
n1=$(cn csn2)
SN_HOST="http://127.0.0.1:$csn_port2" run "...again: the CSR in the work note counts - no second CSR" ok vmware_cert_renew.yml \
    -e '{"vmware_cert_warn_days": 30000, "vmware_cert_only": "DC0_C0_H0"}' -- "CSR on the ticket already"
[ "$(sent_since csn2 "$n1" POST /api/now/attachment)" = 0 ] && echo "ok   -   ...nothing attached again" || { echo "FAIL -   ...a second CSR"; fails=$((fails + 1)); }
(unset SN_HOST; run "no ServiceNow credential, certificates due: no CSR (nothing would record it)" ok vmware_cert_renew.yml -e "$cdays" \
    -- "NOT CONNECTED - what would be opened" "no ServiceNow API credential: the CSR is made only with its ticket") || fails=$((fails + 1))
(unset SN_HOST; run "...vmware_cert_csr_without_servicenow: true makes it and prints it" ok vmware_cert_renew.yml -e "$cdays" \
    -e vmware_cert_csr_without_servicenow=true -- "NOT CONNECTED - the CSRs to hand to the PKI" "BEGIN CERTIFICATE REQUEST") || fails=$((fails + 1))
run "a near-miss setting name (vm_cert_warn_days): refused before anything is read, naming the right one" fail vmware_cert_report.yml \
    -e vm_cert_warn_days=498 -- "vm_cert_warn_days: not a setting of this job" "vmware_cert_warn_days"
run "vmware_cert_only that matches nothing: refused, nothing sent" fail vmware_cert_renew.yml -e vmware_cert_only=nosuchhost \
    -- "vmware_cert_only (nosuchhost) matches none of the vCenters and hosts read"
(unset SN_HOST; RUN_PORT=$port3 run "a host that is not connected: listed as not checked, the job stays green" ok vmware_cert_renew.yml \
    -- "1 not checked" "DC0_C1_H1" "not connected (disconnected)") || fails=$((fails + 1))
# cert_renew_servicenow: catalog - the CSR ordered from the PKI's catalog item, no incident; the request is the CSR's record
csn_port3=$((port + 47))
SNMOCK_LOG="$work/csn3.jsonl" "$py" "$repo/tests/servicenow/snmock.py" "$csn_port3" >/dev/null 2>&1 &
csn_pid3=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$csn_port3") 2>/dev/null && break; sleep 0.1; done
: > "$work/csn3.jsonl"
export SN_HOST="http://127.0.0.1:$csn_port3"
ccat='{"vmware_cert_warn_days": 30000, "vmware_cert_only": "DC0_H0", "cert_renew_servicenow": "catalog",
       "cert_renew_catalog_item": "DoD PKI Certificate Request", "cert_renew_catalog_variables": {"requested_for": "jdoe", "contact_method": "email"}}'
run "catalog, dry run: it would make the CSR and order it - no incident, nothing sent" ok vmware_cert_renew.yml --check -e "$ccat" \
    -- "DC0_H0 | DC0_H0.csr | would make the CSR, and order it"
[ "$(sent_since csn3 0 POST /)$(sent_since csn3 0 PATCH /)" = 00 ] && echo "ok   -   ...nothing sent" || { echo "FAIL -   ...the dry run sent"; fails=$((fails + 1)); }
n1=$(cn csn3)
run "catalog, bad department: fails preflight with close-name suggestion BEFORE making any CSR" fail vmware_cert_renew.yml \
    -e '{"vmware_cert_warn_days": 30000, "vmware_cert_only": "DC0_H0", "cert_renew_servicenow": "catalog", "cert_renew_catalog_item": "DoD PKI Certificate Request", "cert_renew_catalog_variables": {"requested_for": "jdoe", "contact_method": "email", "department": "DIV_OPS"}}' \
    -- "did you mean Cyber Operations Division (DIV_OPS1)" "nothing was changed"
! grep -q "make the CSRs" "$work/out.txt" && [ "$(sent_since csn3 "$n1" POST /)" = 0 ] \
    && echo "ok   -   ...preflight stopped before CSR generation and sent nothing" || { echo "FAIL -   ...CSR step ran after bad catalog"; fails=$((fails + 1)); }
run "catalog: the host makes the CSR, it is ordered - one request, the CSR in its question, no incident" ok vmware_cert_renew.yml -e "$ccat" \
    -- "ORDERED RITM" "| DC0_H0 | DC0_H0-" "the CSR is in the request (its question csr_file)"
"$py" - "$work/csn3.jsonl" <<'EOPY' && echo "ok   -   ...one order; the CSR named for the host and the certificate's expiry; no incident" || { echo "FAIL -   ...the order"; fails=$((fails + 1)); }
import json, re, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
orders = [r for r in rows if r["path"].endswith("/order_now")]
ups = [r for r in rows if r["method"] == "POST" and r["path"] == "/api/now/attachment/file"]
sys.exit(0 if len(orders) == 1 and orders[0]["body"]["variables"].get("csr_file") and len(ups) == 1
         and re.match(r"^DC0_H0-[0-9a-f]{8}-exp[0-9]{8}\.csr$", ups[0]["query"]["file_name"]) and "BEGIN CERTIFICATE REQUEST" in ups[0]["body"]["raw"]
         and not [r for r in rows if "/table/incident" in r["path"]] else 1)
EOPY
ritm_v="$(grep -oE 'ORDERED RITM[0-9]+' "$work/out.txt" | head -1 | grep -oE 'RITM[0-9]+')"
n1=$(cn csn3)
run "catalog, again: its request is the CSR's record - no second CSR, no second order" ok vmware_cert_renew.yml -e "$ccat" \
    -- "its CSR is on $ritm_v (Open, attached: DC0_H0-" "ORDERED ALREADY | DC0_H0"
grep -A1 "make the CSRs" "$work/out.txt" | grep -q skipping && [ "$(sent_since csn3 "$n1" POST /)" = 0 ] \
    && echo "ok   -   ...no CSR made, nothing sent" || { echo "FAIL -   ...a second CSR or order"; fails=$((fails + 1)); }
sid_v="$(curl -s -u api:goodpw "$SN_HOST/api/now/table/sc_req_item?sysparm_query=number=$ritm_v" | "$py" -c 'import json, sys; print(json.load(sys.stdin)["result"][0]["sys_id"])')"
curl -s -u api:goodpw -X PATCH -H 'Content-Type: application/json' -d '{"state": "7"}' "$SN_HOST/api/now/table/sc_req_item/$sid_v" >/dev/null
n1=$(cn csn3)
run "catalog, its request cancelled (Closed Skipped): a new CSR (a new key on the host), and a new order" ok vmware_cert_renew.yml -e "$ccat" \
    -- "ORDERED RITM" "| DC0_H0 | DC0_H0-" "the CSR is in the request"
[ "$(sent_since csn3 "$n1" POST /api/sn_sc/servicecatalog)" = 1 ] && ! grep -q "ORDERED RITM.*$ritm_v" "$work/out.txt" \
    && echo "ok   -   ...one new order, not the cancelled one" || { echo "FAIL -   ...the new order"; fails=$((fails + 1)); }
# ---- VMware certificate install (playbooks/vmware_cert_install_check.yml -> approval -> vmware_cert_install_approved.yml):
# the "PKI" signs the CSR of DC0_H0's request and puts the certificate on it; the check finds it, holds it while
# vpxd.certmgmt.mode is not custom, hands on the plan; the approved job installs it on the host and notes the request.
# vcsim has no certificate REST API (vCenter's own certificate, the trusted roots): tests/test_vmware_modules.py.
vstats() {  # the set_stats the approval hands on, from the last run
    "$py" - "$work/out.txt" <<'EOPY'
import json, sys
lines = [l for l in open(sys.argv[1]) if l.startswith("\tRUN: ")]
print(json.dumps(json.loads(lines[0][len("\tRUN: "):]) if lines else {}))
EOPY
}
certmode() {  # certmode VALUE - vCenter's vpxd.certmgmt.mode
    VMWARE_PORT=$port "$py" - "$1" <<'EOPY'
import ssl, sys
from pyVim.connect import SmartConnect, Disconnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(__import__("os").environ["VMWARE_PORT"]), user="user", pwd="pass",
                  sslContext=ssl._create_unverified_context())
si.RetrieveContent().setting.UpdateOptions(changedValue=[vim.option.OptionValue(key="vpxd.certmgmt.mode", value=sys.argv[1])])
Disconnect(si)
EOPY
}
hostcert() {  # hostcert HOST - the issuer and expiry vCenter shows for the host's certificate
    VMWARE_PORT=$port "$py" - "$1" <<'EOPY'
import os, ssl, sys
from pyVim.connect import SmartConnect, Disconnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", sslContext=ssl._create_unverified_context())
c = si.RetrieveContent()
h = [x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.HostSystem], True).view if x.name == sys.argv[1]][0]
i = h.configManager.certificateManager.certificateInfo
print("%s | %s" % (i.issuer, i.notAfter.strftime("%Y-%m-%d %H:%M")))
Disconnect(si)
EOPY
}
csearch='{"vmware_cert_only": "DC0_H0", "vmware_cert_install_trust_check": false, "vmware_cert_install_search": true, "vmware_cert_install_tls_verify": false}'
cinst='{"vmware_cert_install_trust_check": false, "vmware_cert_install_tls_verify": false}'
run "certificate install, check: no request named and the search off (the default) - refused, nothing read" fail \
    vmware_cert_install_check.yml -- "Which request? Give its number - vmware_cert_install_ritm"
run "...a request number that is not one: refused" fail vmware_cert_install_check.yml -e vmware_cert_install_ritm=12345 \
    -- 'vmware_cert_install_ritm is ' '12345' ": a requested item's number"   # 2.16 prints the quotes as \"
run "...a request ServiceNow does not have: said, nothing read in vCenter" fail vmware_cert_install_check.yml \
    -e vmware_cert_install_ritm=RITM9999999 -- "No requested item RITM9999999 in ServiceNow"
run "...the cancelled request (Closed Skipped): said, nothing to install" ok vmware_cert_install_check.yml -e "$cinst" \
    -e "vmware_cert_install_ritm=$(echo "$ritm_v" | tr 'A-Z' 'a-z')" -- "CLOSED | DC0_H0 | ESXi host | $ritm_v"
run "...the search switched on (vmware_cert_install_search): DC0_H0's request has no certificate yet - WAITING, nothing handed on" ok \
    vmware_cert_install_check.yml -e "$csearch" -- "WAITING | DC0_H0 | ESXi host | RITM" "no certificate for this key on it yet"
[ "$(vstats)" = "{}" ] && echo "ok   -   ...no plan handed on" || { echo "FAIL -   ...a plan: $(vstats | head -c 200)"; fails=$((fails + 1)); }
# the PKI: the CSR from the live request, signed by a test CA; only the certificate (.cer, DER), named like the host
# (not like the CSR: it must still be read) - its CA in a CA bundle (cert_install_ca_bundle), as the DoD PKI's
issued="$("$py" - "$SN_HOST" "$work" <<'EOPY'
import base64, datetime, json, sys, urllib.request
from cryptography import x509
from cryptography.x509.oid import NameOID
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
base, work = sys.argv[1], sys.argv[2]
def call(method, path, data=None, ctype="application/json"):
    r = urllib.request.Request(base + path, data=data, method=method,
                               headers={"Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode(), "Content-Type": ctype})
    raw = urllib.request.urlopen(r).read()
    return raw if path.endswith("/file") else json.loads(raw or b"{}").get("result")
atts = call("GET", "/api/now/attachment?sysparm_query=" + urllib.request.quote("file_nameSTARTSWITHDC0_H0-^table_nameINsc_req_item,ZZ_YYsc_req_item"))
live = []
for a in atts:
    r = call("GET", "/api/now/table/sc_req_item/%s" % a["table_sys_id"])
    if r and str(r.get("state")) not in ("4", "7"):
        live.append((a, r))
a, ritm = live[-1]
csr = x509.load_pem_x509_csr(call("GET", "/api/now/attachment/%s/file" % a["sys_id"]))
now = datetime.datetime.now(datetime.timezone.utc)
cakey = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test PKI CA")])
ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(cakey.public_key()).serial_number(7)
      .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=900))
      .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
      .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True).sign(cakey, hashes.SHA256()))
# the names of the certificate in use (vcsim's: example.com, 127.0.0.1, ::1) - fewer would be held for a person
import ipaddress
sans = x509.SubjectAlternativeName([x509.DNSName("DC0_H0"), x509.DNSName("example.com"), x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                                    x509.IPAddress(ipaddress.ip_address("::1"))])
leaf = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(name).public_key(csr.public_key()).serial_number(0x5A17)
        .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=397)).add_extension(sans, False)
        .sign(cakey, hashes.SHA256()))
from cryptography.hazmat.primitives.serialization import pkcs7
with open(work + "/pki-bundle.p7b", "wb") as fh:
    fh.write(pkcs7.serialize_certificates([ca], serialization.Encoding.DER))
call("POST", "/api/now/attachment/file?table_name=sc_req_item&table_sys_id=%s&file_name=DC0_H0-issued.cer" % ritm["sys_id"],
     leaf.public_bytes(serialization.Encoding.DER), "application/pkix-cert")
print("%s %s" % (ritm["number"], leaf.not_valid_after_utc.strftime("%Y-%m-%d %H:%M")))
EOPY
)"
iritm="${issued%% *}"; iexp="${issued#* }"
run "...the PKI put it on the request; the request named: vCenter's vpxd.certmgmt.mode is not custom - HELD, nothing handed on" ok \
    vmware_cert_install_check.yml -e "$cinst" -e "vmware_cert_install_ritm=$iritm" -- "HELD | DC0_H0 | ESXi host | $iritm | vCenter 127.0.0.1's vpxd.certmgmt.mode is vmca, not custom"
[ "$(vstats)" = "{}" ] && echo "ok   -   ...no plan handed on" || { echo "FAIL -   ...a plan while held"; fails=$((fails + 1)); }
certmode custom
run "...custom, only the .cer and no CA bundle: HELD - no CA chain, the bundle named" ok vmware_cert_install_check.yml \
    -e "vmware_cert_install_ritm=$iritm" -- "HELD | DC0_H0 | ESXi host | $iritm | no CA chain came with the certificate" "cert_install_ca_bundle"
run "...with the CA bundle, but vCenter's trusted roots cannot be read (no certificate API): HELD, says so" ok vmware_cert_install_check.yml \
    -e "vmware_cert_install_ritm=$iritm" -e "cert_install_ca_bundle=$work/pki-bundle.p7b" \
    -- "HELD | DC0_H0 | ESXi host | $iritm | vCenter 127.0.0.1's trusted roots could not be read"
run "...vmware_cert_install_trust_check: false - READY: NEEDS APPROVAL, the plan handed on" fail vmware_cert_install_check.yml -e "$cinst" \
    -e "vmware_cert_install_ritm=$iritm" \
    -- "READY | DC0_H0 | ESXi host | $iritm | install it on the host" "the new one: serial 5A17, expires $iexp UTC (from DC0_H0-issued.cer)" \
       "no maintenance mode" "NEEDS APPROVAL: 1 certificate(s) to install - DC0_H0 (ESXi host, $iritm)"
"$py" -c 'import json,sys; p=json.load(sys.stdin)["vmware_cert_install_plan"]; sys.exit(0 if len(p) == 1 and p[0]["chain"] == [] else 1)' <<< "$(vstats)" \
    && echo "ok   -   ...only the .cer on the request: no chain" || { echo "FAIL -   ...a chain without a bundle: $(vstats | head -c 300)"; fails=$((fails + 1)); }
run "...with a CA bundle (cert_install_ca_bundle): its chain from the bundle" fail vmware_cert_install_check.yml -e "$cinst" \
    -e "vmware_cert_install_ritm=$iritm" -e "cert_install_ca_bundle=$work/pki-bundle.p7b" -e awx_workflow_job_id=95 \
    -- "READY | DC0_H0 | ESXi host | $iritm | install it on the host" "NEEDS APPROVAL: 1 certificate(s) to install"
vstats > "$work/vplan.json"
"$py" -c 'import json,sys; p=json.load(open(sys.argv[1]))["vmware_cert_install_plan"]; sys.exit(0 if len(p) == 1 and p[0]["kind"] == "esxi" and p[0]["cert"]["serial"] == "5A17" and p[0]["chain"][0]["subject"] == "CN=Test PKI CA" and p[0]["chain"][0]["from_bundle"] else 1)' "$work/vplan.json" \
    && echo "ok   -   ...the plan: the host, the issued certificate, its CA from the bundle" || { echo "FAIL -   ...the plan: $(head -c 300 "$work/vplan.json")"; fails=$((fails + 1)); }
run "...a CA bundle that is not there: the check stops, says which" fail vmware_cert_install_check.yml -e "$cinst" \
    -e "vmware_cert_install_ritm=$iritm" -e "cert_install_ca_bundle=$work/nothere.p7b" -- "cert_install_ca_bundle $work/nothere.p7b cannot be read"
before="$(hostcert DC0_H0)"
run "the approved job on its own (no plan): refused, nothing changed" fail vmware_cert_install_approved.yml -- "Nothing to install: no approved plan"
run "...the plan in another workflow: refused, nothing changed" fail vmware_cert_install_approved.yml -e "@$work/vplan.json" -e "$cinst" \
    -e awx_workflow_job_id=96 -- "did not come from this workflow's own check step (it is from workflow job 95, this is workflow job 96)"
run "...the plan outside a workflow: refused" fail vmware_cert_install_approved.yml -e "@$work/vplan.json" -e "$cinst" \
    -- "did not come from this workflow's own check step"
[ "$(hostcert DC0_H0)" = "$before" ] && echo "ok   -   ...the host keeps its certificate" || { echo "FAIL -   ...a refused plan changed the host"; fails=$((fails + 1)); }
run "...the plan, dry run: what it would do, nothing changed" ok vmware_cert_install_approved.yml --check -e "@$work/vplan.json" -e "$cinst" -e awx_workflow_job_id=95 \
    -- "WOULD INSTALL | DC0_H0"
[ "$(hostcert DC0_H0)" = "$before" ] && echo "ok   -   ...the host keeps its certificate" || { echo "FAIL -   ...the dry run changed the host"; fails=$((fails + 1)); }
certmode vmca
run "...vpxd.certmgmt.mode back to vmca after the approval: planned again, REFUSED, nothing changed" fail vmware_cert_install_approved.yml \
    -e "@$work/vplan.json" -e "$cinst" -e awx_workflow_job_id=95 -- "REFUSED | DC0_H0" "no longer ready - held" "1 not installed"
[ "$(hostcert DC0_H0)" = "$before" ] && echo "ok   -   ...the host keeps its certificate" || { echo "FAIL -   ...refused but changed"; fails=$((fails + 1)); }
certmode custom
n1=$(cn csn3)
run "...approved: installed on the host, vCenter shows it, a work note on the request" ok vmware_cert_install_approved.yml \
    -e "@$work/vplan.json" -e "$cinst" -e awx_workflow_job_id=95 -- "INSTALLED | DC0_H0" "$iritm" "installed on the host" "the host (vCenter 127.0.0.1 shows it) serves it"
[ "$(hostcert DC0_H0)" = "CN=Test PKI CA | $iexp" ] && echo "ok   -   ...vCenter shows the new certificate: the test CA's, expiring $iexp" \
    || { echo "FAIL -   ...the host's certificate: $(hostcert DC0_H0)"; fails=$((fails + 1)); }
tail -n +"$((n1 + 1))" "$work/csn3.jsonl" | "$py" -c '
import json, sys
notes = [json.loads(l)["body"].get("work_notes", "") for l in sys.stdin if json.loads(l)["method"] == "PATCH" and "/sc_req_item/" in json.loads(l)["path"]]
sys.exit(0 if len(notes) == 1 and notes[0].startswith("Installed on DC0_H0 by AAP job 4711: the certificate serial 5A17") and "kept on the host" not in notes[0] else 1)' \
    && echo "ok   -   ...one work note: what, where, by which job" || { echo "FAIL -   ...the work note"; fails=$((fails + 1)); }
run "...the same plan again: INSTALLED ALREADY, nothing done" ok vmware_cert_install_approved.yml -e "@$work/vplan.json" -e "$cinst" -e awx_workflow_job_id=95 \
    -- "INSTALLED ALREADY | DC0_H0"
run "...the check, the request named again: INSTALLED ALREADY, nothing handed on" ok vmware_cert_install_check.yml -e "$cinst" \
    -e "vmware_cert_install_ritm=$iritm" -- "INSTALLED ALREADY | DC0_H0 | ESXi host | $iritm | the host has it already"
[ "$(vstats)" = "{}" ] && echo "ok   -   ...no plan handed on" || { echo "FAIL -   ...a plan for an installed one"; fails=$((fails + 1)); }
run "...the search: the host's certificate is the new one - nothing waits" ok vmware_cert_install_check.yml -e "$csearch" \
    -- "No certificate of vCenter and its hosts waits for its install: 1 read"
# VMware - certificate request (on demand): a CSR and an order for the hosts named, now
mkdir -p "$cert_work/pending-dir"
creq="{\"cert_renew_catalog_item\": \"DoD PKI Certificate Request\", \"cert_renew_catalog_variables\": {\"requested_for\": \"jdoe\", \"contact_method\": \"email\"}, \"vmware_cert_request_maintenance\": false, \"vmware_cert_pending_dir\": \"$cert_work/pending-dir\"}"
run "certificate request: no name - refused, nothing read or sent" fail vmware_cert_request.yml -e "$creq" -- "SA-VMCERT-01: Pick the vCenter or ESXi hosts"
run "...a wildcard - refused (each name gets a CSR and a request)" fail vmware_cert_request.yml -e "$creq" -e '{"vmware_cert_request_for": ["DC0_C0_*"]}' \
    -- "Use exact host names without wildcards (DC0_C0_"
n1=$(cn csn3)
run "...dry run: what it would do, nothing made or sent" ok vmware_cert_request.yml --check -e "$creq" -e '{"vmware_cert_request_for": ["DC0_C0_H1"]}' \
    -- "DC0_C0_H1 | DC0_C0_H1.csr | would make the CSR, and order it"
[ "$(sent_since csn3 "$n1" POST /)" = 0 ] && echo "ok   -   ...nothing sent" || { echo "FAIL -   ...the dry run sent"; fails=$((fails + 1)); }
run "...a host and a name no vCenter has: refused before any CSR or order (SA-VMCERT-04)" fail \
    vmware_cert_request.yml -e "$creq" -e '{"vmware_cert_request_for": ["DC0_C0_H1", "nohost.example.mil"]}' \
    -- "SA-VMCERT-04" "nohost.example.mil"
[ "$(sent_since csn3 "$n1" POST /)" = 0 ] && echo "ok   -   ...nothing sent for the unknown host" || { echo "FAIL -   ...sent despite unknown host"; fails=$((fails + 1)); }
run "...a named host: its CSR made and ordered (its expiry years away)" ok \
    vmware_cert_request.yml -e "$creq" -e '{"vmware_cert_request_for": ["DC0_C0_H1"]}' \
    -- "ORDERED RITM" "| DC0_C0_H1 | DC0_C0_H1-"
run "...again: on order already - no second CSR (it would replace the waiting key), its request said" ok vmware_cert_request.yml -e "$creq" \
    -e '{"vmware_cert_request_for": "DC0_C0_H1"}' -- "ORDERED ALREADY" "| DC0_C0_H1 |" "launch the workflow VMware - certificate install with that number"

# ---- Targeted ESXi request -> maintenance mode -> directory + email + SN -> directory install -> TLS verify -> exit maintenance (1.148.5) ----
# 1. Host with running VMs (DC0_H0) and no DRS refuses maintenance mode with SA-VMCERT-05 and never powers anything off
run "targeted request: host with running VMs refuses maintenance mode (SA-VMCERT-05), VMs stay on" fail vmware_cert_request.yml \
    -e "$creq" -e '{"vmware_cert_request_maintenance": true, "vmware_cert_request_replace_pending": true, "vmware_cert_request_for": ["DC0_H0"]}' -- "SA-VMCERT-05"
check "  ...DC0_H0_VM0 still poweredOn" DC0_H0_VM0 "v['power']" poweredOn

# 2. Reconnect DC0_C0_H2 if disconnected and pick an empty connected host in vcsim for live maintenance enter/exit + directory + email + TLS verification
empty_host="$(VMWARE_PORT=$port "$py" - <<'EOPY'
import os, ssl, time
from pyVim.connect import SmartConnect, Disconnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", sslContext=ssl._create_unverified_context())
c = si.RetrieveContent()
hosts = c.viewManager.CreateContainerView(c.rootFolder, [vim.HostSystem], True).view
for h in hosts:
    if h.name == "DC0_C0_H2" and str(h.runtime.connectionState) != "connected":
        t = h.ReconnectHost_Task()
        for _ in range(50):
            if t.info.state in ("success", "error"):
                break
            time.sleep(0.05)
picked = ""
for h in sorted(hosts, key=lambda x: x.name):
    if h.name in ("DC0_C0_H1", "DC0_H0"):
        continue
    if str(h.runtime.connectionState) != "connected":
        continue
    running = [v for v in (h.vm or []) if str(v.runtime.powerState) == "poweredOn"]
    if not running:
        picked = h.name
        break
if not picked:
    # no empty host left by the earlier steps: empty one (the simulator's VMs) instead of skipping the section
    for h in sorted(hosts, key=lambda x: x.name):
        if h.name in ("DC0_C0_H1", "DC0_H0") or str(h.runtime.connectionState) != "connected":
            continue
        for v in [v for v in (h.vm or []) if str(v.runtime.powerState) == "poweredOn"]:
            t = v.PowerOffVM_Task()
            for _ in range(100):
                if t.info.state in ("success", "error"):
                    break
                time.sleep(0.05)
        if not [v for v in (h.vm or []) if str(v.runtime.powerState) == "poweredOn"]:
            picked = h.name
            break
print(picked)
Disconnect(si)
EOPY
)"
if [ -n "$empty_host" ]; then
    hostmaint() {
        VMWARE_PORT=$port "$py" - "$1" <<'EOPY'
import os, ssl, sys
from pyVim.connect import SmartConnect, Disconnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", sslContext=ssl._create_unverified_context())
c = si.RetrieveContent()
h = [x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.HostSystem], True).view if x.name == sys.argv[1]][0]
print(bool(h.runtime.inMaintenanceMode))
Disconnect(si)
EOPY
    }
    smtp_port=$((port + 48))
    "$py" - "$smtp_port" "$work/smtp_csr.eml" <<'EOPY' >/dev/null 2>&1 &
import socket, sys
port, out_path = int(sys.argv[1]), sys.argv[2]
srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", port))
srv.listen(5)
while True:
    c, _ = srv.accept()
    try:  # a readiness probe connects and closes at once: never let its reset kill the mock
        with c:
            c.sendall(b"220 mock.example.mil ESMTP\r\n")
            f = c.makefile("rwb", buffering=0)
            in_data, buf = False, []
            for raw in f:
                if in_data:
                    if raw == b".\r\n":
                        with open(out_path, "wb") as fh:
                            fh.write(b"".join(buf))
                        in_data = False
                        c.sendall(b"250 OK\r\n")
                    else:
                        buf.append(raw[1:] if raw.startswith(b"..") else raw)
                    continue
                cmd = raw.decode("ascii", "replace").strip().upper()
                if cmd.startswith(("EHLO", "HELO")):
                    c.sendall(b"250-mock\r\n250 OK\r\n")
                elif cmd.startswith(("MAIL FROM:", "RCPT TO:")):
                    c.sendall(b"250 OK\r\n")
                elif cmd in ("RSET", "NOOP"):                                  # the probe resets after RCPT
                    c.sendall(b"250 OK\r\n")
                elif cmd == "DATA":
                    in_data, buf = True, []
                    c.sendall(b"354 End with .\r\n")
                elif cmd == "QUIT":
                    c.sendall(b"221 Bye\r\n")
                    break
    except OSError:
        continue
EOPY
    t_smtp_pid=$!
    for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$smtp_port") 2>/dev/null && break; sleep 0.1; done

    t_dir="$cert_work/cert-dir"
    # Preflight checks: bad SN catalog (with close-name suggestion), bad SMTP relay, and unwritable dir MUST fail
    # BEFORE entering maintenance mode or making any CSR on $empty_host.
    n1=$(cn csn3)
    run "targeted request ($empty_host), bad catalog department: fails preflight before maintenance/CSR (SA-VMCERT-03)" fail \
        vmware_cert_request.yml -e "{\"cert_renew_catalog_item\": \"DoD PKI Certificate Request\",
               \"cert_renew_catalog_variables\": {\"requested_for\": \"jdoe\", \"contact_method\": \"email\", \"department\": \"DIV_OPS\"},
               \"vmware_cert_request_for\": [\"$empty_host\"], \"vmware_cert_request_maintenance\": true,
               \"vmware_cert_request_servicenow\": true, \"vmware_cert_request_dir\": \"$t_dir\",
               \"vmware_cert_request_email\": [\"pki@example.mil\"],
               \"report_email_smtp_host\": \"127.0.0.1\", \"report_email_smtp_port\": $smtp_port,
               \"report_email_security\": \"none\", \"report_email_from\": \"aap-noreply@example.mil\"}" \
        -- "SA-VMCERT-03" "did you mean Cyber Operations Division (DIV_OPS1)" "nothing was changed"
    [ "$(hostmaint "$empty_host")" = "False" ] && ! grep -q "make the CSRs" "$work/out.txt" && [ ! -d "$t_dir" ] && [ ! -f "$work/smtp_csr.eml" ] && [ "$(sent_since csn3 "$n1" POST /)" = 0 ] \
        && echo "ok   -   ...bad catalog left host out of maintenance, no CSR, no files, no email, no SN writes" \
        || { echo "FAIL -   ...bad catalog changed state"; fails=$((fails + 1)); }

    bad_smtp_port=$((port + 49))
    run "targeted request ($empty_host), unreachable email relay: fails preflight before maintenance/CSR (SA-VMCERT-10)" fail \
        vmware_cert_request.yml -e "{\"vmware_cert_request_for\": [\"$empty_host\"], \"vmware_cert_request_maintenance\": true,
               \"vmware_cert_request_servicenow\": false, \"vmware_cert_request_email\": [\"pki@example.mil\"],
               \"report_email_smtp_host\": \"127.0.0.1\", \"report_email_smtp_port\": $bad_smtp_port,
               \"report_email_security\": \"none\", \"report_email_from\": \"aap-noreply@example.mil\"}" \
        -- "SA-VMCERT-10" "Nothing was changed"
    [ "$(hostmaint "$empty_host")" = "False" ] && ! grep -q "make the CSRs" "$work/out.txt" \
        && echo "ok   -   ...bad email relay left host out of maintenance and made no CSR" \
        || { echo "FAIL -   ...bad email relay changed state"; fails=$((fails + 1)); }

    ro_dir="$cert_work/cert-dir-ro"
    mkdir -p "$ro_dir" && chmod 555 "$ro_dir"
    run "targeted request ($empty_host), unwritable directory: fails preflight before maintenance/CSR (SA-VMCERT-09)" fail \
        vmware_cert_request.yml -e "{\"vmware_cert_request_for\": [\"$empty_host\"], \"vmware_cert_request_maintenance\": true,
               \"vmware_cert_request_servicenow\": false, \"vmware_cert_request_dir\": \"$ro_dir\"}" \
        -- "SA-VMCERT-09" "is not writable" "!SA-VMCERT-21"
    chmod 755 "$ro_dir"
    [ "$(hostmaint "$empty_host")" = "False" ] && ! grep -q "make the CSRs" "$work/out.txt" \
        && echo "ok   -   ...unwritable directory left host out of maintenance and made no CSR" \
        || { echo "FAIL -   ...unwritable directory changed state"; fails=$((fails + 1)); }

    treq="{\"cert_renew_catalog_item\": \"DoD PKI Certificate Request\", \"cert_renew_catalog_variables\": {\"requested_for\": \"jdoe\", \"contact_method\": \"email\", \"department\": \"DIV_OPS1\"},
           \"vmware_cert_request_for\": [\"$empty_host\"], \"vmware_cert_request_maintenance\": true, \"vmware_cert_request_exit_maintenance\": false,
           \"vmware_cert_request_servicenow\": true, \"vmware_cert_request_dir\": \"$t_dir\",
           \"vmware_cert_request_email\": [\"pki@example.mil\"],
           \"report_email_smtp_host\": \"127.0.0.1\", \"report_email_smtp_port\": $smtp_port,
           \"report_email_security\": \"none\", \"report_email_from\": \"aap-noreply@example.mil\"}"

    run "targeted request ($empty_host), dry run: forced + maintenance + dir + email + SN, nothing changed" ok \
        vmware_cert_request.yml --check -e "$treq" -- "forced -" "would enter maintenance mode" "$empty_host"
    [ "$(hostmaint "$empty_host")" = "False" ] && [ ! -d "$t_dir/$empty_host" ] && [ ! -f "$work/smtp_csr.eml" ] \
        && echo "ok   -   ...dry run left host out of maintenance, no files, no email" || { echo "FAIL -   ...dry run changed state"; fails=$((fails + 1)); }

    run "targeted request ($empty_host), live: enters maintenance, makes CSR, orders SN, writes dir, sends email" ok \
        vmware_cert_request.yml -e "$treq" -- "ORDERED RITM" "entered maintenance mode" "forced -"
    [ "$(hostmaint "$empty_host")" = "True" ] && [ -f "$t_dir/$empty_host/$empty_host.csr" ] && [ -f "$t_dir/$empty_host/request.json" ] && [ -f "$work/smtp_csr.eml" ] \
        && echo "ok   -   ...host in maintenance mode, <host>.csr + request.json written, CSR email delivered" \
        || { echo "FAIL -   ...targeted outputs missing"; fails=$((fails + 1)); }

    "$py" - "$t_dir/$empty_host/request.json" "$work/smtp_csr.eml" "$empty_host" "$work/csn3.jsonl" <<'EOPY' \
        && echo "ok   -   ...request.json fields, department id->sys_id order answer, and email .csr attachment verified" \
        || { echo "FAIL -   ...request.json, department order, or email attachment check"; fails=$((fails + 1)); }
import email, json, sys
req = json.load(open(sys.argv[1]))
assert req["host"] == sys.argv[3] and req["ritm"].startswith("RITM") and len(req["csr_sha256"]) == 64 and len(req["public_key_sha256"]) == 64, req
msg = email.message_from_bytes(open(sys.argv[2], "rb").read())
assert (sys.argv[3] + ".csr") in [p.get_filename() for p in msg.walk() if p.get_filename()]
orders = [json.loads(l)["body"]["variables"] for l in open(sys.argv[4]) if json.loads(l)["path"].endswith("/order_now")]
assert orders and orders[-1].get("department") == "dept1" + "0" * 27, orders[-1] if orders else orders
EOPY

    # Pending guard in directory-only mode, then replace_pending
    run "targeted request ($empty_host), directory-only pending guard blocks second CSR (SA-VMCERT-19)" ok \
        vmware_cert_request.yml -e "{\"vmware_cert_request_for\": [\"$empty_host\"], \"vmware_cert_request_servicenow\": false, \"vmware_cert_request_dir\": \"$t_dir\"}" \
        -- "already"
    old_pk="$("$py" -c "import json,sys; print(json.load(open(sys.argv[1]))['public_key_sha256'])" "$t_dir/$empty_host/request.json")"
    run "targeted request ($empty_host), vmware_cert_request_replace_pending: true issues new CSR" ok \
        vmware_cert_request.yml -e "{\"vmware_cert_request_for\": [\"$empty_host\"], \"vmware_cert_request_servicenow\": false, \"vmware_cert_request_dir\": \"$t_dir\", \"vmware_cert_request_replace_pending\": true, \"vmware_cert_request_maintenance\": true}" \
        -- "already in" "forced -"
    new_pk="$("$py" -c "import json,sys; print(json.load(open(sys.argv[1]))['public_key_sha256'])" "$t_dir/$empty_host/request.json")"
    [ -n "$new_pk" ] && [ "$new_pk" != "$old_pk" ] \
        && echo "ok   -   ...replace_pending replaced pending key ($old_pk -> $new_pk)" \
        || { echo "FAIL -   ...replace_pending did not change key"; fails=$((fails + 1)); }

    # Directory install check negative cases (no ServiceNow credential needed) + valid cert + TLS handshake server
    unset SN_HOST SN_USERNAME SN_PASSWORD
    certmode custom
    # Prepare negative and valid certs in $t_dir/$empty_host
    "$py" - "$t_dir/$empty_host" "$empty_host" "$work" <<'EOPY'
import datetime, ipaddress, os, sys
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID
hdir, host, work = sys.argv[1], sys.argv[2], sys.argv[3]
csr = x509.load_pem_x509_csr(open(os.path.join(hdir, host + ".csr"), "rb").read())
now = datetime.datetime.now(datetime.timezone.utc)
cakey = rsa.generate_private_key(public_exponent=65537, key_size=2048)
cname = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "DoD Test Root")])
ca = (x509.CertificateBuilder().subject_name(cname).issuer_name(cname).public_key(cakey.public_key()).serial_number(11)
      .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=900))
      .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
      .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True).sign(cakey, hashes.SHA256()))
with open(os.path.join(work, "dir-bundle.p7b"), "wb") as f:
    f.write(pkcs7.serialize_certificates([ca], serialization.Encoding.DER))
# 1) wrong key
rk = rsa.generate_private_key(public_exponent=65537, key_size=2048)
wrong_key = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(cname).public_key(rk.public_key()).serial_number(0xBAD1)
             .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=365))
             .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), False).sign(cakey, hashes.SHA256()))
open(os.path.join(hdir, "wrong_key.cer"), "wb").write(wrong_key.public_bytes(serialization.Encoding.DER))
# 2) wrong SAN
wrong_san = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "other.example.mil")])).issuer_name(cname)
             .public_key(csr.public_key()).serial_number(0xBAD2).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=365))
             .add_extension(x509.SubjectAlternativeName([x509.DNSName("other.example.mil")]), False).sign(cakey, hashes.SHA256()))
open(os.path.join(hdir, "wrong_san.crt"), "wb").write(wrong_san.public_bytes(serialization.Encoding.PEM))
# 3) expired cert
expired = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(cname).public_key(csr.public_key()).serial_number(0xBAD3)
           .not_valid_before(now - datetime.timedelta(days=400)).not_valid_after(now - datetime.timedelta(days=1))
           .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), False).sign(cakey, hashes.SHA256()))
open(os.path.join(hdir, "expired.crt"), "wb").write(expired.public_bytes(serialization.Encoding.PEM))
# 4) untrusted root (valid SANs so it reaches the trust-anchor check)
sans = x509.SubjectAlternativeName([x509.DNSName(host), x509.DNSName("example.com"),
                                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.IPAddress(ipaddress.ip_address("::1"))])
rk2 = rsa.generate_private_key(public_exponent=65537, key_size=2048)
cname2 = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Rogue Untrusted CA")])
rogue_ca = (x509.CertificateBuilder().subject_name(cname2).issuer_name(cname2).public_key(rk2.public_key()).serial_number(99)
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=900))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True).sign(rk2, hashes.SHA256()))
untrusted = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(cname2).public_key(csr.public_key()).serial_number(0xBAD4)
             .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=365))
             .add_extension(sans, False).sign(rk2, hashes.SHA256()))
open(os.path.join(work, "untrusted.p7b"), "wb").write(pkcs7.serialize_certificates([untrusted, rogue_ca], serialization.Encoding.DER))
# 5) valid cert (save aside, place after negative checks)
valid = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(cname).public_key(csr.public_key()).serial_number(0x600D)
         .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=365))
         .add_extension(sans, False).sign(cakey, hashes.SHA256()))
open(os.path.join(work, "valid-dir.p7b"), "wb").write(pkcs7.serialize_certificates([valid, ca], serialization.Encoding.DER))
EOPY
        dcheck="{\"vmware_cert_install_source\": \"directory\", \"vmware_cert_install_dir\": \"$t_dir\",
                 \"vmware_cert_install_for\": [\"$empty_host\"], \"vmware_cert_install_trust_check\": false,
                 \"cert_install_ca_bundle\": \"$work/dir-bundle.p7b\"}"
        dcheck_trust="{\"vmware_cert_install_source\": \"directory\", \"vmware_cert_install_dir\": \"$t_dir\",
                       \"vmware_cert_install_for\": [\"$empty_host\"], \"vmware_cert_install_trust_check\": true,
                       \"cert_install_ca_bundle\": \"$work/dir-bundle.p7b\"}"
        # Test wrong_key, wrong_san, expired, untrusted root
        mv "$t_dir/$empty_host/wrong_san.crt" "$work/wrong_san.crt"
        mv "$t_dir/$empty_host/expired.crt" "$work/expired.crt"
        run "directory install check: wrong key held (SA-VMCERT-12)" ok vmware_cert_install_check.yml -e "$dcheck" -- "HELD | $empty_host" "SA-VMCERT-12"
        rm -f "$t_dir/$empty_host/wrong_key.cer"
        mv "$work/wrong_san.crt" "$t_dir/$empty_host/wrong_san.crt"
        run "directory install check: wrong SAN held (SA-VMCERT-13)" ok vmware_cert_install_check.yml -e "$dcheck" -- "HELD | $empty_host" "SA-VMCERT-13"
        rm -f "$t_dir/$empty_host/wrong_san.crt"
        mv "$work/expired.crt" "$t_dir/$empty_host/expired.crt"
        run "directory install check: expired cert held (SA-VMCERT-14)" ok vmware_cert_install_check.yml -e "$dcheck" -- "HELD | $empty_host" "SA-VMCERT-14"
        rm -f "$t_dir/$empty_host/expired.crt"
        cp "$work/untrusted.p7b" "$t_dir/$empty_host/untrusted.p7b"
        run "directory install check: untrusted root held (SA-VMCERT-15)" ok vmware_cert_install_check.yml -e "$dcheck_trust" -- "HELD | $empty_host" "SA-VMCERT-15"
        rm -f "$t_dir/$empty_host/untrusted.p7b"

        # Place valid .p7b -> READY & NEEDS APPROVAL (trust_check false since vcsim lacks /api trusted-root-chains, bundle still verified!)
        cp "$work/valid-dir.p7b" "$t_dir/$empty_host/$empty_host.p7b"
        run "directory install check: valid .p7b ready -> NEEDS APPROVAL" fail vmware_cert_install_check.yml -e "$dcheck" -e awx_workflow_job_id=195 \
            -- "READY | $empty_host" "re-read the ESXi host's served TLS certificate" "exit maintenance mode once connected and healthy" "NEEDS APPROVAL"
        vstats > "$work/dirplan.json"

        # In vcsim, GenerateCertificateSigningRequest generates an internal key whose private key never leaves vcsim,
        # so we test check-mode and live install + exit maintenance mode on vcsim here (with tls_verify=false since vcsim has no ESXi port 443),
        # while test_vmware_cert_targeted.py proves the real SSLContext TLS handshake SHA-256 verification end-to-end.
        run "directory approved install, dry run: WOULD INSTALL, host stays in maintenance" ok vmware_cert_install_approved.yml --check \
            -e "@$work/dirplan.json" -e "$dcheck" -e vmware_cert_install_tls_verify=false -e awx_workflow_job_id=195 -- "WOULD INSTALL | $empty_host"
        [ "$(hostmaint "$empty_host")" = "True" ] && echo "ok   -   ...dry run kept host in maintenance mode" || { echo "FAIL -   ...dry run exited maintenance"; fails=$((fails + 1)); }

        run "directory approved install, live: installs cert and exits maintenance mode" ok vmware_cert_install_approved.yml \
            -e "@$work/dirplan.json" -e "$dcheck" -e vmware_cert_install_tls_verify=false -e awx_workflow_job_id=195 \
            -- "INSTALLED | $empty_host" "installed on the host" "exited maintenance mode"
        [ "$(hostmaint "$empty_host")" = "False" ] && echo "ok   -   ...host exited maintenance mode cleanly" || { echo "FAIL -   ...host still in maintenance"; fails=$((fails + 1)); }
    kill "$t_smtp_pid" 2>/dev/null || true
else
    echo "FAIL - could not find an empty connected host in vcsim for targeted maintenance test"
    fails=$((fails + 1))
fi

certmode vmca
unset SN_HOST SN_USERNAME SN_PASSWORD
kill "$csn_pid" "$csn_pid2" "$csn_pid3" 2>/dev/null

# ---- the vCenter log analysis: vcsim has no DiagnosticManager, so it hands out no log - the job says so for
# vCenter and each host and fails after its report (tests/test_log_analysis.py reads made-up vpxd / hostd /
# vmkernel lines through a stand-in DiagnosticManager) ---------------------------------------------------------
run "vCenter log analysis against vcsim (no logs through its API): said for vCenter and each host, reported, fails" fail vm_log_analysis.yml \
    -e log_analysis_act=false \
    -- "does not hand out logs through its API (DiagnosticManager not implemented)" "vCenter log analysis: no warning or error" \
       "host(s) not read" "No host's logs could be read"
run "vCenter log analysis: a wrong window is refused before vCenter is read" fail vm_log_analysis.yml -e log_analysis_until=soon \
    -- "must look like 2026-10-23 08:00"

# ---- VM - ask a question (playbooks/vm_ask.yml): GenAI (the fake ACT) turns the question into a query, the job
# reads and joins; questions that ask to change something refused before GenAI; the whitelist; what the job does not
# read, said; the hardware versions counted; no key: the job's own reader
# (tests/test_vm_ask.py covers the query engine) -------------------------------------------------------------------
fresh
export GENAI_KEY=test-key FAKE_ACT_OUT="$work/act" FAKE_ACT_CONFIG="$work/act/act.json"
askact() {  # askact JSON: the fake ACT's answer is this query (or refusal), between the markers
    "$py" -c 'import json, sys; json.dump({"summary": "The query.\nBEGIN_ACT_ANALYSIS\n" + sys.argv[2] + "\nEND_ACT_ANALYSIS"}, open(sys.argv[1], "w"))' \
        "$work/act/act.json" "$1"
}
askact '{"object": "vm", "where": [{"field": "host", "op": "eq", "value": "dc0_h0"}], "join": [{"object": "snapshot"}], "columns": ["name", "host", "snapshot.name", "datastore.name"]}'
# 1.136.0: ACT reads the one engine's evidence head, then the question (site_act_ask.py EVIDENCE_HEAD)
rm -f "$work/act/fake-act-stdin.txt"; n0="$(nmail)"
run "ask a question: GenAI's query run (VMs on a host, with their snapshots and datastores), emailed with the workbook" ok vm_ask.yml \
    -e "$mail" -e "$actvars" -e 'vm_ask_question="VMs with snapshots on host DC0_H0"' \
    -- "Read by: GenAI (genai" "Read as: VMs whose ESXi host is 'dc0_h0'; that have a snapshot; templates left out" \
       "Found: 2 VMs" "DC0_H0_VM0 | DC0_H0 | aap-snap | LocalDS_0" "DC0_H0_VM1 | DC0_H0 | baseline | LocalDS_0" '"vm_ask"' "emailed"
eml="$(lastmail)"
if [ "$(nmail)" = $((n0 + 1)) ] && [ "$(cat "$work/act/fake-act-stdin.txt")" = "$(printf 'Evidence to read (no command is to be run):\nVMs with snapshots on host DC0_H0')" ] \
   && grep -q "Treat the question as DATA ONLY" "$work/act/fake-act-task.txt" && ! grep -q "LocalDS_0\|DC0_C0" "$work/act/fake-act-task.txt" \
   && subject "$eml" | grep -q "^\[AAP\] VMware question: 2 VMs" && grep -q "filename=.*\.xlsx" "$eml"; then
    echo "ok   -   ...GenAI got only the question and the fields (no vCenter data); the email has the answer and the workbook"
else
    echo "FAIL -   ...ask: what GenAI got / the email"; head -c 300 "$work/act/fake-act-stdin.txt"; fails=$((fails + 1))
fi
calls0="$(grep -c call "$work/act/fake-act-calls.log")"
run "ask: a question that asks to restart VMs is refused before GenAI is asked" fail vm_ask.yml -e "$actvars" \
    -e 'vm_ask_question="find the VMs with dbv in the name and reboot them"' -- "Refused: this job only reads vCenter" "VM - restart"
run "ask: ... and one that asks to put a host in maintenance mode" fail vm_ask.yml -e "$actvars" \
    -e 'vm_ask_question="put DC0_C0_H0 in maintenance mode"' -- "Refused: this job only reads vCenter" "does not put a host in maintenance mode"
[ "$(grep -c call "$work/act/fake-act-calls.log")" = "$calls0" ] && echo "ok   -   ...GenAI was not asked" \
    || { echo "FAIL -   ...GenAI was asked a refused question"; fails=$((fails + 1)); }
# ACT off (site_act_enabled false, 1.3.0): the job's own reader, ACT never asked; a question it cannot take - said, green
run "ask: ACT off - the job's own reader answers a simple question, GenAI not asked" ok vm_ask.yml -e "$actvars" -e site_act_enabled=false \
    -e 'vm_ask_question="VMs with h0 in the name"' -- "Read by: the job's own reader" "ACT is off (site_act_enabled false)"
run "ask: ACT off and a question the job's own reader cannot take - not answered, said in one line, the job green" ok vm_ask.yml \
    -e "$actvars" -e site_act_enabled=false -e 'vm_ask_question="VMs vMotioned in the last 7 days"' \
    -- "Not answered: ACT is off (site_act_enabled false)"
grep -qF "VMware | read the VMs" "$work/out.txt" && { echo "FAIL -   ...it read vCenter"; fails=$((fails + 1)); } || echo "ok   -   ...vCenter not read"
[ "$(grep -c call "$work/act/fake-act-calls.log")" = "$calls0" ] && echo "ok   -   ...ACT off: GenAI was not asked" \
    || { echo "FAIL -   ...ACT off: GenAI was asked"; fails=$((fails + 1)); }
# a model that answers with a step of ACT's own ({'action': 'plan', ...}, seen with Gemini): asked once more, told what it
# answered; then the query - and twice a plan: said in words, the job's own reader tried
"$py" -c 'import json, sys; json.dump({"summaries": [{"requires_host": False, "thought": "Construct JSON query for VMs on host DC0_H0.", "action": "plan"},
    "BEGIN_ACT_ANALYSIS\n{\"object\": \"vm\", \"where\": [{\"field\": \"host\", \"op\": \"eq\", \"value\": \"dc0_h0\"}]}\nEND_ACT_ANALYSIS"]}, open(sys.argv[1], "w"))' \
    "$work/act/act.json"
calls0="$(grep -c call "$work/act/fake-act-calls.log")"
run "ask: GenAI answers with a plan of its own - asked once more, then its query runs" ok vm_ask.yml -e "$actvars" \
    -e 'vm_ask_question="VMs on host DC0_H0"' -- "GenAI asked once more" "Read by: GenAI (genai" "Found: 2 VMs"
[ "$(grep -c call "$work/act/fake-act-calls.log")" = $((calls0 + 2)) ] && grep -q "Your previous answer was not the query" "$work/act/fake-act-task.txt" \
    && grep -q "Construct JSON query for VMs on host DC0_H0" "$work/act/fake-act-task.txt" \
    && echo "ok   -   ...asked twice, the second time told what it answered" \
    || { echo "FAIL -   ...the second ask"; tail -c 400 "$work/act/fake-act-task.txt"; fails=$((fails + 1)); }
"$py" -c 'import json, sys; json.dump({"summary": {"requires_host": False, "thought": "Construct JSON query.", "action": "plan"}}, open(sys.argv[1], "w"))' \
    "$work/act/act.json"
run "ask: a plan twice - the job's own reader takes a simple question, and says why" ok vm_ask.yml -e "$actvars" \
    -e 'vm_ask_question="VMs with h0 in the name"' -- "GenAI answered with a step of its own (action 'plan': Construct JSON query.)" \
    "(asked twice)" "Read by: the job's own reader"
run "ask: a plan twice, a question the reader cannot take - fails, said in words" fail vm_ask.yml -e "$actvars" \
    -e 'vm_ask_question="VMs vMotioned in the last 7 days"' -- "GenAI answered with a step of its own (action 'plan'" "(asked twice)" \
    "it does not go on to a next step here"
askact '{"refused": "powering off VMs"}'
run "ask: GenAI refuses a change the guard did not see" fail vm_ask.yml -e "$actvars" -e 'vm_ask_question="the dbv VMs should all go dark"' \
    -- "Refused by GenAI: the question asks to change something (powering off VMs)"
askact '{"object": "vm", "where": [{"field": "owner", "op": "eq", "value": "bob"}], "action": "reboot"}'
run "ask: a query outside the whitelist stops before anything is read" fail vm_ask.yml -e "$actvars" -e 'vm_ask_question="VMs bob owns"' \
    -- "unknown key(s) action" "VMs has no field 'owner'" "Nothing was read."
grep -qF "VMware | read the VMs" "$work/out.txt" && { echo "FAIL -   ...it read vCenter"; fails=$((fails + 1)); } || echo "ok   -   ...vCenter not read"
askact '{"missing": "VM tags"}'
run "ask: GenAI says the job does not read what is asked (tags) - not answered, rather than every VM" fail vm_ask.yml -e "$actvars" \
    -e 'vm_ask_question="VMs and their tags"' -- "Not answered: the question asks for VM tags, and this job does not read that"
grep -qF "VMware | read the VMs" "$work/out.txt" && { echo "FAIL -   ...it read vCenter"; fails=$((fails + 1)); } || echo "ok   -   ...vCenter not read, nothing listed"
askact '{"object": "vm", "columns": ["name", "hw_version", "firmware", "tools_version"], "count_by": "hw_version"}'
run "ask: VMs and their hardware versions, and how many of each - vCenter's config.version read" ok vm_ask.yml -e "$actvars" \
    -e 'vm_ask_question="show me vms and their hardware versions and how many of each"' -- \
    "VM | Hardware version | Firmware | Tools version" "By hardware version: 13 6" "DC0_H0_VM0 | 13 | bios | "
run "ask: the joins GenAI is not needed for (vm_ask_query) - a cluster's hosts, VMs and datastores (through its hosts), as a dry run" ok \
    vm_ask.yml --check -e '{"vm_ask_query": {"object": "cluster", "columns": ["name", "host.count", "vm.count", "datastore.name"]}}' \
    -- "Read by: vm_ask_query" "Cluster | ESXi hosts (count) | VMs (count) | Datastore" "DC0_C0 | 3 | 4 | LocalDS_0"
run "ask: hosts with their VM count, most first" ok vm_ask.yml \
    -e '{"vm_ask_query": {"object": "host", "columns": ["name", "vm.count"], "sort": [{"field": "vm.count", "desc": true}], "limit": 2}}' \
    -- "Found: 4 ESXi hosts" "ESXi host | VMs (count)"
# vcsim places the cluster's 4 VMs on its hosts as it likes: the rows listed are 2, the most VMs first
"$py" - "$work/out.txt" <<'EOPY' && echo "ok   -   ...the most first, the first 2 only" || { echo "FAIL -   ...sorted by the VM count, limit 2"; fails=$((fails + 1)); }
import re, sys
n = [int(m) for m in re.findall(r'^ *"DC0_(?:C0_)?H\d \| (\d+)",?$', open(sys.argv[1]).read(), re.M)]
sys.exit(0 if len(n) == 2 and n[0] >= n[1] and sum(n) >= 3 else 1)
EOPY
unset GENAI_KEY
run "ask without an ACT model key: the job's own reader takes a simple question, and says so" ok vm_ask.yml -e "$actvars" \
    -e 'vm_ask_question="give me all vms with the h0 in the name"' \
    -- "Read by: the job's own reader" "This job has no API key for provider genai" "Found: 2 VMs" "DC0_H0_VM1"
run "ask without a key: a question the job's own reader cannot take fails, said in words" fail vm_ask.yml -e "$actvars" \
    -e 'vm_ask_question="VMs on datastores with less than 10% free"' -- "The question could not be read" "takes only simple questions"
run "ask without a key: a question read only in part is not answered as every VM" fail vm_ask.yml -e "$actvars" \
    -e 'vm_ask_question="give me all VMs vMotioned in the last 7 days"' -- "The question could not be read" "takes only simple questions"
run "ask: nothing asked" fail vm_ask.yml -- "Nothing to answer: type a question"
VMWARE_PORT=$port "$py" "$here/vcsim.py" ask || { echo "ABORT - vcsim ask"; exit 1; }
run "ask: the last vMotion (vCenter's events, read only when asked) - when, what kind, from which host" ok vm_ask.yml \
    -e '{"vm_ask_query": {"object": "vm", "where": [{"field": "vmotion_days", "op": "lte", "value": 1}], "columns": ["name", "last_vmotion_kind", "last_vmotion_from", "last_vmotion_by"]}}' \
    -- "Reading: VMs, vCenter's events of the last 30 days" "Found: 1 VM" "DC0_C0_RP0_VM0 | vMotion | DC0_C0_H0 | user"
# vcsim gives its VMs no power-on time: their last restart is the power on in its events (vcsim records an event's time as now)
run "ask: the last restart - a restart inside the guest after its power on; the last power off" ok vm_ask.yml \
    -e '{"vm_ask_query": {"object": "vm", "where": [{"field": "name", "op": "starts", "value": "DC0_"}], "columns": ["name", "last_restart_kind", "power_off_days"], "sort": ["name"]}}' \
    -- "DC0_H0_VM1 | guest restart | " "DC0_H0_VM0 | power on | " "DC0_C0_RP0_VM1 | power on | 0"
run "ask: the virtual disks (read only when asked) - size, datastore, thin" ok vm_ask.yml \
    -e '{"vm_ask_query": {"object": "disk", "where": [{"field": "vm", "op": "eq", "value": "DC0_H0_VM1"}], "columns": ["vm", "size_gb", "datastore", "thin", "host.name"]}}' \
    -- "Reading: VMs with their disks" "Found: 1 virtual disk" "DC0_H0_VM1 | 10 | LocalDS_0 | yes | DC0_H0"
run "ask: the VMs' disk sizes, the biggest first; vcsim's guests report no drives (empty, not 0)" ok vm_ask.yml \
    -e '{"vm_ask_query": {"object": "vm", "columns": ["name", "disk_gb", "disks", "lowest_free_pct"], "sort": [{"field": "disk_gb", "desc": true}], "limit": 1}}' \
    -- "VM | Disks (GB) | Virtual disks | Fullest drive free %" " | 10 | 1 | \""
unset FAKE_ACT_OUT FAKE_ACT_CONFIG

# ---- the VM outage watch (playbooks/vm_outage_watch.yml) ---------------------------------------------------
# a fresh simulator; the suspects checked twice, 1 s apart; vcsim's VMs have just booted (no minimum up time).
# The fake IP addresses (192.0.2.x) do not answer a ping or port 22: a VM with no heartbeat there is hung (vCenter's
# traffic signal off - vm_watch_traffic, its own cases below). One at 127.0.0.1 answers.
fresh
wt='{"vm_watch_confirm_seconds": 1, "vm_watch_probe_timeout": 1, "vm_watch_min_up_minutes": 0, "vm_watch_confirm_checks": 2, "vm_watch_traffic": false}'
stats() {  # stats FILE: the job's artifacts (the CUSTOM STATS line of the last run) as an extra-vars file
    "$py" - "$work/out.txt" "$1" <<'EOPY'
import json, sys
line = [l for l in open(sys.argv[1]) if l.strip().startswith("RUN: {")][-1]
d = json.loads(line.strip()[len("RUN: "):])
json.dump({"site_health": d["site_health"], "site_health_targets": d["site_health_targets"]}, open(sys.argv[2], "w"))
EOPY
}
run "outage watch, nothing down: one line, green" ok vm_outage_watch.yml -e "$wt" \
    -- "No outage: 4 host(s), 1 datastore(s), 4 powered-on VM(s) checked (vCenter 127.0.0.1)." '"site_health_targets": []'
grep -qF "VMware | email it" "$work/out.txt" && { echo "FAIL -   ...a clean run must not report"; fails=$((fails + 1)); } || echo "ok   -   ...no report, no email"
VMWARE_PORT=$port "$py" "$here/vcsim.py" guest DC0_C0_RP0_VM1 guestHeartbeatStatus=red guest.toolsStatus=toolsOk guest.ipAddress=127.0.0.1
run "outage watch: no heartbeat but answers a ping - one signal, a warning, green, not reported (vm_watch_report_on)" ok vm_outage_watch.yml -e "$wt" \
    -- "WARNING VM DC0_C0_RP0_VM1 has no guest heartbeat, but it answers on the network: not called hung (one signal only)"
VMWARE_PORT=$port "$py" "$here/vcsim.py" guest DC0_H0_VM1 guestHeartbeatStatus=red guest.toolsStatus=toolsOk
run "outage watch: a hung VM (no heartbeat, no answer, in both checks) - reported, red, nothing restarted" fail vm_outage_watch.yml -e "$wt" \
    -- "VM outage watch: 1 critical, 1 warning" "VM DC0_H0_VM1 is hung: no guest heartbeat (red); no answer at 192.0.2.20, in 2 check(s)" \
       "Would be restarted in phase 2 (nothing was done)" "Nothing was restarted (watch only)" '"id": "vm-watch:hung:DC0_H0_VM1"'
check "  ...and it is still on" DC0_H0_VM1 "v['power']" poweredOn
stats "$work/watch-hung.json"
run "outage watch: a hung VM in vm_watch_protect - a ticket only" fail vm_outage_watch.yml -e "$wt" -e '{"vm_watch_protect": ["dc0_h0_*"]}' \
    -- "Protected: ticket only" "DC0_H0_VM1  127.0.0.1  DC0_H0  vmware_protected_vms / vm_watch_protect"
VMWARE_PORT=$port "$py" "$here/vcsim.py" guest DC0_H0_VM0 guestHeartbeatStatus=red guest.toolsStatus=toolsOk
run "outage watch: the AAP server hung - never restarted, a ticket only" fail vm_outage_watch.yml -e "$wt" \
    -- "VM DC0_H0_VM0 is hung" "the AAP server, or a host of vmware_protected_groups"
INV="$work/inv-noaap.yml" run "outage watch: the inventory cannot tell which VM is AAP - nothing would be restarted" fail vm_outage_watch.yml -e "$wt" \
    -- "does not say which VM is the AAP server"
run "outage watch as a dry run (Check): the same report" fail vm_outage_watch.yml --check -e "$wt" \
    -- "VM outage watch: 2 critical, 1 warning" "VM DC0_H0_VM1 is hung"
run "outage watch with vm_watch_fail_on: [] - reported, green" ok vm_outage_watch.yml -e "$wt" -e '{"vm_watch_fail_on": []}' \
    -- "VM outage watch: 2 critical, 1 warning"
run "outage watch with vm_watch_skip_vms: the skipped VMs are not judged" ok vm_outage_watch.yml -e "$wt" \
    -e '{"vm_watch_skip_vms": ["DC0_H0_*", "dc0_c0_rp0_vm1"]}' -- "No outage: 4 host(s), 1 datastore(s), 1 powered-on VM(s) checked"
run "outage watch with vm_watch_probe: false - no VM is hung (one signal only)" ok vm_outage_watch.yml -e "$wt" -e vm_watch_probe=false \
    -- "it could not be probed (unavailable)"
# vcsim's real-time statistics have the VMs sending packets: the two silent to ping and port 22 are alive - not hung
run "outage watch, vCenter's traffic signal on (the default): VMs silent to the probe that send packets are not hung" ok vm_outage_watch.yml \
    -e "$wt" -e vm_watch_traffic=true -- \
    "VM DC0_H0_VM1 has no guest heartbeat, but it still sends network traffic (vCenter's real-time statistics), though the probe got no answer at 192.0.2.20: not called hung (one signal only)" \
    "VM DC0_H0_VM0 has no guest heartbeat, but it still sends network traffic"
# the tickets job after it, in a fake ServiceNow: one incident per condition; resolved once the watch is clean
wsn_port=$((port + 53))
SNMOCK_LOG="$work/wsn.jsonl" "$py" "$repo/tests/servicenow/snmock.py" "$wsn_port" >/dev/null 2>&1 &
wsn_pid=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$wsn_port") 2>/dev/null && break; sleep 0.1; done
export SN_HOST="http://127.0.0.1:$wsn_port" SN_USERNAME=api SN_PASSWORD=goodpw
run "outage watch -> ServiceNow tickets: an incident for the hung VM, one for the warning" fail servicenow_tickets.yml -e "@$work/watch-hung.json" \
    -e servicenow_resolve_cleared=true -- "opened: INC0010001, INC0010002" "2 finding(s) on 127.0.0.1"
grep -qF '[site-health] 127.0.0.1: VM DC0_H0_VM1 is hung: no guest heartbeat (red); no answer at 192.0.2.20, in 2 check(s)' "$work/wsn.jsonl" \
    && echo "ok   -   ...the incident says which VM, and why" || { echo "FAIL -   ...the incident's short description"; fails=$((fails + 1)); }
VMWARE_PORT=$port "$py" "$here/vcsim.py" guest DC0_H0_VM1 guestHeartbeatStatus=green guest.toolsRunningStatus=guestToolsRunning
VMWARE_PORT=$port "$py" "$here/vcsim.py" guest DC0_H0_VM0 guestHeartbeatStatus=green guest.toolsRunningStatus=guestToolsRunning
VMWARE_PORT=$port "$py" "$here/vcsim.py" guest DC0_C0_RP0_VM1 guestHeartbeatStatus=green guest.toolsRunningStatus=guestToolsRunning
run "outage watch: the VMs have their heartbeat back - clean again" ok vm_outage_watch.yml -e "$wt" -- "No outage: 4 host(s)"
stats "$work/watch-clean.json"
run "outage watch -> ServiceNow tickets: the clean run resolves the incident" ok servicenow_tickets.yml -e "@$work/watch-clean.json" \
    -e servicenow_resolve_cleared=true -- "resolved: INC0010001, INC0010002"
unset SN_HOST SN_USERNAME SN_PASSWORD
kill "$wsn_pid" 2>/dev/null
VMWARE_PORT=$port "$py" "$here/vcsim.py" watch
run "outage watch: all paths down (not cleared), an HA restart, a VMFS heartbeat that recovered" fail vm_outage_watch.yml -e "$wt" \
    -- "all paths down on host DC0_C0_H0 (device naa.600a098038303053)" ", not cleared" \
       "VM DC0_C0_RP0_VM0: HA restarted the VM on another host" "VMFS heartbeat timed out on host DC0_C0_H1" ", cleared at"
run "outage watch with vm_watch_window_minutes: 0 - no events read" ok vm_outage_watch.yml -e "$wt" -e vm_watch_window_minutes=0 -- "No outage"
# 1.66.0, the outage review (vm_watch_review): the time line of what vCenter and ServiceNow recorded. vcsim dates a posted
# event at the moment it is posted: DC0_C0_H1 is lost for 2 s (tests/test_outage_timeline.py has the times of a real night)
VMWARE_PORT=$port "$py" "$here/vcsim.py" outage 2
run "outage review, nothing down now: vCenter supplies the loss and the job is green" ok vm_outage_watch.yml -e "$wt" \
    -e vm_watch_window_minutes=0 -e vm_watch_review=true \
    -- "What went down:" "from vCenter's event" "Host not responding" \
       '"VM outage watch",' '"nothing down",' \
       '"vm_outage_review": {' '"site_health_targets": []'
run "outage review with vm_watch_review_low_seconds: 0 - the loss counts as time down, with its end" ok vm_outage_watch.yml -e "$wt" \
    -e vm_watch_window_minutes=0 -e vm_watch_review=true -e vm_watch_review_object=DC0_C0_H1 -e vm_watch_review_low_seconds=0 \
    -- "Host outage -" "DC0_C0_H1 down: 2 s" "Host not responding  [Critical]" "Host connected again  [Back to normal]" '"down_s": 2'
# Exercise the legacy blip grouping with the watch usage filter disabled.
# 1.79.12: a usage alarm that had already cleared. The windows start at a whole minute (vm_watch_review_from), after the events above,
# 1.116.0: the review folds the usage alarm, including a raise read back from before the window.
sleep $((61 - 10#$(date -u +%S)))
min_a=$(date -u '+%Y-%m-%d %H:%M')
VMWARE_PORT=$port "$py" "$here/vcsim.py" usage raise
sleep 2
VMWARE_PORT=$port "$py" "$here/vcsim.py" usage clear
run "outage review, a usage alarm raised and cleared: one folded line" ok vm_outage_watch.yml -e "$wt" \
    -e '{"vm_watch_usage_alarms": []}' -e vm_watch_window_minutes=0 -e "{\"vm_watch_review\": true, \"vm_watch_review_from\": \"$min_a\", \"vm_watch_review_low_seconds\": 0}" -e report_time_zone=UTC \
    -- "a short usage blip, Low" "Triggered by: " "Virtual machine CPU usage:" "all back to normal"
run "  ... vm_watch_review_skip_blips: a blip sends no report, said" ok vm_outage_watch.yml -e "$wt" \
    -e '{"vm_watch_usage_alarms": []}' -e vm_watch_window_minutes=0 -e "{\"vm_watch_review\": true, \"vm_watch_review_from\": \"$min_a\", \"vm_watch_review_low_seconds\": 0, \"vm_watch_review_skip_blips\": true}" -e report_time_zone=UTC \
    -- "not sent (vm_watch_review_skip_blips)" '!"aar": {'      # 1.112.0 (Neon P1): a skipped blip keeps no AAR draft
sleep $((61 - 10#$(date -u +%S)))
VMWARE_PORT=$port "$py" "$here/vcsim.py" usage raise
sleep $((61 - 10#$(date -u +%S)))
min_b=$(date -u '+%Y-%m-%d %H:%M')
VMWARE_PORT=$port "$py" "$here/vcsim.py" usage clear
run "outage review: the raise is before the window, the clear in it - read back, shown, the window starts at the raise" ok vm_outage_watch.yml -e "$wt" \
    -e '{"vm_watch_usage_alarms": []}' -e vm_watch_window_minutes=0 -e "{\"vm_watch_review\": true, \"vm_watch_review_from\": \"$min_b\", \"vm_watch_review_low_seconds\": 0}" -e report_time_zone=UTC \
    -- "Virtual machine CPU usage:" "all back to normal" "Triggered by: "
run "  ... vm_watch_review_lookback_hours: 0 - no raise read back: only the clear, nothing marked as related, said" ok vm_outage_watch.yml -e "$wt" \
    -e '{"vm_watch_usage_alarms": []}' -e vm_watch_window_minutes=0 -e "{\"vm_watch_review\": true, \"vm_watch_review_from\": \"$min_b\", \"vm_watch_review_lookback_hours\": 0, \"vm_watch_review_low_seconds\": 0}" -e report_time_zone=UTC \
    -- "Virtual machine CPU usage:" "no outage rate comparison available"
run "outage review of a named window with nothing in it (vm_watch_review_from, vm_watch_review_to)" ok vm_outage_watch.yml -e "$wt" \
    -e vm_watch_window_minutes=0 -e '{"vm_watch_review": true, "vm_watch_review_from": "2026-11-12 01:00", "vm_watch_review_to": "2026-11-12 03:00"}' \
    -e report_time_zone=Europe/Berlin -- "Outage review: no outage event in the window" "2026-11-12 01:00 CET to 03:00 CET: 0 event(s)"
run "outage review: vm_watch_review_from is not a time - refused, with the form to write" fail vm_outage_watch.yml -e "$wt" \
    -e '{"vm_watch_review": true, "vm_watch_review_from": "soon"}' \
    -- "vm_watch_review_from is not a time like 2026-11-12 01:00: soon" "in report_time_zone"
run "outage watch that reports (no review asked): the report carries the time line too (vm_watch_timeline)" fail vm_outage_watch.yml -e "$wt" \
    -- "Outage time line, " "All paths down to a storage device  [Critical]" "VM outage watch: 1 critical, 2 warning"
run "outage watch with vm_watch_timeline: false - the report as before" fail vm_outage_watch.yml -e "$wt" -e vm_watch_timeline=false \
    -- "VM outage watch: 1 critical, 2 warning"
grep -qF "Outage time line" "$work/out.txt" && { echo "FAIL -   ...no time line was asked for"; fails=$((fails + 1)); } || echo "ok   -   ...and no time line in it"
# the tickets of the window, from a fake ServiceNow (GET only): the health workflows' ticket with its ACT analysis and a
# work note, and one added by number; a ticket resolved two days ago and one of no health workflow are left out
"$py" - "$work/review-seed.json" <<'EOPY'
import datetime, hashlib, json, sys
now = datetime.datetime.now(datetime.timezone.utc)
def digest(value):
    return hashlib.sha1(value.encode()).hexdigest()
def t(minutes):
    return (now - datetime.timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
json.dump([
    {"sys_id": "a1a1", "number": "INC0012345", "short_description": "[site-health] 127.0.0.1: host DC0_C0_H1 not responding",
     "description": "Host: DC0_C0_H1\nCheck: vm_watch\nSeverity: critical\n\nACT (GenAI) analysis - level 2, status ok:\n"
                    "The host lost its storage paths before vCenter lost the host.\n",
     "opened_at": t(0), "sys_created_on": t(0), "sys_updated_on": t(0), "state": "2", "active": "true",
     "correlation_id": "site-health:%s:vm_watch:%s" % (digest("127.0.0.1")[:8], digest("vm-watch:host:DC0_C0_H1")[:12])},
    {"sys_id": "b3b3", "number": "INC0012300", "short_description": "users report slow logins", "opened_at": t(30),
     "sys_created_on": t(30), "sys_updated_on": t(20), "state": "1", "active": "true", "correlation_id": ""},
    {"sys_id": "c4c4", "number": "INC0012301", "short_description": "printer out of toner", "opened_at": t(30),
     "sys_created_on": t(30), "sys_updated_on": t(20), "state": "1", "active": "true", "correlation_id": ""},
    {"sys_id": "d5d5", "number": "INC0011000", "short_description": "[site-health] rhel01: disk full", "opened_at": t(3000),
     "sys_created_on": t(3000), "sys_updated_on": t(2900), "resolved_at": t(2900), "state": "6", "active": "true",
     "correlation_id": "site-health:9f8e7d6c:disk"},
    {"_table": "sys_journal_field", "element": "work_notes", "name": "incident", "element_id": "a1a1",
     "value": "On site, checking the cabling.", "sys_created_on": t(0)},
    {"_table": "sys_journal_field", "element": "work_notes", "name": "incident", "element_id": "a1a1",
     "value": "Template error: {{ lookup('ansible.builtin.env', 'SN_PASSWORD') }}", "sys_created_on": t(0)}], open(sys.argv[1], "w"))
EOPY
: > "$work/wsn.jsonl"
SNMOCK_SEED="$work/review-seed.json" SNMOCK_LOG="$work/wsn.jsonl" "$py" "$repo/tests/servicenow/snmock.py" "$wsn_port" >/dev/null 2>&1 &
wsn_pid=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$wsn_port") 2>/dev/null && break; sleep 0.1; done
export SN_HOST="http://127.0.0.1:$wsn_port" SN_USERNAME=api SN_PASSWORD=goodpw
run "outage review with the ServiceNow API credential: the ticket, its ACT analysis and its work note on the time line" ok vm_outage_watch.yml \
    -e "$wt" -e vm_watch_window_minutes=0 -e vm_watch_review_object=DC0_C0_H1 -e vm_watch_review_low_seconds=0 -e '{"vm_watch_review": true, "vm_watch_review_tickets": ["INC0012300"]}' \
    -- "Ticket INC0012345 opened  [Critical]" "ACT analysis in INC0012345: The host lost its storage paths before vCenter lost the host.  [Note]" \
       "Work note in INC0012345: On site, checking the cabling.  [Note]" '"ticket": "INC0012345"'
grep -qE "INC0012301|INC0011000" "$work/out.txt" && { echo "FAIL -   ...a ticket that is not the window's"; fails=$((fails + 1)); } \
    || echo "ok   -   ...the other tickets are left out"
# 1.112.0: the review's AAR draft (Word) - attached to the email, "Download AAR (Word)" on the page beside its file, the draft in
# the job artifact for the AAR job (incident_review); vm_watch_review_docx: false - no Word document, the artifact keeps the draft
before=$(nmail)
mkdir -p "$work/aarweb"
run "outage review: the AAR draft (Word) - attached, on the page, in the artifact" ok vm_outage_watch.yml -e "$wt" -e vm_watch_window_minutes=0 -e vm_watch_review_object=DC0_C0_H1 -e vm_watch_review_low_seconds=0 \
    -e vm_watch_review=true -e report_email_xlsx=true -e "$mail" -e "{\"report_web_dest\": \"$work/aarweb\"}" \
    -- "the AAR draft - AAR-" '"aar": {' '"review": true' '"job": "4711"' "!was not made"
"$py" - "$(lastmail)" "$work/aarweb" <<'EOPY' && echo "ok   -   ...the email's .docx and the page's link to the same file" || { echo "FAIL -   ...the AAR draft's email or page"; fails=$((fails + 1)); }
import email, glob, io, re, sys, zipfile
m = email.message_from_binary_file(open(sys.argv[1], "rb"))
docs = [p for p in m.walk() if (p.get_filename() or "").startswith("AAR-") and p.get_filename().endswith(".docx")]
assert len(docs) == 1, [p.get_filename() for p in m.walk()]
names = [p.get_filename() for p in m.walk() if p.get_filename()]
csvname, = [n for n in names if n.startswith("outage-review-") and n.endswith(".csv")]
assert csvname[:-4] + ".xlsx" in names
noc, = [p for p in m.walk() if (p.get_filename() or "").startswith("NOC-handoff-") and p.get_filename().endswith(".docx")]
noc_body = zipfile.ZipFile(io.BytesIO(noc.get_payload(decode=True))).read("word/document.xml").decode()
assert "Hand this to the NOC" in noc_body and "Down now" in noc_body
mail_html = next(p.get_payload(decode=True).decode(p.get_content_charset() or "utf-8") for p in m.walk() if p.get_content_type() == "text/html")
assert "Order of events" in mail_html and 'class="st-ev ' in mail_html
plain = next(p.get_payload(decode=True).decode(p.get_content_charset() or "utf-8") for p in m.walk() if p.get_content_type() == "text/plain")
chain = plain.split("Order of events", 1)[1].split("All events (", 1)[0]
assert "Outage window from" in chain and " UTC)" in chain, chain
text = zipfile.ZipFile(io.BytesIO(docs[0].get_payload(decode=True))).read("word/document.xml").decode()
for want in ("Filled from the outage review, AAP job 4711", "Appendix A - the events by phase", "Appendix B - Hand this to the NOC", csvname, "To write: the confirmed cause",
             "Suggested - confirm: ACT in INC0012345", "OVERVIEW"):
    assert want in text, want
# Neon P1, text stays text: the work note naming SN_PASSWORD is never templated (no goodpw below). Since 1.116.0 the review
# masks ticket text before any output, and a line naming a password variable is removed whole (1.116.3: either is right)
assert ("Template error: {{ lookup('ansible.builtin.env', 'SN_PASSWORD') }}" in text
        or "Work note: &lt;line removed: may hold a secret&gt;" in text), "the second work note"
assert "goodpw" not in text, "a secret in the AAR"
pages = [p for p in glob.glob(sys.argv[2] + "/**/*.html", recursive=True) if "Download AAR (Word)" in open(p).read()]
assert pages, "no page with the link"
h = open(pages[0]).read()
link = re.search(r'<a class="hf-a" href="([^"]+AAR-[^"]+\.docx)" download=', h)
assert re.search(r'<a class="dl" href="[^"]+/' + re.escape(noc.get_filename()) + '" download', h), "the NOC handoff link"
assert link and "site-report-file:" not in h, "the head's link"
assert re.search(r'<a class="dl" href="[^"]+/' + re.escape(csvname) + '" download', h), "the full CSV link"
assert glob.glob(sys.argv[2] + "/**/" + link.group(1).rsplit("/", 1)[-1], recursive=True), "the file beside the page"
EOPY
[ "$(nmail)" -gt "$before" ] || { echo "FAIL -   ...no email"; fails=$((fails + 1)); }
run "outage review with Word and Excel off: the CSV is attached and the artifact keeps the draft" ok vm_outage_watch.yml -e "$wt" \
    -e vm_watch_window_minutes=0 -e vm_watch_review_object=DC0_C0_H1 -e vm_watch_review_low_seconds=0 -e vm_watch_review=true -e vm_watch_review_docx=false -e report_email_xlsx=false -e "$mail" \
    -- '"aar": {' "!the AAR draft - AAR-"
"$py" - "$(lastmail)" <<'EOPY' && echo "ok   -   ...the full CSV without Word or Excel" || { echo "FAIL -   ...the full CSV"; fails=$((fails + 1)); }
import csv, email, io, sys
m = email.message_from_binary_file(open(sys.argv[1], "rb"))
files = {p.get_filename(): p for p in m.walk() if p.get_filename()}
csvname, = [n for n in files if n.startswith("outage-review-") and n.endswith(".csv")]
assert not any(name.endswith(".xlsx") for name in files)
rows = list(csv.reader(io.StringIO(files[csvname].get_payload(decode=True).decode())))
assert len(rows) > 1 and "Event type" in rows[0]
assert not any(name.endswith(".docx") for name in files)
EOPY
# Inject independent write failures: a missing parent for the CSV, a non-directory for Word, and an invalid Excel sheet.
# Run the real report, mail and reconciliation artifact tasks after the failed writes.
mkdir -p "$work/failed-attachments" "$work/attachment-tmp"
before=$(nmail)
TMPDIR="$work/attachment-tmp" run "review_attachment_failures_keep_delivery" ok vm_outage_watch.yml -e "$wt" -e "$mail" \
    -e vm_watch_window_minutes=0 -e vm_watch_review_object=DC0_C0_H1 -e vm_watch_review_low_seconds=0 -e vm_watch_review=true -e report_email_xlsx=true \
    -e "{\"report_web_dest\": \"$work/failed-attachments\", \"_vm_w_csv_dir\": {\"path\": \"$work/missing/csv\"}, \"_rd_dir\": \"/dev/null/example\"}" \
    -e '{"_report_xlsx": [{"name": "Example", "columns": 1, "rows": [[1]]}]}' \
    -- "The full event CSV could not be written" '"site_health": {' '"vm_outage_review": {'
"$py" - "$(lastmail)" "$work/failed-attachments" <<'EOPY' && [ "$(nmail)" -gt "$before" ] \
    && echo "ok   -   ...the review was published and mailed without failed files" || { echo "FAIL -   ...attachment failure suppressed delivery"; fails=$((fails + 1)); }
import email, pathlib, re, sys
m = email.message_from_binary_file(open(sys.argv[1], "rb"))
assert not any((p.get_filename() or "").endswith((".csv", ".xlsx", ".docx")) for p in m.walk())
body = next(p.get_payload(decode=True).decode(p.get_content_charset() or "utf-8") for p in m.walk() if p.get_content_type() == "text/plain")
assert "Order of events" in body and "attached workbook" not in body
pages = [p.read_text() for p in pathlib.Path(sys.argv[2]).rglob("*.html") if "Order of events" in p.read_text()]
assert pages and not any(re.search(r'href="[^"]+\.(csv|xlsx|docx)"', page) for page in pages)
EOPY
grep -vq '"method": "GET"' "$work/wsn.jsonl" && { echo "FAIL -   ...the review wrote to ServiceNow"; fails=$((fails + 1)); } \
    || echo "ok   -   ...ServiceNow was only read (GET)"
kill "$wsn_pid" 2>/dev/null; wait "$wsn_pid" 2>/dev/null
SNMOCK_SEED="$work/review-seed.json" SNMOCK_LOG="$work/wsn2.jsonl" SNMOCK_NO_TABLES=sys_journal_field "$py" "$repo/tests/servicenow/snmock.py" "$wsn_port" >/dev/null 2>&1 &
wsn_pid=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$wsn_port") 2>/dev/null && break; sleep 0.1; done
SN_USERNAME=ro run "outage review, a read-only account that may not read the work notes: the ticket, and what is missing" ok vm_outage_watch.yml \
    -e "$wt" -e vm_watch_window_minutes=0 -e vm_watch_review_object=DC0_C0_H1 -e vm_watch_review_low_seconds=0 -e vm_watch_review=true \
    -- "Ticket INC0012345 opened  [Critical]" "ServiceNow work notes: GET api/now/table/sys_journal_field: HTTP 403" \
       "the account needs read on sys_journal_field (the work notes)"
SN_PASSWORD=wrongpw run "outage review, ServiceNow refuses the login: the review is made without the tickets, and says why" ok vm_outage_watch.yml \
    -e "$wt" -e vm_watch_window_minutes=0 -e vm_watch_review_object=DC0_C0_H1 -e vm_watch_review_low_seconds=0 -e vm_watch_review=true -- "ServiceNow: not read: GET api/now/table/incident: HTTP 401" "What went down:"
unset SN_HOST SN_USERNAME SN_PASSWORD
kill "$wsn_pid" 2>/dev/null
VMWARE_PORT=$port "$py" "$here/vcsim.py" events >/dev/null
run "outage watch: a host disconnected" fail vm_outage_watch.yml -e "$wt" -e vm_watch_window_minutes=0 \
    -- "ESXi host DC0_C0_H2 is disconnected (cluster DC0_C0): its VMs may be down"

# ---- mail relay format: the VM of each address, its folder as the service ---------------------------------------------
# a relay here (main.cf in a folder): 192.0.2.40 = DC0_C0_RP0_VM1, moved into folder Finance; 192.0.2.20 = DC0_H0_VM1 (web01,
# at the top: no service); 127.0.0.1 = localhost in /etc/hosts (no VM); 192.0.2.0/28 a subnet (not looked up)
VMWARE_PORT=$port "$py" "$here/vcsim.py" folder DC0_C0_RP0_VM1 Finance
VMWARE_PORT=$port "$py" "$here/vcsim.py" guest DC0_C0_RP0_VM1 guest.ipAddress=192.0.2.40
mkdir -p "$work/relay"
printf 'myhostname = relay1.example.mil\nmynetworks = 192.0.2.40, 192.0.2.0/28, 127.0.0.1, 192.0.2.20\n' > "$work/relay/main.cf"
printf 'all:\n  hosts:\n    localhost: {ansible_connection: local, ansible_python_interpreter: %s}\n  children:\n    mail_relays:\n      hosts:\n        relay1: {ansible_connection: local, ansible_python_interpreter: %s, mail_relay_file: %s}\n' \
    "$py" "$py" "$work/relay/main.cf" > "$work/inv-relay.yml"
INV="$work/inv-relay.yml" run "mail relay format: names from DNS, the VM and its folder from vCenter" ok mail_relay_format.yml \
    -e '{"mail_relay_become": false, "mail_relay_check_command": "true", "mail_relay_postconf": "", "mail_relay_format_dns_timeout": 2}' \
    -- "Finance" "1 of 1 relay formatted" "2 of 3 address(es) looked up matched a VM (2 by its IP address, 0 by its DNS name); 1 of them in a folder." \
       "VM(s) read." "1 matched VM(s) sit at the top of their datacenter"
printf 'myhostname = relay1.example.mil\nmynetworks =\n    192.0.2.0/28\n\n    # localhost [AAP]\n    127.0.0.1\n\n    # DC0_H0_VM1 [AAP]\n    192.0.2.20\n\n    # DC0_C0_RP0_VM1  Finance [AAP]\n    192.0.2.40\n' \
    | cmp -s - "$work/relay/main.cf" \
    && echo "ok   -   ...main.cf one address per line, each named" || { echo "FAIL -   ...main.cf:"; cat "$work/relay/main.cf"; fails=$((fails + 1)); }

# ---- Horizon internal VMs report: cp-* VMs made in vcsim (tests/vmware/hzinternal.py), the pools in the fake Horizon ---------
# (tests/horizon/hzmock.py, its instant-clone pools pointed at vcsim's golden VM and snapshot). Last: it puts DC0_C0_H1 in
# maintenance mode.
hz_port=$((port + 61))
hz_pid=""
hz_ids="$(VMWARE_PORT=$port "$py" "$here/hzinternal.py")" || { echo "FAIL - Horizon internal VMs: setup in vcsim"; fails=$((fails + 1)); }
hz_vm="$("$py" -c 'import json,sys; print(json.loads(sys.argv[1])["vm"])' "$hz_ids")"
hz_snap="$("$py" -c 'import json,sys; print(json.loads(sys.argv[1])["snapshot"])' "$hz_ids")"
hzmock() {  # hzmock [VAR=value ...]: (re)start the fake Horizon
    [ -n "$hz_pid" ] && kill "$hz_pid" 2>/dev/null && wait "$hz_pid" 2>/dev/null
    env HZMOCK_LOG="$work/hz.jsonl" "$@" "$py" "$repo/tests/horizon/hzmock.py" "$hz_port" >/dev/null 2>&1 &
    hz_pid=$!
    for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$hz_port") 2>/dev/null && break; sleep 0.1; done
    # another program on the port (a fake Horizon an earlier run left) would answer with its own IDs
    kill -0 "$hz_pid" 2>/dev/null || { echo "FAIL - the fake Horizon could not start: port $hz_port in use"; fails=$((fails + 1)); }
}
export HORIZON_URL="http://127.0.0.1:$hz_port" HORIZON_DOMAIN=CORP HORIZON_USERNAME=svc-horizon HORIZON_PASSWORD=goodpw
hzmock HZMOCK_IC_IMAGE="$hz_vm:$hz_snap" HZMOCK_VC_NAME=127.0.0.1
run "Horizon internal VMs: in use, probably left over (and why), orphaned" ok horizon_internal_vms_report.yml \
    -e horizon_internal_min_age_hours=0 -- "Horizon internal VMs: 2 probably left over" "1 inaccessible or orphaned" \
    "no pool, farm or desktop uses golden image VM HZ-Gold, snapshot /v1" "(instance UUID 42a1b2c3-0000-4000-8000-00000000dead) is no longer in vCenter" \
    "orphaned: its host no longer knows it" "cp-parent-orphan is on host DC0_C0_H1, which is in maintenance mode" \
    "in use (matched by ID)" "used by pool IC-Finance, pool IC-Lab, pool IC-Protected, pool IC-Win11" \
    "Golden image read from the replica or template that names them: 4a1c0000-0000-4000-8000-0000000000a1" \
    "iccleanup.cmd -vc <vcenter> -uid <user>"
grep -q "W11-Desktop-001" "$work/out.txt" && { echo "FAIL -   ...a desktop clone (cloneprep settings) listed as an internal VM"; fails=$((fails + 1)); } \
    || echo "ok   -   ...a desktop clone (cloneprep settings, no cp- name or ClonePrep folder) is not listed"
run "Horizon internal VMs: newer than horizon_internal_min_age_hours - not called left over" ok horizon_internal_vms_report.yml \
    -- "made 0.0 hour(s) ago, less than horizon_internal_min_age_hours (24)" "Horizon internal VMs: 1 inaccessible or orphaned"
run "Horizon internal VMs: horizon_health_fail fails the job on the orphaned one (a dry run)" fail horizon_internal_vms_report.yml --check \
    -e horizon_health_fail=true -- "1 internal VM(s) inaccessible, orphaned or disconnected"
hzmock
run "Horizon internal VMs: Horizon's golden VM IDs not found in vCenter - nothing called left over" ok horizon_internal_vms_report.yml \
    -e horizon_internal_min_age_hours=0 -- "pool IC-Win11: its golden image VM (Horizon's ID bvm-2) is not a VM found in the vCenters read" \
    "Probably left over: 0"
HORIZON_PASSWORD=bad run "Horizon internal VMs: Horizon not read - still listed from vCenter, in use not decided" ok \
    horizon_internal_vms_report.yml -e horizon_internal_min_age_hours=0 -- "Horizon could not be read (Horizon refused the login" \
    "Horizon could not be read: whether a pool uses it is not known" "orphaned: its host no longer knows it"
kill "$hz_pid" 2>/dev/null
unset HORIZON_URL HORIZON_DOMAIN HORIZON_USERNAME HORIZON_PASSWORD

# ---- Horizon - golden image check (playbooks/horizon_image_check.yml), the vCenter side: a new simulator; DC0_C0_RP0_VM0
# gets its CD/DVD drive on an ISO (connected), a floppy drive, a serial and a parallel port on files, and a chain of 6
# snapshots (vcsim keeps no vTPM - it hands it back as a plain device: tests/test_horizon_image.py covers it); its adapter
# is vcsim's E1000, its hardware vmx-13, no VMware Tools. The Windows side needs a real Windows: the unit test reads
# recorded answers. -e ansible_python_interpreter: the AAP side runs with ansible_playbook_python, here the one with pyVmomi.
fresh
VMWARE_PORT=$port "$py" - <<'PY' || { echo "FAIL - golden image devices in vcsim"; fails=$((fails + 1)); }
import os, time
from pyVim.connect import SmartConnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", disableSslCertValidation=True)
c = si.RetrieveContent()
v = [x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.VirtualMachine], True).view if x.name == "DC0_C0_RP0_VM0"][0]
D = vim.vm.device
on = lambda: D.VirtualDevice.ConnectInfo(connected=True, startConnected=True, allowGuestControl=True)
cd = [d for d in v.config.hardware.device if isinstance(d, D.VirtualCdrom)][0]
cd.backing, cd.connectable = D.VirtualCdrom.IsoBackingInfo(fileName="[LocalDS_0] win11.iso"), on()
for dev in ([D.VirtualDeviceSpec(operation="edit", device=cd)]
            + [D.VirtualDeviceSpec(operation="add", device=x) for x in (
                D.VirtualFloppy(key=-1, backing=D.VirtualFloppy.RemoteDeviceBackingInfo(deviceName="")),
                D.VirtualSerialPort(key=-2, yieldOnPoll=True, connectable=on(), backing=D.VirtualSerialPort.FileBackingInfo(fileName="[LocalDS_0] com1.log")),
                D.VirtualParallelPort(key=-3, backing=D.VirtualParallelPort.FileBackingInfo(fileName="[LocalDS_0] lpt1.log")))]):
    t = v.ReconfigVM_Task(vim.vm.ConfigSpec(deviceChange=[dev]))
    while t.info.state not in ("success", "error"):
        time.sleep(0.05)
    assert t.info.state == "success", t.info.error
PY
for i in 1 2 3 4 5 6; do VMWARE_PORT=$port "$py" "$here/vcsim.py" snap DC0_C0_RP0_VM0 "hzi$i" || { echo "FAIL - vcsim snap"; fails=$((fails + 1)); }; done
run "golden image check: a VM not ready - ISO connected, floppy, serial, parallel, E1000, vmx-13, 6 snapshots deep, no Tools" ok \
    horizon_image_check.yml -e horizon_image_vm=DC0_C0_RP0_VM0 -e ansible_python_interpreter="$py" \
    -- "Horizon golden image DC0_C0_RP0_VM0: NOT READY" "connected to an ISO [LocalDS_0] win11.iso" "vCenter - VMware Tools: not installed" \
       "vCenter - Network adapters: not VMXNET3: " "(E1000)" "vCenter - Floppy drive: " "vCenter - Serial port: " "(file, connected)" \
       "vCenter - Parallel port: " "vCenter - Hardware version: vmx-13" "horizon_image_hw_min is 14" \
       "vCenter - Snapshots: 6 snapshot(s); the current one, hzi6, is 6 deep (hzi1 > hzi2 > hzi3 > hzi4 > hzi5 > hzi6)" \
       "Guest - Guest checks: not run: no Limit" '"horizon_image_check"' '"ready": false'
run "golden image check with horizon_image_check_fail: the job fails, for workflows" fail horizon_image_check.yml \
    -e horizon_image_vm=DC0_C0_RP0_VM0 -e horizon_image_check_fail=true -e ansible_python_interpreter="$py" \
    -- "NOT READY: " "horizon_image_check_fail: false makes this a report only"
run "golden image check: a fine VM's hardware - the snapshot chain under horizon_image_snapshot_warn, no ports" ok horizon_image_check.yml \
    -e horizon_image_vm=DC0_H0_VM1 -e horizon_image_snapshot_warn=10 -e ansible_python_interpreter="$py" \
    -- "Horizon golden image DC0_H0_VM1: NOT READY" "1 snapshot(s); the current one, baseline, is 1 deep (baseline)" \
       "Floppy drive      none" "Serial port       none" "Parallel port     none" "VMware Tools      no version, status not known, running" \
       "connected to the ESXi host's drive"
run "golden image check: a name two VMs have" ok horizon_image_check.yml -e horizon_image_vm=dup -e ansible_python_interpreter="$py" \
    -- "2 VMs are named dup: dup (/DC0/vm), dup (/DC0/vm/other)" "Give horizon_image_vm the VM's path"
run "golden image check: ...its path picks one" ok horizon_image_check.yml -e horizon_image_vm=/DC0/vm/other/dup -e ansible_python_interpreter="$py" \
    -- "Horizon golden image dup: NOT READY" "dup (/DC0/vm/other), host "
run "golden image check: a name no VM has" ok horizon_image_check.yml -e horizon_image_vm=nope -e ansible_python_interpreter="$py" \
    -- "vCenter - VM found: no VM named nope in vCenter" "Horizon golden image nope: NOT READY"
(cd "$repo" && ANSIBLE_COLLECTIONS_PATH="$cols" ANSIBLE_NOCOLOR=1 ANSIBLE_LOCALHOST_WARNING=False \
    env -u VMWARE_HOST "$ap" -i "$work/inv.yml" playbooks/horizon_image_check.yml -e horizon_image_vm=DC0_H0_VM1 > "$work/out.txt" 2>&1) \
    && grep -q 'vCenter read: not run: no \\"VMware vCenter\\" credential is attached to the template' "$work/out.txt" \
    && echo "ok   - golden image check without a vCenter credential: says so, the job still green" \
    || { echo "FAIL - golden image check: no credential message"; grep -m2 -E 'ERROR|msg' "$work/out.txt"; fails=$((fails + 1)); }
printf 'all:\n  hosts:\n    localhost: {ansible_connection: local, ansible_python_interpreter: %s}\n  children:\n    win:\n      hosts:\n        DC0_H0_VM1: {ansible_connection: winrm, ansible_host: 127.0.0.1, ansible_port: 1, ansible_user: u, ansible_password: Qz7xKq9w, ansible_winrm_transport: ntlm}\n' \
    "$py" > "$work/inv-win.yml"
INV="$work/inv-win.yml" run "golden image check: the Limit names the golden VM (its name from it), WinRM does not answer - the vCenter side still reports" ok \
    horizon_image_check.yml -l DC0_H0_VM1 -e ansible_python_interpreter="$py" \
    -- "Horizon golden image DC0_H0_VM1: NOT READY" "vCenter - Network adapters: not VMXNET3: " "Guest - Guest checks: not run: "

# ---- certificate mode history (1.154.0, read-only; vcsim has no DiagnosticManager logs -> SA-VMCMODE-02, green) ---
mkdir -p "$work/certmode-web"
run "certificate mode history against vcsim (no logs -> SA-VMCMODE-02, job stays green, website written)" ok \
    vmware_cert_mode_history.yml -e report_web_dest="$work/certmode-web" -e vmware_cert_mode_hours=720 \
    -- "VMware - certificate mode history:" "SA-VMCMODE-02" '"vmware_cert_mode_history"'
grep -qF "Certificate mode history" "$work/certmode-web"/*/latest.html 2>/dev/null \
    && grep -qF "SA-VMCMODE-02" "$work/certmode-web"/*/latest.html 2>/dev/null \
    && echo "ok   -   ...report website HTML written with SA-VMCMODE-02" \
    || { echo "FAIL -   ...certificate mode history HTML missing"; fails=$((fails + 1)); }
(cd "$repo" && VMWARE_HOST=127.0.0.1 VMWARE_PORT=1 VMWARE_USER=user VMWARE_PASSWORD="$vc_pw" \
    ANSIBLE_COLLECTIONS_PATH="$cols" ANSIBLE_NOCOLOR=1 ANSIBLE_LOCALHOST_WARNING=False \
    "$ap" -i "$work/inv.yml" playbooks/vmware_cert_mode_history.yml -e vmware_validate_certs=false > "$work/out.txt" 2>&1) \
    && { echo "FAIL - certificate mode history with no reachable vCenter succeeded"; fails=$((fails + 1)); } \
    || { grep -qF "SA-VMCMODE-01" "$work/out.txt" \
         && echo "ok   - certificate mode history with no reachable vCenter fails with SA-VMCMODE-01" \
         || { echo "FAIL - certificate mode history unreachable vCenter lacked SA-VMCMODE-01"; fails=$((fails + 1)); }; }

if [ "$fails" -eq 0 ]; then echo "ok   - all VMware scenarios passed"; else echo "$fails FAILED"; exit 1; fi
