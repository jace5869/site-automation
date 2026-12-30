#!/bin/bash
# disk_clean.sh scan|scan-only|clean MOUNT KINDS AUDIT JOURNAL_DAYS LOG_DAYS CRASH_DAYS AUDIT_DAYS
#   KEEP_COUNT NAME... TMP_KEEP_COUNT NAME... [--plan EPOCH AUDIT_DIR COUNT FOLDER...] [TMP_DIR DAYS ...]
# NUL records go to awk. Only totals and the five biggest paths go back to Ansible.
set -uo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
root=
mode=$1 mount=$2 kinds=$3 policy=$4 journal_days=$5 log_days=$6 crash_days=$7 audit_days=$8
shift 8
biggest=1
case "$mode" in scan|clean) ;; scan-only) mode=scan; biggest=0 ;; *) exit 2 ;; esac
case "$policy" in forwarded|always|never) ;; *) exit 2 ;; esac
for n in "$journal_days" "$log_days" "$crash_days" "$audit_days"; do
    [[ $n =~ ^[1-9][0-9]{0,8}$ ]] || exit 2
done
# Only a direct test invocation can supply this trailing switch. The role supplies pairs of tmp paths and days.
keep=("${@:2:$1}"); shift $((1 + $1))
tmp_keep=("${@:2:$1}"); shift $((1 + $1))
if [[ ${1:-} == --test-root ]]; then
    root=$2; shift 2
    [[ ${root##*/} == disk-test.* && -f $root/.disk-test && $(realpath -e -- "$root") == "$root" ]] || exit 2
    PATH="$root/bin:$PATH"
    if ! declare -F tmp_run >/dev/null; then
        tmp_script=$(realpath "$(dirname "$0")/../../tmp_cleanup/files/tmp_clean.sh")
        tmp_run() ( source "$tmp_script" "$@" )
    fi
else
    (( EUID == 0 )) || exit 2
    unset TMP_CLEAN_TEST_MINUTES
fi
today=$(date +%s) || exit 1
now=$today planned=() pinned=0
if [[ ${1:-} == --plan ]]; then
    [[ $2 =~ ^[1-9][0-9]{0,9}$ && $4 =~ ^[1-9][0-9]{0,5}$ ]] || exit 2
    now=$2 approved_dir=$3 planned=("${@:5:$4}") pinned=1
    shift $((4 + $4)) || exit 2
    (( now <= today && today - now <= 14*86400 )) || {
        echo 'SA-DISK-05: plan time invalid or expired - run workflow 49 again.' >&2; exit 1
    }
elif [[ $mode == clean && -z $root ]]; then
    exit 2
fi
tmp=("$@")
while (( $# )); do
    [[ $1 =~ ^/([^/]+/)*([^/]*[._-])?tmp/?$ && ! $1 =~ /\.\.?(/|$) && $2 =~ ^[1-9][0-9]{0,8}$ ]] || exit 2
    shift 2
done

real_dir() { [[ -d $1 && $(realpath -e -- "$1") == "$1" ]]; }
on_mount() { real_dir "$1" && [[ $(df --output=target -- "$1" | tail -1) == "$base" ]]; }
base="$root${mount%/}"
base=${base:-/}
on_mount "$base" || { echo 'SA-DISK-03: mount missing or linked - check the mount before Grow a Linux volume.' >&2; exit 1; }
audit_dir=/var/log/audit audit_conf_ok=1 log=
setting() {
    [[ -f $1 && $(realpath -e -- "$1") == "$1" ]] || return 1
    awk -F= -v key="$2" '{sub(/#.*/, ""); gsub(/^[ \t]+|[ \t]+$/, "", $1)}
        tolower($1)==key {if (++n>1 || NF!=2) exit 1; v=$2; gsub(/^[ \t]+|[ \t]+$/, "", v); if (!v) exit 1}
        END {print v}' "$1"
}
conf="$root/etc/audit/auditd.conf"
if [[ -e $conf || -L $conf ]]; then
    log=$(setting "$conf" log_file) || audit_conf_ok=0
    if [[ -n $log ]]; then
        [[ $log == /*/* && $log != *'/../'* && $log != *'/./'* && $log != *'//'* &&
           $log != */ && ! $log =~ [[:cntrl:]] ]] || audit_conf_ok=0
        (( audit_conf_ok )) && audit_dir=${log%/*}
    fi
fi
log=${log:-/var/log/audit/audit.log}
if (( pinned )) && [[ $audit_conf_ok != 1 || $approved_dir != "$audit_dir" ]]; then
    echo 'SA-DISK-05: audit folder changed or unreadable - run workflow 49 again.' >&2; exit 1
fi

# Accept plain routes only. Read defaults before local overrides in each Splunk app.
evidence() {
    local dir="$root/etc/audit" plugin f dest= syslog=0 files=() config=()
    if [[ ! -e $conf ]] || { plugin=$(setting "$conf" plugin_dir) && [[ ${plugin:-/etc/audit/plugins.d} == /etc/audit/plugins.d ]]; }; then
        for f in "$dir"/plugins.d/{au-remote,audisp-remote,syslog,au-syslog}.conf; do
            plugin=$(setting "$f" active) && [[ ${plugin,,} == yes ]] || continue
            if [[ $f == *syslog.conf ]]; then syslog=1
            else dest=$(setting "$dir/audisp-remote.conf" remote_server) || dest=; fi
        done
    fi
    if [[ -z $root || -x $root/bin/pgrep ]]; then
        pgrep -x rsyslogd >/dev/null && files+=("$root/etc/rsyslog.conf" "$root"/etc/rsyslog.d/*.conf)
        pgrep -x splunkd >/dev/null && files+=("$root"/opt/splunkforwarder/etc/{system,apps/*}/{default,local}/{app,inputs,outputs}.conf)
    fi
    for f in "${files[@]}"; do
        [[ -e $f || -L $f ]] || continue
        [[ -f $f && $(realpath -e -- "$f") == "$f" ]] || return 1
        config+=("$f")
    done
    awk -v here="${HOSTNAME,,}" -v dest="$dest" -v syslog="$syslog" -v folder="$audit_dir" '
    function remote(h) {
        h=tolower(h); if (h ~ /^\[.*\]$/) h=substr(h,2,length(h)-2)
        sub(/\.$/,"",h)
        return h ~ /^([a-z0-9][a-z0-9._-]*|[0-9a-f]*:[0-9a-f:]+)$/ &&
            h !~ /^(localhost(\.|$)|127\.|0\.0\.0\.0$|[0:]+1?$)/ && h!=here && h!=short
    }
    function server(h) {sub(/:[0-9]+$/, "", h); return remote(h)}
    BEGIN {short=here; sub(/\..*/, "",short)}
    BEGINFILE {
        app=FILENAME; splunk=sub(/\/(default|local)\/(app|inputs|outputs)\.conf$/, "",app)
        section=""; RS=(splunk ? "\n" : "\0")
    }
    splunk {
        gsub(/^[ \t]+|[ \t]+$/,"")
        if (/^\[/) {section=$0; sub(/\/(\*|\.\.\.)?\]$/, "]",section); next}
        if (!match(tolower($0),/^([a-z]+)[ \t]*=[ \t]*(.*)$/,a)) next
        key=a[1]; v=a[2]; off=(v !~ /^(0|no|false|off)$/)
        if (FILENAME ~ /\/app\.conf$/ && key=="state" && v ~ /^disabled/) skip[app]=1
        if (FILENAME ~ /\/outputs\.conf$/ && (section=="" || section ~ /^\[tcpout(:[^]]+)?\]$/)) {
            if (key=="server") output[app,section]=server(v)
            if (key=="disabled") muted[app,section]=off
        }
        if (FILENAME ~ /\/inputs\.conf$/ && (section=="[monitor://" folder "]" ||
            section=="[monitor://" folder "/audit.log]" || section=="[monitor://" folder "/audit.log*]" ||
            (section=="[monitor:///var/log]" && folder ~ /^\/var\/log(\/|$)/))) {
            if (key ~ /^(blacklist|whitelist|recursive)$/) watch[section][app]=-1
            if (key=="disabled" && watch[section][app]!=-1) watch[section][app]=!off
        }
        next
    }
    # rsyslog.d is included somewhere inside rsyslog.conf: a drop rule in one voids the routes of the other.
    {
        part=(FILENAME ~ /\/rsyslog\.conf$/ ? "main" : "extra")
        gsub(/#[^\n]*|\/\*([^*]|\*+[^*/])*\*+\//," ")
        n=split($0,lines,/\n/)
        for (i=1;i<=n;i++) {
            s=lines[i]; gsub(/^[ \t]+|[ \t]+$/,"",s)
            if (tolower(s) ~ /[{}]|\/\*|^(if|ruleset|then|\$ruleset)([ \t(]|$)|(^|[ \t&])(stop|~)([ \t;]|$)|omdiscard/) halt[part]=1
            if (halt[part]) next
            send=sub(/^\*\.(\*|info|debug)(;(mail|cron|news|uucp|lpr|ftp)\.none)*[ \t]+/,"",s)
            if (send && sub(/^@@?(\([^()]*\))?/,"",s)) {if (server(s)) sent[part]=1; continue}
            if (send ? !sub(/^action[ \t]*\(/," ",s) : !sub(/^input[ \t]*\(/," ",s)) continue
            while (s !~ /\)/ && i<n) s=s " " lines[++i]
            delete arg
            while (match(s,/^[ \t]+([a-zA-Z0-9._]+)[ \t]*=[ \t]*("[^"]*"|\047[^\047]*\047)/,a)) {
                key=tolower(a[1]); if (key in arg) break
                arg[key]=substr(a[2],2,length(a[2])-2); s=substr(s,RLENGTH+1)
            }
            if (s !~ /^[ \t]*\)[ \t]*$/) {halt[part]=1; next}
            if (send && arg["type"]=="omfwd" && remote(arg["target"])) sent[part]=1
            if (!send && arg["type"]=="imfile" && !("ruleset" in arg) &&
                (arg["file"]==folder "/audit.log" || arg["file"]==folder "/audit.log*")) reads=1
        }
    }
    END {
        if (remote(dest)) {print "audisp-remote"; exit}
        sends=(sent["main"] && !halt["extra"]) || (sent["extra"] && !halt["main"])
        if ((syslog || reads) && sends) {print "syslog+rsyslog"; exit}
        # Any app may switch off or redirect the output of another one.
        for (s in muted) {split(s,a,SUBSEP); if (!skip[a[1]] && muted[s]) {dead[a[2]]=1; if (a[2] !~ /:/) none=1}}
        for (s in output) {split(s,a,SUBSEP); if (!skip[a[1]] && !output[s]) dead[a[2]]=1}
        for (s in output) {split(s,a,SUBSEP); if (!skip[a[1]] && !dead[a[2]] && !none) out=1}
        for (s in watch) {
            for (app in watch[s]) if (!skip[app]) {
                if (watch[s][app]==1) enabled[s]=1; else bad[s]=1
            }
            if (out && enabled[s] && !bad[s]) {print "Splunk"; exit}
        }
    }' /dev/null "${config[@]}"
}
resume() {
    local pid
    [[ -z $root || -x $root/bin/auditctl ]] || return 1
    auditctl --signal resume >/dev/null 2>&1 && return
    [[ -z $root ]] || return 1
    pid=$(pgrep -x auditd)
    [[ $pid =~ ^[1-9][0-9]*$ ]] && kill -USR2 "$pid"
}

# Snapshot once per kind. Keep a descriptor on this mount even on an otherwise idle filesystem.
open_ids() {
    local dev
    dev=$(stat -c %d .) || return 1
    opened=$(find /proc/[0-9]*/fd -mindepth 1 -maxdepth 1 -exec stat -Lc '%d:%i' -- {} + 2>/dev/null |
        awk -F: -v dev="$dev" '$1==dev && $2~/^[0-9]+$/ && !seen[$2]++ {print $0}')
    [[ -n $opened ]] || return 1
    export opened
} 9<.
# Older findutils may run this once per file. Compare device and inode even for hard links.
copies() {
    local f id size stamp name failed=0
    for f in "$@"; do
        [[ -f $f && ! -L $f ]] || continue
        read -r id size stamp < <(stat -c '%d:%i %s %Y' -- "$f") || continue
        [[ $'\n'$opened$'\n' != *$'\n'"$id"$'\n'* && $stamp -lt $cutoff ]] || continue
        name="${PWD%/}/${f#./}"
        [[ $kind != rotated || $name != "$audit_log"* ]] || continue
        if [[ $mode == clean ]]; then
            [[ $(stat -c '%d:%i:%Y' -- "$f") == "$id:$stamp" ]] || continue
            rm -- "$f" || { failed=1; continue; }
        fi
        printf 'F %s %s %s %s\0' "$kind" "$stamp" "$size" "$name"
    done
    return "$failed"
}
export -f copies
export mode kind cutoff

# For tools that walk their own trees, refuse linked or nested folders even on a separate mount.
plain_tree() {
    local bad
    bad=$(find . -xdev -type l -printf x -quit) || return 1
    [[ -z $bad ]] && awk -v p="$PWD/" 'index($5,p)==1 {exit 1}' /proc/self/mountinfo
}
cache() {
    local tool=${PWD##*/} found
    local sel=(. -xdev -type f \( -name '*.rpm' -o -path '*/repodata/*' -o -name '*.sqlite*' -o -name '*.xml*' \)
               ! -name '*.lock' ! -name '*.solv' ! -name '*.json' ! -name '*.db')
    plain_tree || return 1
    found=$(find "${sel[@]}" -printf x -quit) || return 1
    [[ -n $found ]] || return 0
    find "${sel[@]}" -printf "F dnf 0 %s $PWD/%P\0" || return 1
    [[ $mode == clean ]] || return 0
    [[ $tool != libdnf5 ]] || tool=dnf5
    [[ -z $root || -x $root/bin/$tool ]] || return 1
    if [[ $tool == dnf5 ]]; then
        timeout 120 dnf5 --no-plugins --setopt=system_cachedir="$PWD" --setopt=cachedir="$PWD" clean all >/dev/null
    else
        timeout 120 "$tool" --noplugins --setopt=cachedir="$PWD" clean all >/dev/null
    fi
}
# Return 2 for an absent or out-of-scope folder. A planned link or changed mount is an error.
covered() {
    local path=$1 p
    if (( pinned )); then
        for p in "${planned[@]}"; do [[ $root$p != "$path" ]] || break; done
        [[ $root$p == "$path" ]] || return 2
    fi
    if ! on_mount "$path"; then
        (( pinned )) && [[ -e $path || -L $path ]] && return 1
        return 2
    fi
    [[ ! $path =~ [[:cntrl:]] ]] || return 1
    printf 'H %s\0' "${path#"$root"}"
}
journals() {
    local path found
    find "$PWD" -xdev -maxdepth 1 \( -type d -o -type l \) -print0 | (
        local failed=0
        while IFS= read -r -d '' path; do
            if [[ $path != "$PWD" ]]; then
                covered "$path" || { (( $? == 2 )) || failed=1; continue; }
            fi
            local sel=("$path" -xdev -maxdepth 1 -type f -name '*@*.journal' ! -newermt "@$cutoff")
            found=$(find "${sel[@]}" -printf x -quit) || exit 1
            [[ -n $found ]] || continue
            find "${sel[@]}" -printf 'F journal 0 %s %p\0' || exit 1
            if [[ $mode == clean ]]; then
                (
                    cd -P -- "$path" && [[ $PWD == "$path" ]] || exit 1
                    [[ -z $root || -x $root/bin/journalctl ]] || exit 1
                    local seconds
                    seconds=$(date +%s) || exit 1
                    timeout 120 journalctl --directory="$PWD" --vacuum-time="$(((seconds-cutoff+86399)/86400))d" >/dev/null 2>&1
                ) || failed=1
            fi
        done
        exit "$failed"
    )
}
rotated() {
    open_ids || return 1
    export audit_log="$root$log"
    local n prune=(-path ./audit -o -path ./journal)
    if [[ $audit_dir == /var/log/* ]]; then prune+=(-o -path "./${audit_dir#/var/log/}"); fi
    for n in "${keep[@]}"; do prune+=(-o -name "$n"); done
    find . -xdev -regextype posix-extended \( "${prune[@]}" \) -prune -o \
        -type f ! -newermt "@$cutoff" \
        ! -regex '.*/(wtmp|btmp|lastlog|faillog|tallylog|audit\.log).*' \
        ! -regex '.*/[^/]*[0-9]{1,3}(\.[0-9]{1,3}){3}[^/]*' \
        -regex '.*/[^/]+((-([0-9]{8})|\.[1-9][0-9]{0,2})(\.(gz|xz|bz2|zst))?|\.log\.(gz|xz|bz2|zst))' \
        -execdir /bin/bash -c 'copies "$@"' disk-copies {} +
}
crashes() {
    local sel=(. -xdev -type f ! -newermt "@$cutoff")
    find "${sel[@]}" -printf "F crash 0 %s $PWD/%P\0" || return 1
    [[ $mode == clean ]] || return 0
    # Only successful deletions can nominate a parent. Walk up until a nonempty directory or the root.
    find . -xdev -depth -mindepth 1 ! -newermt "@$cutoff" \( -type f -o \( -type d -empty \) \) \
        -delete -printf '%h\0' | sort -zu | (
        local dir empty
        while IFS= read -r -d '' dir; do
            while [[ $dir != . && -d $dir ]]; do
                real_dir "$PWD/${dir#./}" || exit 1
                empty=$(find "$dir" -maxdepth 0 -type d -empty -printf x) || exit 1
                [[ -n $empty ]] || break
                rmdir -- "$dir" || exit 1
                dir=${dir%/*}
            done
        done
    )
}
audit() {
    local proof line found failed=0
    [[ $policy != never && $log == */audit.log ]] || return 0
    local sel=(. -xdev -maxdepth 1 -regextype posix-extended -type f -regex './audit\.log\.[0-9]+' ! -newermt "@$cutoff")
    found=$(find "${sel[@]}" -printf x -quit) || return 1
    [[ -n $found ]] || return 0
    proof=$(evidence) || proof=
    if [[ $policy == forwarded && -z $proof ]]; then
        printf 'B\0'
        [[ $mode == scan ]]
        return
    fi
    printf 'E %s\0' "${proof:-none}"
    open_ids || return 1
    # Only direct children, oldest write first. Ask the daemon to resume even after a partial clean.
    find "${sel[@]}" -printf '%T@ %p\0' | sort -zn | (
        local any=0
        while IFS= read -r -d '' line; do
            find "${line#* }" -xdev -maxdepth 0 -type f ! -newermt "@$cutoff" \
                -execdir /bin/bash -c 'copies "$@"' disk-copies {} + || failed=1
            [[ -e ${line#* } ]] || any=1
        done
        if [[ $mode == clean && $any == 1 ]]; then resume || failed=1; fi
        exit "$failed"
    )
}
temporary() {
    local days=$1 n out files bytes after left mins
    local prune=()
    local seconds
    seconds=$(date +%s) || return 1
    (( pinned )) && days=$((days+(seconds-now+86399)/86400))
    out=$(tmp_run "$mode" "$PWD" "$days" "${tmp_keep[@]}") || return 1
    read -r files bytes after left <<< "${out#"$PWD $base "}"
    [[ $files =~ ^[0-9]+$ && $bytes =~ ^[0-9]+$ ]] || return 1
    if [[ $mode == clean ]]; then
        printf 'T %s %s %s %s\0' "$((files-after))" "$((bytes-left))" "$days" "$PWD"
        (( after == 0 ))
        return
    fi
    printf 'T %s %s %s %s\0' "$files" "$bytes" "$days" "$PWD"
    # Exclude the same files from the mount's biggest five.
    mins=${TMP_CLEAN_TEST_MINUTES:-$((days * 1440))}
    for n in "${tmp_keep[@]}"; do prune+=(-name "$n" -prune -o); done
    find "$PWD" -xdev -mindepth 1 "${prune[@]}" -type f -amin +"$mins" -mmin +"$mins" -cmin +"$mins" -printf 'X %p\0'
}

folder() (
    local path="$root${1%/}" action=$2 days=$3
    covered "$path" || { (( $? == 2 )) && exit 0; exit 1; }
    cd -P -- "$path" && [[ $PWD == "$path" ]] || exit 1
    printf 'C %s\0' "$kind"
    cutoff=$((now-days*86400))
    "$action" "$days"
)
run_kind() {
    local i dir failed=0
    if [[ $kind == audit || $kind == rotated ]]; then (( audit_conf_ok )) || return 1; fi
    case "$kind" in
        tmp) for ((i=0;i<${#tmp[@]};i+=2)); do
                 folder "${tmp[i]}" temporary "${tmp[i+1]}" || failed=1
             done ;;
        dnf) for dir in /var/cache/{dnf,yum,libdnf5}; do folder "$dir" cache 0 || failed=1; done ;;
        journal) folder /var/log/journal journals "$journal_days" || failed=1 ;;
        rotated) folder /var/log rotated "$log_days" || failed=1 ;;
        crash) for dir in /var/crash /var/lib/systemd/coredump /var/spool/abrt; do
                   folder "$dir" crashes "$crash_days" || failed=1
               done ;;
        audit) folder "$audit_dir" audit "$audit_days" || failed=1 ;;
    esac
    return "$failed"
}
# A lost forwarding route stops the approved run before any other kind can delete files.
if [[ ( $pinned == 1 || $mode == clean ) && ,$kinds, == *,audit,* && $policy == forwarded ]]; then
    proof=$(evidence) && [[ -n $proof ]] || {
        echo 'SA-DISK-02: audit forwarding not found - check forwarding and plan again.' >&2; exit 1
    }
fi
space() { df -B1 --output=used,avail,pcent -- "$base" | tail -1; }
{
    printf 'N %s %s\0' "$now" "$audit_dir"
    printf 'D %s\0' "$(space)"
    for kind in tmp dnf journal rotated crash audit; do
        [[ ,$kinds, == *,"$kind",* ]] || continue
        failed=0
        run_kind || failed=1
        printf 'R %s %s %s\0' "$kind" "$failed" "$(space)"
    done
    if [[ $mode == scan && $biggest == 1 ]]; then
        timeout 30 find "$base" -xdev -type f -printf 'L %s %p\0' 2>/dev/null || printf 'P\0'
    fi
} | awk -v RS='\0' -v root="$root" '
    $1=="D" {used=$2; print "df", $2, $3, $4}
    $1=="N" {print "plan", substr($0,3)}
    $1=="H" {print "folder", substr($0,3)}
    $1=="C" {covered[$2]=1}
    $1=="B" {print "blocked"}
    $1=="E" {proof=$2}
    $1=="F" {
        k=$2; count[k]++; bytes[k]+=$4
        if (!old || $3<old) old=$3
        if ($3>new) new=$3
        sub(/^F [^ ]+ [0-9]+ [0-9]+ /,""); skip[$0]=k
    }
    $1=="T" {
        count["tmp"]+=$2; bytes["tmp"]+=$3
        if ($2>0) {days=$4; sub(/^T [0-9]+ [0-9]+ [0-9]+ /,""); print "tmp", days, substr($0,length(root)+1)}
    }
    $1=="X" {skip[substr($0,3)]="tmp"}
    $1=="R" {
        printf "kind %s %d %d %.0f %.0f %.0f %s %s %s\n", $2, covered[$2], $3, count[$2], bytes[$2],
            (used>$4 ? used-$4 : 0), (old ? strftime("%Y-%m-%d",old) : "-"), (new ? strftime("%Y-%m-%d",new) : "-"), (proof ? proof : "-")
        failed[$2]=$3; used=$4; old=new=0; last=$6
    }
    $1=="P" {print "partial"}
    $1=="L" && (n<5 || $2+0>size[5]) {
        b=$2+0; sub(/^L [0-9]+ /,""); if ($0 in skip && !failed[skip[$0]]) next
        if (n<5) n++
        for (i=n; i>1 && b>size[i-1]; i--) {size[i]=size[i-1]; path[i]=path[i-1]}
        size[i]=b; path[i]=substr($0,length(root)+1)
    }
    END {
        print "after", last
        for (i=1;i<=n;i++) {gsub(/[^[:print:]]|[{}]/,"?",path[i]); printf "big %.0f %s\n",size[i],path[i]}
    }'
