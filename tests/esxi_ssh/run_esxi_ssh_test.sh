#!/usr/bin/env bash
# The ESXi certificate over SSH (1.157.0), end to end: playbooks/vmware_esxi_ssh_csr.yml, vmware_esxi_ssh_install_check.yml
# and vmware_esxi_ssh_install_approved.yml against vcsim (VMware's vCenter simulator, host DC0_H0) and a FAKE ESXi host - a
# container with sshd, openssl, /etc/vmware/ssl/rui.*, /etc/init.d/hostd (a python https server on 443 serving rui.crt)
# and vpxa, /sbin/auto-backup.sh (tests/esxi_ssh/Containerfile). The share is a local folder with an inbox.
#   request: no host named (refused); a dry run (nothing made); DC0_H0 and the vCenter's own name (the host made, the
#   vCenter refused SA-VMCERT-31): the key on the host 0400 + sticky, saved by auto-backup.sh, the CSR with the planned
#   names on the share with request.json and the zip; again (pending, SA-VMCERT-19); with replace (a new key, the old run
#   marked replaced) -> the check: nothing in the inbox (WAITING) -> the "PKI" signs the CSR with a test CA: the leaf as
#   DER .cer, the CA as a PKCS7 .p7b, a stranger's certificate beside them (UNMATCHED, SA-VMCERT-32) -> held while
#   vpxd.certmgmt.mode is vmca (SA-VMCERT-16) -> custom: READY, NEEDS APPROVAL, the plan handed on -> the approved job
#   without the plan / another workflow's plan (refused), a dry run (WOULD INSTALL, nothing changed) -> hostd fails once:
#   PUT BACK (SA-VMCERT-29), the old certificate served again, the backups on the host -> for real: INSTALLED, port 443
#   serves the new certificate, the staged key gone, request.json says installed; the check again: INSTALLED ALREADY ->
#   a new run, the staged key lost (as after a reboot without auto-backup): REFUSED SA-VMCERT-27, nothing changed -> the
#   staged key swapped for another: REFUSED SA-VMCERT-28, nothing changed.
# vcsim has no host serviceSystem, no lockdown and no certificate REST API: vmware_esxi_ssh_manage: false (the SSH service
# is not touched - tests/test_vmware_esxi_ssh.py covers on/off and lockdown with fakes), vmware_esxi_ssh_vcenter_shows: false
# (vcsim keeps its copy of the host's certificate), vmware_cert_install_trust_check: false; vmware_cert_request_san: [host]
# (vcsim gives the host no DNS name or management IP - the unit tests cover fqdn/short/ip).
#   bash tests/esxi_ssh/run_esxi_ssh_test.sh
# Needs: podman (or docker), a python with pyVmomi and cryptography (VMWARE_TEST_PYTHON=... to pick it), sshpass.
# Never prunes: only its own containers (by name) are removed.
set -u
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
ap="${ANSIBLE_PLAYBOOK:-ansible-playbook}"
py="${VMWARE_TEST_PYTHON:-$(command -v python3)}"
engine="${CONTAINER_ENGINE:-$(command -v podman || command -v docker)}"
vc_port="${ESXSSH_VCSIM_PORT:-18997}"
ssh_port="${ESXSSH_SSH_PORT:-18922}"
tls_port="${ESXSSH_TLS_PORT:-18943}"
vcsim_image="docker.io/vmware/vcsim:v0.52.0"
esxi_image="localhost/sa-fake-esxi:test"
vc_name="vcsim-esxssh-$$"
esxi_name="fake-esxi-esxssh-$$"
vc_pw="Vk7mRw2Tq"
esxi_pw="Esx1TestPw"
work="$(mktemp -d)"            # under TMPDIR: a persistent filesystem (the share refuses /tmp - SA-VMCERT-21)
cleanup() { "$engine" rm -f "$vc_name" "$esxi_name" >/dev/null 2>&1; rm -rf "${work:?}"; }
trap cleanup EXIT
fails=0
ok() { echo "ok   - $1"; }
bad() { echo "FAIL - $1"; fails=$((fails + 1)); }

"$py" -c 'import pyVmomi, cryptography' 2>/dev/null || { echo "ABORT - $py has no pyVmomi / cryptography"; exit 1; }
command -v sshpass >/dev/null || { echo "ABORT - sshpass is needed for the password login of the fake host"; exit 1; }
"$engine" build -q -t "$esxi_image" "$here" >/dev/null 2>"$work/build.log" || { echo "ABORT - the fake ESXi image did not build: $(tail -3 "$work/build.log")"; exit 1; }
"$engine" run -d --name "$esxi_name" --hostname DC0_H0 -p "127.0.0.1:$ssh_port:22" -p "127.0.0.1:$tls_port:443" "$esxi_image" >/dev/null || { echo "ABORT - the fake ESXi did not start"; exit 1; }
"$engine" run -d --name "$vc_name" -p "127.0.0.1:$vc_port:8989" "$vcsim_image" -l 0.0.0.0:8989 -api-version 8.0 >/dev/null || { echo "ABORT - vcsim did not start"; exit 1; }
for _ in $(seq 1 60); do (exec 3<>"/dev/tcp/127.0.0.1/$tls_port") 2>/dev/null && (exec 3<>"/dev/tcp/127.0.0.1/$vc_port") 2>/dev/null && break; sleep 1; done
sleep 2
printf 'all:\n  hosts:\n    localhost: {ansible_connection: local, ansible_python_interpreter: %s}\n' "$py" > "$work/inv.yml"
share="$work/share"; mkdir -p "$share/inbox"

