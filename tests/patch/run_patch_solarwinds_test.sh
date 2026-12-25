#!/usr/bin/env bash
# Patch hosts with the SolarWinds unmanage window (patch_solarwinds): the real playbook on two UBI 9 containers running
# systemd, and a SolarWinds stand-in on this machine (tests/ops_actions/swis_mock.py). Unmanaged before the update and
# re-managed after; re-managed at once when the update fails; a window somebody else set is left alone; SolarWinds down,
# hanging, or taking the window without answering never fails or holds up the patching; a dry run and no credential: nothing.
#   bash tests/patch/run_patch_solarwinds_test.sh
# Needs: podman, openssl, registry.access.redhat.com/ubi9/ubi-init and its repositories (internet).
set -u
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
ap="${ANSIBLE_PLAYBOOK:-ansible-playbook}"
py="$(dirname "$(command -v "$ap")")/python3"
[ -x "$py" ] || py="$(command -v python3)"
engine="$(command -v podman)" || { echo "ABORT - podman is needed (the podman connection)"; exit 1; }
port="${SWIS_PORT:-18977}"
host_image="${PATCH_TEST_IMAGE:-registry.access.redhat.com/ubi9/ubi-init:latest}"
hosts=("sa-patchsw-a-$$" "sa-patchsw-b-$$")
work="$(mktemp -d)"
mock_pid=""
cleanup() { [ -n "$mock_pid" ] && kill "$mock_pid" 2>/dev/null; "$engine" rm -f -t 0 "${hosts[@]}" >/dev/null 2>&1; rm -rf "${work:?}"; }
trap cleanup EXIT
fails=0

cols="${PATCH_TEST_COLLECTIONS:-}"
if [ -z "$cols" ]; then
    cols="$work/collections"
    ansible-galaxy collection install -r "$here/requirements.yml" -p "$cols" >/dev/null || { echo "ABORT - could not install containers.podman"; exit 1; }
fi
cols="$cols:$HOME/.ansible/collections"
for h in "${hosts[@]}"; do
    "$engine" run -d --name "$h" --systemd=always "$host_image" /sbin/init >/dev/null || { echo "ABORT - could not start $host_image"; exit 1; }
done
for h in "${hosts[@]}"; do
    for _ in $(seq 60); do "$engine" exec "$h" systemctl is-system-running 2>/dev/null | grep -qE 'running|degraded' && break; sleep 1; done
done
c="ansible_connection: containers.podman.podman, ansible_python_interpreter: /usr/bin/python3, ansible_become: false"
cat > "$work/inv.yml" <<EOI
all:
  hosts:
    localhost: {ansible_connection: local, ansible_python_interpreter: $py}
  children:
    linux:
      hosts:
        web01.example.mil: {ansible_host: ${hosts[0]}, $c}
        web02.example.mil: {ansible_host: ${hosts[1]}, $c}
    again:   # the same two containers under two more names
      hosts:
        web03.example.mil: {ansible_host: ${hosts[0]}, $c}
        web04.example.mil: {ansible_host: ${hosts[1]}, $c}
EOI

openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost -keyout "$work/key" -out "$work/cert" >/dev/null 2>&1
# the mock with a mode file: hang = no answer at all; lost = the Unmanage is taken, its answer never comes
cat > "$work/mock.py" <<EOP
import http.server, sys, time
sys.path.insert(0, "$repo/tests/ops_actions")
import swis_mock
real = swis_mock.SWIS.do_POST
def do_POST(self):
    mode = open("$work/mode").read().strip()
    if mode == "auth":
        self.send_error(401); return
    if mode == "hang":
        time.sleep(30); return
    if mode == "lost" and self.path.endswith("/Unmanage"):
        out, self.wfile = self.wfile, __import__("io").BytesIO()
        real(self); self.wfile = out
        time.sleep(30); return
    real(self)
