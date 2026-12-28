#!/bin/bash
# Real workflow 49 playbooks. Use only locally installed UBI images and containers.podman.
set -euo pipefail
cd "$(dirname "$0")/../.."
engine=${CONTAINER_ENGINE:-podman}
ap=${ANSIBLE_PLAYBOOK:-ansible-playbook}
if ! "$engine" info >/dev/null 2>&1; then echo 'SKIP podman unavailable'; exit 0; fi
if [[ -n ${DISK_TEST_COLLECTIONS:-} ]]; then export ANSIBLE_COLLECTIONS_PATH=$DISK_TEST_COLLECTIONS; fi
if ! ansible-doc -t connection containers.podman.podman 2>/dev/null | grep -i 'containers.podman.podman' >/dev/null; then
    echo 'SKIP containers.podman missing'; exit 0
fi
DISK_TEST_GUARD=1 python3 tests/test_disk_cleanup_1920.py
work=$(mktemp -d)
container=
cleanup() {
    if [[ -n $container ]]; then "$engine" rm -f "$container" >/dev/null; fi
    rm -rf -- "${work:?}"
}
trap cleanup EXIT
# Stand in for the report job on the controller. No AAP server or network access.
mkdir -p "$work/actions"
cat > "$work/actions/site_finding_ref.py" <<'PY'
from ansible.plugins.action import ActionBase

class ActionModule(ActionBase):
    def run(self, tmp=None, task_vars=None):
        a = self._task.args
        mount = {41: "/var", 42: "/var/log", 43: "/var/log/audit"}[int(a["job_id"])]
        assert a["finding_id"] == "disk_full:app01:" + mount
        return dict(ok=True, job=dict(id=a["job_id"], name="Disk space report"),
                    finding=dict(id=a["finding_id"], host="app01", kind="disk_full", severity="critical",
                                 title="Full", data=dict(os="linux", mount=mount, pct=95, warn=85)))
PY
export ANSIBLE_ACTION_PLUGINS="$work/actions:$PWD/plugins/action"
export ANSIBLE_SHOW_CUSTOM_STATS=True ANSIBLE_NOCOLOR=1 ANSIBLE_STDOUT_CALLBACK=default
run() {
    "$ap" -i "$work/inv.yml" -l app01 -e target=app01 -e portal_requested_by=SITEA \
        -e awx_workflow_job_id=17 -e report_job="$job" -e finding_id="disk_full:app01:$mount" \
        "$@" > "$work/out" 2>&1 || { tail -30 "$work/out"; return 1; }
}
for v in 8 9 10; do
    image="registry.access.redhat.com/ubi$v/ubi:latest"
    if ! "$engine" image exists "$image"; then echo "SKIP $image missing"; continue; fi
    container=$("$engine" run -d --pull=never --network=none --security-opt label=disable \
        -v "$PWD/roles/disk_cleanup:/test/roles/disk_cleanup:ro" -v "$PWD/roles/tmp_cleanup:/test/roles/tmp_cleanup:ro" \
        -v "$PWD/tests/disk:/test/tests/disk:ro" --tmpfs /var:rw,size=64m --tmpfs /var/log:rw,size=32m \
        --tmpfs /var/log/audit:rw,size=16m "$image" sleep infinity)
    "$engine" exec "$container" bash /test/tests/disk/test_disk_clean.sh
    if [[ $v == 8 ]]; then
        "$engine" exec "$container" bash -ec '
            for i in {1..2000}; do echo old > "/var/log/batch-$i.1"; done
            touch -d "60 days ago" /var/log/batch-*.1
            start=$SECONDS
            timeout 60 bash /test/roles/disk_cleanup/files/disk_clean.sh clean /var/log rotated never 30 30 30 7 0 0 \
                --plan "$(date +%s)" /var/log/audit 1 /var/log > /run/batch
            grep -q "^kind rotated 1 0 2000 " /run/batch
            ! compgen -G "/var/log/batch-*.1" || exit 1
            (( SECONDS-start < 60 ))
            echo "PASS UBI 8 2000 rotated files in $((SECONDS-start)) seconds"'
    fi
    cat > "$work/inv.yml" <<YML