esx() { "$engine" exec "$esxi_name" sh -c "$*"; }                 # a command on the fake host
host_uuid() {  # vcsim's UUID of DC0_H0 (hardware.systemInfo.uuid) - the fake host must answer it to esxcli system uuid get
    VMWARE_PORT=$vc_port "$py" - <<'EOPY'
import os, ssl
from pyVim.connect import SmartConnect, Disconnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", sslContext=ssl._create_unverified_context())
c = si.RetrieveContent()
h = [x for x in c.viewManager.CreateContainerView(c.rootFolder, [vim.HostSystem], True).view if x.name == "DC0_H0"][0]
print(h.hardware.systemInfo.uuid.lower())
Disconnect(si)
EOPY
}
vc_uuid() {  # 1.159.3: vcsim's instance UUID (a lockdown record carries it)
    VMWARE_PORT=$vc_port "$py" - <<'EOPY'
import os, ssl
from pyVim.connect import SmartConnect, Disconnect
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", sslContext=ssl._create_unverified_context())
print(str(si.RetrieveContent().about.instanceUuid).lower())
Disconnect(si)
EOPY
}
served() { openssl s_client -connect "127.0.0.1:$tls_port" -servername x </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256 2>/dev/null | cut -d= -f2 | tr -d : | tr 'A-F' 'a-f'; }
certmode() {  # certmode VALUE - vCenter's vpxd.certmgmt.mode
    VMWARE_PORT=$vc_port "$py" - "$1" <<'EOPY'
import os, ssl, sys
from pyVim.connect import SmartConnect, Disconnect
from pyVmomi import vim
si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass", sslContext=ssl._create_unverified_context())
si.RetrieveContent().setting.UpdateOptions(changedValue=[vim.option.OptionValue(key="vpxd.certmgmt.mode", value=sys.argv[1])])
Disconnect(si)
EOPY
}
vstats() {  # the set_stats the approval hands on, from the last run
    "$py" - "$work/out.txt" <<'EOPY'
import json, sys
lines = [l for l in open(sys.argv[1]) if l.startswith("\tRUN: ")]
print(json.dumps(json.loads(lines[0][len("\tRUN: "):]) if lines else {}))
EOPY
}
common="{\"vmware_validate_certs\": false, \"vmware_cert_request_san\": [\"host\"], \"vmware_esxi_ssh_manage\": false, \"vmware_esxi_ssh_vcenter_shows\": false,
 \"vmware_cert_install_trust_check\": false, \"vmware_esxi_ssh_address_map\": {\"DC0_H0\": \"127.0.0.1:$ssh_port\"},
 \"vmware_cert_install_host_tls_map\": {\"DC0_H0\": \"127.0.0.1:$tls_port\"}, \"vmware_cert_install_host_wait\": 60,
 \"vmware_cert_request_dir\": \"$share\", \"ansible_user\": \"root\", \"ansible_password\": \"$esxi_pw\",
 \"ansible_ssh_common_args\": \"-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null\", \"awx_user_name\": \"operator1\"}"
# run NAME EXPECT(ok|fail) PLAYBOOK [args...] then TEXT... after '--' (a text starting with ! must NOT be in the output)
run() {
    local tname="$1" want="$2" pb="$3"; shift 3
    local args=() texts=() seen=0
    for a in "$@"; do if [ "$a" = "--" ]; then seen=1; elif [ $seen -eq 0 ]; then args+=("$a"); else texts+=("$a"); fi; done
    (cd "$repo" && VMWARE_HOST=127.0.0.1 VMWARE_PORT=$vc_port VMWARE_USER=user VMWARE_PASSWORD="$vc_pw" \
        ANSIBLE_STDOUT_CALLBACK=default ANSIBLE_NOCOLOR=1 ANSIBLE_LOCALHOST_WARNING=False ANSIBLE_HOST_KEY_CHECKING=False \
        ANSIBLE_DEPRECATION_WARNINGS=False ANSIBLE_SHOW_CUSTOM_STATS=True \
        "$ap" -i "$work/inv.yml" "playbooks/$pb" -e "$common" -e '{"awx_job_id": 4711}' "${args[@]}") > "$work/out.txt" 2>&1
    local rc=$?
    if { [ "$want" = ok ] && [ $rc -ne 0 ]; } || { [ "$want" = fail ] && [ $rc -eq 0 ]; }; then
        echo "FAIL - $tname: exit $rc (wanted $want)"; grep -E '"msg"|ERROR|FAILED|fatal' "$work/out.txt" | head -8 | cut -c1-300; fails=$((fails + 1)); return 1
    fi
    local t
    for t in "${texts[@]}"; do
        if [ "${t:0:1}" = "!" ]; then
            if grep -qF -- "${t:1}" "$work/out.txt"; then echo "FAIL - $tname: output has: ${t:1}"; fails=$((fails + 1)); return 1; fi
            continue
        fi
        grep -qF -- "$t" "$work/out.txt" || { echo "FAIL - $tname: output lacks: $t"; grep -E '"msg"|ERROR|FAILED|fatal|^\s+"(INSTALLED|PUT BACK|FAILED|REFUSED|MADE|READY|HELD|WAITING|WOULD|UNMATCHED|ZIP)' "$work/out.txt" | head -10 | cut -c1-400; fails=$((fails + 1)); return 1; }
    done
    echo "ok   - $tname"
}

