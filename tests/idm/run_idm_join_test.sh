#!/usr/bin/env bash
# Real FreeIPA + systemd AlmaLinux 9. Use core 2.16 (the client's platform Python is 3.9).
# Images must be local. The client needs working enabled AlmaLinux repositories.
set -euo pipefail
cd "$(dirname "$0")/../.."
eng=${CONTAINER_ENGINE:-podman}
core=${IDM_TEST_ANSIBLE:-$HOME/.cache/sa-venv216-1370/bin/ansible-playbook}
ipa_img=quay.io/freeipa/freeipa-server:almalinux-9
cli_img=${IDM_TEST_CLIENT_IMAGE:-docker.io/library/almalinux:9}
ee_img=docker.io/library/python:3.12-slim
for image in "$ipa_img" "$cli_img" "$ee_img"; do
    "$eng" image exists "$image" || { echo "ABORT - need local $image and working $eng"; exit 1; }
done
test -x "$core"
# FreeIPA restarts nis-domainname.service. Podman blocks setdomainname without SYS_ADMIN.
# Give it only to the disposable rootless client with its own UTS namespace.
[[ $("$eng" info --format '{{.Host.Security.Rootless}}') == true ]] || { echo 'ABORT - use rootless Podman'; exit 1; }
work=$(mktemp -d)
name="sa-idmj-$(printf %s "${work##*.}" | tr "A-Z" "a-z")"
server="$name-server"
client="$name-client"
ee="$name-ee"
fqdn=app01.corp.example.mil
idm=idm1.corp.example.mil
pw="Lab-$(openssl rand -hex 14)"
joinpw="Join-$(openssl rand -hex 14)"
diagnose() {
    export LAB_PASSWORD="$pw"
    echo 'Job summary'
    if [[ -s "$work/output" ]]; then
        grep -E 'SA-IDMJ-|Cause:|FULL LOG:|^fatal:|failed=|^ERROR' "$work/output" | tail -15 |
            python3 roles/idm_join/files/diagnostics.py summary || true
    fi
    echo 'Last 60 lines of /var/log/ipaclient-install.log'
    "$eng" exec "$client" tail -n 60 /var/log/ipaclient-install.log 2>/dev/null |
        python3 roles/idm_join/files/diagnostics.py tail || true
}
cleanup() {
    if [[ $? != 0 && -f "$work/output" ]]; then diagnose; fi
    "$eng" rm -f "$client" "$server" "$ee" >/dev/null 2>&1 || true
    "$eng" rmi "localhost/$name-init:latest" >/dev/null 2>&1 || true
    "$eng" volume rm "$name-data" >/dev/null 2>&1 || true
    "$eng" network rm "$name" >/dev/null 2>&1 || true
    rm -rf "${work:?}"
}
trap cleanup EXIT
"$eng" network create "$name" >/dev/null
"$eng" volume create "$name-data" >/dev/null
"$eng" run --pull=never -d --name "$server" -h "$idm" --network "$name" --network-alias "$idm" \
    --read-only -v "$name-data:/data:Z" -e "PASSWORD=$pw" "$ipa_img" \
    ipa-server-install -U -r CORP.EXAMPLE.MIL --domain=corp.example.mil --no-ntp --no-pkinit >/dev/null
echo "Installing FreeIPA (5-10 minutes)"
for _ in $(seq 1 90); do
    if "$eng" logs "$server" 2>&1 | grep -E 'Setup complete|command failed' >/dev/null; then break; fi
    sleep 10
done
"$eng" logs "$server" 2>&1 | grep 'Setup complete' >/dev/null || { echo 'ABORT - IdM setup failed'; exit 1; }

# Test the two built-in roles independently, with fresh user tickets. Never print an OTP.
"$eng" exec -i -e "JOINPW=$joinpw" "$server" bash -se <<'SERVER'
echo "$PASSWORD" | kinit admin >/dev/null
ipa hostgroup-add rhel9 --desc 'test clients' >/dev/null
for user in svc_enroll svc_join; do
    echo "$JOINPW" | ipa user-add "$user" --first=Svc --last=Join --password >/dev/null
    ipa user-mod "$user" --setattr krbPasswordExpiration=20991231000000Z >/dev/null
done
ipa role-add-member 'Enrollment Administrator' --users=svc_enroll >/dev/null
ipa role-add-member 'IT Specialist' --users=svc_join >/dev/null
echo "$JOINPW" | kinit svc_enroll >/dev/null
if ipa host-add probe1.corp.example.mil --force >/dev/null 2>/tmp/enrollment-error; then
    ipa host-mod probe1.corp.example.mil --random >/dev/null
    echo 'Unexpected role result - Enrollment Administrator can add hosts and set a password. Review docs.'
    exit 1
fi
grep -Ei 'insufficient access|not allowed|permission|access denied' /tmp/enrollment-error >/dev/null || {
    echo 'Unexpected error from host-add'; tail -2 /tmp/enrollment-error; exit 1;
}
echo 'PASS - Enrollment Administrator cannot add a host'
echo "$JOINPW" | kinit svc_join >/dev/null
ipa host-add probe2.corp.example.mil --force >/dev/null
ipa host-mod probe2.corp.example.mil --random >/dev/null
echo 'PASS - IT Specialist can add a host and set its one-time password'
SERVER

"$eng" cp "$server:/etc/ipa/ca.crt" "$work/ca.crt"
"$eng" run --pull=never -d --name "$ee" --network "$name" -v "$work/ca.crt:$work/ca.crt:ro,Z" "$ee_img" sleep infinity >/dev/null
# Prepare the OS only. ipa-client and its dependencies are installed by the playbook.
mkdir "$work/build"
cat >"$work/build/Containerfile" <<BUILD
FROM $cli_img
RUN dnf -qy install systemd python3 python3-dnf hostname procps-ng openssh-server sudo && systemctl enable sshd
BUILD
"$eng" build --pull=never -q -t "localhost/$name-init:latest" "$work/build" >/dev/null
"$eng" run --pull=never -d --name "$client" -h "$fqdn" --network "$name" --network-alias "$fqdn" \
    --uts=private --cap-add=SYS_ADMIN --security-opt=label=disable --security-opt=seccomp=unconfined --publish 127.0.0.1::22 --systemd=always "localhost/$name-init:latest" /sbin/init >/dev/null
"$eng" exec "$client" systemctl is-system-running --wait || "$eng" exec "$client" systemctl --failed --no-legend
"$eng" exec "$client" systemctl start dbus

# Use real SSH with a local Machine account and sudo before SSSD exists.
"$eng" exec "$client" systemctl enable --now sshd
"$eng" exec "$client" systemctl is-active sshd
"$eng" exec "$client" sh -c 'command -v nisdomainname'
ssh-keygen -q -t rsa -b 3072 -N '' -f "$work/machine"
"$eng" exec -i "$client" bash -ec '
    useradd -m operator_ij
    install -d -m 700 -o operator_ij -g operator_ij /home/operator_ij/.ssh
    install -m 600 -o operator_ij -g operator_ij /dev/stdin /home/operator_ij/.ssh/authorized_keys
    echo "operator_ij ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/idm-join
    chmod 440 /etc/sudoers.d/idm-join
' < "$work/machine.pub"
port=$("$eng" port "$client" 22/tcp | cut -d: -f2)
"$eng" exec "$client" cat /etc/ssh/ssh_host_rsa_key.pub | sed "s/^/[127.0.0.1]:$port /" > "$work/known_hosts"
# Local delegation uses a pipelined Python in the EE container for the IdM network and CA.
cat >"$work/ee-python" <<'PYTHON'
#!/bin/sh
exec "$ENGINE" exec -i "$EE" /usr/local/bin/python3 "$@"
PYTHON
chmod 700 "$work/ee-python"
cat >"$work/inventory" <<INV
$idm
localhost ansible_connection=local ansible_python_interpreter=$work/ee-python
[all:vars]
ansible_connection=ssh
ansible_user=operator_ij
ansible_python_interpreter=/usr/bin/python3
ansible_ssh_private_key_file=$work/machine
ansible_ssh_common_args=-o HostName=127.0.0.1 -o Port=$port -o UserKnownHostsFile=$work/known_hosts -o IdentitiesOnly=yes -o HostKeyAlgorithms=rsa-sha2-512,rsa-sha2-256
INV
export EE="$ee" ENGINE="$eng" IDM_SERVER="$idm" IDM_CA_PATH="$work/ca.crt"
export IDM_USER=svc_join IDM_PASSWORD="$joinpw" ANSIBLE_NOCOLOR=1 ANSIBLE_SSH_USETTY=false ANSIBLE_PIPELINING=true
# Only the server is in the inventory. The forwarded port belongs to the client alone.
if grep -Fq "$fqdn" "$work/inventory"; then echo 'FAIL - client was already in inventory'; exit 1; fi
for attempt in join again; do
    "$core" -i "$work/inventory" playbooks/linux_idm_join.yml \
        -e "idm_join_new_hosts=$fqdn" -e '{"idm_join_server_inventory_name":"","idm_join_hostgroups":"rhel9","idm_join_test_user":"svc_join","idm_join_allow_missing_dns":true}' \
        >"$work/output" 2>&1
    if grep -Fq "$joinpw" "$work/output"; then echo 'FAIL - credential printed'; exit 1; fi
    if [[ $attempt == join ]]; then
        grep -F 'joined CORP.EXAMPLE.MIL' "$work/output"
        "$eng" exec "$client" kinit -k "host/$fqdn@CORP.EXAMPLE.MIL"
        "$eng" exec "$client" systemctl is-active sssd
        "$eng" exec "$client" systemctl is-active sshd
        "$eng" exec "$client" systemctl is-active nis-domainname
        "$eng" exec "$client" nisdomainname | grep -Fx corp.example.mil
        "$eng" exec "$client" id svc_join
        "$eng" exec "$client" test -s /etc/ipa/default.conf
        "$eng" exec "$server" ipa hostgroup-show rhel9 | grep -F "$fqdn"
    else
        grep -F 'and healthy. No change.' "$work/output"
        grep -E '^app01[.]corp[.]example[.]mil +: .*changed=0 .*failed=0' "$work/output"
    fi
    echo "PASS - $attempt"
done
echo 'ALL PASSED'
