#!/usr/bin/env bash
# The Horizon 8 jobs (roles/horizon, playbooks/horizon_*.yml) against a fake Horizon REST API (hzmock.py): the API
# test (versions found newest first, a part this release lacks, a refused login, a forbidden path, the settings,
# one user), the health and capacity reports (and an email), the broken desktops check -> approval -> fix (what
# is held back and why, the list handed on, read again after the approval, a refusal, a dry run, the cap), user
# help (look, log off, reset, recover refused on full clones, the ways to name a user), disconnected sessions,
# and the image push plan -> approval -> push. An expired token is refreshed; pages are followed.
#   bash tests/horizon/run_horizon_test.sh            (ANSIBLE_PLAYBOOK=... to pick one)
set -u
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
ap="${ANSIBLE_PLAYBOOK:-ansible-playbook}"
py="$(command -v python3)"
work="$(mktemp -d)"
port="${HZ_TEST_PORT:-18443}"
smtp="${SMTP_TEST_PORT:-18027}"
pid=""
spid=""
fails=0
cleanup() { [ -n "$pid" ] && kill "$pid" 2>/dev/null; [ -n "$spid" ] && kill "$spid" 2>/dev/null; rm -rf "$work"; }
trap cleanup EXIT
cat > "$work/inv.yml" <<INV
all:
  hosts:
    localhost: {ansible_connection: local, ansible_python_interpreter: $py}
INV

# mock [VAR=value ...]: (re)start the fake Horizon with a fresh state and an empty action log
mock() {
    [ -n "$pid" ] && kill "$pid" 2>/dev/null && wait "$pid" 2>/dev/null
    : > "$work/log.jsonl"
    env HZMOCK_LOG="$work/log.jsonl" "$@" "$py" "$here/hzmock.py" "$port" &
    pid=$!
    for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null && break; sleep 0.1; done
}

