#!/usr/bin/env bash
# The Active Directory health report's Ansible side (roles/ad_report) with the collectors' answers
# from tests/ad/fixtures: the PDC emulator reads the domain, a DC that cannot be reached is red and
# does not stop the job, the report is printed and emailed (fake mail relay), ad_report_fail makes a
# critical finding fail the job, and a healthy domain is green.
#   bash tests/ad/run_ad_test.sh            (ANSIBLE_PLAYBOOK=... to pick one)
set -u
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
ap="${ANSIBLE_PLAYBOOK:-ansible-playbook}"
py="$(command -v python3)"
work="$(mktemp -d)"
pid=""
cleanup() { [ -n "$pid" ] && kill "$pid" 2>/dev/null; rm -rf "$work"; }
trap cleanup EXIT
port="${SMTP_TEST_PORT:-18026}"
fails=0
cat > "$work/inv.yml" <<INV
all:
  hosts:
    localhost: {ansible_connection: local, ansible_python_interpreter: $py}
  children:
    dcs:
      hosts:
        dc02.corp.test: {fixture: dc_broken}
        dc01.corp.test: {fixture: dc_ok}
        dc03.corp.test: {fixture: unreachable}
      vars: {ansible_connection: local, ansible_python_interpreter: $py}
INV
mkdir -p "$work/mail"
"$py" "$repo/tests/email/fake_smtp.py" "$port" "$work/mail" --no-starttls 2>"$work/relay.err" &
pid=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null && break; sleep 0.1; done