old_sha="$(served)"
[ -n "$old_sha" ] && ok "the fake host serves a certificate on 443 ($old_sha)" || { echo "ABORT - the fake host serves nothing on $tls_port"; exit 1; }
uuid="$(host_uuid)"; esx "echo $uuid > /etc/vmware/fake-uuid"
[ "$(esx 'esxcli system uuid get')" = "$uuid" ] && ok "the fake host answers vcsim's UUID of DC0_H0 ($uuid)" || { echo "ABORT - uuid"; exit 1; }

# ---- the request ---------------------------------------------------------------------------------------------------
run "CSR: no host named - refused, nothing read or changed" fail vmware_esxi_ssh_csr.yml -- "SA-VMCERT-01: Pick the ESXi hosts"
run "CSR: no share - refused" fail vmware_esxi_ssh_csr.yml -e '{"vmware_cert_request_for": ["DC0_H0"], "vmware_cert_request_dir": ""}' -- "SA-VMCERT-02: No share"
run "CSR: a host no vCenter has - refused (SA-VMCERT-04), the job fails" fail vmware_esxi_ssh_csr.yml -e '{"vmware_cert_request_for": ["nohost.example.mil"]}' \
    -- "REFUSED | nohost.example.mil | SA-VMCERT-04"
run "CSR: dry run - what it would make, nothing made" ok vmware_esxi_ssh_csr.yml --check -e '{"vmware_cert_request_for": ["DC0_H0"]}' \
    -- "WOULD MAKE | DC0_H0 | CN=DC0_H0 | SAN dns:DC0_H0 | key /etc/vmware/ssl/rui-pending-esxi-ssh-" "DRY RUN"
[ -z "$(esx 'ls /etc/vmware/ssl/rui-pending-*.key 2>/dev/null')" ] && ok "  ...no key on the host" || bad "  ...the dry run made a key"
run "CSR: a survey pick (vCenter / cluster / host (expires ...)) finds the host (1.159.1 field bug)" ok vmware_esxi_ssh_csr.yml --check \
    -e '{"vmware_cert_request_for": ["127.0.0.1 / DC0_C0 / DC0_H0 (expires 2028-02-28)"]}' -- "WOULD MAKE | DC0_H0 | CN=DC0_H0" "DRY RUN"
run "CSR: a pick under a vCenter the job does not have - refused, never another vCenter's host (re-gate P1)" fail vmware_esxi_ssh_csr.yml --check \
    -e '{"vmware_cert_request_for": ["vc-other.example.mil / DC0_C0 / DC0_H0 (expires 2028-02-28)"]}' -- "SA-VMCERT-04" "not one of the job's vCenters"
run "CSR: one host picked twice under one vCenter written two ways (127.0.0.1 and 127.0.0.1:<its port>) - one host (re-gate 5)" ok vmware_esxi_ssh_csr.yml --check \
    -e '{"vmware_cert_request_for": ["127.0.0.1 / DC0_C0 / DC0_H0 (expires 2028-02-28)", "127.0.0.1:'"$vc_port"' / DC0_C0 / DC0_H0 (expires 2028-02-28)"]}' -- "WOULD MAKE | DC0_H0 | CN=DC0_H0" "DRY RUN"
run "CSR: one host name picked under two vCenters - refused before anything is read (re-gate 4 P2)" fail vmware_esxi_ssh_csr.yml --check \
    -e '{"vmware_cert_request_for": ["127.0.0.1 / DC0_C0 / DC0_H0 (expires 2028-02-28)", "vc-other.example.mil / DC0_C0 / DC0_H0 (expires 2028-02-28)"]}' -- "SA-VMCERT-20" "picked under more than one vCenter"
