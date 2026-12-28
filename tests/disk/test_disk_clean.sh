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
    case ${!#} in "$r/var/spool/abrt") echo "$r/var/spool/abrt";; *) echo "$r";; esac
else echo '900 100 90%'; fi
STUB
cat > "$r/bin/dnf" <<'STUB'
#!/bin/bash
[[ $* == *"--setopt=cachedir=$PWD clean all" && $PWD == "$r"/var/cache/* ]] || exit 1
echo "dnf $PWD" >> "$r/calls"
[[ ! -e $r/fail ]] && rm -- "$PWD/pkg"
STUB
cat > "$r/bin/journalctl" <<'STUB'
#!/bin/bash
[[ $* == "--directory=$PWD --vacuum-time=30d" && $PWD == "$r"/var/log/journal/site ]] || exit 1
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
printf '#!/bin/bash\n[[ -e $r/running ]]\n' > "$r/bin/pgrep"
chmod +x "$r"/bin/*
old() { printf 'data\n' > "$r/$1"; touch -d '45 days ago' "$r/$1"; }
run() {
    bash "$script" "$1" / "$2" "${3:-forwarded}" 30 30 30 7 2 'maillog*' kept 1 'ssh-*' --test-root "$r" /tmp 10
}
old tmp/old
old tmp/ssh-key
old var/log/audit/audit.log.1
old var/log/audit/audit.log.2
touch -d '55 days ago' "$r/var/log/audit/audit.log.2"
gone=(var/log/{-x.2,app/a-20241231,app/a-20241231.gz,b.1.xz,c.8.bz2,d.11.zst,x.log.gz,'a b.1',$'a\nb.42'} var/crash/core var/lib/systemd/coredump/core var/cache/{dnf,yum,libdnf5}/pkg
      var/log/journal/site/a@old.journal)
stay=(var/log/{current.log,foo.gz,foo.1a,foo-20241,foo.log.1.zip,maillog.1,maillog-20240101.gz,kept/foo.2,wtmp.1,btmp.2.gz,lastlog-20230101,faillog.1,tallylog.1,audit/other.1,audit/audit.log,audit/audit.log.3.gz,audit/audit.log.4,journal/site/system.journal,journal/x.1,open.1}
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
echo 'active = yes' > "$r/etc/audit/plugins.d/syslog.conf"
echo '# *.* @@192.0.2.1' > "$r/etc/rsyslog.d/site.conf"
run scan audit | grep -q '^blocked'
for conf in '*.* @192.0.2.1' '*.* @@192.0.2.1' 'action(type="omfwd" target="192.0.2.1")'; do
    echo "$conf" > "$r/etc/rsyslog.d/site.conf"
    run scan audit | grep -q 'syslog+rsyslog'
done
for conf in 'mail.* @@192.0.2.1' 'authpriv.*;cron.info @192.0.2.1' '*.* @@localhost' '*.* @@(o)127.0.0.1'; do
    echo "$conf" > "$r/etc/rsyslog.d/site.conf"
    run scan audit | grep -q '^blocked'
done
echo 'active=no' > "$r/etc/audit/plugins.d/syslog.conf"
echo '*.* @@192.0.2.1' > "$r/etc/rsyslog.d/site.conf"
run scan audit | grep -q '^blocked'
echo 'input(type="imfile" File="'"$r"'/var/log/audit/audit.log" Tag="audit")' > "$r/etc/rsyslog.d/audit.conf"
run scan audit | grep -q '^blocked'
echo "input(type=\"imfile\"
    File=\"/var/log/audit/audit.log\" Tag=\"audit\")" > "$r/etc/rsyslog.d/audit.conf"
run scan audit | grep -q 'syslog+rsyslog'
rm -- "$r/etc/rsyslog.d/audit.conf"
mkdir -p "$r/opt/splunkforwarder/etc/system/local"
input="$r/opt/splunkforwarder/etc/system/local/inputs.conf"
printf '[monitor:///var/log]\ndisabled=0\n' > "$input"
run scan audit | grep -q '^blocked'
touch "$r/running"
run scan audit | grep -q 'Splunk'
for path in /var/log/audit/audit.log /var/log/audit/ '/var/log/audit/*'; do
    printf '[monitor://%s]\ndisabled=0\n' "$path" > "$input"
    run scan audit | grep -q 'Splunk'
done
printf '[monitor:///var/log/secure]\n' > "$input"
run scan audit | grep -q '^blocked'
printf '[monitor:///var/log]\ndisabled=0\n' > "$input"
echo 'disabled=1' >> "$input"
run scan audit | grep -q '^blocked'
echo 'active=yes' > "$r/etc/audit/plugins.d/au-remote.conf"
run scan audit | grep -q '^blocked'
echo 'remote_server = 192.0.2.1' > "$r/etc/audit/audisp-remote.conf"
run scan audit | grep -q 'audisp-remote'
echo 'log_file = /var/log/other/audit.log' > "$r/etc/audit/auditd.conf"
ln -s "$r/var/log/audit" "$r/var/log/other"
run scan audit | grep -q '^kind audit 0 '
echo 'log_file = /var/log/audit/audit.log' > "$r/etc/audit/auditd.conf"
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
diff <(grep '^kind' "$r/scan") <(grep '^kind' "$r/clean")
for f in "${gone[@]}" tmp/old var/log/audit/audit.log.{1,2}; do [[ ! -e $r/$f ]] || { echo "FAIL kept $f"; exit 1; }; done
for f in "${stay[@]}" tmp/ssh-key var/log/{another.2,app/recent.4,link.1,new.1,audit/audit.log.5,journal/site/a@new.journal}; do
    [[ -e $r/$f ]] || { echo "FAIL removed $f"; exit 1; }
done
[[ $(grep -o 'audit.log.[12]' "$r/removals" | xargs) == 'audit.log.2 audit.log.1' ]]
grep -q resume "$r/calls"
old var/cache/dnf/pkg
old var/log/test.1
old var/crash/core
touch "$r/fail"
run clean dnf,rotated > "$r/partial"
grep -q '^kind dnf 1 1' "$r/partial"
[[ ! -e $r/var/log/test.1 && -e $r/var/crash/core ]]
echo "PASS all disk cleanup scenarios"