swis_mock.SWIS.do_POST = do_POST
swis_mock.HTTPServer = http.server.ThreadingHTTPServer
swis_mock.main()
EOP
start_mock() {  # start_mock MODE [web02's window: from until]
    [ -n "$mock_pid" ] && { kill "$mock_pid" 2>/dev/null; wait "$mock_pid" 2>/dev/null; mock_pid=""; }
    echo "$1" > "$work/mode"; : > "$work/invokes"
    [ "$1" = down ] && return
    "$py" - "$work/nodes.json" "${2:-}" "${3:-}" <<'EOP'
import json, sys
nodes = [dict(NodeID=i, Caption="web0%d" % i, DNS="web0%d.example.mil" % i, IPAddress="192.0.2.%d" % i,
              UnManaged=False, UnManageFrom="", UnManageUntil="") for i in (1, 2)]
if sys.argv[2]:
    nodes[1].update(UnManaged=True, UnManageFrom=sys.argv[2], UnManageUntil=sys.argv[3])
json.dump(nodes, open(sys.argv[1], "w"))
EOP
    "$py" "$work/mock.py" "$work/nodes.json" "$work/invokes" "$work/cert" "$work/key" "$port" >>"$work/mock.log" 2>&1 &
    mock_pid=$!
    for _ in $(seq 50); do (: < "/dev/tcp/127.0.0.1/$port") 2>/dev/null && return; sleep 0.1; done
    echo "ABORT - the SolarWinds stand-in did not start"; tail -5 "$work/mock.log"; exit 1
}
# run NAME EXPECT(ok|fail) WANT-CALLS [args...] -- TEXT...   (a TEXT starting with ! must NOT be in the output)
run() {
    local name="$1" want="$2" calls="$3" rc=0 t got; shift 3
    local args=()
    while [ "$1" != "--" ]; do args+=("$1"); shift; done; shift
    local cred=(SOLARWINDS_MANAGE_URL="https://127.0.0.1:$port" SOLARWINDS_MANAGE_USERNAME=mgr SOLARWINDS_MANAGE_PASSWORD=not-shown-pw SOLARWINDS_MANAGE_VERIFY=false)
    [ -n "${NOCRED:-}" ] && cred=(SA_NONE=1)
    (cd "$repo" && env "${cred[@]}" ANSIBLE_COLLECTIONS_PATH="$cols" ANSIBLE_STDOUT_CALLBACK=default ANSIBLE_NOCOLOR=1 \
        ANSIBLE_LOCALHOST_WARNING=False ANSIBLE_DEPRECATION_WARNINGS=False "$ap" -i "$work/inv.yml" playbooks/patch_hosts.yml \
        -e target=linux -e '{"patch_packages": ["tzdata"], "patch_update_check": false, "patch_reboot": "never", "patch_solarwinds_timeout": 4}' \
        "${args[@]}") > "$work/out.txt" 2>&1 || rc=$?
    got="$("$py" -c 'import json,sys; print(" ".join(sorted("%s:%s" % (v[0], v[1][0][2:]) for v in map(json.loads, open(sys.argv[1])))))' "$work/invokes")"
    for t in "$@" '!not-shown-pw'; do
        if [ "${t:0:1}" = "!" ]; then ! grep -qF -- "${t:1}" "$work/out.txt" || { bad "$name: output has: ${t:1}"; return; }
        else grep -qF -- "$t" "$work/out.txt" || { bad "$name: output lacks: $t"; return; }; fi
    done
    if { [ "$want" = ok ] && [ $rc -ne 0 ]; } || { [ "$want" = fail ] && [ $rc -eq 0 ]; }; then bad "$name: exit $rc (wanted $want)"; return; fi
    [ "$got" = "$calls" ] || { bad "$name: SolarWinds calls [$got], want [$calls]"; return; }
    echo "ok   - $name"
}
bad() {
    echo "FAIL - $1"; grep -E 'SolarWinds|fatal|ERROR|COULD NOT' "$work/out.txt" | head -12 | cut -c1-300; fails=$((fails + 1))
    [ -n "${PATCH_TEST_LOGS:-}" ] && cp "$work/out.txt" "$PATCH_TEST_LOGS/patchsw-$fails.txt"
}
left() { "$py" - "$repo" "$port" "$1" <<'EOP'
import json, ssl, sys, urllib.request
ctx = ssl._create_unverified_context()
r = urllib.request.Request("https://127.0.0.1:%s/SolarWinds/InformationService/v3/Json/Query" % sys.argv[2],
                           json.dumps({"query": "x", "parameters": {"id": int(sys.argv[3])}}).encode())
print(json.load(urllib.request.urlopen(r, context=ctx))["results"][0]["UnManaged"])
EOP
}
check() { if [ "$2" = "$3" ]; then echo "ok   - $1"; else echo "FAIL - $1: got [$2], want [$3]"; fails=$((fails + 1)); fi; }
both="Remanage:1 Remanage:2 Unmanage:1 Unmanage:2"

