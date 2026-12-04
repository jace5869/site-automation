#!/usr/bin/env bash
# The STIG drift report (roles/check_stig, playbooks/stig_drift_report.yml) on this box, as a plain user (no sudo),
# with a fake oscap that writes the results file tests/stig/make_results.py makes, and a stand-in Keycloak + STIG
# Manager (tests/stig/stigman_mock.py, read-only). In order: no oscap (not scanned); the first scan, no STIG Manager
# (nothing to compare: healthy, the scan kept on the host); a rule that passed fails now (new); STIG Manager with
# the asset: drift (CAT I critical), fixed but still Open, no review, the new fail that STIG Manager already has
# open is not new; the same fails on the next run: still drifted; the email; Check mode keeps nothing;
# check_stig_ignore_rules; a host whose first scan fails what STIG Manager has as Not a Finding (the scan and the
# checklist disagree: report only, or a finding with check_stig_disagree_severity); the asset in no collection, in two
# (several), the collection set; check_stig_stigman_asset; a wrong secret; only GET requests reached STIG Manager;
# keep 2. Then Evaluate-STIG (a fake Evaluate-STIG_Bash.sh writing the CKLB tests/stig/make_cklb.py makes): the
# first scan, its checklist kept; drift with what Evaluate-STIG found; after OpenSCAP's scans (not compared with them);
# not there; its own schema check rejecting its checklist (read anyway, or not); check_stig_evaluate_read;
# check_stig_scanner checked.
#   bash tests/stig/run_stig_test.sh        (ANSIBLE_PLAYBOOK=... to pick one; STIG_KEEP=FILE keeps the last output)
set -u
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
ap="${ANSIBLE_PLAYBOOK:-ansible-playbook}"
py="${STIG_TEST_PYTHON:-$(command -v python3)}"
work="$(mktemp -d)"
smtp_pid="" sm_pid=""
cleanup() { [ -n "${STIG_KEEP:-}" ] && cp "$work/out.txt" "$STIG_KEEP"; [ -n "$smtp_pid" ] && kill "$smtp_pid" 2>/dev/null; [ -n "$sm_pid" ] && kill "$sm_pid" 2>/dev/null; rm -rf "$work"; }
trap cleanup EXIT
fails=0
port_sm="${STIG_SM_PORT:-12581}" port_smtp="${STIG_SMTP_PORT:-12582}"
major=$(. /etc/os-release && echo "${VERSION_ID%%.*}")
mkdir -p "$work/bin" "$work/mail" "$work/content"
: > "$work/content/ssg-test-ds.xml"
echo '{}' > "$work/results.json"
cat > "$work/bin/oscap" <<EOF
#!/bin/bash
# oscap xccdf eval --profile P --results R [--report H] [--tailoring-file T] DS
res="" rep=""
while [ \$# -gt 0 ]; do case "\$1" in --results) res="\$2"; shift ;; --report) rep="\$2"; shift ;; esac; shift; done
"$py" "$here/make_results.py" "\$res" "\$(cat "$work/results.json")" || exit 1
[ -n "\$rep" ] && echo "<html><body>OSCAP report</body></html>" > "\$rep"
grep -q '"fail"' "$work/results.json" && exit 2 || exit 0
EOF
chmod +x "$work/bin/oscap"
"$py" "$repo/tests/email/fake_smtp.py" "$port_smtp" "$work/mail" >/dev/null 2>&1 & smtp_pid=$!
"$py" "$here/stigman_mock.py" "$port_sm" "$work/sm.json" "$work/sm.log" >/dev/null 2>&1 & sm_pid=$!
sleep 1
cat > "$work/settings.yml" <<EOF
check_stig_oscap: $work/bin/oscap
check_stig_datastream: $work/content/ssg-test-ds.xml
check_stig_dir: $work/kept
check_stig_stigman_benchmarks: {"$major": RHEL_9_STIG}
report_email_to: [ops@example.mil]
report_email_smtp_host: 127.0.0.1
report_email_smtp_port: $port_smtp
report_email_security: none
report_email_from: aap@example.mil
EOF
sm_on="{\"check_stig_stigman_api\": \"http://127.0.0.1:$port_sm/api\", \"check_stig_stigman_token_url\": \"http://127.0.0.1:$port_sm/token\", \"check_stig_stigman_client_id\": \"autostig\", \"check_stig_stigman_client_secret\": \"s3cret\"}"
sm_data() {  # sm_data ASSETS_JSON: two collections, the reviews of asset 11
    cat > "$work/sm.json" <<EOF
{"secret": "s3cret", "client": "autostig",
 "collections": [{"collectionId": "1", "name": "RHEL Servers"}, {"collectionId": "2", "name": "Lab"}],
 "assets": $1,
 "reviews": {"11": [
   {"ruleId": "SV-257985r1045000_rule", "ruleIds": ["SV-257985r1045000_rule", "SV-257985r1069364_rule"], "result": "pass", "status": {"label": "accepted"}, "ts": "2026-09-01T10:00:00Z",
    "rule": {"ruleId": "SV-257985r1045000_rule", "version": "RHEL-09-255045", "severity": "medium", "title": "RHEL 9 must not permit direct logons to the root account using remote access through SSH."}},
   {"ruleId": "SV-257821r1015077_rule", "ruleIds": ["SV-257821r1015077_rule"], "result": "pass", "status": {"label": "submitted"}, "ts": "2026-09-01T10:00:00Z",
    "rule": {"ruleId": "SV-257821r1015077_rule", "version": "RHEL-09-214020", "severity": "high", "title": "RHEL 9 must check the GPG signature of locally installed software packages."}},
   {"ruleId": "SV-257883r1044925_rule", "ruleIds": ["SV-257883r1044925_rule"], "result": "fail", "status": {"label": "saved"}, "ts": "2026-08-15T10:00:00Z",
    "rule": {"ruleId": "SV-257883r1044925_rule", "version": "RHEL-09-412035", "severity": "medium", "title": "RHEL 9 must automatically exit interactive sessions after 10 minutes."}},
   {"ruleId": "SV-257779r958390_rule", "ruleIds": ["SV-257779r958390_rule"], "result": "pass", "status": {"label": "rejected"}, "ts": "2026-08-15T10:00:00Z",
    "rule": {"ruleId": "SV-257779r958390_rule", "version": "RHEL-09-211020", "severity": "medium", "title": "The banner."}},
   {"ruleId": "SV-258176r1045388_rule", "ruleIds": ["SV-258176r1045388_rule"], "result": "fail", "status": {"label": "accepted"}, "ts": "2026-08-15T10:00:00Z",
    "rule": {"ruleId": "SV-258176r1045388_rule", "version": "RHEL-09-654225", "severity": "medium", "title": "RHEL 9 must audit all uses of privileged commands."}},
   {"ruleId": "SV-258999r1000001_rule", "ruleIds": ["SV-258999r1000001_rule"], "result": "pass", "status": {"label": "accepted"}, "ts": "2026-08-15T10:00:00Z",
    "rule": {"ruleId": "SV-258999r1000001_rule", "version": "RHEL-09-999990", "severity": "medium", "title": "A manual check: a document, never scanned."}}]},
 "rules": {"RHEL_9_STIG": [
   {"ruleId": "SV-257985r1069364_rule", "groupId": "V-257985", "version": "RHEL-09-255045", "severity": "medium", "title": "RHEL 9 must not permit direct logons to the root account using remote access through SSH.",
    "check": "Verify RHEL 9 does not allow a root login over SSH:\\n\\n\$ sudo grep -ir PermitRootLogin /etc/ssh/sshd_config\\n\\nPermitRootLogin no\\n\\nIf it is not no, this is a finding.",
    "fix": "Set the following line in /etc/ssh/sshd_config:\\n\\nPermitRootLogin no"},
   {"ruleId": "SV-257821r1015077_rule", "groupId": "V-257821", "version": "RHEL-09-214020", "severity": "high", "title": "RHEL 9 must check the GPG signature of locally installed software packages.",
    "check": "Verify:\\n\\n\$ grep localpkg_gpgcheck /etc/dnf/dnf.conf\\n\\nlocalpkg_gpgcheck=1", "fix": ""}]}}
EOF
}
web01='{"assetId": "11", "name": "localhost", "fqdn": "", "stigs": [{"benchmarkId": "RHEL_9_STIG", "revisionStr": "V2R7"}]}'
sm_data "{\"1\": [$web01], \"2\": []}"

run() {  # run NAME EXPECT(ok|fail) [args...] -- TEXT...  (a TEXT starting with ! must not be there)
    local tname="$1" want="$2"; shift 2
    local args=() texts=() seen=0
    for a in "$@"; do if [ "$a" = "--" ]; then seen=1; elif [ $seen -eq 0 ]; then args+=("$a"); else texts+=("$a"); fi; done
    (cd "$repo" && env ${st_lib:+ANSIBLE_LIBRARY="$st_lib"} ANSIBLE_STDOUT_CALLBACK=default ANSIBLE_NOCOLOR=1 ANSIBLE_LOCALHOST_WARNING=False ANSIBLE_DEPRECATION_WARNINGS=False \
        "$ap" -i localhost, -c local playbooks/stig_drift_report.yml -e ansible_become=false -e "ansible_python_interpreter=$py" \
        -e "@$work/settings.yml" -e '{"awx_job_id": 4713}' "${args[@]}") > "$work/out.txt" 2>&1
    local rc=$?
    if { [ "$want" = ok ] && [ $rc -ne 0 ]; } || { [ "$want" = fail ] && [ $rc -eq 0 ]; }; then
        echo "FAIL - $tname: exit $rc (wanted $want)"; tail -40 "$work/out.txt"; fails=$((fails + 1)); return
    fi
    local miss=0
    for x in "${texts[@]}"; do
        if [ "${x:0:1}" = "!" ]; then grep -qF -- "${x:1}" "$work/out.txt" && { echo "FAIL - $tname: found '${x:1}'"; miss=1; }
        else grep -qF -- "$x" "$work/out.txt" || { echo "FAIL - $tname: missing '$x'"; miss=1; }; fi
    done
    if [ $miss -eq 0 ]; then echo "ok   - $tname"; else grep -n "finding(s)\|\[WARNING\]\|\[CRITICAL\]\|DRIFT\|NEW \|STIG Manager\|fatal\|ERROR" "$work/out.txt" | cut -c1-300 | head -30; fails=$((fails + 1)); fi
}
kept() { ls "$work/kept"/*_summary.json 2>/dev/null | wc -l; }

run "no oscap: not scanned, a warning" fail -e "check_stig_oscap=$work/bin/none" -- \
    "[WARNING] stig: the STIG scan did not run: oscap is not installed (the package openscap-scanner" "NOT SCANNED" "!Traceback"

run "the first scan, no STIG Manager: nothing to compare, healthy, kept on the host" ok -- \
    "HEALTHY. Checks run: stig" "DISA STIG for Red Hat Enterprise Linux 9 V2R9 - 9 pass, 0 fail; drifted 0, new 0" "STIG Manager: not used" \
    "report on the host: $work/kept/" "!is undefined"
if [ "$(kept)" -eq 1 ] && [ -s "$work/kept/latest-summary.json" ] && [ -s "$work/kept/latest-report.html" ] && ls "$work/kept"/*_results.xml.gz >/dev/null 2>&1 \
   && [ "$(stat -c %a "$work/kept")" = 700 ] && [ "$(stat -c %a "$work/kept/latest-summary.json")" = 600 ]; then echo "ok   - kept on the host: summary, report, results; the folder and files root-only"
else echo "FAIL - what was kept"; ls -la "$work/kept"; fails=$((fails + 1)); fi
sleep 1

echo '{"accounts_tmout": "fail", "audit_rules_privileged_commands_su": "fail"}' > "$work/results.json"
run "a rule that passed fails now: new (CAT II: warning); two SCAP rules of one STIG rule count once" fail -- \
    "[WARNING] stig: 2 STIG rules passed in an earlier scan (last 20" "V-257883 CAT II" "V-258176 CAT II" \
    "7 pass, 2 fail" "NEW   V-258176 (RHEL-09-654225)" "!CRITICAL"
sleep 1

rm -f "$work/mail"/*
echo '{"accounts_tmout": "fail", "audit_rules_privileged_commands_su": "fail", "ensure_gpgcheck_local_packages": "fail", "sshd_disable_root_login": "fail", "banner_etc_issue": "fail", "package_telnet-server_removed": "fail"}' > "$work/results.json"
run "STIG Manager: drift (CAT I critical), the rejected review does not count, Open + now fail is not drift" fail -e "$sm_on" -- \
    "[CRITICAL] stig: 2 STIG rules STIG Manager has as Not a Finding or Not Applicable fail now: V-257821 CAT I, V-257985 CAT II" \
    "DRIFT V-257821 (RHEL-09-214020) CAT I" "STIG Manager: RHEL Servers / localhost" \
    "[CRITICAL] stig: 2 STIG rules passed in an earlier scan" "V-257835 CAT I, V-257779 CAT II" \
    "!DRIFT V-257779" "!DRIFT V-257883" "!DRIFT V-258176" "disagree 0, by hand 1, left out 0"
decoded() {
    "$py" - "$1" > "$work/mail.txt" <<'PY'
import email, sys
m = email.message_from_binary_file(open(sys.argv[1], "rb"))
print("Subject: " + str(m["Subject"]))
for p in m.walk():
    if p.get_content_type() in ("text/plain", "text/html"):
        print(p.get_payload(decode=True).decode("utf-8", "replace"))
PY
}
if [ "$(ls "$work/mail" | wc -l)" -ge 1 ]; then
    decoded "$(ls "$work/mail"/* | head -1)"; m="$work/mail.txt"
    if grep -q "1. Drifted - the host fails what STIG Manager has as Not a Finding" "$m" && grep -q "Every host - the scan, STIG Manager, the counts" "$m" \
       && grep -q "Fails STIG Manager has no review for" "$m" && grep -q "RHEL Servers / localhost (V2R7)" "$m" && grep -q "Subject: .*STIG drift: [0-9]* critical" "$m" \
       && grep -q "Not a Finding (submitted)" "$m" && grep -q "Last passed" "$m" && grep -q "Start here" "$m" \
       && grep -q "sudo oscap xccdf eval --profile xccdf_org.ssgproject.content_profile_stig --rule xccdf_org.ssgproject.content_rule_ensure_gpgcheck_local_packages" "$m"
    then echo "ok   - the email: Start here with the command to check the rule again, drifted (last passed), every host (collection / asset, revision), no review"
    else echo "FAIL - the email's content"; grep -i "subject\|drift\|every host\|start here\|oscap" "$m" | head -8; fails=$((fails + 1)); fi
else echo "FAIL - no email arrived"; fails=$((fails + 1)); fi
sleep 1

# 1.73.0: each listed rule's check and fix text, from STIG Manager (one read of RHEL_9_STIG V2R7's rules): the email has each
# rule once with its command alone and no button; the website's rows open to them, Copy copies the command only
rm -f "$work/mail"/*; mkdir -p "$work/web"
n0=$(grep -c 'stigs/RHEL_9_STIG/revisions/V2R7/rules' "$work/sm.log")
run "check and fix text: read once per STIG revision, on the report" fail -e "$sm_on" -e "report_web_dest=$work/web" -- \
    "Check and fix text: 2 rules have them on the report (2 of the 4 asked read from STIG Manager)."
decoded "$(ls "$work/mail"/* | head -1)"; m="$work/mail.txt"; page="$(command grep -rl 'Copy check' "$work/web" --include='*.html' | head -1)"
if grep -q "Check text and fix text (2 rules)" "$m" && grep -q "sudo grep -ir PermitRootLogin /etc/ssh/sshd_config</div>" "$m" \
   && grep -q "No command in this text" "$m" && ! grep -q 'class="copy"' "$m" && grep -q "  Command: sudo grep -ir PermitRootLogin" "$m" \
   && [ "$(grep -c 'stigs/RHEL_9_STIG/revisions/V2R7/rules' "$work/sm.log")" -eq $((n0 + 1)) ]
then echo "ok   - the email: each rule's texts once, its command alone, no button; one read of the revision's rules"
else echo "FAIL - the email's check and fix text"; grep -n "Check text\|Command\|No command" "$m" | head; grep -c "revisions/V2R7/rules" "$work/sm.log"; fails=$((fails + 1)); fi
# 1.100.0: a rule's texts are built when its row opens (a defer-detail block): the page unpacked as site-report.js does
# 1.139.0: report by server - the DISA fix text (no command) is the server's "What to do" line, no Copy, no "No command" note
[ -n "$page" ] && "$py" "$repo/tests/email/unpack_deferred.py" "$page" > "$work/unpacked.html"
if [ -n "$page" ] && grep -q 'class="defer-detail"' "$page" && ! grep -q 'class="defer-' "$work/unpacked.html" \
   && grep -q 'data-copy="sudo grep -ir PermitRootLogin /etc/ssh/sshd_config">Copy check</button>' "$work/unpacked.html" \
   && grep -q '<p class="srv-fix"><b>What to do:</b> Set the following line in /etc/ssh/sshd_config' "$work/unpacked.html" \
   && ! grep -q '<p class="rtn">' "$work/unpacked.html" && grep -q 'class="xb"' "$page" \
   && ! grep -q "Copies the whole text" "$work/unpacked.html"
then echo "ok   - the website: a rule's row opens to its texts, Copy copies the command only; the fix text as What to do, no button"
else echo "FAIL - the website's check and fix text"; find "$work/web" -type f | head; f=$(find "$work/web" -name "*.html" ! -name index.html | head -1); [ -n "$f" ] && command grep -o "class=\"xb\"\|rtx\|data-copy=\"[^\"]*\"\|rule_texts\|Check text" "$f" | sort | uniq -c | head; fails=$((fails + 1)); fi
run "check_stig_rule_texts: false - none read, none shown" fail -e "$sm_on" -e check_stig_rule_texts=false -- "!Check and fix text:"
[ "$(grep -c 'revisions/V2R7/rules' "$work/sm.log")" -eq $((n0 + 1)) ] && echo "ok   - check_stig_rule_texts false: STIG Manager not asked" \
    || { echo "FAIL - texts read with check_stig_rule_texts false"; fails=$((fails + 1)); }
sleep 1

run "the same fails on the next run: still drifted (they passed in an earlier scan), still a finding" fail -e "$sm_on" -- \
    "[CRITICAL] stig: 2 STIG rules STIG Manager has as Not a Finding or Not Applicable fail now: V-257821 CAT I, V-257985 CAT II" \
    "DRIFT V-257821 (RHEL-09-214020) CAT I" "!DISAGREE"
sleep 1
run "check_stig_ignore_rules: a rule left out is never a finding, it is counted" fail -e "$sm_on" -e '{"check_stig_ignore_rules": ["V-257821", "RHEL-09-215040"]}' -- \
    "[WARNING] stig: 1 STIG rule STIG Manager has as Not a Finding or Not Applicable fails now: V-257985 CAT II" "left out 2" "!DRIFT V-257821" "!CRITICAL"
run "check_stig_disagree_severity must be none, low, warning or critical" fail -e check_stig_disagree_severity=high -- \
    "check_stig_disagree_severity must be none, low, warning or critical (it is high)"
sleep 1

echo '{"audit_rules_privileged_commands_su": "fail"}' > "$work/results.json"
rm -f "$work/mail"/*
run "fixed on the host, still Open in STIG Manager: report only" ok -e "$sm_on" -- "HEALTHY" "fixed but open 1"
decoded "$(ls "$work/mail"/* | head -1)"
grep -q "4. Fixed on the host, still Open in STIG Manager" "$work/mail.txt" && grep -q "Open (saved, 2026-08-15)" "$work/mail.txt" \
    && echo "ok   - the email: fixed, still Open, with the review's status and date" || { echo "FAIL - the fixed-open table"; fails=$((fails + 1)); }

n=$(kept)
echo '{"sshd_disable_root_login": "fail"}' > "$work/results.json"
run "Check mode: scanned and compared, nothing kept" fail --check -e "$sm_on" -- "[WARNING] stig: 1 STIG rule STIG Manager has as Not a Finding or Not Applicable fails now: V-257985 CAT II" "(not kept: dry run)"
[ "$(kept)" -eq "$n" ] && echo "ok   - Check mode kept nothing on the host" || { echo "FAIL - Check mode kept a scan"; fails=$((fails + 1)); }

echo '{"sshd_disable_root_login": "fail", "ensure_gpgcheck_local_packages": "fail"}' > "$work/results.json"
rm -f "$work/mail"/*
run "a host's first scan fails what STIG Manager has as Not a Finding: the scan and the checklist disagree - report only" ok \
    -e "$sm_on" -e check_stig_dir="$work/kept2" -- "HEALTHY" "drifted 0, new 0" "disagree 2, by hand 1, left out 0" \
    "DISAGREE V-257821 (RHEL-09-214020) CAT I" "the scan's check: ensure_gpgcheck_local_packages" "!DRIFT"
decoded "$(ls "$work/mail"/* | head -1)"
grep -q "3. The scan and the checklist disagree - look at each once" "$work/mail.txt" && grep -q "check_stig_disagree_severity: warning makes them findings" "$work/mail.txt" \
    && grep -q "No drift - but the scan and the checklist disagree" "$work/mail.txt" && ! grep -q "Every host scanned passes" "$work/mail.txt" \
    && echo "ok   - the email: the scan and the checklist disagree, report only; the No drift card says so, not that every host passes" \
    || { echo "FAIL - the disagree table or the No drift card"; fails=$((fails + 1)); }
sleep 1
run "the next scan fails them again: still disagree (they never passed here); check_stig_disagree_severity: warning - a finding" fail \
    -e "$sm_on" -e check_stig_dir="$work/kept2" -e check_stig_disagree_severity=warning -- \
    "[WARNING] stig: 2 STIG rules STIG Manager has as Not a Finding or Not Applicable have failed in every scan of this host: V-257821 CAT I, V-257985 CAT II" \
    "disagree 2" "!DRIFT" "!CRITICAL"

echo '{}' > "$work/results.json"
sm_data '{"1": [], "2": []}'
run "the asset is in no collection: a warning, not compared" fail -e "$sm_on" -- \
    "[WARNING] stig: not compared with STIG Manager: no asset named localhost with RHEL_9_STIG in any collection the client can read (2)"
run "check_stig_stigman_missing_severity: none - listed only" ok -e "$sm_on" -e check_stig_stigman_missing_severity=none -- "HEALTHY" "no asset named localhost"
lab='{"assetId": "21", "name": "LOCALHOST.example.mil", "fqdn": "", "stigs": [{"benchmarkId": "RHEL_9_STIG", "revisionStr": "V2R9"}]}'
sm_data "{\"1\": [], \"2\": [$lab]}"
run "the asset by its short name (localhost = LOCALHOST.example.mil), in any collection" ok -e "$sm_on" -- "STIG Manager: Lab / LOCALHOST.example.mil (V2R9)"
sm_data "{\"1\": [$web01], \"2\": [$lab]}"
run "an exact name wins over a short one" ok -e "$sm_on" -- "STIG Manager: RHEL Servers / localhost"
lab2='{"assetId": "21", "name": "localhost", "fqdn": "", "stigs": [{"benchmarkId": "RHEL_9_STIG", "revisionStr": "V2R9"}]}'
sm_data "{\"1\": [$web01], \"2\": [$lab2]}"
run "the same name in two collections: several, not compared" fail -e "$sm_on" -- \
    "2 assets match: localhost in RHEL Servers, localhost in Lab - set check_stig_stigman_collection"
# 1.79.7: check_stig_stigman_collections_exclude leaves a copy's collection out of the search (Lab* here)
run "a collection in check_stig_stigman_collections_exclude: left out, the other one compared" ok -e "$sm_on" \
    -e '{"check_stig_stigman_collections_exclude": ["lab*"]}' -- "STIG Manager: RHEL Servers / localhost"
run "the collection set: found there" ok -e "$sm_on" -e '{"check_stig_stigman_collection": "Lab"}' -- "STIG Manager: Lab / localhost"
run "a collection that is not there" fail -e "$sm_on" -e '{"check_stig_stigman_collection": "Nope"}' -- "the collection Nope is not there, or the client has no grant in it"
sm_data "{\"1\": [$web01], \"2\": [$lab]}"
run "check_stig_stigman_asset: the asset's own name" ok -e "$sm_on" -e '{"check_stig_stigman_asset": "localhost.example.mil"}' -- "Lab / LOCALHOST.example.mil"
run "a wrong secret: said once, every host not compared" fail -e "$sm_on" -e check_stig_stigman_client_secret=nope -- \
    "STIG Manager: no token for the client autostig: HTTP 401" "!s3cret"
if grep -qvE '^(GET /api/|POST /token$)' "$work/sm.log"; then echo "FAIL - a request that is not a read reached STIG Manager"; grep -vE '^(GET /api/|POST /token$)' "$work/sm.log" | head -3; fails=$((fails + 1))
else echo "ok   - only GET requests reached STIG Manager ($(grep -c '^GET' "$work/sm.log") of them) and the token POSTs"; fi

run "keep 2: the oldest scans go" ok -e check_stig_keep=2 -- "HEALTHY"
[ "$(kept)" -eq 2 ] && [ "$(ls "$work/kept"/*_report.html | wc -l)" -eq 2 ] && echo "ok   - 2 scans kept" || { echo "FAIL - keep 2: $(kept) kept"; fails=$((fails + 1)); }

# ---- Evaluate-STIG (check_stig_scanner: evaluate_stig) ----
mkdir -p "$work/es" "$work/esout/WEB01/Checklist"
echo '{}' > "$work/es_results.json"
cat > "$work/es/Evaluate-STIG_Bash.sh" <<EOF
#!/bin/bash
# Evaluate-STIG_Bash.sh --Output CKLB --OutputPath DIR [--SelectSTIG S] [--AFPath DIR] ...: DIR/HOST/Checklist/HOST_RHEL9.cklb
out=""; af=""; echo "\$*" > "$work/es_args.txt"
while [ \$# -gt 0 ]; do case "\$1" in --OutputPath) out="\$2"; shift ;; --AFPath) af="\$2"; shift ;; esac; shift; done
[ -n "\$af" ] && { ls "\$af" > "$work/es_af.txt"; stat -c %a "\$af" >> "$work/es_af.txt"; }
mkdir -p "\$out/WEB01/Checklist" && "$py" "$here/make_cklb.py" "\$out/WEB01/Checklist/WEB01_RHEL9_V2R10.cklb" "\$(cat "$work/es_results.json")" V2R10
echo "Done"
EOF
es_on="{\"check_stig_scanner\": \"evaluate_stig\", \"check_stig_evaluate\": \"$work/es\", \"check_stig_evaluate_select\": {\"$major\": \"RHEL9\"}}"
run "Evaluate-STIG, the first scan: its RHEL 9 checklist read (the Firefox one left), kept on the host" ok -e "$es_on" -e check_stig_dir="$work/kept3" -- \
    "HEALTHY" "Red Hat Enterprise Linux 9 V2R10 - 8 pass, 0 fail; drifted 0, new 0" "!Traceback"
if ls "$work/kept3"/*_results.cklb.gz >/dev/null 2>&1 && grep -q -- "--Output CKLB --OutputPath .* --SelectSTIG RHEL9" "$work/es_args.txt"; then
    echo "ok   - Evaluate-STIG ran with --Output CKLB, its own output folder and --SelectSTIG; its checklist kept on the host"
else echo "FAIL - Evaluate-STIG's arguments or its checklist kept"; cat "$work/es_args.txt"; ls "$work/kept3"; fails=$((fails + 1)); fi
sleep 1
echo '{"SV-257821": "open"}' > "$work/es_results.json"
rm -f "$work/mail"/*
run "Evaluate-STIG: drift (CAT I critical), what it found in Start here" fail -e "$es_on" -e "$sm_on" -e check_stig_dir="$work/kept3" -- \
    "[CRITICAL] stig: 1 STIG rule STIG Manager has as Not a Finding or Not Applicable fails now: V-257821 CAT I" "DRIFT V-257821 (RHEL-09-214020) CAT I"
decoded "$(ls "$work/mail"/* | head -1)"
grep -q "What Evaluate-STIG found:" "$work/mail.txt" && grep -q "SV-257821 is not set as required" "$work/mail.txt" && grep -q "V2R10 (Evaluate-STIG)" "$work/mail.txt" \
    && grep -q "_results.cklb.gz" "$work/mail.txt" && grep -q "What Evaluate-STIG found - in full" "$work/mail.txt" && ! grep -q "ResultHash" "$work/mail.txt" \
    && echo "ok   - the email: Start here with what Evaluate-STIG found (its header left out), in full below the tables, the scan's column says Evaluate-STIG, its checklist on the host" || { echo "FAIL - the Evaluate-STIG email"; fails=$((fails + 1)); }
sleep 1
echo '{"SV-257985": "open"}' > "$work/es_results.json"
rm -f "$work/mail"/*
run "Evaluate-STIG after OpenSCAP's scans: not compared with them - the Not a Finding it fails is disagree, not drift" ok -e "$es_on" -e "$sm_on" -- \
    "HEALTHY" "disagree 1" "!DRIFT" "!NEW " "- STIG Manager: Not a Finding; Evaluate-STIG found: Found: SV-257985 is not set as required."
decoded "$(ls "$work/mail"/* | head -1)"
grep -q "first scan with it, after OpenSCAP" "$work/mail.txt" && echo "ok   - the email says the scanner changed" || { echo "FAIL - scanner changed not said"; fails=$((fails + 1)); }
run "Evaluate-STIG not there: not scanned, a warning" fail -e "$es_on" -e check_stig_evaluate="$work/nope" -e check_stig_dir="$work/kept3" -- \
    "[WARNING] stig: the STIG scan did not run: Evaluate-STIG is not at $work/nope: no Evaluate-STIG_Bash.sh or Evaluate-STIG.ps1 there"
# ---- answer files (check_stig_evaluate_answers, 0.55.0): copied down for the run, Evaluate-STIG given them, removed after ----
# 1.77.1: a real answer file - its STIG, rules and keys read for the report (never its comments)
afx() {  # afx FILE V-ID STATUS [V-ID STATUS ...]: an answer file of RHEL_9_STIG, key DEFAULT, each rule set to STATUS
    local f="$1"; shift
    { echo '<?xml version="1.0" encoding="utf-8"?>'; echo '<STIGComments Name="RHEL_9_STIG">'
      while [ $# -gt 1 ]; do
          printf '<Vuln ID="%s"><AnswerKey Name="DEFAULT"><ExpectedStatus>Open</ExpectedStatus><ValidationCode /><ValidTrueStatus>%s</ValidTrueStatus><ValidTrueComment>Approved by the ISSM.</ValidTrueComment><ValidFalseStatus /><ValidFalseComment /></AnswerKey></Vuln>\n' "$1" "$2"
          shift 2
      done; echo '</STIGComments>'; } > "$f"
}
mkdir -p "$work/answers" && afx "$work/answers/RHEL_9.xml" V-257985 NotAFinding && echo 'x' > "$work/answers/readme.txt"
afsize="$(wc -c < "$work/answers/RHEL_9.xml")"
echo '{"SV-257985": "af:not_a_finding"}' > "$work/es_results.json"   # a rule answered from an answer file (0.58.0)
run "answer files from a folder: copied to the host for this run, Evaluate-STIG given them (--AFPath), said in the report" ok -e "$es_on" \
    -e check_stig_evaluate_answers="$work/answers" -e check_stig_dir="$work/kept3" -- \
    "answer files: USED - read from $work/answers" "1 answer file(s) from $work/answers: RHEL_9.xml" "RHEL_9.xml - $afsize bytes, changed 20" \
    "Evaluate-STIG: with 1 answer file from $work/answers; 1 rule answered from them (answer key DEFAULT)" \
    "Answer files: 1 file given (1 STIG), 1 rule answered - the report's Answer files sections" "!Approved by the ISSM"
afd="$(sed -n 's/.*--AFPath \([^ ]*\).*/\1/p' "$work/es_args.txt")"
[ "$(head -1 "$work/es_af.txt")" = RHEL_9.xml ] && [ "$(wc -l < "$work/es_af.txt")" = 2 ] && [ "$(tail -1 "$work/es_af.txt")" = 700 ] && [ -n "$afd" ] && [ ! -e "$afd" ] \
    && echo "ok   - ... only the .xml there, in a root-only folder of this run, removed after the scan" \
    || { echo "FAIL - the answer files' folder: $(cat "$work/es_af.txt") ($afd)"; fails=$((fails + 1)); }
rm -f "$work/es_args.txt"
# 1.77.0c: the copy of the answer files fails part way (a stand-in copy module writes one file, then fails): the host's
# folder of this run is removed all the same (the staging is inside the block whose always removes it)
mkdir -p "$work/lib"
cat > "$work/lib/copy.py" <<PYEOF
#!/usr/bin/python
import json, os, sys
from ansible.module_utils.basic import _load_params
p = _load_params()
dest = p.get("dest") or ""
with open("$work/copied.txt", "a") as f:
    f.write(dest + "\n")
path = os.path.join(dest, "partial.xml") if os.path.isdir(dest) else dest
if path and os.path.isdir(os.path.dirname(path)):
    with open(path, "w") as f:
        f.write("partial")
print(json.dumps({"failed": True, "msg": "the stand-in copy failed part way (a full disk)"}))
sys.exit(1)
PYEOF
st_lib="$work/lib"
run "the answer files' copy fails part way: the host's folder still removed" fail -e "$es_on" \
    -e check_stig_evaluate_answers="$work/answers" -e check_stig_dir="$work/kept3" -- "the stand-in copy failed part way" "this run's folders removed"
st_lib=""
cdest="$(head -1 "$work/copied.txt" 2>/dev/null)"
cdir="${cdest%/}"; [ "$cdir" = "$cdest" ] && cdir="$(dirname "$cdest")"     # the host's folder: dest itself, or its folder
if [ -n "$cdest" ] && [ ! -e "$cdir" ]; then echo "ok   - ... the stand-in wrote into the host's folder ($cdest), that folder is gone"
else echo "FAIL - the host's answer files folder after a failed copy: '$cdest'"; [ -n "$cdest" ] && ls -la "$cdir"; fails=$((fails + 1)); fi

# 1.77.1: two files answer the same STIG - one rule the same in both (Info), one different (a conflict); the checklist
# names the file it used (a CKLB rule's evaluate-stig object): on the website after "Every host", the email a line, the
# note last; the workbook every row; no comment of a file anywhere
mkdir -p "$work/answers2" && afx "$work/answers2/RHEL_9.xml" V-257985 NotAFinding V-257900 Open \
    && afx "$work/answers2/RHEL_9_extra.xml" V-257985 NotAFinding V-257900 NotAFinding
echo '{"SV-257985": "afn:RHEL_9_extra.xml:not_a_finding"}' > "$work/es_results.json"
rm -f "$work/mail"/*; mkdir -p "$work/web-af"
run "answer files: which file answered which rule, the same rule in two files - Info when the same, a Warning when not" ok -e "$es_on" \
    -e check_stig_evaluate_answers="$work/answers2" -e check_stig_dir="$work/kept3" -e report_web_dest="$work/web-af" -e report_email_xlsx=true -- \
    "Answer files: 2 files given (1 STIG), 1 rule answered, 1 conflict, 1 rule in two files, same answer - the report's Answer files sections" \
    "!Approved by the ISSM"
afpage="$(command grep -rl 'Answer files - what Evaluate-STIG was given' "$work/web-af" --include='*.html' | head -1)"
aft="$(sed 's/<[^>]*>/ /g; s/&middot;/·/g; s/  */ /g' "$afpage" 2>/dev/null | tr -s ' \n' ' ')"
case "$aft" in *"Every host"*"Answer files - what Evaluate-STIG was given"*"RHEL_9_extra.xml"*"Answer files - the same rule in two files"*"V-257900"*"differ"*"V-257985"*"same answer in both"*"RHEL_9_extra.xml on"*"Rules answered from an answer file"*"RHEL_9_extra.xml · DEFAULT"*"named in the checklist"*"How the answer files are read"*) true ;; *) false ;; esac \
    && ! grep -q "Approved by the ISSM" "$afpage" \
    && echo "ok   - the website: the files, the same rule in two files, the rules each answered (named), the note last; no file's comment" \
    || { echo "FAIL - answer files on the website ($afpage)"; fails=$((fails + 1)); }