[ -z "$(ls "$share" | grep esxi-ssh)" ] && ok "  ...nothing on the share" || bad "  ...the dry run wrote to the share"
[ -z "$(esx 'ls -d /tmp/sa-esxssh.* 2>/dev/null')" ] && ok "  ...no work folder left on the host" || bad "  ...a work folder left: $(esx 'ls -d /tmp/sa-esxssh.*')"
# (1.159.3: "!SA-VMCERT-20:" - the message; the task name "... (SA-VMCERT-20)" of 1.159.1 is in every run's output)
# 1.159.2 field bug: the credential's name (127.0.0.1 here) and vmware_vcenters' other name of the same vCenter (localhost) -
# before: "SA-VMCERT-20: 2 hosts named DC0_H0 (127.0.0.1, localhost)"; now vCenter's instance UUID tells: read once
run "CSR: the same vCenter under two names (127.0.0.1 and localhost) - read once, no SA-VMCERT-20" ok vmware_esxi_ssh_csr.yml --check \
    -e '{"vmware_cert_request_for": ["DC0_H0"], "vmware_vcenters": ["localhost"]}' \
    -- "WOULD MAKE | DC0_H0 | CN=DC0_H0" "localhost is the same vCenter as 127.0.0.1 - read once" "!SA-VMCERT-20:"
run "CSR: dry run with lockdown flag 'false' and 'true' (survey strings) - the host out of lockdown untouched" ok vmware_esxi_ssh_csr.yml --check \
    -e '{"vmware_cert_request_for": ["DC0_H0"], "vmware_esxi_lockdown_off_for_run": "false"}' -- "WOULD MAKE | DC0_H0" "!LOCKDOWN"
run "CSR: dry run with lockdown flag 'true'" ok vmware_esxi_ssh_csr.yml --check \
    -e '{"vmware_cert_request_for": ["DC0_H0"], "vmware_esxi_lockdown_off_for_run": "true"}' -- "WOULD MAKE | DC0_H0" "!WOULD TURN LOCKDOWN OFF" "!SA-VMCERT-25"
# 1.159.3: a lockdown record an earlier run left on the share (it died before its end) - put back first by every run; a
# young one (a run that may still be going) left for its run. vcsim changes no lockdown: a dry run says what it would do.
mkdir -p "$share/lockdown-restore"
vcu="$(vc_uuid)"
printf '{"kind": "esxi-ssh-lockdown", "name": "DC0_H0", "vcenter": "127.0.0.1", "vc_uuid": "%s", "host_uuid": "%s", "run": "esxi-ssh-lock-job4000", "job": "4000", "time": "2026-01-01T00:00:00Z"}\n' "$vcu" "$uuid" \
    > "$share/lockdown-restore/lock-esxi-ssh-lock-job4000-0123456789abcdef.json"
printf '{"kind": "esxi-ssh-lockdown", "name": "DC0_H0", "vcenter": "127.0.0.1", "vc_uuid": "%s", "host_uuid": "%s", "run": "esxi-ssh-lock-job4001", "job": "4001", "time": "%s"}\n' \
    "$vcu" "$uuid" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$share/lockdown-restore/lock-esxi-ssh-lock-job4001-0123456789abcdef.json"
run "CSR: a lockdown record an earlier run left - put back first (dry run: would), a young one left for its run" ok vmware_esxi_ssh_csr.yml --check \
    -e '{"vmware_cert_request_for": ["DC0_H0"]}' -- "LOCKDOWN LEFTOVER | DC0_H0 | would put lockdown back (normal) in vCenter 127.0.0.1 (left by esxi-ssh-lock-job4000" \
    "[SA-VMCERT-36]" "LOCKDOWN RECORD | DC0_H0 | of esxi-ssh-lock-job4001" "WOULD MAKE | DC0_H0"
[ "$(ls "$share/lockdown-restore" | wc -l)" = 2 ] && ok "  ...a dry run removes no record" || bad "  ...records: $(ls "$share/lockdown-restore")"
rm -f -- "$share/lockdown-restore/"lock-esxi-ssh-lock-job400[01]-0123456789abcdef.json
esx 'echo 11111111-2222-3333-4444-555555555555 > /etc/vmware/fake-uuid'
run "CSR: the SSH address leads to another host (its UUID is not vCenter's) - REFUSED SA-VMCERT-33 before anything is made" fail vmware_esxi_ssh_csr.yml \
    -e '{"vmware_cert_request_for": ["DC0_H0"]}' -- "REFUSED | DC0_H0 | SA-VMCERT-33: DC0_H0: the host reached over SSH has UUID 11111111-2222-3333-4444-555555555555" "nothing was made"
