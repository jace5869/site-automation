#!/usr/bin/env bash
# End-to-end test for ServiceNow PROD -> DEV MariaDB 10.6 clone-down (roles/servicenow_clone).
# Requires local docker.io/library/mariadb:10.6 (no fallback to mariadb:11).
# Verifies:
#   1. Admin-run "ServiceNow clone - set up access" with separate PROD/DEV admin creds:
#      - Refuses PROD == DEV (SA-SNCL-01, nothing changed)
#      - Check, Run, idempotent re-Run create least-privilege svc_aap (PROD: SELECT, SHOW VIEW, TRIGGER only)
#   2. Locked-down sudoers wrappers enforcing ONLY:
#      - PROD DB VM: exact `podman inspect --format {{.State.Status}}|{{.Id}}|{{.ImageName}} <ctr>`,
#                    `podman exec -i <ctr> mariadb *`, `podman exec -i <ctr> mariadb-dump *`
#                    (NO podman cp, NO -u 0, NO sh/bash, NO property script rule, NO wildcard inspect, NO systemctl!)
#      - DEV DB VM: the same 3 rules PLUS ONE exact rule `podman exec -i <ctr> /bin/sh /root/.snclone/sys_prop_script.sh`
#                   (NO extra args, NO other scripts, NO arbitrary shell)
#      - DEV app VM: `systemctl stop|start|is-active servicenow-dev.service` ONLY
#   3. Local fake AAP HTTP API verifying workflow approval gates (SA-SNCL-25):
#      - Standalone drop_create refused; pending approval refused; approved passes!
#   4. Full 12-stage clone as svc_aap on MariaDB 10.6 with 0600 files, removed property SQL, zero leaked secrets,
#      zero leftover .cnf/.probe files, and all DEV/PROD postconditions verified.
#   5. Security/data-safety refusal tests:
#      - Missing grant (SA-SNCL-20), extra LOCK TABLES/EVENT/global grant (SA-SNCL-21), repair
#      - Re-export after restore refused (SA-SNCL-03)
#      - Stale/tampered marker refused (SA-SNCL-11)
#      - Reset overlap with keep table refused (SA-SNCL-14)
#      - Property file with client command (\! id) refused (SA-SNCL-13)
#      - Truncated dump refused (SA-SNCL-04), missing keep table refused (SA-SNCL-07)
#   6. 1.157.0 "ServiceNow clone - snapshot DEV" against vcsim (VMware's vCenter simulator, tests/vmware):
#      snclone-<run>-pre after 02 and snclone-<run>-post after 08 of the DEV VM (guest host name = DEV DB host),
#      disk only, run ID in the description; refusals SA-SNCL-26 (no marker, no kind, 0 / 2 VMs, guest host name
#      of another host, the snapshot already there); Check mode takes nothing. Needs docker.io/vmware/vcsim:v0.52.0
#      locally, pyVmomi + vSphere Automation SDK in the ansible python, and the vmware.vmware collection.
#
# Container names are unique (snclone-test-*) and removed by exact name on exit; never podman prune.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
ANSIBLE_PLAYBOOK="${ANSIBLE_PLAYBOOK:-$(command -v ansible-playbook || true)}"
if [ -z "$ANSIBLE_PLAYBOOK" ] && [ -x "$HOME/.cache/sa-venv222/bin/ansible-playbook" ]; then
  ANSIBLE_PLAYBOOK="$HOME/.cache/sa-venv222/bin/ansible-playbook"
fi
if [ -z "$ANSIBLE_PLAYBOOK" ]; then
  echo "FAIL: ansible-playbook not found"
  exit 1
fi

command -v podman >/dev/null 2>&1 || { echo "FAIL: podman not installed"; exit 1; }
PODMAN_BIN="$(command -v podman)"

# REQUIRE MariaDB 10.6 locally (no fallback to MariaDB 11).
IMAGE="docker.io/library/mariadb:10.6"
if ! podman image exists "$IMAGE" 2>/dev/null; then
  echo "FAIL: required local image '$IMAGE' is missing (pull docker.io/library/mariadb:10.6; no fallback to mariadb:11)"
  exit 1
fi

# 1.157.0: the DEV snapshot step needs a vCenter: vcsim (pinned like tests/vmware/run_vmware_test.sh)
VCSIM_IMAGE="docker.io/vmware/vcsim:v0.52.0"
if ! podman image exists "$VCSIM_IMAGE" 2>/dev/null; then
  echo "FAIL: required local image '$VCSIM_IMAGE' is missing (podman pull $VCSIM_IMAGE)"
  exit 1
fi
VMWARE_TEST_PY="${VMWARE_TEST_PYTHON:-$(dirname "$ANSIBLE_PLAYBOOK")/python3}"
if ! "$VMWARE_TEST_PY" -c 'import pyVmomi, vmware.vapi' 2>/dev/null; then
  echo "FAIL: $VMWARE_TEST_PY has no pyVmomi / vSphere Automation SDK (VMWARE_TEST_PYTHON=... to pick one)"
  exit 1
fi

TMPBASE="${TMPDIR:-$HOME/.cache/sa-test-tmp}"
mkdir -p "$TMPBASE"
WORK="$(mktemp -d "$TMPBASE/snclone-e2e.XXXXXX")"
PROD_CTR="snclone-test-prod-$$"
DEV_CTR="snclone-test-dev-$$"
VCSIM_CTR="snclone-test-vcsim-$$"
FAKE_AAP_PID=""

PASS=0
FAIL=0

ok() { echo "PASS: $*"; PASS=$((PASS + 1)); }
bad() { echo "FAIL: $*"; FAIL=$((FAIL + 1)); }

cleanup() {
  if [ -n "${FAKE_AAP_PID:-}" ]; then
    kill "$FAKE_AAP_PID" >/dev/null 2>&1 || true
    wait "$FAKE_AAP_PID" >/dev/null 2>&1 || true
  fi
  podman rm -f -- "$PROD_CTR" "$DEV_CTR" "$VCSIM_CTR" >/dev/null 2>&1 || true
  if [ -n "${WORK:-}" ] && [ -d "$WORK" ]; then
    rm -rf "${WORK:?}"
  fi
}
trap cleanup EXIT

echo "Using MariaDB image: $IMAGE"
echo "Containers: $PROD_CTR (PROD), $DEV_CTR (DEV)"

mkdir -p "$WORK/backup" "$WORK/host_scripts" "$WORK/bin" "$WORK/logs" "$WORK/inv/group_vars"
chmod 755 "$WORK/backup" "$WORK/host_scripts"

# Start local fake AAP HTTP API server for workflow approval gate tests (Item 4)
cat > "$WORK/aap_state.json" <<'EOF'
{
  "approve_pre_snap": "pending",
  "approve_drop": "pending",
  "approve_post_snap": "pending",
  "approve_start": "pending"
}
EOF

cat > "$WORK/fake_aap.py" <<'PY'
import http.server, json, sys

state_file = sys.argv[1]
port_file = sys.argv[2]