mf="$(ls "$work/mail"/* 2>/dev/null | head -1)"; [ -n "$mf" ] && decoded "$mf"
sheets="$("$py" - "$mf" <<'PY'
import email, io, re, sys, zipfile
m = email.message_from_binary_file(open(sys.argv[1], "rb"))
for p in m.walk():
    if (p.get_filename() or "").endswith(".xlsx"):
        z = zipfile.ZipFile(io.BytesIO(p.get_payload(decode=True)))
        print("|".join(re.findall(r'<sheet name="([^"]+)"', z.read("xl/workbook.xml").decode())))
        print(sum(1 for n in z.namelist() if n.startswith("xl/") and b"Approved by the ISSM" in z.read(n)))
PY
)"
grep -q "Answer files: 2 files given" "$work/mail.txt" && ! grep -q "Answer files - the same rule in two files" "$work/mail.txt" \
    && case "$sheets" in *"Answer files|Answer files - same rule|Answer files - rules"*$'\n'0) true ;; *) false ;; esac \
    && echo "ok   - the email: one line; the workbook: the Answer files sheets (every row), no file's comment" \
    || { echo "FAIL - answer files in the email / workbook ($sheets)"; fails=$((fails + 1)); }
rm -f "$work/es_args.txt"
run "answer files that cannot be read: Evaluate-STIG not run, not scanned (a warning) - not scanned without them" fail -e "$es_on" \
    -e check_stig_evaluate_answers="$work/no-answers" -e check_stig_dir="$work/kept3" -- \
    "NOT READ - Evaluate-STIG is not run: no folder $work/no-answers on the AAP side" \
    "[WARNING] stig: the STIG scan did not run: Evaluate-STIG was not run: its answer files could not be read (check_stig_evaluate_answers; the job's output says why"