[ -z "$(esx 'ls /etc/vmware/ssl/rui-pending-*.key 2>/dev/null')" ] && ok "  ...no key on the wrong host" || bad "  ...a key was made on the wrong host"
[ -z "$(ls "$share" | grep esxi-ssh)" ] && ok "  ...nothing on the share" || bad "  ...the wrong host's run on the share"
esx "echo $uuid > /etc/vmware/fake-uuid"
esx 'cat > /bin/hostname <<"EOH"
#!/bin/sh
echo esx99.example.mil
EOH
chmod 755 /bin/hostname'
run "CSR: the right UUID but another name on the host (hostname -f) - REFUSED SA-VMCERT-33, nothing made" fail vmware_esxi_ssh_csr.yml \
    -e '{"vmware_cert_request_for": ["DC0_H0"]}' -- "REFUSED | DC0_H0 | SA-VMCERT-33" "fqdn=esx99.example.mil expected_name=dc0_h0"
[ -z "$(esx 'ls /etc/vmware/ssl/rui-pending-*.key 2>/dev/null')" ] && ok "  ...no key made" || bad "  ...a key was made despite the name"
esx 'rm -f /bin/hostname'
run "CSR: the host and the vCenter's own name - the host's CSR made, the vCenter refused (SA-VMCERT-31), the job fails" fail vmware_esxi_ssh_csr.yml \
    -e '{"vmware_cert_request_for": ["DC0_H0", "127.0.0.1"]}' \
    -- "MADE | DC0_H0 | CN=DC0_H0 | SAN dns:DC0_H0 | key /etc/vmware/ssl/rui-pending-esxi-ssh-" "2048 bits, saved by auto-backup.sh" "| host UUID $uuid |" \
       "REFUSED | 127.0.0.1 | SA-VMCERT-31" "ZIP | $share/esxi-ssh-"
run1="$(ls "$share" | grep '^esxi-ssh-.*-job4711$' | head -1)"
[ -n "$run1" ] && [ -s "$share/$run1/DC0_H0.csr" ] && [ -s "$share/$run1/request.json" ] && [ -s "$share/$run1/$run1.zip" ] \
    && ok "  ...the run folder: $run1/DC0_H0.csr, request.json, the zip" || bad "  ...the run folder ($run1): $(ls "$share/$run1" 2>/dev/null)"
"$py" - "$share/$run1" <<'EOPY' && ok "  ...request.json: the host, CN, SANs, key path, the public key the CSR's; the zip holds the CSR and request.json" || bad "  ...request.json or the zip"
import json, sys, zipfile
from cryptography import x509
d = json.load(open(sys.argv[1] + "/request.json"))
h = d["hosts"][0]
csr = x509.load_pem_x509_csr(open(sys.argv[1] + "/DC0_H0.csr", "rb").read())
import hashlib
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
pk = hashlib.sha256(csr.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).hexdigest()
z = zipfile.ZipFile(sys.argv[1] + "/" + d["run"] + ".zip").namelist()
assert d["kind"] == "esxi-ssh" and h["host"] == "DC0_H0" and h["cn"] == "DC0_H0" and h["sans"] == ["DC0_H0"], h
assert h["public_key_sha256"] == pk and h["key_path"].startswith("/etc/vmware/ssl/rui-pending-esxi-ssh-") and h["status"] == "pending", h
assert h["key_bits"] == 2048 and h["vcenter"] == "127.0.0.1" and d["aap_job_id"] == "4711", h
assert len(h["host_uuid"]) == 36, h
assert sorted(z) == ["DC0_H0.csr", "request.json"], z
EOPY
key1="$(esx 'ls /etc/vmware/ssl/rui-pending-*.key')"
[ "$(esx "stat -c '%a %U' $key1")" = "1400 root" ] && ok "  ...the key on the host: $key1, 0400 root + sticky bit" || bad "  ...the key's mode: $(esx "stat -c '%a %U' $key1")"
esx 'tar tzf /bootbank/state.tgz' | grep -q 'rui-pending-' && ok "  ...auto-backup.sh saved it (state.tgz)" || bad "  ...not in state.tgz"
run "CSR: again - a pending CSR for the host (SA-VMCERT-19), nothing made" fail vmware_esxi_ssh_csr.yml -e '{"vmware_cert_request_for": ["DC0_H0"]}' \
    -e '{"awx_job_id": 4712}' -- "REFUSED | DC0_H0 | SA-VMCERT-19: DC0_H0 has a pending CSR from $run1"
[ "$(esx 'ls /etc/vmware/ssl/rui-pending-*.key | wc -l')" = 1 ] && ok "  ...still one key on the host" || bad "  ...a second key"
run "CSR: again with replace - a new key, the earlier run marked replaced" ok vmware_esxi_ssh_csr.yml \
    -e '{"vmware_cert_request_for": ["DC0_H0"], "vmware_cert_request_replace_pending": true, "awx_job_id": 4712}' -- "MADE | DC0_H0"
run2="$(ls "$share" | grep '^esxi-ssh-.*-job4712$' | head -1)"
[ "$(esx 'ls /etc/vmware/ssl/rui-pending-*.key | wc -l')" = 1 ] && [ "$(esx 'ls /etc/vmware/ssl/rui-pending-*.key')" != "$key1" ] \
    && ok "  ...one key on the host, the new run's" || bad "  ...the keys on the host: $(esx 'ls /etc/vmware/ssl/rui-pending-*.key')"
