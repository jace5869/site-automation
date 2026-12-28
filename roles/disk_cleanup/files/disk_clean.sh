#!/bin/bash
# disk_clean.sh scan|clean MOUNT KINDS AUDIT JOURNAL_DAYS LOG_DAYS CRASH_DAYS AUDIT_DAYS
#   KEEP_COUNT NAME... TMP_KEEP_COUNT NAME... [TMP_DIR DAYS ...]
# NUL records go to awk. Only totals and the five biggest paths go back to Ansible.
set -uo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
root=
mode=$1 mount=$2 kinds=$3 policy=$4 journal_days=$5 log_days=$6 crash_days=$7 audit_days=$8
shift 8
case "$mode" in scan|clean) ;; *) exit 2 ;; esac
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
now=$(date +%s)
audit_dir=/var/log/audit audit_conf_ok=1
setting() {
    [[ -f $1 && $(realpath -e -- "$1") == "$1" ]] || return 1
    awk -F= -v key="$2" '{sub(/#.*/, ""); gsub(/^[ \t]+|[ \t]+$/, "", $1)}
        tolower($1)==key {v=$2; gsub(/^[ \t]+|[ \t]+$/, "", v)} END {print v}' "$1"
}
conf="$root/etc/audit/auditd.conf"
if [[ -e $conf || -L $conf ]]; then
    log=$(setting "$conf" log_file) || audit_conf_ok=0
    if [[ -n $log ]]; then
        [[ $log == /*/* && $log != *'/../'* && $log != *'/./'* && $log != *'//'* ]] || audit_conf_ok=0
        audit_dir=${log%/*}
    fi
fi

# One rsyslog file that sends to another host: 1. A line for other facilities only (mail.* @@relay) is no evidence.
sends() {
    awk '{sub(/#.*/, ""); line=tolower($0)}
        line ~ /^[ \t]*((auth|authpriv|cron|daemon|ftp|kern|lpr|mail|news|uucp)(,[a-z]+)*\.[^ \t;]+;?)+[ \t]/ {next}
        line ~ /(^|[ \t])@@?(\([^)]*\))?[[:alnum:]_.[]/ && line !~ /@@?(\([^)]*\))?(localhost|127\.|\[::1\])/ {ok=1}
        {s=s " " line}
        END {exit !(ok || s ~ /action[ \t]*\([^)]*type[ \t]*=[ \t]*"?omfwd"?[ \t)]/)}' "$1"
}
evidence() {
    local dir plugin remote f reads=0 files=() rules=()
    for f in "$root/etc/rsyslog.conf" "$root"/etc/rsyslog.d/*.conf; do
        [[ -f $f && $(realpath -e -- "$f") == "$f" ]] || continue
        rules+=("$f")
        awk -v file="$audit_dir/audit.log" '{sub(/#.*/, ""); s=s " " $0}
            END {exit !(tolower(s) ~ /type[ \t]*=[ \t]*"?imfile/ && index(s, "\"" file "\""))}' "$f" && reads=1
    done
    for dir in "$root/etc/audit" "$root/etc/audisp"; do
        for plugin in au-remote audisp-remote; do
            [[ $(setting "$dir/plugins.d/$plugin.conf" active) == yes ]] || continue
            remote=$(setting "$dir/audisp-remote.conf" remote_server)
            [[ -n $remote ]] || remote=$(setting "$dir/plugins.d/$plugin.conf" remote_server)
            if [[ $remote =~ ^[[:alnum:]_.:-]+$ && $remote != localhost && $remote != 127.* && $remote != ::1 ]]; then
                echo audisp-remote; return
            fi
        done
        [[ $reads == 1 || $(setting "$dir/plugins.d/syslog.conf" active) == yes ||
           $(setting "$dir/plugins.d/au-syslog.conf" active) == yes ]] || continue
        for f in "${rules[@]}"; do
            if sends "$f"; then echo syslog+rsyslog; return; fi
        done
    done
    dir="$root/opt/splunkforwarder"
    [[ -z $root || -x $root/bin/pgrep ]] || return 1
    real_dir "$dir" && pgrep -x splunkd >/dev/null || return
    for f in "$dir"/etc/{system,apps/*}/{local,default}/inputs.conf; do
        [[ -f $f && $(realpath -e -- "$f") == "$f" ]] || continue
        files+=("$f")
    done
    # A local disabled stanza must not be overridden by an enabled example in defaults.
    (( ${#files[@]} )) || return 1
    awk -v folder="$audit_dir" '
        {sub(/^[ \t]+/, ""); sub(/[ \t]+$/, "")}
        /^\[/ {sub(/\/(\*|audit\.log\*?)?\]$/, "]"); section=$0
            if (section=="[monitor://" folder "]" || (section=="[monitor:///var/log]" && index(folder,"/var/log/")==1))
                watched[section]=1}
        /^disabled[ \t]*=/ && tolower($0) !~ /=[ \t]*(0|false|no)$/ {off[section]=1}
        END {for (s in watched) if (!off[s]) {print "Splunk"; exit}}' "${files[@]}"
}
resume() {
    local pid
    [[ -z $root || -x $root/bin/auditctl ]] || return 1
    auditctl --signal resume >/dev/null 2>&1 && return
    [[ -z $root ]] || return 1
    pid=$(pgrep -x auditd)
    [[ $pid =~ ^[1-9][0-9]*$ ]] && kill -USR2 "$pid"
}

# find calls this in the file's own directory, in batches. Compare device and inode, including
# descriptors opened through another name. A vanished descriptor is normal on a busy server.
copies() {
    local f id size stamp name failed=0
    declare -A opened=()
    while IFS= read -r id; do
        if [[ $id =~ ^[0-9]+:[0-9]+$ ]]; then
            opened[$id]=1
        elif (( EUID == 0 )) && [[ $id != *"No such file or directory" ]]; then
            return 1
        fi
    done < <(find /proc/[0-9]*/fd -mindepth 1 -maxdepth 1 -exec stat -Lc '%d:%i' -- {} + 2>&1)
    (( ${#opened[@]} )) || return 1
    for f in "$@"; do
        [[ -f $f && ! -L $f ]] || continue
        read -r id size stamp < <(stat -c '%d:%i %s %Y' -- "$f") || continue
        [[ ! ${opened[$id]+x} && $stamp -lt $cutoff ]] || continue
        name="${PWD%/}/${f#./}"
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
    plain_tree || return 1
    find . -xdev -type f -printf "F dnf 0 %s $PWD/%P\0" || return 1
    [[ $mode == clean ]] || return 0
    [[ -n $(find . -xdev -type f -printf x -quit) ]] || return 0
    if [[ -z $root || -x $root/bin/dnf5 ]] && command -v dnf5 >/dev/null; then
        timeout 120 dnf5 --no-plugins --setopt=system_cachedir="$PWD" --setopt=cachedir="$PWD" clean all >/dev/null
    elif [[ -z $root || -x $root/bin/dnf ]] && command -v dnf >/dev/null; then
        timeout 120 dnf --noplugins --setopt=cachedir="$PWD" clean all >/dev/null
    else
        [[ -z $root || -x $root/bin/yum ]] || return 1
        timeout 120 yum --noplugins --setopt=cachedir="$PWD" clean all >/dev/null
    fi
}
journals() {
    local dir failed=0
    for dir in . ./*; do
        [[ -d $dir && ! -L $dir ]] || continue
        (
            local path="$PWD/${dir#./}"
            [[ $dir != . ]] || path=$PWD
            on_mount "$path" || exit 0
            local sel=("$path" -xdev -maxdepth 1 -type f -name '*@*.journal' ! -newermt "@$cutoff")
            [[ -n $(find "${sel[@]}" -printf x -quit) ]] || exit 0
            find "${sel[@]}" -printf 'F journal 0 %s %p\0' || exit 1
            if [[ $mode == clean ]]; then
                cd -P -- "$path" && [[ $PWD == "$path" ]] || exit 1
                [[ -z $root || -x $root/bin/journalctl ]] || exit 1
                timeout 120 journalctl --directory="$PWD" --vacuum-time="${journal_days}d" >/dev/null 2>&1
            fi
        ) || failed=1
    done
    return "$failed"
}
rotated() {
    local n prune=(-path ./audit -o -path ./journal)
    if [[ $audit_dir == /var/log/* ]]; then prune+=(-o -path "./${audit_dir#/var/log/}"); fi
    for n in "${keep[@]}"; do prune+=(-o -name "$n"); done
    find . -xdev -regextype posix-extended \( "${prune[@]}" \) -prune -o \
        -type f ! -newermt "@$cutoff" \
        ! -regex '.*/(wtmp|btmp|lastlog|faillog|tallylog|audit\.log).*' \
        -regex '.*/[^/]+((-([0-9]{8})|\.[0-9]+)(\.(gz|xz|bz2|zst))?|\.log\.(gz|xz|bz2|zst))' \
        -execdir /bin/bash -c 'copies "$@"' disk-copies {} +
}
crashes() {
    local sel=(. -xdev -type f ! -newermt "@$cutoff")
    find "${sel[@]}" -printf "F crash 0 %s $PWD/%P\0" || return 1
    if [[ $mode == clean ]]; then
        find "${sel[@]}" -execdir rm -- {} + || return 1
        find . -xdev -mindepth 1 -depth -type d -empty ! -newermt "@$cutoff" -execdir rmdir -- {} +
    fi
}
audit() {
    local proof line failed=0
    [[ $policy != never && ${log:-/var/log/audit/audit.log} == */audit.log ]] || return 0
    local sel=(. -xdev -maxdepth 1 -regextype posix-extended -type f -regex './audit\.log\.[0-9]+' ! -newermt "@$cutoff")
    [[ -n $(find "${sel[@]}" -printf x -quit) ]] || return 0
    proof=$(evidence)
    if [[ $policy == forwarded && -z $proof ]]; then
        printf 'B\0'
        [[ $mode == scan ]]
        return
    fi
    printf 'E %s\0' "${proof:-none}"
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
    on_mount "$path" || exit 0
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
space() { df -B1 --output=used,avail,pcent -- "$base" | tail -1; }
{
    printf 'D %s\0' "$(space)"
    for kind in tmp dnf journal rotated crash audit; do
        [[ ,$kinds, == *,"$kind",* ]] || continue
        failed=0
        run_kind || failed=1
        printf 'R %s %s %s\0' "$kind" "$failed" "$(space)"
    done
    if [[ $mode == scan ]]; then
        timeout 30 find "$base" -xdev -type f -printf 'L %s %p\0' 2>/dev/null || printf 'P\0'
    fi
} | awk -v RS='\0' -v root="$root" '
    $1=="D" {used=$2; print "df", $2, $3, $4}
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