[ ! -e "$work/es_args.txt" ] && echo "ok   - ... Evaluate-STIG was not run" || { echo "FAIL - Evaluate-STIG ran without its answer files"; fails=$((fails + 1)); }
mkdir -p "$work/es_noaf" && grep -v -- '--AFPath' "$work/es/Evaluate-STIG_Bash.sh" > "$work/es_noaf/Evaluate-STIG_Bash.sh"
run "an Evaluate-STIG without the option: not run, said what to set" fail -e "$es_on" -e check_stig_evaluate="$work/es_noaf" \
    -e check_stig_evaluate_answers="$work/answers" -e check_stig_dir="$work/kept3" -- "this Evaluate-STIG has no AFPath option"
"$py" "$here/make_cklb.py" "$work/esout/WEB01/Checklist/WEB01_RHEL9.ckl" '{}' V2R9 ckl
run "check_stig_evaluate_read: the checklist Evaluate-STIG already wrote (CKL) read, it is not run" ok -e "$es_on" -e check_stig_evaluate=/nowhere \
    -e check_stig_evaluate_read="$work/esout" -e check_stig_dir="$work/kept4" -- "HEALTHY" "Red Hat Enterprise Linux 9 Security Technical Implementation Guide V2R9 - 8 pass, 0 fail"