# run NAME EXPECT(ok|fail) PLAYBOOK EXTRA_VARS_JSON [TEXT...]: the output (and the mail) must contain each TEXT;
# a TEXT starting with ! must NOT be there. HZ_ENV: more environment (e.g. HORIZON_PASSWORD=bad).
run() {
    local name="$1" want="$2" pb="$3" vars="$4"; shift 4
    : > "$work/log.jsonl"                 # the actions of this run only
    (cd "$repo" && env HORIZON_URL="http://127.0.0.1:$port" HORIZON_DOMAIN=CORP HORIZON_USERNAME=svc-horizon HORIZON_PASSWORD=goodpw \
        ANSIBLE_NOCOLOR=1 ANSIBLE_ROLES_PATH=roles ANSIBLE_FILTER_PLUGINS=plugins/filter ANSIBLE_LOCALHOST_WARNING=False \
        ANSIBLE_DEPRECATION_WARNINGS=False ANSIBLE_STDOUT_CALLBACK=default ANSIBLE_SHOW_CUSTOM_STATS=1 ${HZ_ENV:-} \
        "$ap" -i "$work/inv.yml" "playbooks/$pb" -e '{"horizon_protected_pools": ["IC-Prot*"], "awx_workflow_job_id": 71}' -e "$vars" ${CHECK:+--check}) > "$work/out.txt" 2>&1
    local rc=$?
    if { [ "$want" = ok ] && [ $rc -ne 0 ]; } || { [ "$want" = fail ] && [ $rc -eq 0 ]; }; then
        echo "FAIL - $name: exit $rc (wanted $want)"; grep -E '"msg"|ERROR|FAILED|fatal' "$work/out.txt" | head -8 | cut -c1-300; fails=$((fails + 1)); return 1
    fi
    local t
    for t in "$@"; do
        if [ "${t:0:1}" = "!" ]; then
            if grep -qF -- "${t:1}" "$work/out.txt" "$work/log.jsonl" "$work"/mail/*.eml 2>/dev/null; then
                echo "FAIL - $name: has: ${t:1}"; fails=$((fails + 1)); return 1
            fi
        elif ! grep -qF -- "$t" "$work/out.txt" "$work/log.jsonl" "$work"/mail/*.eml 2>/dev/null; then
            echo "FAIL - $name: lacks: $t"; grep -E '"msg"|fatal' "$work/out.txt" | head -5 | cut -c1-300
            grep -F -- "${t:0:12}" "$work/out.txt" | head -3 | sed 's/^/    near: /' | cut -c1-300; fails=$((fails + 1)); return 1
        fi
    done
    echo "ok   - $name"
}

# the job's set_stats (ANSIBLE_SHOW_CUSTOM_STATS), as AAP hands them to the next workflow node: KEY -> extra vars JSON
stats() {
    "$py" - "$work/out.txt" "$1" <<'PY'
import json, sys
text = open(sys.argv[1]).read()
i = text.rindex("RUN: ")
obj, _ = json.JSONDecoder().raw_decode(text[i + 5:].lstrip())
print(json.dumps({k: obj[k] for k in (sys.argv[2], sys.argv[2] + "_workflow") if k == sys.argv[2] or k in obj}))
PY
}
logged() { grep -c -- "$1" "$work/log.jsonl"; }

# ---- API test ------------------------------------------------------------------------------------
mock
run "API test: every path at the newest version the pod has (v2), one user found" ok horizon_api_test.yml '{"horizon_test_user": "jdoe"}' \
    'PASS 1 login: CORP\\svc-horizon at http://127.0.0.1:' 'PASS connection_servers: rest/monitor/v2/connection-servers - 2 record(s)' \
    'PASS machines: rest/inventory/v2/machines - 19 record(s)' 'PASS license: rest/config/v2/licenses' \
    'PASS audit_events: rest/external/v2/audit-events' 'PASS settings_general: rest/config/v2/settings/general' 'PASS cs_config: rest/config/v2/connection-servers' \
    'horizon_protected_pools: IC-Prot* matches IC-Protected' 'PASS 4 user: CORP\\jdoe (Jane Doe), S-1-5-21-1-2-3-1001' \
    'Session: desktop on w11-002 (pool IC-Win11), connected' 'Session: application on (an RDS host)' '"logout": true'
mock HZMOCK_NEWEST=4 HZMOCK_VERSIONS=machines=1,license=0
run "API test: newer releases (v4), an older path (v1), a part this release lacks" ok horizon_api_test.yml '{}' \
    'rest/monitor/v4/connection-servers' 'PASS machines: rest/inventory/v1/machines' \
    '----  license: not in this Horizon (HTTP 404 at every API version, v9 to v1)'
HZ_ENV="HORIZON_PASSWORD=bad" run "API test: a wrong password is said plainly" fail horizon_api_test.yml '{}' \
    'FAIL 1 login: Horizon refused the login of CORP\\svc-horizon (HTTP 401: Invalid user name, password or domain)'
HZ_ENV="HORIZON_URL=" run "no credential: what to attach" fail horizon_health_report.yml '{}' \
    'No Horizon connection: attach a credential of type \"Horizon API\"'
HZ_ENV="HORIZON_DOMAIN= HORIZON_USERNAME=CORP\\svc-horizon" run "API test: DOMAIN\\user in the user name, no domain field" ok horizon_api_test.yml '{}' \
    'PASS 1 login: CORP\\svc-horizon'
run "API test: settings that name no pool, a state and an action that do not exist, an ambiguous user" fail horizon_api_test.yml \
    '{"horizon_protected_pools": ["VIP-*"], "horizon_push_pools": ["IC-Nope"], "horizon_broken_states": ["AGENT_UNREACHABLE", "BROKN"],
      "horizon_fix_actions": {"ERROR": "reboot"}, "horizon_test_user": "sam"}' \
    'FAIL 3 settings' 'horizon_push_pools: IC-Nope matches no pool' 'horizon_protected_pools: VIP-* matches no pool' \
    'horizon_broken_states: BROKN is not a desktop state' 'horizon_fix_actions ERROR: reboot is not one of' \
    'FAIL 4 user: 2 users are sam (CORP\\sam, LAB\\sam): write it DOMAIN\\user'
mock HZMOCK_FORBID=sessions
run "API test: a path the account may not read" fail horizon_api_test.yml '{}' \
    'FAIL sessions: the account may not read rest/inventory/v2/sessions (HTTP 403)' '1 path(s) refused'

# ---- reports -------------------------------------------------------------------------------------
mock
run "health: a pool that stopped provisioning (red), the broken desktops (amber), the job green" ok horizon_health_report.yml '{}' \
    'Horizon health report: 1 critical, 1 warning' 'provisioning STOPPED: Insufficient disk space on datastore DS2' \
    '7 broken: 1 AGENT_ERROR_NEEDS_REBOOT, 3 AGENT_UNREACHABLE, 1 ALREADY_USED, 1 ERROR, 1 PROVISIONING_ERROR' \
    'Read from http://127.0.0.1:' 'connection_servers: rest/monitor/v2/connection-servers' '!emailed' '!NOT_IN_USE'
mock HZMOCK_BAD=1 HZMOCK_EXPIRE=1 HZMOCK_VERSIONS=license=0
run "health: an unhealthy pod, an expired token refreshed, horizon_health_fail" fail horizon_health_report.yml '{"horizon_health_fail": true}' \
    'status ERROR' 'service VMware Horizon Security Gateway Component is DOWN' 'its certificate expires in 4 days' \
    'replication with cs02: ERROR RPC server unavailable' 'status PROBLEM' 'from Connection Server cs02: CANNOT_LOGIN' \
    'status CONNECTION_ERROR' 'not in this Horizon (HTTP 404 at every API version, v9 to v1)' '"refresh": true' 'critical finding(s) (the report is above)' \
    'it serves its own self-signed certificate' '20 GB free of 1000 GB (2%)' 'DISCONNECTED (vCenter vcsa01.example.mil)' \
    'its last configuration backup was 80 hours ago'
mock HZMOCK_BAD=1 HZMOCK_NEWEST=4
run "health on Horizon 2512+ (monitor v4: connection_servers_v3, hosts_v3): the bad rows still reported" ok horizon_health_report.yml '{}' \
    'from Connection Server cs02: CANNOT_LOGIN' 'DISCONNECTED (vCenter vcsa01.example.mil)'
mock HZMOCK_EXPIRE=2
run "a token another Connection Server does not take, its refresh refused too: the job logs in again once" ok horizon_desktops_check.yml '{}' \
    'Horizon desktops: 7 broken, 4 to fix'
mock HZMOCK_FORBID=sessions
run "capacity: the sessions not readable - the report still comes, with the gap" ok horizon_capacity_report.yml '{}' 'Horizon capacity'
mkdir -p "$work/mail"
"$py" "$repo/tests/email/fake_smtp.py" "$smtp" "$work/mail" --no-starttls 2>"$work/relay.err" &
spid=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$smtp") 2>/dev/null && break; sleep 0.1; done
mock
run "capacity: a full pool (red), every pool, pages of 4 followed, emailed" ok horizon_capacity_report.yml \
    '{"horizon_page_size": 4, "report_email_to": ["vdi-team@example.mil"], "report_email_smtp_host": "localhost", "report_email_smtp_port": '"$smtp"',
      "report_email_from": "aap@example.mil", "report_email_security": "none"}' \
    'Horizon capacity: 1 pool(s) full or nearly' 'full: no desktop left for the next user' '24 desktops at most' \
    'IC-Win11      instant clone  10   10        2     2       5       1      3         20%' 'sessions on RDS hosts' 'X-Envelope-To: vdi-team@example.mil'
kill "$spid" 2>/dev/null; spid=""

# ---- broken desktops: check -> approval -> fix ----------------------------------------------------
mock
run "desktops check (report): what to fix, what is held back and why, green" ok horizon_desktops_check.yml '{}' \
    'Horizon desktops: 7 broken, 4 to fix' 'w11-008  IC-Win11  AGENT_ERROR_NEEDS_REBOOT  restart' 'w11-004  IC-Win11  AGENT_UNREACHABLE         recover' \
    "w11-006   IC-Win11      AGENT_UNREACHABLE  a user's session is on it (disconnected)" \
    'recover is for instant clones, and pool FC-Legacy is full clone: fix it by hand' 'pool IC-Protected is protected' '!NEEDS APPROVAL:'
run "desktops check (approval): the list handed on, the job fails on purpose" fail horizon_desktops_check.yml '{"horizon_desktops_mode": "approval"}' \
    'NEEDS APPROVAL: 4 broken desktop(s) to fix - w11-008 (AGENT_ERROR_NEEDS_REBOOT: restart), w11-004 (AGENT_UNREACHABLE: recover)' \
    '3 more held back for a person' '"horizon_desktops_fix": {'
fix="$(stats horizon_desktops_fix)"
CHECK=1 run "fix (dry run): what it would do, nothing sent" ok horizon_desktops_fix_approved.yml "$fix" \
    'w11-004: would recover (it was AGENT_UNREACHABLE) (a dry run)' 'w11-008: would restart' '!machines/action'
run "fix: exactly the approved desktops, one request per action" ok horizon_desktops_fix_approved.yml "$fix" \
    'Horizon desktops fixed: 4 of 4' 'w11-004: recover (it was AGENT_UNREACHABLE) requested - Horizon took it' \
    '"path": "inventory/machines/action/recover", "query": {}, "body": ["m-w04", "m-w05", "m-w07"]' \
    '"path": "inventory/machines/action/restart", "query": {}, "body": ["m-w08"]'
run "fix again: each desktop read again first - none broken now, nothing sent" ok horizon_desktops_fix_approved.yml "$fix" \
    'none - every approved desktop changed since the check' 'it is PROVISIONING now: it recovered by itself' '!machines/action'
run "fix on its own (no approved list): refused" fail horizon_desktops_fix_approved.yml '{}' 'Nothing to fix: no approved list (horizon_desktops_fix)'
mock HZMOCK_REFUSE=m-w04
run "fix: a desktop Horizon refuses fails the job, the others are done" fail horizon_desktops_fix_approved.yml "$fix" \
    'w11-004: REFUSED - recover refused (HTTP 400): the machine is busy' 'w11-005: recover (it was ALREADY_USED) requested' 'refused 1 action(s)'
mock
run "desktops check: horizon_fix_max, a desktop excluded, an action by state" ok horizon_desktops_check.yml \
    '{"horizon_fix_max": 2, "horizon_fix_exclude_machines": ["w11-00[5]"], "horizon_fix_actions": {"PROVISIONING_ERROR": "remove"}}' \
    'over horizon_fix_max (2 per run): the next run takes it' 'the desktop is excluded (horizon_fix_exclude_machines or site_exclude_hosts)' \
    'Horizon desktops: 7 broken, 2 to fix'
mock HZMOCK_GAPS=1
run "desktops check: stuck, a domain clone error, a ghost, five broken on one host, a timeout recovered" ok horizon_desktops_check.yml '{}' \
    'Horizon desktops: 15 broken, 5 to fix' 'w11-011' 'stuck customizing since' \
    'its clone error is a domain problem (The domain join failed' 'ERROR - not in vCenter' \
    '5 desktops on ESXi host esx07.example.mil are broken at once' 'Look at these first' \
    'w11-007  timeout  Customization operation timed out'
run "desktops check: a stuck state with an action" ok horizon_desktops_check.yml '{"horizon_fix_stuck_actions": {"CUSTOMIZING": "recover"}}' \
    'Horizon desktops: 15 broken, 6 to fix' 'w11-011  IC-Win11  CUSTOMIZING for 9 h'
run "desktops check (approval): the ghost goes to the approval as a remove" fail horizon_desktops_check.yml '{"horizon_desktops_mode": "approval"}' \
    'w11-013 (ERROR: remove)' 'w11-007 (PROVISIONING_ERROR: recover)' '!w11-012 ('
gfix="$(stats horizon_desktops_fix)"
run "fix: the ghost removed, the others recovered" ok horizon_desktops_fix_approved.yml "$gfix" \
    'Horizon desktops fixed: 5 of 5' '"method": "DELETE", "path": "inventory/machines"' '"m-g03"'
run "health: agents of two versions, a 169.254 address, one address twice, a desktop left on the older image" ok horizon_health_report.yml '{}' \
    'Horizon Agent of 2 versions: 8.12.0' '1 with a 169.254 address' 'the same IP address on two or more desktops: 192.0.2.50' \
    'not in use still on an older image after the push: w11-204'
mock
run "desktops check: approval list while AD answers" fail horizon_desktops_check.yml '{"horizon_desktops_mode": "approval"}' 'NEEDS APPROVAL: 4'
afix="$(stats horizon_desktops_fix)"
mock HZMOCK_AD_DOWN=1
run "desktops check: AD down - every recover waits, the restart goes on" ok horizon_desktops_check.yml '{}' \
    'Horizon desktops: 7 broken, 1 to fix' 'AD domain corp.example.mil from Connection Server cs02: CANNOT_BIND: a new clone could not join its domain'
run "fix: AD went down after the approval - only the restart" ok horizon_desktops_fix_approved.yml "$afix" \
    'Horizon desktops fixed: 1 of 1' 'CANNOT_BIND' '"path": "inventory/machines/action/restart"' '!machines/action/recover'
mock HZMOCK_AD_DOWN=1
run "desktops check: the AD gate off" ok horizon_desktops_check.yml '{"horizon_fix_ad_gate": false}' 'Horizon desktops: 7 broken, 4 to fix'
mock HZMOCK_NEWEST=4 HZMOCK_AD_DOWN=1
run "desktops check: AD down on Horizon 2512+ (monitor v4, connection_servers_v3) - every recover waits" ok horizon_desktops_check.yml '{}' \
    'Horizon desktops: 7 broken, 1 to fix' 'from Connection Server cs02: CANNOT_BIND'
mock HZMOCK_FORBID=ad_domains
run "desktops check: the AD status could not be read - the gate stays closed, the restart goes on (SA-HZ-04)" ok horizon_desktops_check.yml '{}' \
    'Horizon desktops: 7 broken, 1 to fix' 'SA-HZ-04'
run "fix: the AD status could not be read after the approval - only the restart" ok horizon_desktops_fix_approved.yml "$afix" \
    'Horizon desktops fixed: 1 of 1' 'SA-HZ-04' '"path": "inventory/machines/action/restart"' '!machines/action/recover'
mock
run "desktops check: rebuild on an assigned desktop of a dedicated full-clone pool is held" fail horizon_desktops_check.yml \
    '{"horizon_desktops_mode": "approval", "horizon_fix_actions": {"ERROR": "rebuild", "AGENT_ERROR_NEEDS_REBOOT": "restart"}}' \
    'NEEDS APPROVAL' 'it is assigned to a user in a dedicated pool' '!leg-001 ('
mock HZMOCK_GHOSTS=1
run "desktops check (approval): two desktops vCenter no longer has, in two pools" fail horizon_desktops_check.yml '{"horizon_desktops_mode": "approval"}' \
    'fin-009 (ERROR: remove)' 'leg-009 (ERROR: remove)'
kfix="$(stats horizon_desktops_fix)"
run "fix: one remove per pool; the instant clone deleted from disk, the full clone's VM left in vCenter (record only)" ok horizon_desktops_fix_approved.yml "$kfix" \
    '"method": "DELETE", "path": "inventory/machines", "query": {}, "body": {"machine_ids": ["m-k01"], "machine_delete_data": {"delete_from_disk": true' \
    '"method": "DELETE", "path": "inventory/machines", "query": {}, "body": {"machine_ids": ["m-k02"], "machine_delete_data": {"delete_from_disk": false' \
    '!vm_deleted_from_vcenter' '!archive_persistent_disk'

# ---- events and settings -------------------------------------------------------------------------
mock
run "events: failed logons by user, errors by type, admin changes, the last 24 h only" ok horizon_events_report.yml '{}' \
    'Horizon events, last 24 h: 7 failed logon(s), 3 error(s), 1 change(s)' '1 user(s) failed to log on 5 or more times: CORP\\jdoe' \
    'bad user password (6)' 'not entitled (1)' 'BROKER_DESKTOP_LAUNCH_FAILURE' 'CORP\\admin1' '!CORP\\old' '198.51.100.23'
run "events: a shorter window" ok horizon_events_report.yml '{"horizon_events_hours": 3}' 'Horizon events, last 3 h: 3 failed logon(s), 0 error(s), 0 change(s)'
run "settings: no baseline - every setting listed" ok horizon_settings_report.yml '{}' \
    'Horizon settings: no baseline set' 'general.client_idle_session_timeout_policy' 'connection_server.smart_card_support'
run "settings: against a baseline - drift on each server, a setting this Horizon lacks" fail horizon_settings_report.yml \
    '{"horizon_health_fail": true, "horizon_settings_baseline": {"general.client_idle_session_timeout_policy": "TIMEOUT_AFTER",
      "general.client_max_session_timeout_minutes": {"max": 720}, "connection_server.fips_mode_enabled": true,
      "connection_server.smart_card_support": "REQUIRED", "general.nope": 1}}' \
    'Horizon settings: 3 setting(s) differ from the baseline' 'DRIFT' "(not in Horizon's answer)" '3 setting(s) differ from the baseline (the report is above)'

# ---- user help -----------------------------------------------------------------------------------
mock
run "user help (look): sessions and desktops, nothing changed" ok horizon_user_help.yml '{"horizon_user": "jdoe"}' \
    'CORP\\jdoe (Jane Doe), S-1-5-21-1-2-3-1001: 3 session(s), 2 desktop(s)' \
    'Session: desktop on fin-001 (pool IC-Finance), connected' 'Session: application on (an RDS host) (pool farm RDS-Farm), disconnected since' \
    'Desktop: w11-002 (pool IC-Win11) is CONNECTED' '!inventory/sessions/action'
run "user help: log off all of a user's sessions (forced)" ok horizon_user_help.yml '{"horizon_user": "CORP\\asmith", "horizon_user_action": "logoff"}' \
    'disconnected session on w11-003: logoff requested - Horizon took it' \
    '"path": "inventory/sessions/action/logoff", "query": {"forced": "true"}, "body": ["s2", "s6"]'
run "user help: recover refused on full clones, by user@domain" ok horizon_user_help.yml '{"horizon_user": "eve@corp.example.mil", "horizon_user_action": "recover"}' \
    'leg-002: left alone - recover is for instant clones; pool FC-Legacy is not' 'Desktop: leg-001 (pool FC-Legacy) is ERROR, assigned to them - BROKEN' \
    '!machines/action'
run "user help: reset a user's desktops, by SID" ok horizon_user_help.yml '{"horizon_user": "S-1-5-21-1-2-3-1001", "horizon_user_action": "reset"}' \
    '"path": "inventory/machines/action/reset", "query": {}, "body": ["m-w02", "m-f01"]'
mock HZMOCK_NEWEST=10
run "user help: restart on Horizon 2512+ (machines v6+: the body is {machineIds})" ok horizon_user_help.yml \
    '{"horizon_user": "S-1-5-21-1-2-3-1001", "horizon_user_action": "restart"}' \
    '"path": "inventory/machines/action/restart", "query": {}, "body": {"machineIds": ["m-w02", "m-f01"]}'
mock HZMOCK_NEWEST=4
run "user help on Horizon 2512+ (AD users v4 take no filter): the v1 search, never the whole directory" ok horizon_user_help.yml \
    '{"horizon_user": "jdoe"}' 'CORP\\jdoe (Jane Doe)' '!ad_list_unbounded'
mock HZMOCK_NO_LOGIN_FILTER=1
run "user help: an API that searches by name only" ok horizon_user_help.yml '{"horizon_user": "bwayne"}' 'CORP\\bwayne (Bo Wayne)'
run "user help: a user Horizon does not know" fail horizon_user_help.yml '{"horizon_user": "nobody"}' \
    'Horizon knows no user nobody (the AD users it can see), and no session carries that name. Nothing was changed.'
run "user help: a wrong action" fail horizon_user_help.yml '{"horizon_user": "jdoe", "horizon_user_action": "reboot"}' \
    "horizon_user_action is 'reboot': look, logoff, disconnect, reset, restart or recover."

# ---- disconnected sessions -----------------------------------------------------------------------
mock
CHECK=1 run "session cleanup (dry run): the old ones, the held ones, nothing logged off" ok horizon_session_cleanup.yml '{}' \
    'Horizon disconnected sessions: 3 to log off' 'CORP\\jdoe    (an RDS host)  farm RDS-Farm' 'CORP\\asmith  w11-003' \
    'pool IC-Protected is excluded' 'when it was disconnected is not known' 'CORP\\asmith on w11-003: would log off (a dry run)' '!sessions/action'
run "session cleanup: logged off oldest first, users excluded by name" ok horizon_session_cleanup.yml '{"horizon_session_cleanup_exclude_users": ["asmith"]}' \
    'Horizon disconnected sessions: 1 to log off' 'the user is excluded (horizon_session_cleanup_exclude_users)' \
    '"path": "inventory/sessions/action/logoff", "query": {"forced": "true"}, "body": ["s8"]'
mock HZMOCK_RECONNECT=s8
run "session cleanup: a user who reconnects before the logoff is left alone" ok horizon_session_cleanup.yml '{"horizon_session_cleanup_exclude_users": ["asmith"]}' \
    'reconnected since the first look: left alone' '!"body": ["s8"]' '!ad_list_unbounded'
mock
CHECK=1 run "session cleanup (dry run): an application session on a protected farm is held" ok horizon_session_cleanup.yml \
    '{"horizon_protected_pools": ["IC-Prot*", "RDS-Farm"]}' 'farm RDS-Farm is protected' '!(an RDS host): would log off'
mock HZMOCK_NEWEST=4
CHECK=1 run "session cleanup on Horizon 2512+: the users' names read by ID at v1, never the whole directory" ok horizon_session_cleanup.yml '{}' \
    'Horizon disconnected sessions: 3 to log off' '!ad_list_unbounded'
mock
run "session cleanup: report only" ok horizon_session_cleanup.yml '{"horizon_session_cleanup_report_only": true, "horizon_session_max_disconnected_hours": 24}' \
    'Horizon disconnected sessions: 1 to log off' 'Nothing logged off: horizon_session_cleanup_report_only is true.' '!sessions/action'

# ---- sessions, logon times, messages ---------------------------------------------------------------
mock
run "sessions: an old client, a pending launch, a session on a broken desktop, long ones, PCoIP, users named" ok horizon_sessions_report.yml \
    '{"horizon_client_min_versions": {"WINDOWS": "8.10"}, "horizon_session_long_hours": 24}' \
    'Horizon sessions: 10 session(s), 2 to look at' 'Low - worth knowing' 'CORP\\bwayne  WINDOWS  8.9.0    8.10' 'CORP\\cclark  fin-003  IC-Finance' \
    'w11-006  IC-Win11  AGENT_UNREACHABLE  disconnected' 'Long sessions (2)' '1 session(s) on a protocol other than BLAST' \
    'Users with two or more desktop sessions (3)' 'WINDOWS 8.12.0'
run "sessions: no baseline - the versions in use, still green" ok horizon_sessions_report.yml '{"horizon_session_protocols": []}' \
    'No baseline: set horizon_client_min_versions' '!on a protocol other than'
run "logon times: per pool, the slowest phase, a slow pool red with horizon_health_fail" fail horizon_logon_report.yml '{"horizon_health_fail": true}' \
    'Horizon logon times: 1 pool(s) slow' 'IC-Finance  2       95      130   130      userGpo (56 s on average)' \
    'CORP\\bwayne  fin-002  IC-Finance' 'userProfile 70 s' '5 session(s) without timing' 'pool(s) with slow logons'
mock HZMOCK_LOGON_404=s4
run "logon times: one session without timing (404) does not blank the others" ok horizon_logon_report.yml '{}' \
    'CORP\\bwayne  fin-002  IC-Finance' 'Horizon refused the timing read of 1 session(s)'
mock
CHECK=1 run "message (dry run): who would get it, nothing sent" ok horizon_message_users.yml \
    '{"horizon_message": "Back at 17:00", "horizon_message_pools": ["IC-Fin*"]}' \
    'Horizon message: 4 of 4 session(s) (a dry run)' 'on fin-001: would message (a dry run)' '!"path": "inventory/sessions/action/send-message"'
run "message: to one user's sessions" ok horizon_message_users.yml '{"horizon_message": "Call the help desk", "horizon_message_users": ["CORP\\jdoe"], "horizon_message_type": "info"}' \
    '"path": "inventory/sessions/action/send-message"' '"message": "Call the help desk", "message_type": "INFO", "session_ids": ["s1", "s4", "s8"]'
run "message: nobody named" fail horizon_message_users.yml '{"horizon_message": "x"}' 'Nobody to message: set horizon_message_pools'

# ---- host maintenance: plan -> approval -> start, end ------------------------------------------------
mock
run "host maintenance plan: the free desktops into maintenance, the sessions messaged, the protected pool held" ok horizon_host_maintenance_plan.yml \
    '{"horizon_maint_host": "esx02"}' \
    'READY FOR APPROVAL: ESXi host esx02 - 2 desktop(s) into Horizon maintenance mode, 3 session(s) get the message' \
    'CORP\\jdoe    fin-001  IC-Finance' 'pool IC-Protected is protected' '"horizon_maint_plan": {'
mplan="$(stats horizon_maint_plan)"
run "host maintenance start: the message, then the desktops into maintenance" ok horizon_host_maintenance_start.yml "$mplan" \
    'Horizon host maintenance: esx02 - 2 desktop(s) into maintenance' '"path": "inventory/machines/action/enter-maintenance", "query": {}, "body": ["m-w05", "m-w08"]' \
    '"path": "inventory/sessions/action/send-message"'
mdone="$(stats horizon_maint_done)"
order="$(grep -nE 'action/enter-maintenance|action/send-message' "$work/log.jsonl" | cut -d: -f1 | tr '\n' ' ')"
case "$order" in [0-9]*" "[0-9]*" ") a="${order%% *}"; b="${order#* }"; b="${b%% *}"
    if [ "$(grep -n 'action/enter-maintenance' "$work/log.jsonl" | cut -d: -f1)" = "$a" ]; then echo "ok   - ... the desktops went into maintenance before the message"
    else echo "FAIL - the message went out before the desktops were in maintenance ($order)"; fails=$((fails + 1)); fi;;
    *) echo "FAIL - maintenance/message order: $order"; fails=$((fails + 1));; esac
case "$mdone" in *'"ids": ["m-w05", "m-w08"]'*) echo "ok   - ... the start job hands on the desktops it put in maintenance mode";;
    *) echo "FAIL - horizon_maint_done: $mdone"; fails=$((fails + 1));; esac
run "host maintenance end: the desktops the start job put in maintenance mode come back" ok horizon_host_maintenance_end.yml \
    "$("$py" -c 'import json,sys; d=json.loads(sys.argv[1]); d["horizon_maint_host"]="esx02.example.mil"; print(json.dumps(d))' "$mdone")" \
    'Horizon host maintenance end: esx02.example.mil - 2 desktop(s) back' '"path": "inventory/machines/action/exit-maintenance", "query": {}, "body": ["m-w05", "m-w08"]'
run "host maintenance plan: a host Horizon has no desktop on" fail horizon_host_maintenance_plan.yml '{"horizon_maint_host": "esx99"}' \
    'Horizon has no desktop on host esx99 (hosts it knows: esx01.example.mil' '!horizon_maint_plan": {'
run "host maintenance start on its own: refused" fail horizon_host_maintenance_start.yml '{}' 'Nothing to do: no approved plan (horizon_maint_plan)'
mock HZMOCK_REFUSE=m-w05,m-w08
run "host maintenance start: Horizon refuses every desktop - no message goes out (SA-HZ-07)" fail horizon_host_maintenance_start.yml "$mplan" \
    'SA-HZ-07' '!action/send-message' 'w11-005: REFUSED'
mdone="$(stats horizon_maint_done)"
case "$mdone" in *'"ids": []'*) echo "ok   - ... a refused desktop is not handed on as ours";;
    *) echo "FAIL - horizon_maint_done after refusals: $mdone"; fails=$((fails + 1));; esac
mock HZMOCK_REFUSE=s4
run "host maintenance start: a message Horizon refuses is a warning - the desktops still go in, the job green" ok horizon_host_maintenance_start.yml "$mplan" \
    'REFUSED - send-message refused' '"body": ["m-w05", "m-w08"]'
mdone="$(stats horizon_maint_done)"
case "$mdone" in *'"ids": ["m-w05", "m-w08"]'*) echo "ok   - ... both desktops handed on after a refused message";;
    *) echo "FAIL - horizon_maint_done after a refused message: $mdone"; fails=$((fails + 1));; esac
mock HZMOCK_REFUSE=m-w08
run "host maintenance start: one refused - the other is handed on, the workflow goes on to the end (Always)" fail horizon_host_maintenance_start.yml "$mplan" \
    'w11-008: REFUSED' '"path": "inventory/sessions/action/send-message"'
mdone="$(stats horizon_maint_done)"
case "$mdone" in *'"ids": ["m-w05"]'*) echo "ok   - ... only the desktop Horizon took is handed on";;
    *) echo "FAIL - horizon_maint_done after one refusal: $mdone"; fails=$((fails + 1));; esac
# a desktop an admin parked in maintenance mode (m-f04) stays there; the start's desktops come back wherever DRS moved them
mock HZMOCK_PARKED=m-f04 HZMOCK_DRS_TO=esx01.example.mil
run "host maintenance plan, a desktop parked in maintenance mode by an admin" ok horizon_host_maintenance_plan.yml '{"horizon_maint_host": "esx02"}' \
    'READY FOR APPROVAL: ESXi host esx02 - 2 desktop(s) into Horizon maintenance mode'
mplan="$(stats horizon_maint_plan)"
run "host maintenance start (DRS then moves its desktops to esx01)" ok horizon_host_maintenance_start.yml "$mplan" '"body": ["m-w05", "m-w08"]'
mdone="$(stats horizon_maint_done)"
run "host maintenance end on its own, without the start job's list: refused, nothing sent" fail horizon_host_maintenance_end.yml '{"horizon_maint_host": "esx02"}' \
    'Nothing is brought back: no list of the desktops the start job put in maintenance mode (horizon_maint_done) reached this job - run the end from the host maintenance workflow (after the start job), or put horizon_maint_end_all: true and horizon_maint_host in the Variables of this template for one run to bring back every desktop in maintenance mode on esx02, also any put there for another reason.' \
    '!exit-maintenance'
run "host maintenance end, the list of another host: refused" fail horizon_host_maintenance_end.yml \
    "$("$py" -c 'import json,sys; d=json.loads(sys.argv[1]); d["horizon_maint_host"]="esx03"; print(json.dumps(d))' "$mdone")" \
    'The list of the start job is for host esx02, not esx03' '!exit-maintenance'
run "host maintenance end: only the start job's desktops (moved to esx01), not the parked one" ok horizon_host_maintenance_end.yml "$mdone" \
    'Horizon host maintenance end: esx02 - 2 desktop(s) back' '"path": "inventory/machines/action/exit-maintenance", "query": {}, "body": ["m-w05", "m-w08"]' '!m-f04'
run "host maintenance end, horizon_maint_end_all: every desktop in maintenance mode on the host (as before)" ok horizon_host_maintenance_end.yml \
    '{"horizon_maint_host": "esx02", "horizon_maint_end_all": true}' '"path": "inventory/machines/action/exit-maintenance", "query": {}, "body": ["m-f04"]' \
    'horizon_maint_end_all: every desktop in maintenance mode on esx02 is brought back, whether the start job put it there or not.'

# ---- image push: plan -> approval -> push ---------------------------------------------------------
mock HZMOCK_VERSIONS=virtual_centers=5
run "push plan: two pools, the golden image and its snapshot found, handed on" ok horizon_image_push_plan.yml \
    '{"horizon_push_pools": "IC-Win11, IC-Finance", "horizon_push_base_vm": "W11-Gold", "horizon_push_snapshot": "v2026-11"}' \
    'READY FOR APPROVAL: Push W11-Gold / /v2026-10/v2026-11 to IC-Win11, IC-Finance, starting as soon as the approved push job runs' \
    'each desktop is replaced when its user logs off' '"horizon_push_plan": {' \
    "the snapshot's vGPU profile (grid_a40-2q) is not the pool's (none)" 'datastore DS2 has 500 GB free; the new image'"'"'s replica needs about 586 GB'
plan="$(stats horizon_push_plan)"
run "push (approved): scheduled on each pool, exactly the plan" ok horizon_image_push_approved.yml "$plan" \
    'Horizon image push: 2 of 2 approved pool(s) scheduled' 'IC-Win11: push the image requested - Horizon took it' \
    '"path": "inventory/desktop-pools/pool-ic1/action/schedule-push-image"' '"parent_vm_id": "bvm-1", "snapshot_id": "snap-2"' \
    '"logoff_policy": "WAIT_FOR_LOGOFF", "stop_on_first_error": true' \
    '{"push": "pool-ic1", "add_virtual_tpm": true}' '{"push": "pool-ic2", "add_virtual_tpm": false}'
run "push again: the pools have a push pending now - nothing scheduled" fail horizon_image_push_approved.yml "$plan" \
    'a push is already scheduled or running on it (pending image pending)' 'every pool of the plan changed since the approval'
mock
run "push plan: monitor v2 gives no datastore ID - the free space is said not checked" ok horizon_image_push_plan.yml \
    '{"horizon_push_pools": "IC-Win11", "horizon_push_base_vm": "W11-Gold", "horizon_push_snapshot": "v2026-11"}' \
    "the datastores' free space was not checked" '!has 500 GB free'
soon="$(date -u -d '+1 hour' '+%Y-%m-%d %H:%M')"; later="$(date -u -d '+2 hours' '+%s')"
run "push plan: a window in an hour" ok horizon_image_push_plan.yml \
    '{"horizon_push_pools": "IC-Win11", "horizon_push_base_vm": "W11-Gold", "horizon_push_snapshot": "v2026-11", "horizon_push_logoff_policy": "FORCE_LOGOFF",
      "horizon_push_start": "'"$soon"'"}' 'READY FOR APPROVAL'
wplan="$(stats horizon_push_plan)"
run "push approved after its window passed: nothing scheduled (SA-HZ-02)" fail horizon_image_push_approved.yml \
    "$("$py" -c 'import json,sys; d=json.loads(sys.argv[1]); d["horizon_now"]=int(sys.argv[2]); print(json.dumps(d))' "$wplan" "$later")" \
    'SA-HZ-02' '!schedule-push-image'
mock HZMOCK_NO_VTPM=pool-ic2
run "push plan: a pool whose vTPM setting Horizon did not give is refused (SA-HZ-03)" fail horizon_image_push_plan.yml \
    '{"horizon_push_pools": "IC-Win11, IC-Finance", "horizon_push_base_vm": "W11-Gold", "horizon_push_snapshot": "v2026-11"}' \
    'SA-HZ-03' 'IC-Finance' '!horizon_push_plan": {'
run "push on its own (no approved plan): refused" fail horizon_image_push_approved.yml '{}' 'Nothing to push: no approved plan (horizon_push_plan)'
mock
run "push plan: what stops it - not instant clones, a push pending, a protected pool, two snapshots named alike, a past start" fail \
    horizon_image_push_plan.yml \
    '{"horizon_push_pools": ["FC-Legacy", "IC-Lab", "IC-Protected", "IC-Win11"], "horizon_push_base_vm": "W11-Gold", "horizon_push_snapshot": "dup",
      "horizon_push_start": "2020-01-01 00:00"}' \
    'pool FC-Legacy is not instant clones (full clone)' 'pool IC-Lab already has a push scheduled or running' 'pool IC-Protected is protected' \
    '2 snapshots are named dup: give its path instead (/dup, /v2026-10/dup)' 'horizon_push_start 2020-01-01 00:00 UTC is in the past' \
    'Nothing was scheduled and nothing goes to the approval' '!horizon_push_plan": {'
run "push plan: a golden image VM that is not there" fail horizon_image_push_plan.yml \
    '{"horizon_push_pools": ["IC-Win11"], "horizon_push_base_vm": "W10-Gold", "horizon_push_snapshot": "x", "horizon_push_logoff_policy": "FORCE_LOGOFF"}' \
    'no golden image VM named W10-Gold (there are: Server-2022, W11-Gold, W11-Gold-Old)'
run "push plan: a golden image Horizon flags as incompatible stops it" fail horizon_image_push_plan.yml \
    '{"horizon_push_pools": ["IC-Win11"], "horizon_push_base_vm": "Server-2022", "horizon_push_snapshot": "x"}' \
    'Horizon will not push golden image VM Server-2022: UNSUPPORTED_OS'

echo
if [ "$fails" -eq 0 ]; then echo "All Horizon tests passed."; else echo "$fails Horizon test(s) FAILED."; fi
[ "$fails" -eq 0 ]