start_mock normal
run "both hosts patched: unmanaged before, re-managed after" ok "$both" -- 'web01 (N:1) unmanaged' 'web02 (N:2) re-managed (patch done and healthy)'
order="$(grep -oE 'SolarWinds - unmanage node before|install the updates|SolarWinds - re-manage node after' "$work/out.txt" | uniq | tr '\n' ';')"
one="SolarWinds - unmanage node before;install the updates;SolarWinds - re-manage node after;"
check "  ...in this order, one host after the other" "$order" "$one$one"

start_mock normal
run "a dry run: SolarWinds is not touched" ok "" --check -- '!unmanaged '
run "patch_solarwinds false: SolarWinds is not touched" ok "" -e patch_solarwinds=false -- '!(N:1)'
NOCRED=1 run "no credential: one line, patched as before" ok "" -- 'no SolarWinds (manage nodes) credential attached' 'install the updates'

start_mock normal
for h in "${hosts[@]}"; do   # a repository nobody answers for: dnf itself fails
    "$engine" exec "$h" sh -c 'printf "[sa-broken]\nname=broken\nbaseurl=http://127.0.0.1:1/\nenabled=1\ngpgcheck=0\nskip_if_unavailable=0\n" > /etc/yum.repos.d/sa-broken.repo'
done
run "the update fails: re-managed at once" fail "$both" -- 'COULD NOT PATCH' 'web01 (N:1) unmanaged' 'web02 (N:2) unmanaged'
for h in "${hosts[@]}"; do "$engine" exec "$h" rm -f /etc/yum.repos.d/sa-broken.repo; done
check "  ...the nodes are managed again" "$(left 1) $(left 2)" "False False"

now="$(date -u -d '-10 minutes' +%Y-%m-%dT%H:%M:%SZ)"; end="$(date -u -d '+20 minutes' +%Y-%m-%dT%H:%M:%SZ)"
start_mock normal "$now" "$end"
run "a window somebody else set is left alone" ok "Remanage:1 Unmanage:1" -- 'web02 (N:2) already has an unmanage window'
check "  ...it is still there" "$(left 1) $(left 2)" "False True"

start_mock lost
run "SolarWinds takes the window but never answers: a warning, patched, re-managed" ok "$both" -- 'unmanage failed' 'install the updates'
check "  ...the nodes are managed again" "$(left 1) $(left 2)" "False False"

start_mock hang
run "SolarWinds hangs: a warning, both patched" ok "" -- 'patching continues' 'install the updates'
run "...four hosts: three wait for it, the fourth is left out of SolarWinds" ok "" -e target=linux,again -- 'patching continues' 'web04.example.mil: SolarWinds: not unmanaged' '!web03.example.mil: SolarWinds: not unmanaged'
start_mock auth
run "SolarWinds refuses the login: asked once, the other host left out, both patched" ok "" -e patch_serial=1 -- 'refused the login' 'not unmanaged - SolarWinds refused the login or did not answer at earlier hosts' 'install the updates'
start_mock down
run "SolarWinds is down: a warning, both patched" ok "" -- 'patching continues' 'install the updates'

[ $fails -eq 0 ] && echo "all patch SolarWinds tests passed" || echo "$fails failed"
exit $((fails > 0))