def build_nodes():
    st = json.load(open(state_file, encoding="utf-8"))
    def app_node(nid, ident, jid, name, succ):
        return {
            "id": nid, "workflow_job": 42, "identifier": ident, "job": jid, "success_nodes": succ,
            "summary_fields": {
                "job": {"id": jid, "type": "workflow_approval", "status": st.get(ident, "pending"),
                        "timed_out": False, "failed": st.get(ident) == "failed", "name": name},
                "unified_job_template": {"unified_job_type": "workflow_approval", "name": name},
            },
        }
    def job_node(nid, ident, jid, name, succ):
        return {
            "id": nid, "workflow_job": 42, "identifier": ident, "job": jid, "success_nodes": succ,
            "summary_fields": {
                "job": {"id": jid, "type": "job", "status": "running", "name": name},
                "unified_job_template": {"unified_job_type": "job", "name": name},
            },
        }
    return [
        job_node(1, "check_access", 101, "ServiceNow clone - check access", [2]),
        job_node(2, "preflight", 102, "ServiceNow clone - 01 preflight", [3]),
        job_node(3, "prod_dump", 103, "ServiceNow clone - 02 PROD dump", [18]),
        job_node(18, "snapshot_pre", 118, "ServiceNow clone - snapshot DEV", [4]),
        app_node(4, "approve_pre_snap", 104, "DEV pre-restore snapshot taken (no memory)", [5]),
        job_node(5, "stop_dev", 105, "ServiceNow clone - 04 stop DEV", [6]),
        job_node(6, "dev_export", 106, "ServiceNow clone - 05 DEV export", [7]),
        app_node(7, "approve_drop", 107, "drop DEV database", [8]),
        job_node(8, "drop_create", 108, "ServiceNow clone - 07 drop and create DEV", [9]),
        job_node(9, "restore_prod", 109, "ServiceNow clone - 08 restore PROD", [19]),
        job_node(19, "snapshot_post", 119, "ServiceNow clone - snapshot DEV", [10]),
        app_node(10, "approve_post_snap", 110, "post-restore snapshot taken", [11]),
        job_node(11, "reimport_dev", 111, "ServiceNow clone - 10 reimport DEV tables", [12]),
        job_node(12, "apply_props", 112, "ServiceNow clone - 11 apply property updates", [13]),
        job_node(13, "resets", 113, "ServiceNow clone - 12 runtime resets and mail off", [14]),
        job_node(14, "sso", 114, "ServiceNow clone - 13 SSO redirect", [15]),
        job_node(15, "saml", 115, "ServiceNow clone - 14 SAML URLs", [16]),
        app_node(16, "approve_start", 116, "start DEV", [17]),
        job_node(17, "start_dev", 117, "ServiceNow clone - 15 start DEV and verify", []),
    ]

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass
    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer fake-e2e-token":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"detail":"unauthorized"}')
            return
        if self.path.startswith("/api/controller/v2/me/"):
            body = json.dumps({"results": [{"username": "svc_aap"}]}).encode()
            self.send_response(200)
        elif self.path.rstrip("/") == "/api/controller/v2/workflow_jobs/42":
            body = json.dumps({
                "id": 42,
                "workflow_job_template": 7,
                "name": "ServiceNow - clone PROD to DEV",
                "summary_fields": {"workflow_job_template": {"id": 7, "name": "ServiceNow - clone PROD to DEV"}},
            }).encode()
            self.send_response(200)
        elif self.path.startswith("/api/controller/v2/workflow_jobs/42/workflow_nodes/"):
            nodes = build_nodes()
            body = json.dumps({"count": len(nodes), "next": None, "results": nodes}).encode()
            self.send_response(200)
        elif self.path.rstrip("/") == "/api/controller/v2/workflow_jobs/99":
            # Same display name in another AAP organization, DIFFERENT workflow_job_template ID (99 != 7)
            body = json.dumps({
                "id": 99,
                "workflow_job_template": 99,
                "name": "ServiceNow - clone PROD to DEV",
                "summary_fields": {"workflow_job_template": {"id": 99, "name": "ServiceNow - clone PROD to DEV"}},
            }).encode()
            self.send_response(200)
        elif self.path.startswith("/api/controller/v2/workflow_jobs/99/workflow_nodes/"):
            other_nodes = [
                {
                    "id": 901, "workflow_job": 99, "identifier": "approve_drop", "job": 910, "success_nodes": [902],
                    "summary_fields": {
                        "job": {"id": 910, "type": "workflow_approval", "status": "successful",
                                "timed_out": False, "failed": False, "name": "drop DEV database"},
                        "unified_job_template": {"unified_job_type": "workflow_approval", "name": "drop DEV database"},
                    },
                },
                {
                    "id": 902, "workflow_job": 99, "identifier": "drop_create", "job": 911, "success_nodes": [],
                    "summary_fields": {
                        "job": {"id": 911, "type": "job", "status": "running",
                                "name": "ServiceNow clone - 07 drop and create DEV"},
                        "unified_job_template": {"unified_job_type": "job", "name": "ServiceNow clone - 07 drop and create DEV"},
                    },
                },
            ]
            body = json.dumps({"count": len(other_nodes), "next": None, "results": other_nodes}).encode()
            self.send_response(200)
        else:
            body = b'{"detail":"not found"}'
            self.send_response(404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
with open(port_file, "w", encoding="utf-8") as fh:
    fh.write(str(srv.server_address[1]))
srv.serve_forever()
PY

python3 "$WORK/fake_aap.py" "$WORK/aap_state.json" "$WORK/aap_port" &
FAKE_AAP_PID=$!
for _i in $(seq 1 30); do
  [ -s "$WORK/aap_port" ] && break
  sleep 0.1
done
AAP_PORT="$(cat "$WORK/aap_port")"
export CONTROLLER_HOST="http://127.0.0.1:${AAP_PORT}"
export CONTROLLER_OAUTH_TOKEN="fake-e2e-token"
export CONTROLLER_VERIFY_SSL="false"

# vcsim: a free port, the test VMs (tests/vmware/vcsim.py setup); the DEV DB VM = DC0_C0_RP0_VM1 with the guest host
# name of the DEV DB host (FQDN, other case: dev-db-01 is snclone_dev_host); DC0_H0_VM1 is web01 (another host)
VCSIM_PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"
podman run -d --name "$VCSIM_CTR" -p "127.0.0.1:$VCSIM_PORT:8989" "$VCSIM_IMAGE" -l 0.0.0.0:8989 -api-version 8.0 -pg 2 -ds 1 >/dev/null
vcsim_ready=0
for _i in $(seq 1 60); do
  if VMWARE_PORT="$VCSIM_PORT" "$VMWARE_TEST_PY" "$REPO/tests/vmware/vcsim.py" setup >"$WORK/vcsim_setup.log" 2>&1; then
    vcsim_ready=1
    break
  fi
  sleep 1
done
if [ "$vcsim_ready" != 1 ]; then
  echo "FAIL: vcsim did not start or set up"
  tail -n 5 "$WORK/vcsim_setup.log"
  exit 1
fi
VMWARE_PORT="$VCSIM_PORT" "$VMWARE_TEST_PY" "$REPO/tests/vmware/vcsim.py" guest DC0_C0_RP0_VM1 guest.hostName=DEV-DB-01.corp.example.mil >/dev/null
vc_snaps() {  # vc_snaps VM -> its snapshot names, comma separated
  VMWARE_PORT="$VCSIM_PORT" "$VMWARE_TEST_PY" "$REPO/tests/vmware/vcsim.py" state \
    | "$VMWARE_TEST_PY" -c 'import json,sys; d=json.load(sys.stdin); print(",".join(s["name"] for s in d[sys.argv[1]][0]["snapshots"]))' "$1"
}
vc_snap_desc() {  # vc_snap_desc VM NAME -> that snapshot's description
  VMWARE_PORT="$VCSIM_PORT" "$VMWARE_TEST_PY" "$REPO/tests/vmware/vcsim.py" state \
    | "$VMWARE_TEST_PY" -c 'import json,sys; d=json.load(sys.stdin); print([s["description"] for s in d[sys.argv[1]][0]["snapshots"] if s["name"] == sys.argv[2]][0])' "$1" "$2"
}
ok "vcsim started (port $VCSIM_PORT); DEV DB VM DC0_C0_RP0_VM1 has guest host name DEV-DB-01.corp.example.mil"

set_approval() {
  python3 -c 'import json,sys; p=sys.argv[1]; k=sys.argv[2]; v=sys.argv[3]; d=json.load(open(p)); d[k]=v; json.dump(d, open(p,"w"))' "$WORK/aap_state.json" "$1" "$2"
}

# Fake systemctl script for separate DEV front-end VM (tracks active/inactive in $WORK/unit_state)
echo "active" > "$WORK/unit_state"
cat > "$WORK/bin/systemctl" <<EOF
#!/usr/bin/env bash
set -euo pipefail
STATE_FILE="$WORK/unit_state"
cmd="\${1:-}"
unit="\${2:-}"
case "\$cmd" in
  list-unit-files)
    if [ "\$unit" = "servicenow-dev.service" ]; then
      echo "servicenow-dev.service enabled"
      exit 0
    fi
    exit 1
    ;;
  cat)
    if [ "\$unit" = "servicenow-dev.service" ]; then
      echo "[Unit]"
      exit 0
    fi
    exit 1
    ;;
  is-active)
    if [ "\$unit" = "servicenow-dev.service" ]; then
      st="\$(cat "\$STATE_FILE")"
      echo "\$st"
      [ "\$st" = "active" ] && exit 0 || exit 3
    fi
    echo "inactive"
    exit 3
    ;;
  stop)
    if [ "\$unit" = "servicenow-dev.service" ]; then
      echo "inactive" > "\$STATE_FILE"
      exit 0
    fi
    exit 1
    ;;
  start)
    if [ "\$unit" = "servicenow-dev.service" ]; then
      echo "active" > "\$STATE_FILE"
      exit 0
    fi
    exit 1
    ;;
  *)
    exit 1
    ;;
esac
EOF
chmod +x "$WORK/bin/systemctl"

# Strict locked-down sudo wrappers ENFORCING exact rules:
# - PROD DB VM: 3 rules ONLY with non-root `-u mysql` for DB clients (NO root client exec, NO cp, NO -u 0, NO sh/bash, NO property script rule, NO wildcard inspect, NO systemctl)
# - DEV DB VM: the same 3 DB rules (`-u mysql`) + ONE exact root rule `/bin/sh /root/.snclone/sys_prop_script.sh` (NO extra args, NO other scripts)
make_db_sudo() {
  local out_path="$1" host_label="$2" ctr="$3" allow_prop="${4:-no}"
  local extra_sudo_l=""
  local extra_exec_block=""
  if [ "$allow_prop" = "yes" ]; then
    extra_sudo_l=", $PODMAN_BIN exec -i $ctr /bin/sh /root/.snclone/sys_prop_script.sh"
    extra_exec_block='  if [ "${2:-}" = "exec" ] && [ "${3:-}" = "-i" ] && [ "${4:-}" = "'"$ctr"'" ] && [ "${5:-}" = "/bin/sh" ] && [ "${6:-}" = "/root/.snclone/sys_prop_script.sh" ] && [ "$#" -eq 6 ]; then
    exec "$@"
  fi'
  fi
  cat > "$out_path" <<EOF
#!/usr/bin/env bash
set -euo pipefail
[ "\${1:-}" = "-n" ] && shift
if [ "\${1:-}" = "-l" ]; then
  cat <<'SUDO_L'
Matching Defaults entries for svc_aap on $host_label:
    !visiblepw, always_set_home, !requiretty

User svc_aap may run the following commands on $host_label:
    (root) NOPASSWD: $PODMAN_BIN inspect --format {{.State.Status}}|{{.Id}}|{{.ImageName}} $ctr, $PODMAN_BIN exec -i -u mysql $ctr mariadb *, $PODMAN_BIN exec -i -u mysql $ctr mariadb-dump *$extra_sudo_l
SUDO_L
  exit 0
fi
if [ "\${1:-}" = "$PODMAN_BIN" ]; then
  if [ "\${2:-}" = "inspect" ] && [ "\${3:-}" = "--format" ] && [ "\${4:-}" = "{{.State.Status}}|{{.Id}}|{{.ImageName}}" ] && [ "\${5:-}" = "$ctr" ] && [ "\$#" -eq 5 ]; then
    exec "\$@"
  fi
  if [ "\${2:-}" = "exec" ] && [ "\${3:-}" = "-i" ] && [ "\${4:-}" = "-u" ] && [ "\${5:-}" = "mysql" ] && [ "\${6:-}" = "$ctr" ] && { [ "\${7:-}" = "mariadb" ] || [ "\${7:-}" = "mariadb-dump" ]; }; then
    exec "\$@"
  fi
$extra_exec_block
fi
echo "Sorry, user svc_aap is not allowed to execute '\$*' as root on $host_label." >&2
exit 1
EOF
  chmod +x "$out_path"
}

make_db_sudo "$WORK/bin/sudo-prod" "prod-db-01" "$PROD_CTR" "no"
make_db_sudo "$WORK/bin/sudo-dev" "dev-db-01" "$DEV_CTR" "yes"

cat > "$WORK/bin/sudo-app" <<EOF
#!/usr/bin/env bash
set -euo pipefail
[ "\${1:-}" = "-n" ] && shift
if [ "\${1:-}" = "-l" ]; then
  cat <<'SUDO_L'
Matching Defaults entries for svc_aap on dev-app-01:
    !visiblepw, always_set_home, !requiretty

User svc_aap may run the following commands on dev-app-01:
    (root) NOPASSWD: $WORK/bin/systemctl stop servicenow-dev.service, $WORK/bin/systemctl start servicenow-dev.service, $WORK/bin/systemctl is-active servicenow-dev.service
SUDO_L
  exit 0
fi
if [ "\${1:-}" = "$WORK/bin/systemctl" ] && [ "\${3:-}" = "servicenow-dev.service" ] && [ "\$#" -eq 3 ]; then
  case "\${2:-}" in
    stop|start|is-active) exec "\$@" ;;
  esac
fi
echo "Sorry, user svc_aap is not allowed to execute '\$*' as root on dev-app-01." >&2
exit 1
EOF
chmod +x "$WORK/bin/sudo-app"

# Host-side source property update script (outside /backup; copied into DEV container at /root/.snclone/sys_prop_script.sh by admin set up access).
# Runs INSIDE the DEV container as root using container root's own unix_socket DB login and emits strict single-line UPDATE sys_properties SQL.
cat > "$WORK/host_scripts/generate_sys_prop_updates.sh" <<'EOF'
#!/bin/sh
set -eu
[ "$(id -u)" = "0" ] || { echo "must run as container root" >&2; exit 2; }
db_ok="$(mariadb -N -B servicenow_dev -e "SELECT COUNT(*) FROM sys_properties WHERE name = 'glide.snclone.script_target'")"
[ "$db_ok" = "1" ] || { echo "expected target property row in DEV DB" >&2; exit 3; }
cat <<'SQL'
-- Synthetic DEV property update statements (generated inside DEV container as root)
UPDATE sys_properties SET value = 'DEV_SCRIPT_SECRET_VALUE_999' WHERE name = 'glide.snclone.script_target';
SQL
EOF
chmod 700 "$WORK/host_scripts/generate_sys_prop_updates.sh"
EXPECTED_PROP_SCRIPT_SHA="$(sha256sum "$WORK/host_scripts/generate_sys_prop_updates.sh" | awk '{print $1}')"

