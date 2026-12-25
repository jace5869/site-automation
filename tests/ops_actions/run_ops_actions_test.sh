#!/usr/bin/env bash
# Exercise both AAP playbooks and verify the resulting SWIS and vCenter state.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
cd "$here/../.."
ap="${ANSIBLE_PLAYBOOK:-ansible-playbook}"
py="${VMWARE_TEST_PYTHON:-$(command -v python3)}"
engine="${CONTAINER_ENGINE:-$(command -v podman || command -v docker)}"
port="${VCSIM_PORT:-18959}"
name="vcsim-ops-$$"
work="$(mktemp -d)"
mock_pid=""
cleanup() {
    if [[ -n "$mock_pid" ]]; then kill "$mock_pid" 2>/dev/null || true; fi
    "$engine" rm -f "$name" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT
export VMWARE_HOST=127.0.0.1 VMWARE_USER=user VMWARE_PASSWORD=pass VMWARE_PORT="$port"
export ANSIBLE_COLLECTIONS_PATH="${VMWARE_COLLECTIONS:-$work/collections}"
export ANSIBLE_NOCOLOR=1 ANSIBLE_SHOW_CUSTOM_STATS=true
export SOLARWINDS_MANAGE_URL="https://127.0.0.1:$((port+2))"
export SOLARWINDS_MANAGE_USERNAME=operator1 SOLARWINDS_MANAGE_PASSWORD=mock SOLARWINDS_MANAGE_VERIFY=false
"$engine" run -d --name "$name" -p "127.0.0.1:$port:8989" docker.io/vmware/vcsim:v0.52.0 \
    -l 0.0.0.0:8989 -api-version 8.0 -cluster 1 -host 3 -vm 1 >/dev/null
# Discover the fixture names from vCenter. Consolidate the fixture VMs on one host if all hosts have guests.
cat > "$work/state.py" <<'PY'
import json, os, sys, time
from pathlib import Path
from pyVim.connect import Disconnect, SmartConnect
from pyVmomi import vim

for _ in range(120):
    try:
        si = SmartConnect(host="127.0.0.1", port=int(os.environ["VMWARE_PORT"]), user="user", pwd="pass",
                          disableSslCertValidation=True)
        break
    except Exception:
        time.sleep(0.5)
else:
    sys.exit("vcsim did not start")

def wait(task):
    for _ in range(300):
        if task.info.state == "success":
            return
        if task.info.state == "error":
            raise RuntimeError(task.info.error.msg)
        time.sleep(0.1)
    raise RuntimeError("vcsim fixture task timed out")

try:
    content = si.RetrieveContent()
    view = content.viewManager.CreateContainerView(content.rootFolder, [vim.ClusterComputeResource], True)
    cluster = next(c for c in view.view if c.name == "DC0_C0")
    hosts = sorted(cluster.host, key=lambda h: h.name)
    if sys.argv[1] == "setup":
        wait(cluster.ReconfigureComputeResource_Task(
            spec=vim.cluster.ConfigSpecEx(drsConfig=vim.cluster.DrsConfigInfo(enabled=False)), modify=True))
        busy = next(h for h in hosts if any(v.runtime.powerState == "poweredOn" for v in h.vm))
        empty = next((h for h in hosts if not h.vm), None)
        if empty is None:
            empty = next(h for h in hosts if h != busy)
            for v in list(empty.vm):
                wait(v.RelocateVM_Task(spec=vim.vm.RelocateSpec(host=busy)))
        nodes = [dict(NodeID=i, Caption=h.name, DNS=h.name, UnManaged=False) for i, h in enumerate(hosts, 1)]
        nodes.append(dict(NodeID=50, Caption="esx01", DNS="esx01.example.mil", IPAddress="192.0.2.1", UnManaged=False))
        nodes.append(dict(NodeID=60, Caption="Core Switch 01", DNS="", IPAddress="192.0.2.60", UnManaged=False))
        nodes.append(dict(NodeID=61, Caption="DC1 | Core | Sw 01", DNS="", IPAddress="192.0.2.61", UnManaged=False))
        nodes.append(dict(NodeID=62, Caption="dup-node", DNS="dup1.example.mil", IPAddress="192.0.2.62", UnManaged=False))
        nodes.append(dict(NodeID=63, Caption="dup-node", DNS="dup2.example.mil", IPAddress="192.0.2.63", UnManaged=False))
        nodes.append(dict(NodeID=64, Caption="renamed-node", DNS="", IPAddress="192.0.2.64", UnManaged=False))
        Path(sys.argv[2]).write_text(json.dumps(nodes))
        print(empty.name, busy.name)
    else:
        host = next(h for h in hosts if h.name == sys.argv[2])
        if sys.argv[1] == "running":
            print(sorted(v.name for v in host.vm if v.runtime.powerState == "poweredOn"))
        else:
            print(host.runtime.inMaintenanceMode)
finally:
    Disconnect(si)
PY
"$py" "$work/state.py" setup "$work/nodes.json" > "$work/hosts"
read -r empty busy < "$work/hosts"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
    -keyout "$work/key" -out "$work/cert" >/dev/null 2>&1
touch "$work/invokes"
"$py" "$here/swis_mock.py" "$work/nodes.json" "$work/invokes" "$work/cert" "$work/key" "$((port+2))" >"$work/mock.log" 2>&1 &
mock_pid=$!
printf 'localhost ansible_connection=local ansible_python_interpreter=%s\n' "$py" > "$work/inventory"
fails=0
run() {
    local label="$1" want="$2" pb="$3" rc=0 needle
    shift 3
    local args=()
    while [[ "$1" != -- ]]; do args+=("$1"); shift; done
    shift
    "$ap" -i "$work/inventory" "playbooks/$pb.yml" -e vmware_validate_certs=false \
        -e awx_user_name=operator1 -e awx_job_id=42 "${args[@]}" >"$work/out" 2>&1 || rc=$?
    if [[ "$want" == ok && $rc != 0 || "$want" == fail && $rc == 0 ]]; then
        echo "FAIL - $label (exit $rc)"; cat "$work/out"; fails=$((fails+1)); return
    fi
    for needle in "$@"; do
        if ! grep -Fq -- "$needle" "$work/out"; then
            echo "FAIL - $label (missing $needle)"; cat "$work/out"; fails=$((fails+1)); return
        fi
    done
    echo "ok   - $label"
}
equal() {
    if [[ "$2" == "$3" ]]; then echo "ok   - $1"; else echo "FAIL - $1 ($2 != $3)"; fails=$((fails+1)); fi
}
sw=solarwinds_node_manage
vm=vmware_host_maintenance
reason=(-e sw_node_reason=maintenance)
node=(-e sw_node_hosts=esx01 "${reason[@]}")
real=(-e sw_node_dry_run=false)
run 'preview node' ok "$sw" "${node[@]}" -- "DRY RUN - nothing was changed. Set 'Dry run?' to false to do it." 'would unmanage' 'by operator1 | AAP job 42'
equal 'preview made no invoke' "$(wc -l < "$work/invokes")" 0
run 'unmanage for four hours' ok "$sw" "${node[@]}" "${real[@]}" -e sw_node_duration=4h -- 'unmanaged until' 'to undo: run with action remanage' ' | done | '
# The existing four-hour window covers this new one-hour request in full.
run 'already covered' ok "$sw" "${node[@]}" "${real[@]}" -- 'already unmanaged until' ' | unchanged | '
equal 'one unmanage invoke' "$(wc -l < "$work/invokes")" 1
run 'remanage' ok "$sw" "${node[@]}" "${real[@]}" -e sw_node_action=remanage -- 'remanaged node'
equal 'one remanage invoke' "$(wc -l < "$work/invokes")" 2
run 'picked node with space and custom 30m' ok "$sw" "${reason[@]}" "${real[@]}" -e sw_node_duration=30m \
    -e '{"sw_node_picked": ["Core Switch 01 | 192.0.2.60 | N:60"]}' -- 'unmanaged until' 'to undo: run with action remanage'
run 'picked node with pipe' ok "$sw" "${reason[@]}" "${real[@]}" \
    -e '{"sw_node_picked": ["DC1 | Core | Sw 01 | 192.0.2.61 | N:61"]}' -- 'unmanaged until'
run 'picked duplicate caption takes exact NodeID' ok "$sw" "${reason[@]}" "${real[@]}" \
    -e '{"sw_node_picked": ["dup-node | 192.0.2.62 | N:62"]}' -- 'unmanaged until'
run 'picked renamed caption fails 04' fail "$sw" "${reason[@]}" "${real[@]}" \
    -e '{"sw_node_picked": ["old-name | 192.0.2.64 | N:64"]}' -- SA-SWNODE-04
run 'picked deleted node fails 04' fail "$sw" "${reason[@]}" "${real[@]}" \
    -e '{"sw_node_picked": ["gone-node | 192.0.2.99 | N:99"]}' -- SA-SWNODE-04
equal 'five total invokes after picks' "$(wc -l < "$work/invokes")" 5
run 'missing node' fail "$sw" "${reason[@]}" -e sw_node_hosts=absent -- 'host | node/state | result | why' SA-SWNODE-03
run 'empty reason' fail "$sw" -e sw_node_hosts=esx01 -- SA-SWNODE-01
run 'cluster node preview' ok "$sw" "${reason[@]}" -e sw_node_cluster=DC0_C0 -- 'would unmanage' "$empty" "$busy"
equal 'cluster preview made no invoke' "$(wc -l < "$work/invokes")" 5
host=(-e vmware_host_maint_reason=maintenance -e "vmware_host_maint_hosts=$empty")
write=(-e vmware_host_maint_dry_run=false)
run 'preview host entry' ok "$vm" "${host[@]}" -- 'would enter maintenance mode' 'by operator1 | AAP job 42'
equal 'preview preserved host state' "$("$py" "$work/state.py" maintenance "$empty")" False
run 'enter maintenance' ok "$vm" "${host[@]}" "${write[@]}" -- 'entered maintenance mode'
run 'already in maintenance' ok "$vm" "${host[@]}" "${write[@]}" -- 'already in maintenance' ' | unchanged | '
run 'exit maintenance' ok "$vm" "${host[@]}" "${write[@]}" -e vmware_host_maint_action=exit -- 'exited maintenance mode'
equal 'host exited maintenance' "$("$py" "$work/state.py" maintenance "$empty")" False
running="$("$py" "$work/state.py" running "$busy")"
run 'running guests without DRS' fail "$vm" "${host[@]}" "${write[@]}" -e "vmware_host_maint_hosts=$busy" -- SA-HOSTMM-04
equal 'same guests still powered on' "$("$py" "$work/state.py" running "$busy")" "$running"
run 'whole cluster refused' fail "$vm" "${host[@]}" "${write[@]}" -e vmware_host_maint_cluster=DC0_C0 -- SA-HOSTMM-06
run 'unknown host refused' fail "$vm" "${host[@]}" -e vmware_host_maint_hosts=absent -- SA-HOSTMM-02
if ((fails)); then echo "$fails FAIL"; exit 1; fi
echo 'all ops action scenarios passed'