# run NAME EXPECT(ok|fail) EXTRA_VARS_JSON [TEXT...]: the output (and the mail) must contain each TEXT
run() {
    local name="$1" want="$2" vars="$3"; shift 3
    (cd "$repo" && ANSIBLE_NOCOLOR=1 ANSIBLE_ROLES_PATH=roles ANSIBLE_FILTER_PLUGINS=plugins/filter ANSIBLE_LOCALHOST_WARNING=False \
        ANSIBLE_DEPRECATION_WARNINGS=False ANSIBLE_STDOUT_CALLBACK=default ANSIBLE_SHOW_CUSTOM_STATS=True \
        "$ap" -i "$work/inv.yml" "$here/report.yml" -e '{"fixture_domain": "domain_changes"}' -e "$vars" ${CHECK:+--check} ${LIMIT:+-l "$LIMIT"}) > "$work/out.txt" 2>&1
    local rc=$?
    if { [ "$want" = ok ] && [ $rc -ne 0 ]; } || { [ "$want" = fail ] && [ $rc -eq 0 ]; }; then
        echo "FAIL - $name: exit $rc (wanted $want)"; grep -E '"msg"|ERROR|FAILED' "$work/out.txt" | head -5 | cut -c1-300; fails=$((fails + 1)); return 1
    fi
    local t
    for t in "$@"; do
        grep -qF -- "$t" "$work/out.txt" "$work"/mail/*.eml 2>/dev/null || { echo "FAIL - $name: lacks: $t"; fails=$((fails + 1)); return 1; }
    done
    echo "ok   - $name"
}
mail='{"report_email_to": ["ad-team@example.mil"], "report_email_smtp_host": "localhost", "report_email_smtp_port": '"$port"', "report_email_from": "aap@example.mil", "report_email_security": "none"}'

run "the PDC emulator reads the domain, not the first DC (fails on unread dc03)" fail '{}' \
    'corp.test: read by dc01.corp.test'
run "a broken domain: red, the unreachable DC listed, fails on unread DC" fail '{}' \
    'Active Directory health' 'critical' 'UNREACHABLE' 'ntlm: the specified credentials were rejected' \
    'DC02  corp.test' '8453 (replication access was denied)' 'No email: report_email_to is not set'
LIMIT=dc01.corp.test,dc02.corp.test run "a broken domain with every DC read stays green (ad_report_fail: false)" ok '{}' \
    'Active Directory health' 'critical' 'DC02  corp.test' '8453 (replication access was denied)'
run "emailed, HTML and plain text (even when dc03 is unread)" fail "$mail" \
    '[AAP] Active Directory health: ' 'Content-Type: text/html' 'X-Envelope-To: ad-team@example.mil' \
    'emailed \"[AAP] Active Directory health:'
# 1.63.0: the replication matrix - on the website (atlas) DC x DC; the email has the late links, not the matrix; the
# workbook every link; the trend says it has no history outside AAP; the artifact ad_repl for the next runs
mkdir -p "$work/web"
run "the replication matrix: on the website; the late links in the email; every link in the workbook" fail \
    "$(echo "$mail" | sed 's/}$//'), \"report_web_dest\": \"$work/web\", \"report_email_xlsx\": true}" \
    'Replication links that need a look' 'link(s) between 3 DCs' 'DC01 (HQ)  DC02 (HQ)  Configuration  never' 'not run from AAP'
page="$(find "$work/web" -name latest.html | head -1)"
if [ -z "$page" ] || ! grep -q '<table class="rm rm-dc"' "$page" || ! grep -q 'data-tip="DC02 (' "$page"; then
    echo "FAIL - the matrix is not on the website's page ($page)"; fails=$((fails + 1))
else echo "ok   - the matrix on the website's page"; fi
if grep -l 'class="rm rm-' "$work"/mail/*.eml >/dev/null 2>&1; then echo "FAIL - the matrix is in the email"; fails=$((fails + 1)); fi
# 1.102.0: the artifact ad_repl keeps the matrix's points and, for the network map's AD layer, its "layer"
"$py" - "$work/out.txt" <<'PY' || fails=$((fails + 1))
import json, sys
run = [x for x in open(sys.argv[1]).read().splitlines() if x.startswith("\tRUN: ")]
a = (json.loads(run[-1][6:]) if run else {}).get("ad_repl") or {}
lay = a.get("layer") or {}
if not (a.get("sites") and lay.get("v") == 1 and lay.get("dcs") and isinstance(lay.get("pairs"), list) and lay.get("scale", {}).get("crit") == 24):
    print("FAIL - the artifact ad_repl has no layer for the network map: %s" % json.dumps(a)[:300]); sys.exit(1)
print("ok   - the artifact ad_repl: the matrix's points and the network map's layer (%d AD sites, %d pairs)" % (len(lay["dcs"]), len(lay["pairs"])))
PY
"$py" - "$work/mail" <<'PY' || fails=$((fails + 1))
import email, glob, io, sys, zipfile
m = email.message_from_binary_file(open(sorted(glob.glob(sys.argv[1] + "/*.eml"))[-1], "rb"))
att = [p for p in m.walk() if (p.get_filename() or "").endswith(".xlsx")]
names = zipfile.ZipFile(io.BytesIO(att[0].get_payload(decode=True))).read("xl/workbook.xml").decode()
for want in ('name="Replication links that need a l', 'name="Replication"', 'name="Replication by site"'):
    if want not in names:
        print("FAIL - the workbook has no sheet %s" % want); sys.exit(1)
print("ok   - the workbook: the late links, every link, each site by day")
PY
run "ad_repl_matrix: false - no matrix sections, Inbound replication as before" fail '{"ad_repl_matrix": false}' 'Inbound replication'
grep -q 'Replication links that need a look' "$work/out.txt" && { echo "FAIL - ad_repl_matrix: false still has the sections"; fails=$((fails + 1)); }
LIMIT=dc01.corp.test,dc02.corp.test run "ad_report_fail: a critical finding fails the job" fail '{"ad_report_fail": true}' \
    'ad_report_fail: false makes this a report only'
LIMIT=dc01.corp.test,dc02.corp.test run "a dry run (Check) shows the same report" ok '{}' 'Inbound replication'
LIMIT=dc01.corp.test,dc02.corp.test CHECK=1 run "  ...in check mode" ok '{}' 'Inbound replication'
LIMIT=dc01.corp.test run "a healthy domain is green, also with ad_report_fail" ok '{"ad_report_fail": true, "fixture_domain": "domain_ok"}' \
    'Active Directory health' 'all 1 domain controller healthy (corp.test)'
# 1.94.0: From SolarWinds - no credential: one line under Not read; SolarWinds itself (a fake over HTTPS, the
# "SolarWinds (read-only)" credential's variables): the section, the email's own table of the AD monitors not up, and the
# job's result never changed by it
run "From SolarWinds: no credential, one line under Not read" fail '{}' 'SolarWinds: not read - this job has no SolarWinds credential'
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$work/sw.key" -out "$work/sw.crt" -days 2 -subj /CN=127.0.0.1 >/dev/null 2>&1
swport="${SWIS_TEST_PORT:-18027}"
"$py" "$repo/tests/netmap/fake_swis.py" "$swport" "$here/swis_fixture.json" "$work/swis.log" "$work/sw.crt" "$work/sw.key" 2>"$work/swis.err" &
swpid=$!
for _ in $(seq 1 50); do (exec 3<>"/dev/tcp/127.0.0.1/$swport") 2>/dev/null && break; sleep 0.1; done
export SOLARWINDS_URL="https://127.0.0.1:$swport" SOLARWINDS_USERNAME=svc_swis_ro SOLARWINDS_PASSWORD='ro&"<test>9' SOLARWINDS_VERIFY=false
rm -f "$work"/mail/*.eml
run "From SolarWinds: read live, the section, the AD monitors not up in the email" fail "$mail" \
    'From SolarWinds (swis-live): 3 DC(s)' 'From SolarWinds' '2 of 9 down: AD Replication (repadmin), Netlogon service' \
    'From SolarWinds: AD monitors not up' 'Last success 7 h ago: 8524' 'not in SolarWinds'
grep -qF 'ro&"<test>9' "$work/out.txt" "$work"/mail/*.eml && { echo "FAIL - the SolarWinds password is in the output or the mail"; fails=$((fails + 1)); }
grep -q 'SECRET-COLUMN-ASKED' "$work/swis.log" && { echo "FAIL - a secret column was asked of SolarWinds"; fails=$((fails + 1)); }
# 1.101.0: the replication map - on the website (its piece: markup, data, script), How AD sites were matched in the email too
mkdir -p "$work/web2"; rm -f "$work"/mail/*.eml
run "the replication map on the website, How AD sites were matched in the email" fail \
    "$(echo "$mail" | sed 's/}$//'), \"report_web_dest\": \"$work/web2\", \"netmap_sites\": {\"DC*\": {\"lat\": 38.9, \"lon\": -77.0}}}" \
    'Replication map: ' 'How AD sites were matched'
page2="$(find "$work/web2" -name latest.html | head -1)"
if [ -z "$page2" ] || ! grep -q 'id="admap-data"' "$page2" || ! grep -q 'class="am"' "$page2" || grep -q '@@ADMAP@@' "$page2"; then
    echo "FAIL - the replication map is not on the website's page ($page2)"; fails=$((fails + 1))
else echo "ok   - the replication map on the website's page"; fi
grep -l 'admap-data' "$work"/mail/*.eml >/dev/null 2>&1 && { echo "FAIL - the replication map is in the email"; fails=$((fails + 1)); }
LIMIT=dc01.corp.test run "From SolarWinds never fails the job: a healthy domain stays green with ad_report_fail" ok \
    '{"ad_report_fail": true, "fixture_domain": "domain_ok"}' 'Active Directory health' 'all 1 domain controller healthy (corp.test)' \
    'From SolarWinds (swis-live): 2 DC(s)'          # dc01, and the DC AD lists that was not polled (1.101.2: its grey row)
LIMIT=dc01.corp.test,dc02.corp.test run "ad_solarwinds: false - not read, no line" ok '{"ad_solarwinds": false}' 'Inbound replication'
grep -q 'From SolarWinds (swis-live)\|SolarWinds: not read\|SolarWinds: down or warning' "$work/out.txt" && { echo "FAIL - ad_solarwinds: false still reads SolarWinds"; fails=$((fails + 1)); }
kill "$swpid" 2>/dev/null
unset SOLARWINDS_URL SOLARWINDS_USERNAME SOLARWINDS_PASSWORD SOLARWINDS_VERIFY
if [ "$fails" -gt 0 ]; then echo "$fails test(s) failed"; exit 1; fi
echo "all AD report tests passed"
