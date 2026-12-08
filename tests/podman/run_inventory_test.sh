#!/usr/bin/env bash
# Real playbooks, fake local Podman, sudo identities and database sink. SSH failure uses an offline stub.
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
work=$(mktemp -d)
trap 'rm -rf "${work:?}"' EXIT
mkdir -p "$work/actions" "$work/bin"
ln -s "$root/tests/podman/podman" "$work/bin/podman"
cat > "$work/bin/sudo" <<'STUB'
#!/usr/bin/env bash
while [[ $# -gt 0 ]]; do
    case "$1" in
      -u) export TEST_OWNER="$2"; [[ "$TEST_OWNER" != unavailable ]] || exit 1; shift 2 ;;
      -*) shift ;;
      *) exec "$@" ;;
    esac
done
STUB
cat > "$work/bin/id" <<'STUB'
#!/usr/bin/env bash
if [[ "$*" == "-un" && -n "${TEST_OWNER:-}" ]]; then echo "$TEST_OWNER"; else exec /usr/bin/id "$@"; fi
STUB
cat > "$work/bin/getent" <<'STUB'
#!/usr/bin/env bash
case "$2" in
  ansible|root) echo "$2:x:1000:1000::/:/bin/sh" ;;
  missing) exit 2 ;;
  *) exit 99 ;;
esac
STUB
chmod +x "$work/bin/getent"
chmod +x "$work/bin/sudo" "$work/bin/id"
cat > "$work/actions/site_podman_db.py" <<'STUB'
import json
import os
from ansible.plugins.action import ActionBase

class ActionModule(ActionBase):
    def run(self, tmp=None, task_vars=None):
        args = self._task.args
        if args.get("cursors"):
            return {"failed": True} if os.getenv("FAIL_CURSOR") else {"reads": {}}
        with open(os.environ["TEST_SNAPSHOT"], "w") as f:
            json.dump(args["hosts"], f)
        return {"failed": True, "msg": "SA-PODINV-03: INSERT denied"} if os.getenv("FAIL_STORE") else {"findings": {}}
STUB
printf '#!/bin/sh\nexit 255\n' > "$work/bin/ssh"
chmod +x "$work/bin/ssh"
cat > "$work/hosts" <<INV
app01 ansible_connection=local ansible_python_interpreter=$(command -v python3)
app02 ansible_connection=ssh ansible_ssh_executable=$work/bin/ssh
INV
export PATH="$work/bin:$PATH" TEST_SNAPSHOT="$work/snapshot" ANSIBLE_ACTION_PLUGINS="$work/actions:$root/plugins/action"
export ANSIBLE_SSH_CONTROL_PATH_DIR="$work/control"
export ANSIBLE_LOCAL_TEMP="$work/local" ANSIBLE_REMOTE_TEMP="$work/remote" ANSIBLE_PIPELINING=true
ansible-playbook -i "$work/hosts" playbooks/podman_inventory.yml -e "ansible_become_exe=$work/bin/sudo" \
    -e '{"podman_inventory_users":["ansible","missing","invalid.name"]}'
python3 - "$TEST_SNAPSHOT" <<'PY'
import json, sys
doc = json.load(open(sys.argv[1]))
assert "sentinel-secret" not in str(doc)
for owner in ("root", "ansible"):
    rows = doc["app01"][owner]
    assert not rows["errors"], rows
    assert rows["containers"][0]["name"] == "web-" + owner, rows
    assert rows["containers"][0]["env_names"] == ["TOKEN"]
assert "SA-PODINV-01" in str(doc["app02"])
for bad in ("missing","invalid.name"):
    assert "owner skipped: invalid name" in str(doc["app01"][bad])
PY
cat > "$work/actions/site_podman_inventory.py" <<'STUB'
from ansible.plugins.action import ActionBase

class ActionModule(ActionBase):
    def run(self, tmp=None, task_vars=None):
        if self._task.args.get("discover"):
            return {"failed": True, "msg": "discovery failed"}
        return self._execute_module(module_name="site_podman_inventory", module_args=self._task.args, task_vars=task_vars)
STUB
if FAIL_STORE=1 FAIL_CURSOR=1 ansible-playbook -i "$work/hosts" playbooks/podman_inventory.yml -l app01 \
    -e "ansible_become_exe=$work/bin/sudo" >"$work/failed"; then exit 1; fi
for expected in 'rootless owners not discovered' 'events gap' 'SA-PODINV-03: INSERT denied'; do
    grep -F "$expected" "$work/failed" >/dev/null
done
for op in stop restart remove-unused-images; do
    if ansible-playbook -i "$work/hosts" playbooks/podman_container_action.yml -l app01 \
        -e "target=app01 podman_user=ansible podman_action=$op podman_container=web" >"$work/refused"; then exit 1; fi
    grep -F SA-PODACT-01 "$work/refused" >/dev/null
done
ansible-playbook -i "$work/hosts" playbooks/podman_container_action.yml -l app01 --check \
    -e "ansible_become_exe=$work/bin/sudo target=app01 podman_user=ansible podman_action=remove-unused-images" >"$work/check"
grep -F 'Would run podman image prune --force' "$work/check" >/dev/null
export ANSIBLE_SHOW_CUSTOM_STATS=true
cid=$(python3 -c 'print("a" * 64)')
python3 - "$work/approved" "$cid" <<'PYTEST'
import json, sys
plan = dict(workflow="71", host="app01", owner="ansible", action="stop", container=sys.argv[2])
with open(sys.argv[1], "w") as f:
    json.dump(dict(awx_workflow_job_id=71, awx_workflow_job_name="Podman - approved action", podman_approval_plan=plan,
                   target="app01", podman_user="ansible", podman_action="stop", podman_container=sys.argv[2]), f)
PYTEST
if ansible-playbook -i "$work/hosts" playbooks/podman_container_action.yml -l app01 -e "@$work/approved" \
    -e 'awx_workflow_job_name=unrelated' >"$work/refused"; then exit 1; fi
grep -F SA-PODACT-01 "$work/refused" >/dev/null
ansible-playbook -i "$work/hosts" playbooks/podman_container_action.yml -l app01 -e "@$work/approved" \
    -e "ansible_become_exe=$work/bin/sudo" >"$work/accepted"
grep -F podman_result "$work/accepted" >/dev/null
for op in logs inspect; do
    ansible-playbook -i "$work/hosts" playbooks/podman_container_action.yml -l app01 \
        -e "ansible_become_exe=$work/bin/sudo target=app01 podman_user=ansible podman_action=$op podman_container=$cid" >"$work/$op"
    grep -F podman_result "$work/$op" >/dev/null
done
grep -F 'sample log line' "$work/logs" >/dev/null
grep -F env_names "$work/inspect" >/dev/null
if grep -F 'sentinel-secret' "$work/inspect" "$work/logs"; then exit 1; fi
echo 'PASS: root and rootless scopes, unreachable host, secret redaction, check-mode cleanup preview and logs/inspect job artifacts'
