#!/bin/bash
# Workflow 49 in a private tree. Only df, package/journal tools and the daemons are stand-ins.
set -euo pipefail
script="$(cd "$(dirname "$0")"/../.. && pwd)/roles/disk_cleanup/files/disk_clean.sh"
r=$(mktemp -d "${TMPDIR:-/tmp}/disk-test.XXXXXX")
trap 'rm -rf -- "${r:?}"' EXIT
export r TMP_CLEAN_TEST_MINUTES=1
mkdir -p "$r"/{tmp,bin,etc/audit/plugins.d,etc/rsyslog.d,var/{log/{audit,journal/site,app,kept},cache/{dnf,yum,libdnf5},crash,spool/abrt,lib/systemd/coredump}}
touch "$r/.disk-test"
cat > "$r/bin/df" <<'STUB'
#!/bin/bash
if [[ $1 == --output=target ]]; then
    if [[ -f $r/moved && ${!#} == "$r/var/cache/dnf" ]]; then echo "$r/var/cache/dnf"; exit; fi
    case ${!#} in "$r/var/spool/abrt") echo "$r/var/spool/abrt";; *) echo "$r";; esac
else echo '900 100 90%'; fi
STUB
cat > "$r/bin/dnf" <<'STUB'
#!/bin/bash
[[ $* == *"--setopt=cachedir=$PWD clean all" && $PWD == "$r"/var/cache/* ]] || exit 1
echo "${0##*/} $PWD" >> "$r/calls"
[[ ! -e $r/fail ]] && rm -- "$PWD/pkg.rpm"
STUB
cp "$r/bin/dnf" "$r/bin/yum"
cp "$r/bin/dnf" "$r/bin/dnf5"
cat > "$r/bin/journalctl" <<'STUB'
#!/bin/bash
[[ $* == "--directory=$PWD --vacuum-time=${VACUUM:-30}d" && $PWD == "$r"/var/log/journal/site ]] || exit 1
echo journal >> "$r/calls"
rm -- "$PWD/a@old.journal"
STUB
cat > "$r/bin/auditctl" <<'STUB'
#!/bin/bash
[[ $* == '--signal resume' ]] && echo resume >> "$r/calls"
STUB
cat > "$r/bin/rm" <<'STUB'
#!/bin/bash
echo "$*" >> "$r/removals"
exec /bin/rm "$@"
STUB
printf '#!/bin/bash\n[[ $1 == -x && -e $r/$2 ]]\n' > "$r/bin/pgrep"
chmod +x "$r"/bin/*
old() { printf 'data\n' > "$r/$1"; touch -d '45 days ago' "$r/$1"; }
run() {
    bash "$script" "$1" / "$2" "${3:-forwarded}" 30 30 30 7 2 'maillog*' kept 1 'ssh-*' --test-root "$r" "${pin[@]}" /tmp 10
}
pin=()
old tmp/old
old tmp/ssh-key
old var/log/audit/audit.log.1
old var/log/audit/audit.log.2
touch -d '55 days ago' "$r/var/log/audit/audit.log.2"
gone=(var/log/{-x.2,app/a-20241231,app/a-20241231.gz,b.1.xz,c.8.bz2,d.11.zst,x.log.gz,'a b.1',$'a\nb.42'} var/crash/core var/lib/systemd/coredump/core var/cache/{dnf,yum,libdnf5}/pkg.rpm
      var/log/journal/site/a@old.journal)
stay=(var/log/{current.log,log.192.0.2.50,192.0.2.1,log.192.0.2.1.1.gz,192.0.2.1.access.2,foo.1000,foo.0,foo.gz,foo.1a,foo-20241,foo.log.1.zip,maillog.1,maillog-20240101.gz,kept/foo.2,wtmp.1,btmp.2.gz,lastlog-20230101,faillog.1,tallylog.1,audit/other.1,audit/audit.log,audit/audit.log.3.gz,audit/audit.log.4,journal/site/system.journal,journal/x.1,open.1}
      var/spool/abrt/report outside/foo.1)
mkdir "$r/outside"
for f in "${gone[@]}" "${stay[@]}"; do old "$f"; done
ln -s "$r/outside" "$r/var/log/linked"
ln -s "$r/outside/foo.1" "$r/var/log/link.1"
touch "$r/var/log/new.1" "$r/var/log/audit/audit.log.5" "$r/var/log/journal/site/a@new.journal"
exec 8<"$r/var/log/open.1" 9<"$r/var/log/audit/audit.log.4"
ln "$r/var/log/open.1" "$r/var/log/another.2"
truncate -s 8000000 "$r/var/log/current.log"
truncate -s 9000000 "$r/var/log/c.8.bz2"
touch -d '45 days ago' "$r/var/log/c.8.bz2"
run scan audit | grep -q '^blocked'
run scan audit never | grep -q '^kind audit 1 0 0 '
run scan audit always | grep -q '^kind audit 1 0 2 '
site="$r/etc/rsyslog.d/site.conf"
plugin="$r/etc/audit/plugins.d/syslog.conf"
audit_conf="$r/etc/audit/auditd.conf"
echo 'active = YeS' > "$plugin"
echo '*.* @@192.0.2.1' > "$site"
run scan audit | grep -q '^blocked'
touch "$r/rsyslogd"
echo 'plugin_dir = /etc/audit/other' > "$audit_conf"
run scan audit | grep -q '^blocked'
echo 'plugin_dir = /etc/audit/plugins.d' > "$audit_conf"
for conf in '*.* @192.0.2.1' '*.info @@relay:514' '*.debug @@(o)[2001:db8::1]:514' \
    '*.*;mail.none;cron.none @relay' '*.* action(type="omfwd" target="192.0.2.1")' \
    $'/* ignore */ *.* action(\n type="omfwd"\n target="relay" port="514"\n) # comment'; do
    echo "$conf" > "$site"
    run scan audit | grep -q 'syslog+rsyslog'
done
mv "$plugin" "$r/etc/audit/plugins.d/au-syslog.conf"
run scan audit | grep -q 'syslog+rsyslog'
mv "$r/etc/audit/plugins.d/au-syslog.conf" "$plugin"
for conf in 'mail.* @@192.0.2.1' 'authpriv.* @relay' '*.*;local6.none @relay' 'local0.* @relay' \
    'action(type="omfwd" target="relay")' '*.* action(type="omfwd")' '*.* action(type="omfile" target="relay")' \
    'if $msg then action(type="omfwd" target="relay")' $'if $msg then\n*.* @relay' \
    $'ruleset(name="local") {\n*.* @@relay\n}' $'stop\n*.* @relay' $'& stop\n*.* @relay' $'*.* stop\n*.* @relay' \
    $'/*\n*.* @relay\n*/' '# *.* @relay' '/* *.* @relay */' '*.* action(type="omfwd") action(target="relay")'; do
    echo "$conf" > "$site"
    run scan audit | grep -q '^blocked'
done
# rsyslog.conf includes rsyslog.d: a drop rule in either file voids a route in the other.
main="$r/etc/rsyslog.conf"
drops=('if $programname == "audispd" then stop' 'user.* stop' ':msg, contains, "x" ~' '& ~' '$RuleSet other' '*.* action(type="omdiscard")')
for conf in "${drops[@]}"; do
    echo '*.* @@192.0.2.1' > "$main"; echo "$conf" > "$site"
    run scan audit | grep -q '^blocked'
    echo "$conf" > "$main"; echo '*.* @@192.0.2.1' > "$site"
    run scan audit | grep -q '^blocked'
done
printf '*.* @@192.0.2.1\nuser.* stop\n' > "$site"
echo 'mail.* /var/log/maillog' > "$main"
run scan audit | grep -q 'syslog+rsyslog'
rm -- "$main"
hosts=(localhost LOCALHOST.localdomain 127.0.0.1 127.3.4.5 ::1 0:0:0:0:0:0:0:1 0.0.0.0 :: "$HOSTNAME")
for host in "${hosts[@]}"; do
    for conf in "*.* @@(o)[$host]:514" "*.* action(type=\"omfwd\" target=\"$host\")"; do
        echo "$conf" > "$site"
        run scan audit | grep -q '^blocked'
    done
done
echo 'active=no' > "$plugin"
echo '*.* @@192.0.2.1' > "$site"
im="$r/etc/rsyslog.d/audit.conf"
for conf in '' 'input(type="imfile" File="/other") # /var/log/audit/audit.log' \
    'input(type="imfile" File="/var/log/audit/audit.log" ruleset="local")' \
    'input(type="imfile" File="/var/log/audit/audit.log.1")' \
    $'input(type="imfile" File="/other")\ninput(type="other" File="/var/log/audit/audit.log")'; do
    echo "$conf" > "$im"
    run scan audit | grep -q '^blocked'
done
for conf in $'input(type="imfile"\n File="/var/log/audit/audit.log" Tag="audit")' \
    "input(type='imfile' File='/var/log/audit/audit.log*')"; do
    echo "$conf" > "$im"
    run scan audit | grep -q 'syslog+rsyslog'
done
rm -- "$r/rsyslogd"
run scan audit | grep -q '^blocked'
rm -- "$im"
splunk="$r/opt/splunkforwarder/etc"
app="$splunk/apps/site"
mkdir -p "$splunk/system/local" "$app"/{default,local}
input="$splunk/system/local/inputs.conf"
output="$app/local/outputs.conf"
printf '[monitor:///var/log]\ndisabled=0\n' > "$input"
touch "$r/splunkd"
run scan audit | grep -q '^blocked'
for host in "${hosts[@]}"; do
    echo "server = [$host]:9997" > "$output"
    run scan audit | grep -q '^blocked'
done
printf '[tcpout:site]\nserver = 192.0.2.1:9997\n' > "$output"
for path in /var/log /var/log/audit/audit.log '/var/log/audit/audit.log*' /var/log/audit/ '/var/log/audit/*' /var/log/audit/...; do
    printf '[monitor://%s]\ndisabled=0\n' "$path" > "$input"
    run scan audit | grep -q 'Splunk'
done
# Another app can switch the output off or send it somewhere else.
other="$splunk/system/local/outputs.conf"
for conf in $'[tcpout]\ndisabled = true' 'disabled = 1' $'[tcpout:site]\ndisabled = true' $'[tcpout:site]\nserver = localhost:9997'; do
    echo "$conf" > "$other"
    run scan audit | grep -q '^blocked'
done
for conf in $'[tcpout]\ndisabled = false' $'[tcpout:old]\ndisabled = true'; do
    echo "$conf" > "$other"
    run scan audit | grep -q 'Splunk'
done
rm -- "$other"
rm -- "$r/splunkd"
run scan audit | grep -q '^blocked'
touch "$r/splunkd"
printf '[monitor:///var/log/secure]\n' > "$input"
run scan audit | grep -q '^blocked'
printf '[monitor:///var/log]\nDISABLED=1\n' > "$app/default/inputs.conf"
run scan audit | grep -q '^blocked'
printf '[monitor:///var/log]\ndisabled = 0\n' > "$app/local/inputs.conf"
run scan audit | grep -q 'Splunk'
for key in blacklist whitelist Recursive; do
    echo "$key = audit" >> "$app/default/inputs.conf"
    run scan audit | grep -q '^blocked'
    sed -i '$d' "$app/default/inputs.conf"
done
printf '[monitor:///var/log]\nrecursive = false\n' > "$input"
run scan audit | grep -q '^blocked'
printf '[monitor:///var/log]\nDISABLED=1\n' > "$input"
run scan audit | grep -q '^blocked'
printf '[monitor:///var/log]\ndisabled=0\n' > "$input"
printf '[install]\nstate = disabled\n' > "$app/local/app.conf"
run scan audit | grep -q '^blocked'
mkdir -p "$r/etc/audisp/plugins.d"
echo 'active = YES' > "$r/etc/audisp/plugins.d/au-remote.conf"
echo 'remote_server = 192.0.2.1' > "$r/etc/audisp/audisp-remote.conf"
run scan audit | grep -q '^blocked'
echo 'active=YES' > "$r/etc/audit/plugins.d/au-remote.conf"
run scan audit | grep -q '^blocked'
for host in "${hosts[@]}"; do
    echo "remote_server = $host" > "$r/etc/audit/audisp-remote.conf"
    run scan audit | grep -q '^blocked'
done
echo 'remote_server = 192.0.2.1' > "$r/etc/audit/audisp-remote.conf"
run scan audit | grep -q 'audisp-remote'
echo 'log_file = /var/log/other/audit.log' > "$r/etc/audit/auditd.conf"
ln -s "$r/var/log/audit" "$r/var/log/other"
run scan audit | grep -q '^kind audit 0 '
echo 'log_file = /var/log/audit/audit.log' > "$r/etc/audit/auditd.conf"
for f in custom_audit.log.1 custom_audit.log-20260101.gz custom_audit.log.999; do old "var/log/$f"; done
echo 'log_file = /var/log/custom_audit.log' > "$audit_conf"
run scan rotated never | grep -q '^kind rotated 1 0 9 '
rm -- "$r"/var/log/custom_audit.log*
echo 'log_file = /var/log/audit/audit.log' > "$audit_conf"
old var/log/app/recent.4
run scan rotated | grep -q '^kind rotated 1 0 10 '
touch "$r/var/log/app/recent.4"
run clean audit never >/dev/null
[[ -f $r/var/log/audit/audit.log.1 ]]
[[ ! -e $r/calls && ! -e $r/removals ]]
echo "PASS audit policies, evidence and symlinks"
# Like tmp_cleanup's test, allow the change time to age.
sleep 70
all=tmp,dnf,journal,rotated,crash,audit
run scan "$all" > "$r/scan"
grep '^kind' "$r/scan"
grep -q '^big 8000000 /var/log/current.log$' "$r/scan"
[[ $(grep -c '^big ' "$r/scan") == 5 ]] && ! grep -q '^big 9000000 ' "$r/scan" || exit 1
[[ $(awk '/^kind/{print $5}' "$r/scan" | xargs) == '1 3 1 9 2 2' ]]
[[ ! -e $r/calls && ! -e $r/removals ]]
run clean "$all" > "$r/clean"
[[ $(grep '^kind' "$r/scan") == "$(grep '^kind' "$r/clean")" ]] || { echo "FAIL scan and clean differ"; exit 1; }
for f in "${gone[@]}" tmp/old var/log/audit/audit.log.{1,2}; do [[ ! -e $r/$f ]] || { echo "FAIL kept $f"; exit 1; }; done
for f in "${stay[@]}" tmp/ssh-key var/log/{another.2,app/recent.4,link.1,new.1,audit/audit.log.5,journal/site/a@new.journal}; do
    [[ -e $r/$f ]] || { echo "FAIL removed $f"; exit 1; }
done
[[ $(grep -o 'audit.log.[12]' "$r/removals" | xargs) == 'audit.log.2 audit.log.1' ]]
grep -q resume "$r/calls"
old var/cache/dnf/pkg.rpm
old var/log/test.1
old var/crash/core
touch "$r/fail"
run clean dnf,rotated > "$r/partial"
grep -q '^kind dnf 1 1' "$r/partial"
[[ ! -e $r/var/log/test.1 && -e $r/var/crash/core ]]
grep -q "dnf $r/var/cache/dnf$" "$r/calls"
grep -q "dnf5 $r/var/cache/libdnf5$" "$r/calls"
grep -q "yum $r/var/cache/yum$" "$r/calls"
rm -- "$r/fail" "$r/var/cache/dnf/pkg.rpm"
for f in expired_repos.json tempfiles.json packages.db repo.solv repo.solv.lock lock.pid; do old "var/cache/dnf/$f"; done
run scan dnf | grep -q '^kind dnf 1 0 0 '
mkdir -p "$r/var/crash"/{new,old,host/day}
touch -d '45 days ago' "$r/var/crash/old"
old var/crash/host/day/vmcore
run clean crash >/dev/null
[[ -d $r/var/crash/new && ! -e $r/var/crash/old && ! -e $r/var/crash/host ]]

# Failed searches, stale planned folders and individual stale descriptors.
cat > "$r/bin/find" <<'STUB'
#!/bin/bash
if [[ $1 == /proc/* ]]; then
    echo proc >> "$r/proc"
    [[ ! -e $r/empty ]] || exit 1
    echo 'stat: Stale file handle' >&2
    echo 'stat: Permission denied' >&2
elif [[ -e $r/find-error && $* == *-quit* ]]; then
    exit 1
fi
exec /usr/bin/find "$@"
STUB
chmod +x "$r/bin/find"
old var/log/audit/audit.log.7
old var/log/old.999
old var/log/journal/site/a@old.journal
touch "$r/find-error"
run scan audit,journal,dnf > "$r/error"
[[ $(grep -cE '^kind (audit|journal|dnf) 1 1 ' "$r/error") == 3 ]]
rm -- "$r/find-error"
touch "$r/empty"
run scan rotated | grep -q '^kind rotated 1 1 '
rm -- "$r/empty"
: > "$r/proc"
run scan rotated,audit > "$r/result"
[[ $(wc -l < "$r/proc") == 2 ]]
grep -q '^kind rotated 1 0 1 ' "$r/result"
grep -q '^kind audit 1 0 1 ' "$r/result"
run scan "$all" > "$r/plan"
read -r _ epoch folder < <(grep '^plan ' "$r/plan")
mapfile -t folders < <(sed -n 's/^folder //p' "$r/plan")
[[ $folder == /var/log/audit ]]
pin=(--plan "$epoch" "$folder" "${#folders[@]}" "${folders[@]}")
touch "$r/moved"
run scan dnf | grep -q '^kind dnf 1 1 '
rm -- "$r/moved"
mv "$r/var/cache/dnf" "$r/cache"
ln -s "$r/cache" "$r/var/cache/dnf"
run scan dnf | grep -q '^kind dnf 1 1 '
rm -- "$r/var/cache/dnf"
run scan dnf | grep -q '^kind dnf 1 0 '
run scan crash | grep -q '^kind crash 1 0 '
echo "PASS mount changes, errors, cache, crash folders and open files"

for bad in 1.5 0 $((epoch+86400)) $((epoch-15*86400)); do
    pin[1]=$bad
    if run clean "$all" >/dev/null 2>&1; then exit 1; fi
done
pin[1]=$((epoch-4*86400-3600))
echo 'log_file = /var/log/other/audit.log' > "$audit_conf"
if run clean "$all" >/dev/null 2>&1; then exit 1; fi
echo 'log_file = /var/log/audit/audit.log' > "$audit_conf"
echo 'active = no' > "$r/etc/audit/plugins.d/au-remote.conf"
if run clean "$all" > "$r/refused" 2>&1; then exit 1; fi
grep -q 'SA-DISK-02' "$r/refused"
[[ -e $r/var/log/old.999 && -e $r/var/log/audit/audit.log.7 ]]
echo 'active = yes' > "$r/etc/audit/plugins.d/au-remote.conf"
for f in var/log/later.1 var/crash/later var/log/journal/site/a@later.journal; do
    old "$f"; touch -d '32 days ago' "$r/$f"
done
old var/log/audit/audit.log.8
touch -d '9 days ago' "$r/var/log/audit/audit.log.8"
# Record the adjusted argument passed to the unchanged tmp helper.
export tmp_script="${script%/disk_cleanup/files/*}/tmp_cleanup/files/tmp_clean.sh"
tmp_run() ( echo "$3" > "$r/tmp-age"; source "$tmp_script" "$@" )
export -f tmp_run
VACUUM=35 run clean "$all" > "$r/pinned"
[[ $(cat "$r/tmp-age") == 15 ]]
! grep -qE '^kind [^ ]+ [01] 1 ' "$r/pinned" || exit 1
[[ ! -e $r/var/log/old.999 && ! -e $r/var/log/audit/audit.log.7 && ! -e $r/var/log/journal/site/a@old.journal ]]
for f in var/log/later.1 var/crash/later var/log/journal/site/a@later.journal var/log/audit/audit.log.8; do
    [[ -e $r/$f ]]
done
echo "PASS pinned ages and all disk cleanup scenarios"