PROD_ROOT_PW="ProdRootAdmin_7711!"
DEV_ROOT_PW="DevRootAdmin_6622!"
PROD_SVC_PW="ProdSvcAap_8821!"
DEV_SVC_PW="DevSvcAap_9932!"

# Start two MariaDB 10.6 containers sharing $WORK/backup -> /backup
podman run -d --name "$PROD_CTR" --hostname snclone-prod-db \
  --security-opt label=disable \
  -v "$WORK/backup:/backup" \
  -e MARIADB_ROOT_PASSWORD="$PROD_ROOT_PW" \
  -e MARIADB_DATABASE=servicenow_prod \
  "$IMAGE" --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci >/dev/null

podman run -d --name "$DEV_CTR" --hostname snclone-dev-db \
  --security-opt label=disable \
  -v "$WORK/backup:/backup" \
  -e MARIADB_ROOT_PASSWORD="$DEV_ROOT_PW" \
  -e MARIADB_DATABASE=servicenow_dev \
  "$IMAGE" --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci >/dev/null

wait_db() {
  local ctr="$1" pw="$2" db="$3"
  local i=0 stable=0
  while [ "$i" -lt 60 ]; do
    if podman exec -i "$ctr" mariadb -uroot -p"$pw" "$db" -e "SELECT 1" >/dev/null 2>&1; then
      stable=$((stable + 1))
      if [ "$stable" -ge 3 ]; then
        return 0
      fi
    else
      stable=0
    fi
    sleep 1
    i=$((i + 1))
  done
  echo "FAIL: container $ctr did not become ready"
  podman logs "$ctr" | tail -n 30
  exit 1
}

wait_db "$PROD_CTR" "$PROD_ROOT_PW" servicenow_prod
wait_db "$DEV_CTR" "$DEV_ROOT_PW" servicenow_dev
ok "Both MariaDB 10.6 containers started and ready"

# Build common schema + seed SQL
KEEP_GENERIC_TABLES=(
  sys_kmf_crypto_module sys_kmf_algorithm sys_kmf_crypto_purpose
  sys_kmf_crypto_spec_algorithm sys_kmf_crypto_spec_template sys_kmf_ephemeral_key
  sys_kmf_external_key sys_kmf_instance_key sys_kmf_certificate
  sn_kmf_identity_group sn_kmf_identity_group_alias sn_kmf_identity_group_member
  sn_kmf_resolution_framework_log sys_kmf_key_metadata sys_kmf_module_key
  sys_kmf_wrapped_module_key sys_attachment sys_certificate sys_auth_profile
  saml2_update1 saml2_update2 ecc_agent ecc_queue ecc_agent_capability
  ecc_agent_capability_m2m ecc_agent_property ecc_agent_cluster
  saml2_assertion_attribute saml2_assertion_keystore saml2_assertion_producer
  u_imp_saml_user_example idp_certificate ecc_agent_cluster_m2m_agent
  ecc_agent_validation mid_server
)