grep -q '"status": "replaced"' "$share/$run1/request.json" && ok "  ...$run1 says replaced" || bad "  ...$run1 not marked replaced"

# ---- the install ----------------------------------------------------------------------------------------------------
run "check: nothing in the inbox - WAITING, nothing handed on" ok vmware_esxi_ssh_install_check.yml -- "WAITING | DC0_H0 | ESXi host | $run2 | no certificate for its key in the inbox yet"
[ "$(vstats)" = "{}" ] && ok "  ...no plan handed on" || bad "  ...a plan: $(vstats | head -c 200)"
# the "PKI": the CSR of the run signed by a test CA - the leaf as DER .cer (named like nothing), the CA as a PKCS7 .p7b,
# a stranger's certificate beside them
issued="$("$py" - "$share/$run2" "$share/inbox" <<'EOPY'
import datetime, ipaddress, sys
from cryptography import x509
from cryptography.x509.oid import NameOID
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs7
run, inbox = sys.argv[1], sys.argv[2]
csr = x509.load_pem_x509_csr(open(run + "/DC0_H0.csr", "rb").read())
now = datetime.datetime.now(datetime.timezone.utc)
rootkey = rsa.generate_private_key(public_exponent=65537, key_size=2048)
rootname = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test PKI Root CA")])
root = (x509.CertificateBuilder().subject_name(rootname).issuer_name(rootname).public_key(rootkey.public_key()).serial_number(7)
        .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=900))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True).sign(rootkey, hashes.SHA256()))
cakey = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test PKI Issuing CA")])
ca = (x509.CertificateBuilder().subject_name(name).issuer_name(rootname).public_key(cakey.public_key()).serial_number(8)
      .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=800))
      .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
      .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True).sign(rootkey, hashes.SHA256()))
sans = csr.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
leaf = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(name).public_key(csr.public_key()).serial_number(0x5A17)
        .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=397)).add_extension(sans, False).sign(cakey, hashes.SHA256()))
open(inbox + "/issued-7f3a.cer", "wb").write(leaf.public_bytes(serialization.Encoding.DER))
open(inbox + "/chain.p7b", "wb").write(pkcs7.serialize_certificates([ca, root], serialization.Encoding.DER))
other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
other = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "esx99.example.mil")])).issuer_name(name)
         .public_key(other_key.public_key()).serial_number(99).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=397))
         .sign(cakey, hashes.SHA256()))
open(inbox + "/other.crt", "wb").write(other.public_bytes(serialization.Encoding.PEM))
import hashlib
print("%s %s" % (hashlib.sha256(leaf.public_bytes(serialization.Encoding.DER)).hexdigest(), leaf.not_valid_after_utc.strftime("%Y-%m-%d %H:%M")))
EOPY
)"
new_sha="${issued%% *}"; new_exp="${issued#* }"
run "check: the PKI's files in the inbox, vpxd.certmgmt.mode vmca - HELD (SA-VMCERT-16); the stranger's certificate UNMATCHED (SA-VMCERT-32)" ok \
    vmware_esxi_ssh_install_check.yml -- "HELD | DC0_H0 | ESXi host | $run2 | SA-VMCERT-16: vCenter 127.0.0.1's vpxd.certmgmt.mode is vmca, not custom" \
    "UNMATCHED | other.crt | CN=esx99.example.mil" "SA-VMCERT-32" "issued-7f3a.cer (1 certificate(s))" "chain.p7b (2 certificate(s))"
[ "$(vstats)" = "{}" ] && ok "  ...no plan handed on while held" || bad "  ...a plan while held"
certmode custom
run "check: custom - READY, NEEDS APPROVAL, the plan handed on" fail vmware_esxi_ssh_install_check.yml -e awx_workflow_job_id=95 \
    -- "READY | DC0_H0 | ESXi host | $run2 | over SSH: check the staged key" "the new one: serial 5A17, expires $new_exp UTC" "(from issued-7f3a.cer)" \
       "no maintenance mode" "NEEDS APPROVAL: 1 certificate(s) to install over SSH - DC0_H0"
vstats > "$work/plan.json"
"$py" - "$work/plan.json" "$new_sha" "$uuid" <<'EOPY' && ok "  ...the plan: the host, the certificate, its key path, the issuing and root CA from chain.p7b, the host's UUID" || bad "  ...the plan (see above)"
import json, sys
p = json.load(open(sys.argv[1]))["vmware_esxi_ssh_install_plan"]
got = (len(p), p[0]["name"], p[0]["cert"]["serial"], p[0]["cert"]["sha256"] == sys.argv[2], p[0]["key_path"][:28], sorted(c["subject"] for c in p[0]["chain"]), p[0].get("host_uuid"))
want = (1, "DC0_H0", "5A17", True, "/etc/vmware/ssl/rui-pending-", ["CN=Test PKI Issuing CA", "CN=Test PKI Root CA"], sys.argv[3])
if got != want:
    print("plan mismatch:\n got  %r\n want %r" % (got, want))
    sys.exit(1)
