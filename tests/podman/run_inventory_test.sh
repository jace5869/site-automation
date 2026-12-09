#!/usr/bin/env bash
# Real playbooks, fake local Podman, sudo identities and database sink. SSH failure uses an offline stub.
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
work=$(mktemp -d)
trap 'rm -rf "${work:?}"' EXIT
mkdir -p "$work/actions" "$work/bin"
mkdir -p "$work/archive/localhost"
touch "$work/archive/localhost/sample.index"
cat > "$work/bin/pmrep" <<'STUB'
#!/usr/bin/env python3
import time
t = int(time.time()) // 60 * 60 - 120
states = ("user", "nice", "sys", "idle", "wait.total", "irq.hard", "irq.soft", "steal")
print("Time,hinv.ncpu,mem.physmem,mem.util.available," + ",".join("kernel.all.cpu." + s for s in states))
for i in range(12):
    print("%d,4,8388608,2097152,%d,0,0,%d,0,0,0,0" % (t + 10*i, i*4000, i*36000))
STUB
chmod +x "$work/bin/pmrep"
ln -s "$root/tests/podman/podman" "$work/bin/podman"
cat > "$work/bin/sudo" <<'STUB'
#!/usr/bin/env bash
while [[ $# -gt 0 ]]; do
    case "$1" in
      -u) export TEST_OWNER="$2"; echo "$2" >> "$TEST_BECOME"; [[ "$TEST_OWNER" != unavailable ]] || exit 1; shift 2 ;;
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
        with open(os.environ["TEST_SNAPSHOT"] + ".perf", "w") as f:
            json.dump(args["performance"], f)
        return {"failed": True, "msg": "SA-PODINV-03: INSERT denied"} if os.getenv("FAIL_STORE") else {"findings": {}}
STUB
printf '#!/bin/sh\nexit 255\n' > "$work/bin/ssh"
chmod +x "$work/bin/ssh"
cat > "$work/hosts" <<INV
app03 ansible_connection=local podman_inventory_perf_archive_dir=$work/empty ansible_python_interpreter=$(command -v python3)
app01 ansible_connection=local podman_inventory_perf_archive_dir=$work/archive ansible_python_interpreter=$(command -v python3)
app02 ansible_connection=ssh ansible_ssh_executable=$work/bin/ssh
INV
export PATH="$work/bin:$PATH" TEST_BECOME="$work/become" TEST_SNAPSHOT="$work/snapshot" ANSIBLE_ACTION_PLUGINS="$work/actions:$root/plugins/action"
export ANSIBLE_SSH_CONTROL_PATH_DIR="$work/control"
export ANSIBLE_LOCAL_TEMP="$work/local" ANSIBLE_REMOTE_TEMP="$work/remote" ANSIBLE_PIPELINING=true
ansible-playbook -i "$work/hosts" playbooks/podman_inventory.yml -e "ansible_become_exe=$work/bin/sudo" \
    -e '{"podman_inventory_users":["ansible","missing","lookupfailed","invalid.name","x;id"]}'
python3 - "$TEST_SNAPSHOT" <<'PY'
import json, sys
doc = json.load(open(sys.argv[1]))
perf = json.load(open(sys.argv[1] + ".perf"))
assert perf["app03"]["note"] == "PCP not on this host", perf["app03"]
assert any(p[1:] == ["used", "", 6.0] for p in perf["app01"]["points"]), perf["app01"]
assert any(p[1:] == ["user", "", 10.0] for p in perf["app01"]["points"])
assert "sentinel-secret" not in str(doc)
for owner in ("root", "ansible"):
    rows = doc["app01"][owner]
    assert not rows["errors"], rows
    assert rows["containers"][0]["name"] == "web-" + owner, rows
    assert rows["containers"][0]["env_names"] == ["TOKEN"]
assert "SA-PODINV-01" in str(doc["app02"])
assert "owner lookup failed" in str(doc["app01"]["lookupfailed"]["errors"])
assert not doc["app01"]["missing"]["errors"]
assert "owner account does not exist" in str(doc["app01"]["missing"]["notes"])
for bad in ("invalid.name","x;id"):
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
grep -Fx ansible "$TEST_BECOME" >/dev/null
if grep -Fx 'x;id' "$TEST_BECOME"; then exit 1; fi
if ansible-playbook -i "$work/hosts" playbooks/podman_inventory.yml -l app01 \
    -e '{"_pi_account":{"rc":0}}' >"$work/reserved"; then exit 1; fi
grep -F SA-PODINV-09 "$work/reserved" >/dev/null
export ANSIBLE_SHOW_CUSTOM_STATS=true
cid=$(python3 -c 'print("a" * 64)')
ansible-playbook -i "$work/hosts" playbooks/podman_container_action.yml -l app01 --check \
    -e "ansible_become_exe=$work/bin/sudo target=app01 podman_user=ansible podman_action=logs podman_container=$cid" >"$work/check"
grep -F 'Would run podman logs' "$work/check" >/dev/null
for op in logs inspect; do
    ansible-playbook -i "$work/hosts" playbooks/podman_container_action.yml -l app01 \
        -e "ansible_become_exe=$work/bin/sudo target=app01 podman_user=ansible podman_action=$op podman_container=$cid" >"$work/$op"
    grep -F podman_result "$work/$op" >/dev/null
done
grep -F 'sample log line' "$work/logs" >/dev/null
grep -F env_names "$work/inspect" >/dev/null
if grep -F 'sentinel-secret' "$work/inspect" "$work/logs"; then exit 1; fi
ansible-playbook -i "$work/hosts" playbooks/linux_pcp_enable.yml -l app01 --check \
    -e "ansible_become_exe=$work/bin/sudo pcp_enable_confirm=Yes" >"$work/pcp-check"
grep -F 'Would install pcp, enable pmcd and pmlogger' "$work/pcp-check" >/dev/null
ansible-playbook -i "$work/hosts" playbooks/linux_pcp_enable.yml -l app01 >"$work/pcp-no"
if grep -F 'TASK [Install PCP' "$work/pcp-no"; then exit 1; fi
echo 'PASS: PCP archive, absent PCP, setup confirmation and preview, root and rootless scopes, unreachable host, secret redaction, owner validation, check-mode logs preview and logs/inspect job artifacts'