write_schema_sql() {
  local db="$1" env_tag="$2"
  cat <<SQL
USE \`$db\`;
CREATE TABLE sys_properties (
  sys_id VARCHAR(32) NOT NULL PRIMARY KEY,
  name VARCHAR(128) NOT NULL,
  value TEXT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE sys_attachment_doc (
  sys_id VARCHAR(32) NOT NULL PRIMARY KEY,
  position INT NOT NULL DEFAULT 0,
  data LONGBLOB
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE sso_properties (
  sys_id VARCHAR(32) NOT NULL PRIMARY KEY,
  sys_class_name VARCHAR(64) NOT NULL DEFAULT 'sso_properties',
  name VARCHAR(128) NOT NULL,
  active TINYINT(1) NOT NULL DEFAULT 0
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE saml2_update1_properties (
  sys_id VARCHAR(32) NOT NULL PRIMARY KEY,
  name VARCHAR(128) NOT NULL,
  issuer VARCHAR(255),
  service_url VARCHAR(255),
  audience VARCHAR(255)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE sys_ha_database (
  sys_id VARCHAR(32) NOT NULL PRIMARY KEY,
  node_name VARCHAR(64)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE sys_cluster_state (
  sys_id VARCHAR(32) NOT NULL PRIMARY KEY,
  system_id VARCHAR(64)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE sys_status (
  sys_id VARCHAR(32) NOT NULL PRIMARY KEY,
  name VARCHAR(64)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE incident (
  sys_id VARCHAR(32) NOT NULL PRIMARY KEY,
  number VARCHAR(40) NOT NULL,
  short_description VARCHAR(255)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
SQL
  for t in "${KEEP_GENERIC_TABLES[@]}"; do
    cat <<SQL
CREATE TABLE \`$t\` (
  sys_id VARCHAR(32) NOT NULL PRIMARY KEY,
  label VARCHAR(128)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
INSERT INTO \`$t\` (sys_id, label) VALUES ('${env_tag}_${t:0:20}', '${env_tag}-${t}');
SQL
  done
}

# Seed PROD
{
  write_schema_sql servicenow_prod prod
  cat <<'SQL'
USE `servicenow_prod`;
INSERT INTO sys_properties (sys_id, name, value) VALUES
  ('prod_prop_0000000000000000000001', 'glide.servlet.uri', 'https://prod.corp.example.mil/'),
  ('prod_prop_0000000000000000000002', 'glide.email.read.active', 'true'),
  ('prod_prop_0000000000000000000003', 'glide.email.smtp.active', 'true'),
  ('prod_prop_0000000000000000000004', 'glide.authenticate.sso.redirect.idp', 'prod_idp_00000000000000000000001'),
  ('prod_prop_0000000000000000000005', 'glide.snclone.prod_only_flag', 'prod-only'),
  ('prod_prop_0000000000000000000006', 'glide.snclone.script_target', 'prod-value'),
  ('prod_prop_0000000000000000000007', 'glide.authenticate.sso.saml2.encryption.keystore', 'prod_ks_enc_001'),
  ('prod_prop_0000000000000000000008', 'glide.authenticate.sso.saml2.keystore', 'prod_ks_sig_001');

INSERT INTO sys_attachment_doc (sys_id, position, data) VALUES
  ('prod_att_00000000000000000000001', 0, UNHEX('010203040506'));

INSERT INTO sso_properties (sys_id, sys_class_name, name, active) VALUES
  ('prod_idp_00000000000000000000001', 'saml2_update1_properties', 'PROD IdP', 1);

INSERT INTO saml2_update1_properties (sys_id, name, issuer, service_url, audience) VALUES
  ('prod_saml_0000000000000000000001', 'Primary SAML', 'https://prod.corp.example.mil', 'https://prod.corp.example.mil/navpage.do', 'https://prod.corp.example.mil');

INSERT INTO sys_ha_database (sys_id, node_name) VALUES ('ha_001', 'prod-node-1'), ('ha_002', 'prod-node-2');
INSERT INTO sys_cluster_state (sys_id, system_id) VALUES ('cl_001', 'prod-cluster-1');
INSERT INTO sys_status (sys_id, name) VALUES ('st_001', 'prod-status-1');

INSERT INTO incident (sys_id, number, short_description) VALUES
  ('prod_inc_00000000000000000000001', 'INC0009999', 'PROD outage cloned 🚀 𐐷');
SQL
} | podman exec -i "$PROD_CTR" mariadb --default-character-set=utf8mb4 -uroot -p"$PROD_ROOT_PW"

# Seed DEV (distinct sys_ids, DEV-only row, binary blob, 4-byte text, 2 SAML providers, 3 IdPs)
{
  write_schema_sql servicenow_dev dev
  cat <<'SQL'
USE `servicenow_dev`;
INSERT INTO sys_properties (sys_id, name, value) VALUES
  ('dev_prop_00000000000000000000001', 'glide.servlet.uri', 'https://dev.corp.example.mil/'),
  ('dev_prop_00000000000000000000002', 'glide.email.read.active', 'true'),
  ('dev_prop_00000000000000000000003', 'glide.email.smtp.active', 'true'),
  ('dev_prop_00000000000000000000004', 'glide.authenticate.sso.redirect.idp', 'dev_idp_active_00000000000000001'),
  ('dev_only_00000000000000000000005', 'glide.snclone.dev_only_flag', 'DEV-only UTF8MB4 🚀 𐐷'),
  ('dev_prop_00000000000000000000006', 'glide.snclone.script_target', 'before-script'),
  ('dev_prop_00000000000000000000007', 'glide.authenticate.sso.saml2.encryption.keystore', 'dev_ks_enc_001'),
  ('dev_prop_00000000000000000000008', 'glide.authenticate.sso.saml2.keystore', 'dev_ks_sig_001');

INSERT INTO sys_attachment_doc (sys_id, position, data) VALUES
  ('dev_att_000000000000000000000001', 0, UNHEX('00FF10FE89504E470D0A1A0ADEADBEEF'));

INSERT INTO sso_properties (sys_id, sys_class_name, name, active) VALUES
  ('aaa_other_active_idp_00000000001', 'saml2_update1_properties', 'Secondary Active IdP', 1),
  ('dev_idp_active_00000000000000001', 'saml2_update1_properties', 'Primary DEV IdP', 1),
  ('dev_idp_inact_000000000000000003', 'saml2_update1_properties', 'Inactive DEV IdP', 0);

INSERT INTO saml2_update1_properties (sys_id, name, issuer, service_url, audience) VALUES
  ('dev_saml_00000000000000000000001', 'Corp SAML', 'https://prod.corp.example.mil', 'https://prod.corp.example.mil/navpage.do', 'https://prod.corp.example.mil'),
  ('dev_saml_00000000000000000000002', 'Partner SAML', 'https://idp.other.example.org', 'https://idp.other.example.org/sso', 'https://idp.other.example.org');

INSERT INTO incident (sys_id, number, short_description) VALUES
  ('dev_inc_old_00000000000000000001', 'INC0000001', 'Old DEV incident replaced by PROD');
SQL
} | podman exec -i "$DEV_CTR" mariadb --default-character-set=utf8mb4 -uroot -p"$DEV_ROOT_PW"

# Enable unix_socket alongside password for root@localhost on PROD to prove -u mysql STILL cannot log in as DB root!
podman exec -i -u 0 "$PROD_CTR" mariadb -uroot -p"$PROD_ROOT_PW" -e "ALTER USER 'root'@'localhost' IDENTIFIED VIA unix_socket OR mysql_native_password USING PASSWORD('$PROD_ROOT_PW'); FLUSH PRIVILEGES;"
if podman exec -i -u 0 "$PROD_CTR" mariadb -u root -e "SELECT 1" >/dev/null 2>&1; then
  ok "PROD root@localhost unix_socket enabled for container root (baseline for -u mysql refusal proof)"
else
  bad "Failed to enable PROD root@localhost unix_socket"
  exit 1
fi

# Configure container root's own DB login inside DEV container (as on the site's DEV MariaDB container)
printf '[client]\nuser=root\npassword=%s\n' "$DEV_ROOT_PW" | podman exec -i -u 0 "$DEV_CTR" sh -c 'umask 077; cat > /root/.my.cnf; chown 0:0 /root/.my.cnf; chmod 0600 /root/.my.cnf'

ok "Seeded PROD and DEV MariaDB 10.6 containers (39 keep tables, blobs, 4-byte text, runtime tables, SAML, IdPs)"

ROOT_OWNED_SRC="/usr/bin/true"
EXPECTED_ROOT_SRC_SHA="$(sha256sum "$ROOT_OWNED_SRC" | awk '{print $1}')"
ln -s "$ROOT_OWNED_SRC" "$WORK/host_scripts/symlink_prop.sh"

# Inventory and group_vars/all.yml using strict 3-rule sudo wrappers (no podman cp, no -u 0, no shell, no systemctl on DB VMs)
cat > "$WORK/inv/hosts.yml" <<EOF
all:
  hosts:
    prod-db-01:
      ansible_connection: local
      ansible_python_interpreter: "$(command -v python3)"
      snclone_sudo_bin: "$WORK/bin/sudo-prod"
    dev-db-01:
      ansible_connection: local
      ansible_python_interpreter: "$(command -v python3)"
      snclone_sudo_bin: "$WORK/bin/sudo-dev"
    dev-app-01:
      ansible_connection: local
      ansible_python_interpreter: "$(command -v python3)"
      snclone_sudo_bin: "$WORK/bin/sudo-app"
EOF

cat > "$WORK/inv/group_vars/all.yml" <<EOF
---
snclone_site_label: SITEA
snclone_prod_host: prod-db-01
snclone_prod_container: "$PROD_CTR"
snclone_prod_db: servicenow_prod
snclone_dev_host: dev-db-01
snclone_dev_container: "$DEV_CTR"
snclone_dev_db: servicenow_dev
snclone_service_user: svc_aap
snclone_db_client_host: localhost
snclone_container_client_user: mysql
snclone_workflow_template_id: 7
snclone_backup_container_dir: /backup
snclone_backup_host_dir: "$WORK/backup"
snclone_require_mount: false
snclone_become: false
snclone_setup_become: false
snclone_use_sudo: true
snclone_check_sudo: true
snclone_podman_bin: "$PODMAN_BIN"
snclone_mariadb_client_bin: mariadb
snclone_mariadb_dump_bin: mariadb-dump
snclone_dev_app_hosts:
  - dev-app-01
snclone_dev_app_units:
  - servicenow-dev.service
snclone_systemctl_bin: "$WORK/bin/systemctl"
snclone_saml_import_table: u_imp_saml_user_example
snclone_property_script_source: "$ROOT_OWNED_SRC"
snclone_saml_issuer: "https://dev.corp.example.mil"
snclone_saml_service_url: "https://dev.corp.example.mil/navpage.do"
snclone_saml_audience: "https://dev.corp.example.mil"
snclone_saml_prod_domain: "corp.example.mil"
snclone_report_enabled: false
snclone_dev_vm_name: DC0_C0_RP0_VM1
vmware_validate_certs: false
EOF

export ANSIBLE_CONFIG="$REPO/ansible.cfg"

run_pb() {
  local name="$1" pb="$2"; shift 2
  local log="$WORK/logs/${name}.log"
  if "$ANSIBLE_PLAYBOOK" -i "$WORK/inv/hosts.yml" "$REPO/playbooks/$pb" "$@" > "$log" 2>&1; then
    return 0
  else
    return 1
  fi
}

# the snapshot step: the AAP side with a VMware vCenter credential (vcsim takes any account)
run_snap() {
  local name="$1"; shift
  VMWARE_HOST=127.0.0.1 VMWARE_PORT="$VCSIM_PORT" VMWARE_USER=user VMWARE_PASSWORD="Vk7mRw2Tq" ANSIBLE_NOCOLOR=1 ANSIBLE_SHOW_CUSTOM_STATS=True \
    run_pb "$name" servicenow_clone_snapshot_dev.yml -e awx_job_id=4711 -e awx_user_name=operator1 "$@"
}
snap_refused() {  # snap_refused LABEL LOGNAME TEXT args... -> PASS when it failed with SA-SNCL-26 and TEXT, took nothing
  local label="$1" lname="$2" text="$3"; shift 3
  local before; before="$(vc_snaps DC0_C0_RP0_VM1)"
  if run_snap "$lname" "$@"; then
    bad "$label: unexpectedly succeeded"
  elif grep -q "SA-SNCL-26" "$WORK/logs/$lname.log" && grep -qF -- "$text" "$WORK/logs/$lname.log" \
       && [ "$(vc_snaps DC0_C0_RP0_VM1)" = "$before" ]; then
    ok "$label (SA-SNCL-26, nothing taken)"
  else
    bad "$label: not refused with SA-SNCL-26 / '$text', or a snapshot was taken"
    tail -n 25 "$WORK/logs/$lname.log" | cut -c1-400 || true
  fi
}

dev_root_q() {
  podman exec -i "$DEV_CTR" mariadb --default-character-set=utf8mb4 -N -B -uroot -p"$DEV_ROOT_PW" servicenow_dev -e "$1"
}
prod_root_q() {
  podman exec -i "$PROD_CTR" mariadb --default-character-set=utf8mb4 -N -B -uroot -p"$PROD_ROOT_PW" servicenow_prod -e "$1"
}

# --- PART 1: Admin set up access (separate PROD/DEV admin creds; proves PROD != DEV first) ---
export SNCLONE_ADMIN_PROD_USER=root
export SNCLONE_ADMIN_PROD_PASSWORD="$PROD_ROOT_PW"
export SNCLONE_ADMIN_DEV_USER=root
export SNCLONE_ADMIN_DEV_PASSWORD="$DEV_ROOT_PW"
export SNCLONE_PROD_USER=svc_aap
export SNCLONE_PROD_PASSWORD="$PROD_SVC_PW"
export SNCLONE_DEV_USER=svc_aap
export SNCLONE_DEV_PASSWORD="$DEV_SVC_PW"

# 1a. Refuses if DEV points to PROD (nothing changed!)
if SNCLONE_ADMIN_DEV_PASSWORD="$PROD_ROOT_PW" run_pb "00_setup_same_refused" servicenow_clone_setup_access.yml \
    -e "snclone_dev_host=prod-db-01" -e "snclone_dev_container=$PROD_CTR" -e "snclone_dev_db=servicenow_prod"; then
  bad "Set up access unexpectedly allowed DEV == PROD"
elif grep -q "SA-SNCL-01" "$WORK/logs/00_setup_same_refused.log"; then
  cnt_p="$(prod_root_q "SELECT COUNT(*) FROM mysql.user WHERE user='svc_aap' AND host='localhost'")"
  if [ "$cnt_p" = "0" ]; then
    ok "Set up access refused PROD == DEV with SA-SNCL-01 and changed nothing"
  else
    bad "Set up access modified DB despite PROD == DEV refusal"
  fi
else
  bad "Set up access PROD == DEV failed without SA-SNCL-01"
  tail -n 25 "$WORK/logs/00_setup_same_refused.log"
fi

# 1a2. Gate3 #5: Admin setup refuses symlink AND non-root property script source (O_NOFOLLOW + root-only stat checks)
if run_pb "00_setup_symlink_refused" servicenow_clone_setup_access.yml -e "snclone_property_script_source=$WORK/host_scripts/symlink_prop.sh"; then
  bad "Set up access unexpectedly accepted symlink property script source"
elif grep -q "SA-SNCL-13" "$WORK/logs/00_setup_symlink_refused.log"; then
  ok "Set up access refused symlink property script source with SA-SNCL-13 (O_NOFOLLOW/stat)"
else
  bad "Set up access symlink refusal failed without SA-SNCL-13"
  tail -n 25 "$WORK/logs/00_setup_symlink_refused.log"
fi

if run_pb "00_setup_nonroot_refused" servicenow_clone_setup_access.yml -e "snclone_property_script_source=$WORK/host_scripts/generate_sys_prop_updates.sh"; then
  bad "Set up access unexpectedly accepted non-root-owned property script source"
elif grep -q "SA-SNCL-13" "$WORK/logs/00_setup_nonroot_refused.log"; then
  ok "Set up access refused non-root-owned property script source with SA-SNCL-13"
else
  bad "Set up access non-root source refusal failed without SA-SNCL-13"
  tail -n 25 "$WORK/logs/00_setup_nonroot_refused.log"
fi

# 1b. Check mode creates nothing (no DB users, no /etc/snclone/svc_aap.cnf, no /root/.snclone/sys_prop_script.sh),
#     reports root-owned property script sha256 AND lists mysql.global_priv unix_socket accounts for root/mysql
if run_pb "00_setup_check" servicenow_clone_setup_access.yml --check; then
  cnt_p="$(prod_root_q "SELECT COUNT(*) FROM mysql.user WHERE user='svc_aap' AND host='localhost'")"
  dev_ps_exists="$(podman exec -u 0 "$DEV_CTR" sh -c '[ -e /root/.snclone/sys_prop_script.sh ] && echo yes || echo no' 2>/dev/null || echo err)"
  if [ "$cnt_p" = "0" ] && [ "$dev_ps_exists" = "no" ] \
     && grep -q "does NOT create Linux users" "$WORK/logs/00_setup_check.log" \
     && grep -q "unix_socket" "$WORK/logs/00_setup_check.log" \
     && grep -q "sha256=$EXPECTED_ROOT_SRC_SHA" "$WORK/logs/00_setup_check.log"; then
    ok "Set up access --check passed, made no DB/container changes, reported unix_socket accounts and property script sha256"
  else
    bad "Set up access --check unexpected state (cnt_p=$cnt_p dev_ps_exists=$dev_ps_exists)"
    tail -n 30 "$WORK/logs/00_setup_check.log"
  fi
else
  bad "Set up access --check failed"
  tail -n 30 "$WORK/logs/00_setup_check.log"
  exit 1
fi

# 1c. Run mode creates least-privilege svc_aap@localhost, writes /etc/snclone/svc_aap.cnf (dir 0700, file 0600, owner mysql)
#     via mktemp in root-only /root/.snclone/tmp, reports mysql.global_priv socket accounts, and copies root-owned script to DEV /root/.snclone/sys_prop_script.sh
if run_pb "00_setup_run" servicenow_clone_setup_access.yml; then
  mysql_uid="$(podman exec -u 0 "$PROD_CTR" id -u mysql)"
  mysql_gid="$(podman exec -u 0 "$PROD_CTR" id -g mysql)"
  prod_cnf_dir_stat="$(podman exec -u 0 "$PROD_CTR" stat -c '%a|%u|%g' /etc/snclone 2>/dev/null || true)"
  prod_cnf_stat="$(podman exec -u 0 "$PROD_CTR" stat -c '%a|%u|%g' /etc/snclone/svc_aap.cnf 2>/dev/null || true)"
  dev_cnf_dir_stat="$(podman exec -u 0 "$DEV_CTR" stat -c '%a|%u|%g' /etc/snclone 2>/dev/null || true)"
  dev_cnf_stat="$(podman exec -u 0 "$DEV_CTR" stat -c '%a|%u|%g' /etc/snclone/svc_aap.cnf 2>/dev/null || true)"
  prod_tmp_stat="$(podman exec -u 0 "$PROD_CTR" stat -c '%a|%u|%g' /root/.snclone/tmp 2>/dev/null || true)"
  prod_tmp_cnt="$(podman exec -u 0 "$PROD_CTR" sh -c 'ls -1A /root/.snclone/tmp | wc -l' 2>/dev/null || echo 99)"
  dev_pdir_stat="$(podman exec -u 0 "$DEV_CTR" stat -c '%a|%u|%g' /root/.snclone 2>/dev/null || true)"
  dev_pfile_stat="$(podman exec -u 0 "$DEV_CTR" stat -c '%a|%u|%g' /root/.snclone/sys_prop_script.sh 2>/dev/null || true)"
  dev_psha_stat="$(podman exec -u 0 "$DEV_CTR" stat -c '%a|%u|%g' /root/.snclone/sys_prop_script.sha256 2>/dev/null || true)"
  dev_psha_act="$(podman exec -u 0 "$DEV_CTR" sha256sum /root/.snclone/sys_prop_script.sh 2>/dev/null | awk '{print $1}' || true)"
  prod_ps_exists="$(podman exec -u 0 "$PROD_CTR" sh -c '[ -e /root/.snclone/sys_prop_script.sh ] && echo yes || echo no' 2>/dev/null || echo err)"
  if grep -q "IDENTIFIED BY PASSWORD '<redacted>'" "$WORK/logs/00_setup_run.log" \
     && grep -q "GRANT SELECT, SHOW VIEW, TRIGGER ON" "$WORK/logs/00_setup_run.log" \
     && grep -q "unix_socket" "$WORK/logs/00_setup_run.log" \
     && grep -q "sha256=$EXPECTED_ROOT_SRC_SHA" "$WORK/logs/00_setup_run.log" \
     && [ "$prod_cnf_dir_stat" = "700|${mysql_uid}|${mysql_gid}" ] && [ "$prod_cnf_stat" = "600|${mysql_uid}|${mysql_gid}" ] \
     && [ "$dev_cnf_dir_stat" = "700|${mysql_uid}|${mysql_gid}" ] && [ "$dev_cnf_stat" = "600|${mysql_uid}|${mysql_gid}" ] \
     && [ "$prod_tmp_stat" = "700|0|0" ] && [ "$prod_tmp_cnt" = "0" ] \
     && [ "$dev_pdir_stat" = "700|0|0" ] && [ "$dev_pfile_stat" = "700|0|0" ] \
     && [ "$dev_psha_stat" = "600|0|0" ] && [ "$dev_psha_act" = "$EXPECTED_ROOT_SRC_SHA" ] \
     && [ "$prod_ps_exists" = "no" ]; then
    ok "Set up access created svc_aap, /etc/snclone/svc_aap.cnf (dir 0700 / file 0600 mysql), root-only /root/.snclone/tmp (0 leftover), socket report, and DEV 0700 root script"
  else
    bad "Set up access output or in-container files unexpected (pdir=$prod_cnf_dir_stat pcnf=$prod_cnf_stat ddir=$dev_cnf_dir_stat dcnf=$dev_cnf_stat tmp=$prod_tmp_stat:$prod_tmp_cnt dir=$dev_pdir_stat file=$dev_pfile_stat sha_stat=$dev_psha_stat sha=$dev_psha_act prod_ps=$prod_ps_exists)"
    tail -n 30 "$WORK/logs/00_setup_run.log"
  fi
else
  bad "Set up access run failed"
  tail -n 40 "$WORK/logs/00_setup_run.log"
  exit 1
fi

# 1d. Idempotent re-run reports already compliant
if run_pb "00_setup_idemp" servicenow_clone_setup_access.yml; then
  if grep -q "already compliant" "$WORK/logs/00_setup_idemp.log"; then
    ok "Set up access second run is idempotent (already compliant)"
  else
    bad "Set up access second run did not report already compliant"
    tail -n 25 "$WORK/logs/00_setup_idemp.log"
  fi
else
  bad "Set up access second run failed"
  tail -n 30 "$WORK/logs/00_setup_idemp.log"
  exit 1
fi

# Install synthetic DEV property script into DEV /root/.snclone/sys_prop_script.sh (0700 root) for stage 05/11 clone test
install_dev_prop_script_in_container() {
  local src="$1"
  podman exec -i -u 0 "$DEV_CTR" sh -c 'umask 077; cat > /root/.snclone/sys_prop_script.sh; chown 0:0 /root/.snclone/sys_prop_script.sh; chmod 0700 /root/.snclone/sys_prop_script.sh' < "$src"
}
install_dev_prop_script_in_container "$WORK/host_scripts/generate_sys_prop_updates.sh"

# --- PART 2: Drop ALL DB password env vars! Prove -u mysql cannot log in as DB root, test check_access socket warning, then run FULL clone strictly as svc_aap ---
unset SNCLONE_ADMIN_PROD_USER SNCLONE_ADMIN_PROD_PASSWORD SNCLONE_ADMIN_DEV_USER SNCLONE_ADMIN_DEV_PASSWORD
unset SNCLONE_PROD_USER SNCLONE_PROD_PASSWORD SNCLONE_DEV_USER SNCLONE_DEV_PASSWORD

# Gate3 #1 proof: -u mysql client CANNOT log in as DB root even with root@localhost unix_socket enabled!
if "$WORK/bin/sudo-prod" -n "$PODMAN_BIN" exec -i -u mysql "$PROD_CTR" mariadb -u root -e "SELECT 1" >/dev/null 2>&1; then
  bad "Gate3 #1: -u mysql client unexpectedly logged in as MariaDB root!"
else
  ok "Gate3 #1: -u mysql client refused MariaDB root login (mariadb -u root refused even with root unix_socket enabled)"
fi

# Gate3 #1 proof: check access WARNS when 'mysql'@'localhost' has a socket login with privileges
prod_root_q "CREATE USER 'mysql'@'localhost' IDENTIFIED VIA unix_socket; GRANT SELECT ON \`servicenow\\_prod\`.* TO 'mysql'@'localhost'; FLUSH PRIVILEGES;"
if run_pb "00_check_access_sock_warn" servicenow_clone_check_access.yml && grep -q "mysql@localhost" "$WORK/logs/00_check_access_sock_warn.log" && grep -q "WARN" "$WORK/logs/00_check_access_sock_warn.log"; then
  ok "Gate3 #1: check access warned when 'mysql'@'localhost' had a privileged unix_socket login"
else
  bad "Gate3 #1: check access did not warn for privileged 'mysql'@'localhost' socket login"
  tail -n 35 "$WORK/logs/00_check_access_sock_warn.log"
fi
prod_root_q "DROP USER 'mysql'@'localhost'; FLUSH PRIVILEGES;"

if run_pb "00_check_access" servicenow_clone_check_access.yml; then
  ok "Stage 00 check access passed green as svc_aap (-u mysql) via /etc/snclone/svc_aap.cnf (no AAP DB creds)"
else
  bad "Stage 00 check access failed"
  tail -n 40 "$WORK/logs/00_check_access.log"
  exit 1
fi

RUN_ID="snclone-e2e-106"

# Check mode dry run on preflight writes nothing
if run_pb "01_check" servicenow_clone_preflight.yml --check -e "snclone_run_id=snclone-e2e-check"; then
  if [ ! -d "$WORK/backup/snclone-e2e-check" ]; then
    ok "Stage 01 preflight --check passed as svc_aap and created no run dir"
  else
    bad "Stage 01 preflight --check unexpectedly created run dir"
  fi
else
  bad "Stage 01 preflight --check failed"
  tail -n 30 "$WORK/logs/01_check.log"
fi

# Verify standalone destructive stage (no awx_workflow_job_id) is REFUSED (SA-SNCL-25)
if run_pb "fail_standalone_drop" servicenow_clone_drop_create.yml -e "snclone_run_id=$RUN_ID"; then
  bad "Standalone drop_create without workflow unexpectedly succeeded"
elif grep -q "SA-SNCL-25" "$WORK/logs/fail_standalone_drop.log"; then
  ok "Standalone drop_create refused without awx_workflow_job_id (SA-SNCL-25)"
else
  bad "Standalone drop_create failed without SA-SNCL-25"
  tail -n 20 "$WORK/logs/fail_standalone_drop.log"
fi

# Full 12-stage clone strictly as svc_aap with fake AAP approval API (workflow job 42)
STAGES=(
  "01_preflight:servicenow_clone_preflight.yml:102"
  "02_prod_dump:servicenow_clone_prod_dump.yml:103"
  "02a_snapshot_pre:servicenow_clone_snapshot_dev.yml:118"
  "04_stop_dev:servicenow_clone_stop_dev.yml:105"
  "05_dev_export:servicenow_clone_dev_export.yml:106"
  "07_drop_create:servicenow_clone_drop_create.yml:108"
  "08_restore_prod:servicenow_clone_restore_prod.yml:109"
  "08a_snapshot_post:servicenow_clone_snapshot_dev.yml:119"
  "10_reimport_dev:servicenow_clone_reimport_dev.yml:111"
  "11_apply_props:servicenow_clone_apply_props.yml:112"
  "12_resets:servicenow_clone_resets.yml:113"
  "13_sso:servicenow_clone_sso.yml:114"
  "14_saml:servicenow_clone_saml.yml:115"
  "15_start_dev:servicenow_clone_start_dev.yml:117"
)

for entry in "${STAGES[@]}"; do
  sname="${entry%%:*}"
  rest="${entry#*:}"
  pb="${rest%%:*}"
  jid="${rest#*:}"

  # 1.157.0: the DEV snapshot steps (AAP side, vCenter = vcsim); refusals first, before the pre snapshot
  case "$sname" in
    02a_snapshot_pre|08a_snapshot_post)
      kind="${sname#*_snapshot_}"
      if [ "$kind" = "pre" ]; then
        snap_refused "Snapshot DEV refused for a run without a preflight marker" snap_no_marker "has no preflight marker" \
          -e snclone_run_id=snclone-e2e-nomarker -e snclone_snapshot_kind=pre
        snap_refused "Snapshot DEV refused without pre/post" snap_no_kind "must be pre or post" -e "snclone_run_id=$RUN_ID"
        snap_refused "Snapshot DEV refused when the VM name matches no VM" snap_zero_vm "no VM is named NOPE-DEV" \
          -e "snclone_run_id=$RUN_ID" -e snclone_snapshot_kind=pre -e snclone_dev_vm_name=NOPE-DEV
        snap_refused "Snapshot DEV refused when the VM name matches 2 VMs" snap_dup_vm "2 VMs are named dup" \
          -e "snclone_run_id=$RUN_ID" -e snclone_snapshot_kind=pre -e snclone_dev_vm_name=dup
        snap_refused "Snapshot DEV refused when the VM's guest host name is another host (web01)" snap_wrong_host \
          "is not the DEV database host" -e "snclone_run_id=$RUN_ID" -e snclone_snapshot_kind=pre -e snclone_dev_vm_name=DC0_H0_VM1
        if [ "$(vc_snaps DC0_H0_VM1)" = "baseline" ]; then
          ok "  ...and web01 (DC0_H0_VM1) got no snapshot"
        else
          bad "web01 got a snapshot: $(vc_snaps DC0_H0_VM1)"
        fi
        before_chk="$(vc_snaps DC0_C0_RP0_VM1)"
        if run_snap snap_check --check -e "snclone_run_id=$RUN_ID" -e snclone_snapshot_kind=pre \
           && grep -qF "Would take snapshot snclone-${RUN_ID#snclone-}-pre" "$WORK/logs/snap_check.log" \
           && [ "$(vc_snaps DC0_C0_RP0_VM1)" = "$before_chk" ]; then
          ok "Snapshot DEV in Check mode says what it would take and takes nothing"
        else
          bad "Snapshot DEV Check mode failed or took a snapshot"
          tail -n 25 "$WORK/logs/snap_check.log" | cut -c1-400 || true
        fi
      fi
      # in AAP the step before (02 / 08) hands on its site_approval_summary artifact: the snapshot step keeps its items
      printf '%s\n' '{"site_approval_summary": {"title": "earlier step", "counts": {"changes": 1, "hosts": 1, "critical": 0, "warning": 0},' \
        '"items": [{"host": "dev-db-01", "what": "EARLIER_STEP_ITEM_'"$kind"'", "level": "info"}]}}' > "$WORK/prior_summary_$kind.json"
      if run_snap "$sname" -e "snclone_run_id=$RUN_ID" -e "snclone_snapshot_kind=$kind" -e awx_workflow_job_id=42 -e "awx_job_id=$jid" \
         -e "@$WORK/prior_summary_$kind.json"; then
        got="$(vc_snaps DC0_C0_RP0_VM1)"
        desc="$(vc_snap_desc DC0_C0_RP0_VM1 "snclone-${RUN_ID#snclone-}-$kind")"
        if printf '%s' "$got" | tr ',' '\n' | grep -qx "snclone-${RUN_ID#snclone-}-$kind" \
           && printf '%s' "$desc" | grep -qF "ServiceNow clone run $RUN_ID ($kind-restore DEV snapshot)" \
           && printf '%s' "$desc" | grep -qF "AAP job $jid, operator1"; then
          ok "Stage $sname took snclone-${RUN_ID#snclone-}-$kind of the DEV VM (description: run ID, AAP job, user)"
        else
          bad "Stage $sname: snapshot missing or description wrong (snapshots=$got desc=$desc)"
        fi
        if grep -qF "the workflow took snapshot snclone-${RUN_ID#snclone-}-$kind: check it in vCenter, then approve" "$WORK/logs/$sname.log" \
           && grep -qF "EARLIER_STEP_ITEM_$kind" "$WORK/logs/$sname.log"; then
          ok "  ...its approval summary keeps the earlier step's item and says: the workflow took snapshot snclone-${RUN_ID#snclone-}-$kind: check it in vCenter, then approve"
        else
          bad "Stage $sname: no approval summary line"
        fi
      else
        bad "Stage $sname failed"
        tail -n 40 "$WORK/logs/$sname.log" | cut -c1-400 || true
        exit 1
      fi
      if [ "$kind" = "pre" ]; then
        snap_refused "Snapshot DEV refused when the snapshot is already there (rerun of pre)" snap_exists \
          "already has a snapshot named snclone-${RUN_ID#snclone-}-pre" -e "snclone_run_id=$RUN_ID" -e snclone_snapshot_kind=pre
        if [ "$(vc_snaps DC0_C0_RP0_VM1 | tr ',' '\n' | grep -cx "snclone-${RUN_ID#snclone-}-pre")" = "1" ]; then
          ok "  ...still one snclone-${RUN_ID#snclone-}-pre"
        else
          bad "more than one snclone-${RUN_ID#snclone-}-pre: $(vc_snaps DC0_C0_RP0_VM1)"
        fi
      fi
      continue
      ;;
  esac

  # Before approving drop, prove pending approval AND approval from another workflow_job_template ID (same display name!) refuse drop_create (SA-SNCL-25)
  if [ "$sname" = "07_drop_create" ]; then
    if run_pb "fail_other_wf_drop" servicenow_clone_drop_create.yml -e "snclone_run_id=$RUN_ID" -e "awx_workflow_job_id=99" -e "awx_job_id=911"; then
      bad "drop_create unexpectedly accepted approval from another workflow_job_template ID (wf 99, same display name)"
    elif grep -q "SA-SNCL-25" "$WORK/logs/fail_other_wf_drop.log"; then
      ok "Gate3 #2: drop_create refused approval from another workflow_job_template ID (99 != 7) despite identical display name (SA-SNCL-25)"
    else
      bad "drop_create other-workflow refusal failed without SA-SNCL-25"
      tail -n 20 "$WORK/logs/fail_other_wf_drop.log"
    fi
    if run_pb "fail_zero_tpl_drop" servicenow_clone_drop_create.yml -e "snclone_run_id=$RUN_ID" -e "awx_workflow_job_id=42" -e "awx_job_id=108" -e "snclone_workflow_template_id=0"; then
      bad "drop_create unexpectedly succeeded with snclone_workflow_template_id=0"
    elif grep -q "SA-SNCL-25" "$WORK/logs/fail_zero_tpl_drop.log"; then
      ok "Gate3 #2: drop_create refused when snclone_workflow_template_id is unset (0) (SA-SNCL-25)"
    else
      bad "drop_create unset template ID failed without SA-SNCL-25"
      tail -n 20 "$WORK/logs/fail_zero_tpl_drop.log"
    fi
    if run_pb "fail_pending_drop" servicenow_clone_drop_create.yml -e "snclone_run_id=$RUN_ID" -e "awx_workflow_job_id=42" -e "awx_job_id=108"; then
      bad "drop_create unexpectedly succeeded while approve_drop was pending"
    elif grep -q "SA-SNCL-25" "$WORK/logs/fail_pending_drop.log"; then
      ok "drop_create refused while workflow approval 'drop DEV database' is pending (SA-SNCL-25)"
    else
      bad "drop_create pending approval failed without SA-SNCL-25"
      tail -n 20 "$WORK/logs/fail_pending_drop.log"
    fi
    set_approval approve_drop successful
  fi

  if run_pb "$sname" "$pb" -e "snclone_run_id=$RUN_ID" -e "awx_workflow_job_id=42" -e "awx_job_id=$jid"; then
    ok "Stage $sname ($pb) succeeded as svc_aap (locked-down sudo, cp-free, sh-free)"
  else
    bad "Stage $sname ($pb) failed as svc_aap"
    tail -n 45 "$WORK/logs/${sname}.log"
    exit 1
  fi
  case "$sname" in
    02_prod_dump) set_approval approve_pre_snap successful ;;
    08_restore_prod) set_approval approve_post_snap successful ;;
    14_saml) set_approval approve_start successful ;;
  esac
done

if grep -qF "DEV snapshots the workflow took: snclone-${RUN_ID#snclone-}-pre, snclone-${RUN_ID#snclone-}-post - delete them once DEV is confirmed" "$WORK/logs/15_start_dev.log"; then
  ok "Stage 15 lists both DEV snapshots: delete them once DEV is confirmed"
else
  bad "Stage 15 does not list both DEV snapshot names"
fi
if [ "$(vc_snaps DC0_C0_RP0_VM1)" = "baseline,snclone-${RUN_ID#snclone-}-pre,snclone-${RUN_ID#snclone-}-post" ]; then
  ok "DEV VM has exactly baseline, snclone-${RUN_ID#snclone-}-pre, snclone-${RUN_ID#snclone-}-post (no other VM snapshotted)"
else
  bad "DEV VM snapshots unexpected: $(vc_snaps DC0_C0_RP0_VM1)"
fi

# --- PART 3: Verify 0600 permissions, removed property SQL, zero secrets leaked, zero leftover .cnf ---
if grep -rnF -e "$PROD_ROOT_PW" -e "$DEV_ROOT_PW" -e "$PROD_SVC_PW" -e "$DEV_SVC_PW" -e "DEV_SCRIPT_SECRET_VALUE_999" "$WORK/logs/" >/dev/null 2>&1; then
  bad "Secret password or property script value leaked into Ansible job logs!"
else
  ok "Zero secret passwords or property script values in job logs"
fi

leftover_cnf="$(ls -1a "$WORK/backup"/.snclone_cnf_* "$WORK/backup"/.snclone_probe_* 2>/dev/null || true)"
if [ -z "$leftover_cnf" ]; then
  ok "Temporary 0600 host option files and backup probe files cleaned up on exit"
else
  bad "Leftover temp files in backup dir: $leftover_cnf"
fi

if [ ! -e "$WORK/backup/$RUN_ID/dev_sys_prop_updates.sql" ]; then
  ok "Property update SQL file removed immediately after stage 11 apply"
else
  bad "Property update SQL file still exists after apply"
fi

dump_perm="$(stat -c '%a' "$WORK/backup/$RUN_ID/prod_servicenow_prod.sql.gz")"
exp_perm="$(stat -c '%a' "$WORK/backup/$RUN_ID/dev_exports/dev_sys_properties.sql")"
if [ "$dump_perm" = "600" ] && [ "$exp_perm" = "600" ]; then
  ok "PROD dump and DEV export files created with strict 0600 permissions (umask 077)"
else
  bad "Unexpected file permissions: dump=$dump_perm export=$exp_perm"
fi

# --- PART 4: Query DEV and PROD independently and assert every postcondition ---
uri_row="$(dev_root_q "SELECT sys_id, value FROM sys_properties WHERE name='glide.servlet.uri'")"
if [ "$uri_row" = $'dev_prop_00000000000000000000001\thttps://dev.corp.example.mil/' ]; then
  ok "DEV sys_id preserved for glide.servlet.uri (not PROD sys_id)"
else
  bad "Expected DEV sys_id for glide.servlet.uri, got: $uri_row"
fi

dev_only="$(dev_root_q "SELECT sys_id, value FROM sys_properties WHERE name='glide.snclone.dev_only_flag'")"
if [ "$dev_only" = $'dev_only_00000000000000000000005\tDEV-only UTF8MB4 🚀 𐐷' ]; then
  ok "DEV-only row and 4-byte UTF-8 text preserved intact"
else
  bad "DEV-only row / 4-byte text mismatch: $dev_only"
fi

prod_only_cnt="$(dev_root_q "SELECT COUNT(*) FROM sys_properties WHERE name='glide.snclone.prod_only_flag'")"
if [ "$prod_only_cnt" = "0" ]; then
  ok "PROD-only sys_properties row replaced by DEV keep-table"
else
  bad "PROD-only sys_properties row leaked into DEV (count=$prod_only_cnt)"
fi

script_val="$(dev_root_q "SELECT value FROM sys_properties WHERE name='glide.snclone.script_target'")"
if [ "$script_val" = "DEV_SCRIPT_SECRET_VALUE_999" ]; then
  ok "Property update script applied cleanly to DEV"
else
  bad "Property update script value mismatch: $script_val"
fi

blob_hex="$(dev_root_q "SELECT HEX(data) FROM sys_attachment_doc WHERE sys_id='dev_att_000000000000000000000001'")"
if [ "$blob_hex" = "00FF10FE89504E470D0A1A0ADEADBEEF" ]; then
  ok "Binary blob bytes preserved identically via --hex-blob"
else
  bad "Binary blob mismatch: $blob_hex"
fi

inc_row="$(dev_root_q "SELECT sys_id, number, short_description FROM incident")"
if [ "$inc_row" = $'prod_inc_00000000000000000000001\tINC0009999\tPROD outage cloned 🚀 𐐷' ]; then
  ok "PROD business row and 4-byte UTF-8 text cloned into DEV incident table"
else
  bad "PROD incident row mismatch in DEV: $inc_row"
fi

reset_sum="$(dev_root_q "SELECT (SELECT COUNT(*) FROM sys_ha_database)+(SELECT COUNT(*) FROM sys_cluster_state)+(SELECT COUNT(*) FROM sys_status)")"
if [ "$reset_sum" = "0" ]; then
  ok "All 3 runtime tables (sys_ha_database, sys_cluster_state, sys_status) verified 0 rows"
else
  bad "Runtime reset tables not empty (sum=$reset_sum)"
fi

mail_vals="$(dev_root_q "SELECT GROUP_CONCAT(CONCAT(name,'=',value) ORDER BY name SEPARATOR ';') FROM sys_properties WHERE name IN ('glide.email.read.active','glide.email.smtp.active')")"
if [ "$mail_vals" = "glide.email.read.active=false;glide.email.smtp.active=false" ]; then
  ok "Both DEV email properties verified false"
else
  bad "Email properties unexpected: $mail_vals"
fi

redir_val="$(dev_root_q "SELECT value FROM sys_properties WHERE name='glide.authenticate.sso.redirect.idp'")"
if [ "$redir_val" = "dev_idp_active_00000000000000001" ]; then
  ok "SSO redirect set to exact saved active DEV IdP"
else
  bad "SSO redirect mismatch: $redir_val"
fi

saml1="$(dev_root_q "SELECT issuer, service_url, audience FROM saml2_update1_properties WHERE sys_id='dev_saml_00000000000000000000001'")"
saml2="$(dev_root_q "SELECT issuer, service_url, audience FROM saml2_update1_properties WHERE sys_id='dev_saml_00000000000000000000002'")"
if [ "$saml1" = $'https://dev.corp.example.mil\thttps://dev.corp.example.mil/navpage.do\thttps://dev.corp.example.mil' ] \
   && [ "$saml2" = $'https://idp.other.example.org\thttps://idp.other.example.org/sso\thttps://idp.other.example.org' ]; then
  ok "SAML URLs updated on PROD-domain provider only; partner provider untouched"
else
  bad "SAML URLs unexpected: p1='$saml1' p2='$saml2'"
fi

if [ "$(cat "$WORK/unit_state")" = "active" ]; then
  ok "DEV ServiceNow systemd unit started and verified active"
else
  bad "DEV ServiceNow systemd unit not active: $(cat "$WORK/unit_state")"
fi

prod_check="$(prod_root_q "SELECT value FROM sys_properties WHERE name='glide.servlet.uri'")"
if [ "$prod_check" = "https://prod.corp.example.mil/" ]; then
  ok "PROD database remains completely untouched"
else
  bad "PROD database changed unexpectedly: $prod_check"
fi

# --- PART 5: Access failure tests (missing grant SA-SNCL-20, extra LOCK TABLES/EVENT/global SA-SNCL-21, repair) ---
prod_root_q "REVOKE TRIGGER ON \`servicenow\\_prod\`.* FROM 'svc_aap'@'localhost'; FLUSH PRIVILEGES;"
if run_pb "fail_missing_grant" servicenow_clone_check_access.yml; then
  bad "Missing TRIGGER grant unexpectedly passed check access"
elif grep -q "SA-SNCL-20" "$WORK/logs/fail_missing_grant.log"; then
  ok "Missing grant (TRIGGER revoked on PROD) failed check access with SA-SNCL-20"
else
  bad "Missing grant failed without SA-SNCL-20"
  tail -n 25 "$WORK/logs/fail_missing_grant.log"
fi

prod_root_q "GRANT LOCK TABLES, EVENT ON \`servicenow\\_prod\`.* TO 'svc_aap'@'localhost'; FLUSH PRIVILEGES;"
if run_pb "fail_extra_lock_event" servicenow_clone_check_access.yml; then
  bad "Extra LOCK TABLES/EVENT on PROD unexpectedly passed check access"
elif grep -q "SA-SNCL-21" "$WORK/logs/fail_extra_lock_event.log"; then
  ok "Extra LOCK TABLES/EVENT on PROD failed check access with SA-SNCL-21"
else
  bad "Extra LOCK TABLES/EVENT failed without SA-SNCL-21"
  tail -n 25 "$WORK/logs/fail_extra_lock_event.log"
fi

# Repair with set up access -> check access green again (re-provide creds only for admin setup)
export SNCLONE_ADMIN_PROD_USER=root
export SNCLONE_ADMIN_PROD_PASSWORD="$PROD_ROOT_PW"
export SNCLONE_ADMIN_DEV_USER=root
export SNCLONE_ADMIN_DEV_PASSWORD="$DEV_ROOT_PW"
export SNCLONE_PROD_USER=svc_aap
export SNCLONE_PROD_PASSWORD="$PROD_SVC_PW"
export SNCLONE_DEV_USER=svc_aap
export SNCLONE_DEV_PASSWORD="$DEV_SVC_PW"
if run_pb "repair_access" servicenow_clone_setup_access.yml; then
  unset SNCLONE_ADMIN_PROD_USER SNCLONE_ADMIN_PROD_PASSWORD SNCLONE_ADMIN_DEV_USER SNCLONE_ADMIN_DEV_PASSWORD
  unset SNCLONE_PROD_USER SNCLONE_PROD_PASSWORD SNCLONE_DEV_USER SNCLONE_DEV_PASSWORD
  if run_pb "check_after_repair" servicenow_clone_check_access.yml; then
    ok "Set up access repaired missing+extra grants and check access passed green again"
  else
    bad "Check access still failed after set up access repair"
    tail -n 30 "$WORK/logs/check_after_repair.log"
  fi
else
  bad "Set up access repair failed"
  tail -n 30 "$WORK/logs/repair_access.log"
fi

# --- PART 6: Security & data-safety refusal tests ---
# 6a0. Gate3 #3: Repeating preflight with an existing run_id that has later-stage markers is REFUSED (SA-SNCL-11) and preserves original preflight marker
ORIG_PREF_SHA="$(sha256sum "$WORK/backup/$RUN_ID/stage_01_preflight.json" | awk '{print $1}')"
if run_pb "fail_repeat_preflight" servicenow_clone_preflight.yml -e "snclone_run_id=$RUN_ID"; then
  bad "Gate3 #3: Repeating preflight with existing run_id unexpectedly succeeded"
elif grep -q "SA-SNCL-11" "$WORK/logs/fail_repeat_preflight.log" \
     && [ "$(sha256sum "$WORK/backup/$RUN_ID/stage_01_preflight.json" | awk '{print $1}')" = "$ORIG_PREF_SHA" ]; then
  ok "Gate3 #3: Repeating preflight on existing run_id refused with SA-SNCL-11 (write-once identity preserved)"
else
  bad "Gate3 #3: Repeating preflight did not fail with SA-SNCL-11 or modified preflight marker"
  tail -n 20 "$WORK/logs/fail_repeat_preflight.log"
fi

# 6a. Re-export after restore refused (Item 6: write-once DEV export)
echo "inactive" > "$WORK/unit_state"
if run_pb "fail_reexport_after_restore" servicenow_clone_dev_export.yml -e "snclone_run_id=$RUN_ID"; then
  bad "Re-export after restore unexpectedly succeeded"
elif grep -q "SA-SNCL-03" "$WORK/logs/fail_reexport_after_restore.log"; then
  ok "Re-export after restore refused with SA-SNCL-03 (write-once DEV export)"
else
  bad "Re-export after restore failed without SA-SNCL-03"
  tail -n 20 "$WORK/logs/fail_reexport_after_restore.log"
fi

# 6b. Reset overlap with keep table refused (Item 15)
if run_pb "fail_reset_overlap" servicenow_clone_resets.yml \
    -e "snclone_run_id=$RUN_ID" -e "awx_workflow_job_id=42" -e "awx_job_id=113" \
    -e '{"snclone_runtime_reset_tables":["sys_ha_database","sys_cluster_state","sys_properties"]}'; then
  bad "Reset overlapping keep table sys_properties unexpectedly succeeded"
elif grep -q "SA-SNCL-14" "$WORK/logs/fail_reset_overlap.log"; then
  ok "Reset overlapping keep table (sys_properties) refused with SA-SNCL-14"
else
  bad "Reset overlap failed without SA-SNCL-14"
  tail -n 20 "$WORK/logs/fail_reset_overlap.log"
fi

# 6c. In-container property script printing a DROP line is refused (SA-SNCL-13)
cat > "$WORK/host_scripts/drop_prop_script.sh" <<'EOF'
#!/bin/sh
cat <<'SQL'
UPDATE sys_properties SET value = 'ok' WHERE name = 'glide.snclone.script_target';
DROP TABLE sys_properties;
SQL
EOF
chmod 700 "$WORK/host_scripts/drop_prop_script.sh"
install_dev_prop_script_in_container "$WORK/host_scripts/drop_prop_script.sh"
DROP_RUN="snclone-drop-prop"
run_pb "drop_01_pref" servicenow_clone_preflight.yml -e "snclone_run_id=$DROP_RUN"
run_pb "drop_02_dump" servicenow_clone_prod_dump.yml -e "snclone_run_id=$DROP_RUN"
run_pb "drop_04_stop" servicenow_clone_stop_dev.yml -e "snclone_run_id=$DROP_RUN" -e "awx_workflow_job_id=42" -e "awx_job_id=105"
if run_pb "fail_drop_prop" servicenow_clone_dev_export.yml -e "snclone_run_id=$DROP_RUN"; then
  bad "In-container property script printing DROP TABLE unexpectedly succeeded"
elif grep -q "SA-SNCL-13" "$WORK/logs/fail_drop_prop.log"; then
  ok "In-container property script printing DROP TABLE refused with SA-SNCL-13"
else
  bad "In-container property script with DROP line failed without SA-SNCL-13"
  tail -n 20 "$WORK/logs/fail_drop_prop.log"
fi

# 6c1. In-container property script with client command (\! id) refused (SA-SNCL-13)
cat > "$WORK/host_scripts/evil_prop_script.sh" <<'EOF'
#!/bin/sh
printf '\\! id\nUPDATE sys_properties SET value = '\''x'\'' WHERE name = '\''glide.snclone.script_target'\'';\n'
EOF
chmod 700 "$WORK/host_scripts/evil_prop_script.sh"
install_dev_prop_script_in_container "$WORK/host_scripts/evil_prop_script.sh"
EVIL_RUN="snclone-evil-prop"
run_pb "evil_01_pref" servicenow_clone_preflight.yml -e "snclone_run_id=$EVIL_RUN"
run_pb "evil_02_dump" servicenow_clone_prod_dump.yml -e "snclone_run_id=$EVIL_RUN"
run_pb "evil_04_stop" servicenow_clone_stop_dev.yml -e "snclone_run_id=$EVIL_RUN" -e "awx_workflow_job_id=42" -e "awx_job_id=105"
if run_pb "fail_evil_prop" servicenow_clone_dev_export.yml -e "snclone_run_id=$EVIL_RUN"; then
  bad "In-container property script containing \\! client command unexpectedly succeeded"
elif grep -q "SA-SNCL-13" "$WORK/logs/fail_evil_prop.log"; then
  ok "In-container property script with MariaDB client command (\\! id) refused with SA-SNCL-13"
else
  bad "Property script with client command failed without SA-SNCL-13"
  tail -n 20 "$WORK/logs/fail_evil_prop.log"
fi

# 6c2. Gate2 F: In-container property script with backslash line refused (SA-SNCL-13)
cat > "$WORK/host_scripts/backslash_prop_script.sh" <<'EOF'
#!/bin/sh
cat <<'SQL'
UPDATE sys_properties SET value = 'C:\path\with\backslash' WHERE name = 'glide.snclone.script_target';
SQL
EOF
chmod 700 "$WORK/host_scripts/backslash_prop_script.sh"
install_dev_prop_script_in_container "$WORK/host_scripts/backslash_prop_script.sh"
BS_RUN="snclone-bs-prop"
run_pb "bs_01_pref" servicenow_clone_preflight.yml -e "snclone_run_id=$BS_RUN"
run_pb "bs_02_dump" servicenow_clone_prod_dump.yml -e "snclone_run_id=$BS_RUN"
run_pb "bs_04_stop" servicenow_clone_stop_dev.yml -e "snclone_run_id=$BS_RUN" -e "awx_workflow_job_id=42" -e "awx_job_id=105"
if run_pb "fail_bs_prop" servicenow_clone_dev_export.yml -e "snclone_run_id=$BS_RUN"; then
  bad "In-container property script containing backslash line unexpectedly succeeded"
elif grep -q "SA-SNCL-13" "$WORK/logs/fail_bs_prop.log"; then
  ok "In-container property script with backslash line refused with SA-SNCL-13"
else
  bad "Property script with backslash line failed without SA-SNCL-13"
  tail -n 20 "$WORK/logs/fail_bs_prop.log"
fi

# 6c2b. Empty snclone_property_script_source skips cleanly and prints manual step
SKIP_RUN="snclone-skip-prop"
run_pb "skip_01_pref" servicenow_clone_preflight.yml -e "snclone_run_id=$SKIP_RUN" -e "snclone_property_script_source="
run_pb "skip_02_dump" servicenow_clone_prod_dump.yml -e "snclone_run_id=$SKIP_RUN"
run_pb "skip_04_stop" servicenow_clone_stop_dev.yml -e "snclone_run_id=$SKIP_RUN" -e "awx_workflow_job_id=42" -e "awx_job_id=105"
if run_pb "skip_05_exp" servicenow_clone_dev_export.yml -e "snclone_run_id=$SKIP_RUN" -e "snclone_property_script_source=" \
   && grep -q "manually" "$WORK/logs/skip_05_exp.log"; then
  ok "Empty snclone_property_script_source skipped property step cleanly and printed manual instructions"
else
  bad "Empty snclone_property_script_source did not skip cleanly with manual instructions"
  tail -n 20 "$WORK/logs/skip_05_exp.log"
fi

# 6c2c. Gate3 #4: DROP refuses an old-format PROD dump marker lacking row-data evidence (SA-SNCL-04) WITHOUT dropping DEV
python3 -c '
import json, sys
mp = sys.argv[1]
d = json.load(open(mp))
for k in ("non_empty_prod_tables", "insert_tables", "insert_table_count"):
    d.pop(k, None)
json.dump(d, open(mp, "w"))
' "$WORK/backup/$SKIP_RUN/stage_02_prod_dump.json"
if run_pb "fail_oldfmt_drop" servicenow_clone_drop_create.yml -e "snclone_run_id=$SKIP_RUN" -e "awx_workflow_job_id=42" -e "awx_job_id=108" -e "snclone_property_script_source="; then
  bad "Gate3 #4: DROP unexpectedly accepted old-format PROD dump marker without data evidence"
elif grep -q "SA-SNCL-04" "$WORK/logs/fail_oldfmt_drop.log" \
     && [ "$(dev_root_q "SELECT COUNT(*) FROM sys_properties")" -gt 0 ]; then
  ok "Gate3 #4: DROP refused old-format PROD dump marker (SA-SNCL-04) and left DEV database intact"
else
  bad "Gate3 #4: DROP old-format refusal failed without SA-SNCL-04 or dropped DEV"
  tail -n 25 "$WORK/logs/fail_oldfmt_drop.log"
fi

# 6c3. Gate2 C: Concurrent stage refused when per-run O_EXCL lock is held (SA-SNCL-11)
printf '{"run_id":"%s","stage":"dev_export","pid":999999,"started_at":"now"}\n' "$BS_RUN" > "$WORK/backup/$BS_RUN/.snclone.lock"
chmod 600 "$WORK/backup/$BS_RUN/.snclone.lock"
if run_pb "fail_concurrent_lock" servicenow_clone_dev_export.yml -e "snclone_run_id=$BS_RUN" -e "snclone_property_script_source="; then
  bad "Concurrent stage unexpectedly succeeded while .snclone.lock was held"
elif grep -q "SA-SNCL-11" "$WORK/logs/fail_concurrent_lock.log"; then
  ok "Concurrent stage on same run_id refused with SA-SNCL-11 while .snclone.lock held"
else
  bad "Concurrent stage failed without SA-SNCL-11"
  tail -n 20 "$WORK/logs/fail_concurrent_lock.log"
fi
rm -f "$WORK/backup/$BS_RUN/.snclone.lock"

# 6c4. Gate2 E + C: Schema-only PROD dump refused at stage 08 (SA-SNCL-04) AND old restore marker deleted FIRST
SCHEMA_DUMP="$WORK/backup/$RUN_ID/prod_servicenow_prod.sql.gz"
podman exec -i -u mysql "$PROD_CTR" mariadb-dump --defaults-file=/etc/snclone/svc_aap.cnf --single-transaction --no-data --no-tablespaces servicenow_prod | gzip -c > "$SCHEMA_DUMP"
chmod 600 "$SCHEMA_DUMP"
python3 -c '
import hashlib, json, sys
run_dir, dump_path = sys.argv[1], sys.argv[2]
sha = hashlib.sha256(open(dump_path, "rb").read()).hexdigest()
mp = run_dir + "/stage_02_prod_dump.json"
d = json.load(open(mp))
d["sha256"] = sha
d["outputs"][d["dump_filename"]] = sha
json.dump(d, open(mp, "w"))
' "$WORK/backup/$RUN_ID" "$SCHEMA_DUMP"
if run_pb "fail_schema_only" servicenow_clone_restore_prod.yml -e "snclone_run_id=$RUN_ID" -e "awx_workflow_job_id=42" -e "awx_job_id=109"; then
  bad "Schema-only PROD dump unexpectedly passed stage 08 restore"
elif grep -q "SA-SNCL-04" "$WORK/logs/fail_schema_only.log" && [ ! -e "$WORK/backup/$RUN_ID/stage_08_restore_prod.json" ]; then
  ok "Schema-only PROD dump refused with SA-SNCL-04 and old stage_08_restore_prod.json marker deleted first"
else
  bad "Schema-only PROD dump did not fail with SA-SNCL-04 or left stale marker"
  tail -n 25 "$WORK/logs/fail_schema_only.log"
fi

# 6d. Stale / non-ok predecessor marker refused (Item 5)
python3 -c 'import json,sys; p=sys.argv[1]; json.dump({"run_id":sys.argv[2],"stage":"restore_prod","attempt":1,"status":"failed","outputs":{},"finished_at":"2026-12-03T19:00:00+01:00"}, open(p,"w"))' "$WORK/backup/$RUN_ID/stage_08_restore_prod.json" "$RUN_ID"
if run_pb "fail_stale_marker" servicenow_clone_reimport_dev.yml -e "snclone_run_id=$RUN_ID" -e "awx_workflow_job_id=42" -e "awx_job_id=111"; then
  bad "Stage 10 unexpectedly accepted non-ok predecessor marker"
elif grep -q "SA-SNCL-11" "$WORK/logs/fail_stale_marker.log"; then
  ok "Stale/non-ok predecessor marker refused with SA-SNCL-11"
else
  bad "Stale predecessor marker failed without SA-SNCL-11"
  tail -n 20 "$WORK/logs/fail_stale_marker.log"
fi

# 6e. Truncated PROD dump refused (SA-SNCL-04)
truncate -s 64 "$WORK/backup/$RUN_ID/prod_servicenow_prod.sql.gz"
if run_pb "fail_trunc" servicenow_clone_restore_prod.yml -e "snclone_run_id=$RUN_ID" -e "awx_workflow_job_id=42" -e "awx_job_id=109"; then
  bad "Truncated dump file unexpectedly passed stage 08"
elif grep -q "SA-SNCL-04" "$WORK/logs/fail_trunc.log"; then
  ok "Truncated PROD dump file failed stage 08 with SA-SNCL-04"
else
  bad "Truncated dump file failed without SA-SNCL-04"
  tail -n 20 "$WORK/logs/fail_trunc.log"
fi

# 6f. Missing keep table refused at preflight (SA-SNCL-07)
dev_root_q "DROP TABLE mid_server;"
if run_pb "fail_missing_tbl" servicenow_clone_preflight.yml -e "snclone_run_id=snclone-missing-tbl"; then
  bad "Missing keep table unexpectedly passed preflight"
elif grep -q "SA-SNCL-07" "$WORK/logs/fail_missing_tbl.log"; then
  ok "Missing keep table (mid_server) failed preflight with SA-SNCL-07"
else
  bad "Missing keep table failed without SA-SNCL-07"
  tail -n 20 "$WORK/logs/fail_missing_tbl.log"
fi

echo ""
echo "Summary: PASS=$PASS FAIL=$FAIL"
if [ "$FAIL" -ne 0 ]; then
  exit 1
fi
echo "ALL PASSED"