EOPY
run "approved: on its own (no plan) - refused, nothing changed" fail vmware_esxi_ssh_install_approved.yml -- "Nothing to install: no approved plan"
run "approved: another workflow's plan - refused" fail vmware_esxi_ssh_install_approved.yml -e "@$work/plan.json" -e awx_workflow_job_id=96 \
    -- "did not come from this workflow's own check step (it is from workflow job 95, this is workflow job 96)"
run "approved: dry run - WOULD INSTALL, nothing changed" ok vmware_esxi_ssh_install_approved.yml --check -e "@$work/plan.json" -e awx_workflow_job_id=95 \
    -- "WOULD INSTALL | DC0_H0 | serial 5A17"
[ "$(served)" = "$old_sha" ] && ok "  ...the host serves its old certificate" || bad "  ...the dry run changed the certificate"
esx 'touch /etc/vmware/rhttpproxy-fail-once'
run "approved: rhttpproxy fails to restart - PUT BACK (SA-VMCERT-29), the job fails" fail vmware_esxi_ssh_install_approved.yml -e "@$work/plan.json" -e awx_workflow_job_id=95 \
    -- "PUT BACK | DC0_H0 | installed, but" "rhttpproxy 1)" "the old certificate is back (port 443 (read at 127.0.0.1:$tls_port) serves it" "SA-VMCERT-29" "1 not installed"
[ "$(served)" = "$old_sha" ] && ok "  ...the host serves the old certificate again" || bad "  ...served: $(served) (old $old_sha, new $new_sha)"
[ "$(esx 'ls /etc/vmware/ssl/rui.crt.*.bak /etc/vmware/ssl/rui.key.*.bak | wc -l')" = 2 ] && ok "  ...the backups rui.crt/rui.key.<stamp>.bak on the host" || bad "  ...the backups: $(esx 'ls /etc/vmware/ssl/')"
[ "$(esx 'ls /etc/vmware/ssl/rui-pending-*.key | wc -l')" = 1 ] && ok "  ...the staged key stays for another try" || bad "  ...the staged key is gone"
grep -q '"status": "pending"' "$share/$run2/request.json" && ok "  ...$run2 still pending" || bad "  ...$run2 marked"
# 1.159.3: "Turn lockdown off for the run?" answered 'true' as the survey sends it - vcsim's host is out of lockdown (vcsim has
# no HostAccessManager.ChangeLockdownMode: normal -> off -> back is covered by tests/test_vmware_esxi_ssh.py with fakes): never touched
run "approved: for real - INSTALLED, port 443 serves it, the staged key removed (lockdown flag 'true': a host out of lockdown untouched)" ok \
    vmware_esxi_ssh_install_approved.yml -e "@$work/plan.json" -e awx_workflow_job_id=95 -e '{"vmware_esxi_lockdown_off_for_run": "true"}' \
    -- "INSTALLED | DC0_H0 | serial 5A17, expires $new_exp UTC, sha256 $new_sha | port 443 (read at 127.0.0.1:$tls_port) serves it" "staged key removed" "backup rui.crt/rui.key." \
    "!LOCKDOWN |" "!LOCKDOWN NOT PUT BACK"
[ "$(served)" = "$new_sha" ] && ok "  ...the host serves the new certificate ($new_sha)" || bad "  ...served: $(served)"
[ -z "$(esx 'ls /etc/vmware/ssl/rui-pending-*.key 2>/dev/null')" ] && ok "  ...no staged key left on the host" || bad "  ...a staged key left: $(esx 'ls /etc/vmware/ssl/rui-pending-*.key')"
[ "$(esx "stat -c '%a' /etc/vmware/ssl/rui.key /etc/vmware/ssl/rui.crt" | tr '\n' ' ')" = "1400 1444 " ] && ok "  ...rui.key 0400 + sticky, rui.crt 0444 + sticky" || bad "  ...modes: $(esx "stat -c '%a' /etc/vmware/ssl/rui.key /etc/vmware/ssl/rui.crt" | tr '\n' ' ')"
[ "$(esx 'grep -c "BEGIN CERTIFICATE" /etc/vmware/ssl/rui.crt')" = 2 ] && ok "  ...rui.crt holds the leaf and the issuing CA (not the root)" || bad "  ...rui.crt holds $(esx 'grep -c "BEGIN CERTIFICATE" /etc/vmware/ssl/rui.crt') certificate(s)"
esx 'grep -q "Test PKI Root CA" /etc/vmware/ssl/rui.crt' && bad "  ...the root is in rui.crt" || ok "  ...no root in rui.crt"
[ -z "$(esx 'ls -d /tmp/sa-esxssh.* 2>/dev/null')" ] && ok "  ...no work folder left on the host" || bad "  ...a work folder left"
grep -q '"status": "installed"' "$share/$run2/request.json" && grep -q "\"installed_sha256\": \"$new_sha\"" "$share/$run2/request.json" && ok "  ...$run2 says installed, the sha256" || bad "  ...$run2 not marked installed"
run "check again: INSTALLED ALREADY, nothing handed on" ok vmware_esxi_ssh_install_check.yml -- "INSTALLED ALREADY | DC0_H0 | ESXi host | $run2" "!NEEDS APPROVAL:"
[ "$(vstats)" = "{}" ] && ok "  ...no plan handed on" || bad "  ...a plan for an installed one"
run "approved: the same plan again - the run is installed already; planned again: vCenter does not show it (vcsim), the staged key is gone - REFUSED SA-VMCERT-27" fail \
    vmware_esxi_ssh_install_approved.yml -e "@$work/plan.json" -e awx_workflow_job_id=95 -- "REFUSED | DC0_H0 | SA-VMCERT-27: the staged key"