mkdir -p "$work/es_bad" "$work/esbad/Bad_CKL"
: > "$work/esbad/Evaluate-STIG.log"
cat > "$work/es_bad/Evaluate-STIG_Bash.sh" <<EOF
#!/bin/bash
# as Evaluate-STIG does when its own schema check rejects the checklist: moved to Bad_CKL, none in the results
"$py" "$here/make_cklb.py" "$work/esbad/Bad_CKL/WEB01_RHEL9_V2R10_20261030-132053.cklb" '{"SV-257985": "open"}' V2R10
echo "ERROR: 'WEB01_RHEL9_V2R10_20261030-132053.cklb' : failed schema validation. Moving to $work/esbad/Bad_CKL."
echo "Scan-RHEL8_Checks (Get-V244531) : Failed. See Evaluate-STIG.log for details."
echo "Total checklists in Results Directory : 0"
EOF
run "Evaluate-STIG's schema check rejects its checklist: read from Bad_CKL anyway, said, its failed check named" ok -e "$es_on" \
    -e check_stig_evaluate="$work/es_bad" -e check_stig_dir="$work/kept5" -- "HEALTHY" "7 pass, 1 fail" \
    "Evaluate-STIG: its checklist failed Evaluate-STIG's own schema check (moved to $work/esbad/Bad_CKL) - read anyway; its checks that failed: V-244531 - see $work/esbad/Evaluate-STIG.log"
run "check_stig_evaluate_rejected: false - not scanned, said in short" fail -e "$es_on" -e check_stig_evaluate="$work/es_bad" \
    -e check_stig_dir="$work/kept5" -e check_stig_evaluate_rejected=false -- \
    "Evaluate-STIG wrote no checklist (exit 0): its schema check rejected WEB01_RHEL9_V2R10_20261030-132053.cklb (moved to $work/esbad/Bad_CKL; check_stig_evaluate_rejected: true reads them); its checks that failed: V-244531" \
    "!Total checklists"
run "check_stig_scanner must be openscap or evaluate_stig" fail -e check_stig_scanner=scc -- "check_stig_scanner must be openscap or evaluate_stig (it is scc)"

echo
if [ $fails -eq 0 ]; then echo "all STIG drift scenarios passed"; else echo "$fails STIG drift scenario(s) FAILED"; exit 1; fi