all:
  hosts:
    app01:
      ansible_host: $container
      ansible_connection: containers.podman.podman
      ansible_podman_executable: $engine
      ansible_become: false
YML
    "$engine" exec "$container" bash -ec '
        mkdir -p /var/crash /etc/audit/plugins.d
        echo "log_file = /var/log/audit/audit.log" > /etc/audit/auditd.conf
        echo "active = yes" > /etc/audit/plugins.d/au-remote.conf
        echo "remote_server = 192.0.2.1" > /etc/audit/audisp-remote.conf
        printf "#!/bin/bash\n[[ \$* == \"--signal resume\" ]] && touch /run/resumed\n" > /usr/sbin/auditctl
        chmod +x /usr/sbin/auditctl
        for f in /var/crash/core /var/log/messages.1 /var/log/maillog.1 /var/log/audit/audit.log{,.1}; do
            echo old > "$f"; touch -d "60 days ago" "$f"
        done'
    for job in 41 42 43; do
        case $job in
            41) mount=/var; kind=crash; file=/var/crash/core ;;
            42) mount=/var/log; kind=rotated; file=/var/log/messages.1 ;;
            43) mount=/var/log/audit; kind=audit; file=/var/log/audit/audit.log.1 ;;
        esac
        run playbooks/disk_cleanup_plan.yml
        python3 - "$work" "$kind" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
stats = json.JSONDecoder().raw_decode((p / "out").read_text().split("CUSTOM STATS")[-1].split("RUN:")[1].lstrip())[0]
assert stats["disk_cleanup_plan"]["app01"]["kinds"] == [sys.argv[2]], stats
plan = stats["disk_cleanup_plan"]["app01"]
assert type(plan["now"]) is int and plan["audit_dir"] == "/var/log/audit" and plan["folders"]
if sys.argv[2] == "audit":
    assert "not that every record arrived" in str(stats["site_approval_summary"])
(p / "plan.json").write_text(json.dumps({k: v for k, v in stats.items() if k.startswith("disk_cleanup_plan")}))
PY
        run playbooks/workflow_gate.yml -e workflow_gate_var=disk_cleanup_plan -e @"$work/plan.json"
        run playbooks/disk_cleanup.yml -e @"$work/plan.json" --check
        "$engine" exec "$container" test -f "$file"
        if [[ $kind == audit ]]; then
            "$engine" exec "$container" bash -ec 'echo "remote_server = LOCALHOST" > /etc/audit/audisp-remote.conf'
            if run playbooks/disk_cleanup.yml -e @"$work/plan.json" >/dev/null; then exit 1; fi
            grep -q SA-DISK-02 "$work/out"
            "$engine" exec "$container" test -f "$file"
            "$engine" exec "$container" bash -ec 'echo "remote_server = 192.0.2.1" > /etc/audit/audisp-remote.conf'
        fi
        run playbooks/disk_cleanup.yml -e @"$work/plan.json"
        grep -q 'Fixed - before' "$work/out"
        "$engine" exec "$container" test ! -e "$file"
        echo "PASS UBI $v $mount"
    done
    "$engine" exec "$container" bash -ec 'test -f /var/log/maillog.1 && test -f /var/log/audit/audit.log && test -f /run/resumed'
    "$engine" exec "$container" bash -ec '
        echo old > /var/log/audit/audit.log.1
        touch -d "60 days ago" /var/log/audit/audit.log.1
        printf "#!/bin/bash\\nexit 1\\n" > /usr/sbin/auditctl'
    if run playbooks/disk_cleanup.yml -e @"$work/plan.json" >/dev/null; then exit 1; fi
    grep -q 'Still there - before' "$work/out"
    grep -q 'Failed: audit' "$work/out"
    echo "PASS UBI $v partial failure is not Fixed"
    "$engine" rm -f "$container" >/dev/null
    container=
done