[ "$(served)" = "$new_sha" ] && ok "  ...the host keeps the new certificate" || bad "  ...served: $(served)"

# ---- the staged key lost, or another one ------------------------------------------------------------------------------
rm -f "$share"/inbox/*
run "CSR: a new run for the next certificate" ok vmware_esxi_ssh_csr.yml -e '{"vmware_cert_request_for": ["DC0_H0"], "awx_job_id": 4713}' -- "MADE | DC0_H0"
run3="$(ls "$share" | grep '^esxi-ssh-.*-job4713$' | head -1)"
"$py" - "$share/$run3" "$share/inbox" <<'EOPY'
import datetime, sys
from cryptography import x509
from cryptography.x509.oid import NameOID
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
run, inbox = sys.argv[1], sys.argv[2]
csr = x509.load_pem_x509_csr(open(run + "/DC0_H0.csr", "rb").read())
now = datetime.datetime.now(datetime.timezone.utc)
cakey = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test PKI CA 2")])
sans = csr.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
leaf = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(name).public_key(csr.public_key()).serial_number(0x5A18)
        .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=397)).add_extension(sans, False).sign(cakey, hashes.SHA256()))
open(inbox + "/DC0_H0.pem", "wb").write(leaf.public_bytes(serialization.Encoding.PEM))
EOPY
run "check: the next certificate (PEM) READY" fail vmware_esxi_ssh_install_check.yml -e awx_workflow_job_id=97 -- "READY | DC0_H0 | ESXi host | $run3" "serial 5A18"
vstats > "$work/plan3.json"
key3="$(esx 'ls /etc/vmware/ssl/rui-pending-*.key')"
esx "rm -f $key3"
run "approved: the staged key lost (a reboot before auto-backup.sh) - REFUSED SA-VMCERT-27, nothing changed" fail vmware_esxi_ssh_install_approved.yml \
    -e "@$work/plan3.json" -e awx_workflow_job_id=97 -- "REFUSED | DC0_H0 | SA-VMCERT-27: the staged key $key3 is not on the host" "run VMware - ESXi CSR over SSH again"
[ "$(served)" = "$new_sha" ] && ok "  ...the host keeps its certificate" || bad "  ...served: $(served)"
esx "openssl genrsa -out $key3 2048 >/dev/null 2>&1 && chmod 1400 $key3"
run "approved: another key staged under the name - REFUSED SA-VMCERT-28, nothing changed" fail vmware_esxi_ssh_install_approved.yml \
    -e "@$work/plan3.json" -e awx_workflow_job_id=97 -- "REFUSED | DC0_H0 | SA-VMCERT-28: the staged key $key3 is not the key of this certificate (key_mismatch"
esx 'echo 11111111-2222-3333-4444-555555555555 > /etc/vmware/fake-uuid'
run "approved: the SSH address leads to another host - REFUSED SA-VMCERT-33, nothing written" fail vmware_esxi_ssh_install_approved.yml \
    -e "@$work/plan3.json" -e awx_workflow_job_id=97 -- "REFUSED | DC0_H0 | SA-VMCERT-33: the host reached over SSH has UUID 11111111-2222-3333-4444-555555555555"
[ "$(served)" = "$new_sha" ] && ok "  ...the host keeps its certificate" || bad "  ...served: $(served)"
esx "echo $uuid > /etc/vmware/fake-uuid"
[ "$(served)" = "$new_sha" ] && ok "  ...the host keeps its certificate" || bad "  ...served: $(served)"
[ "$(esx 'ls /etc/vmware/ssl/rui.crt.*.bak | wc -l')" = 2 ] && ok "  ...no new backup was made (nothing written)" || bad "  ...backups: $(esx 'ls /etc/vmware/ssl/rui.crt.*.bak')"

echo
if [ $fails -eq 0 ]; then echo "ALL PASSED"; else echo "$fails FAILED"; exit 1; fi
