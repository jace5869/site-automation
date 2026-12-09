#!/usr/bin/env bash
# Podman - the PCP reader (site_podman_perf) against a REAL pmlogger archive (1.163.0): a throw-away AlmaLinux 9 container
# installs pcp, runs pmcd + pmlogger without systemd for ~3.5 minutes under CPU/disk/network load, then the module runs in it.
# Checks: rc ok and no note, per-minute points for cpu/memory/load/disk/net, no negative or NaN values, CPU 0-100,
# memory used <= physmem, filesystem mounts present; second run with cursor = last minute: no duplicates; after pmlogger stops and
# the archive is gone: note "PCP not on this host" (not an error). Only the container this run started is removed, by its ID.
# Skipped (exit 0) when there is no podman/docker, no image or no network.
#   bash tests/podman/run_pcp_real_test.sh   (PCP_TEST_IMAGE=..., PCP_TEST_SECONDS=210, PCP_TEST_RUNTIME=...)
set -u
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
mod="$repo/roles/podman_inventory/library/site_podman_perf.py"
image="${PCP_TEST_IMAGE:-quay.io/almalinuxorg/almalinux:9}"
secs="${PCP_TEST_SECONDS:-210}"
rt=${PCP_TEST_RUNTIME:-$(command -v podman || command -v docker || true)}
[ -n "$rt" ] || { echo "skip - no podman or docker"; exit 0; }
"$rt" image exists "$image" 2>/dev/null || "$rt" image inspect "$image" >/dev/null 2>&1 || { echo "skip - no image $image ($rt pull it)"; exit 0; }
case "$rt" in *podman) rtc=("$rt" --cgroup-manager=cgroupfs) ;; *) rtc=("$rt") ;; esac
work="$(mktemp -d)"
cid=""
cleanup() { [ -n "$cid" ] && "${rtc[@]}" rm -f -v "$cid" >/dev/null 2>&1; rm -rf "${work:?}"; }
trap cleanup EXIT
fails=0
ok() { echo "ok   - $1"; }
bad() { echo "FAIL - $1"; fails=$((fails + 1)); }

cid=$("${rtc[@]}" run -d --network host --name "sa-pcp-real-test-$$" "$image" sleep 1500) || { echo "skip - container did not start"; exit 0; }
ex() { "${rtc[@]}" exec "$cid" bash -c "$1"; }
ex 'dnf -y install pcp pcp-system-tools python3 python3-pip procps-ng >/tmp/dnf.log 2>&1 && pip3 install -q ansible-core==2.15.13 >>/tmp/dnf.log 2>&1' \
    || { echo "skip - pcp or ansible-core could not be installed (no network?)"; exit 0; }
"${rtc[@]}" cp "$mod" "$cid:/tmp/site_podman_perf.py" || { echo "ABORT - cannot copy the module"; exit 1; }
# pmcd + pmlogger without systemd, pmcd on its own port (PMCD_PORT, so it cannot clash with a pmcd on the host; the host network
# namespace gives it real interfaces). The config comes from pmlogconf, the same default a service would write.
ex 'export PMCD_PORT=44399; H=$(hostname); D=/var/log/pcp/pmlogger/$H; mkdir -p $D; chown pcp:pcp $D
    /usr/libexec/pcp/lib/pmcd start >/tmp/pmcd.log 2>&1; sleep 2
    pmlogconf -c /tmp/pm.conf >/dev/null 2>&1
    cd $D; (nohup pmlogger -h localhost -c /tmp/pm.conf -t 10sec -l /tmp/pmlogger.log $D/$(date +%Y%m%d.%H.%M) >/dev/null 2>&1 &)
    sleep 3; ls $D/*.index >/dev/null' || { echo "ABORT - pmlogger did not start"; ex 'tail -5 /tmp/pmcd.log /tmp/pmlogger.log' 2>&1; exit 1; }
# load while it records: CPU, direct disk writes, network (the curl is best effort)
ex "(nohup sh -c 'end=\$((\$(date +%s)+$secs)); while [ \$(date +%s) -lt \$end ]; do dd if=/dev/zero of=/tmp/l bs=1M count=64 oflag=direct 2>/dev/null; python3 -c \"import time;t=time.time()
while time.time()-t<4: pass\"; curl -s -o /dev/null https://example.com; done' >/dev/null 2>&1 &)"
echo "recording for ${secs}s ..."
sleep "$secs"
ex 'sleep 5; true'

run() {  # $1 = cursor, $2 = output file in the container
    ex "echo '{\"ANSIBLE_MODULE_ARGS\":{\"hours\":1,\"cursor\":$1,\"archive_dir\":\"/var/log/pcp/pmlogger\"}}' | python3 /tmp/site_podman_perf.py > $2"
}
check() {  # $1 = first|second|gone ; $2 = file ; $3 = cursor of the first run
"${rtc[@]}" exec -i "$cid" python3 - "$1" "$2" "${3:-0}" <<'EOPY'
import json, math, sys
mode, path, cursor = sys.argv[1], sys.argv[2], int(sys.argv[3])
d = json.load(open(path))
errs = []
def fail(m):
    errs.append(m)
if d.get("failed"):
    fail("module failed: %s" % d.get("msg"))
if mode == "gone":
    if d.get("note") != "PCP not on this host" or d.get("points"):
        fail("note %r points %d" % (d.get("note"), len(d.get("points", []))))
    print("; ".join(errs) or "ok")
    sys.exit(1 if errs else 0)
if d.get("note"):
    fail("note: %s" % d["note"])
pts = d.get("points", [])
by = {}
for t, metric, inst, v in pts:
    if not isinstance(v, (int, float)) or math.isnan(v) or math.isinf(v) or v < 0:
        fail("bad value %s %s %r" % (metric, t, v))
    by.setdefault((metric, inst), []).append((t, v))
    if t % 60:
        fail("time %s not on a minute" % t)
for k, rows in by.items():
    if len({t for t, _ in rows}) != len(rows):
        fail("duplicate minutes in %s" % (k,))
if mode == "first":
    names = {m for m, _ in by}
    for m in ("cores", "user", "sys", "wait", "cpu_total", "physmem", "available", "cached", "used", "load", "read_bytes", "write_bytes", "in.bytes", "out.bytes"):
        if m not in names:
            fail("no %s points (have %s)" % (m, sorted(names)))
    for m in ("cpu_total", "user", "sys", "wait"):
        for t, v in by.get((m, ""), []):
            if v > 100.01:
                fail("%s %s above 100: %s" % (m, t, v))
    phys = max([v for _, v in by.get(("physmem", ""), [])] or [0])
    for m in ("used", "available", "cached"):
        for t, v in by.get((m, ""), []):
            if v > phys + 1e-6:
                fail("%s %s above physmem: %s > %s" % (m, t, v, phys))
    if not d.get("mounts", {}).get("filesystems"):
        fail("no filesystem mounts")
    minutes = sorted({t for (m, _), rows in by.items() if m == "cpu_total" for t, _ in rows})
    if len(minutes) < 2:
        fail("fewer than 2 cpu minutes: %d" % len(minutes))
    print("points=%d minutes=%d metrics=%s" % (len(pts), len(minutes), sorted(names)))
    print("LAST %d" % (minutes[-1] if minutes else 0))
else:
    first = json.load(open(path + ".first"))
    seen = {(m, i, t) for t, m, i, _ in first.get("points", [])}
    for t, m, i, _ in pts:
        if t <= cursor:
            fail("point %s at %s not after cursor %s" % (m, t, cursor))
        if (m, i, t) in seen:
            fail("duplicate of first run: %s %s" % (m, t))
print("; ".join(errs) or "ok")
sys.exit(1 if errs else 0)
EOPY
}

run 0 /tmp/p1.json && ok "run 1 exits ok" || bad "run 1 failed"
out=$(check first /tmp/p1.json) && ok "run 1 points: $(echo "$out" | head -1)" || bad "run 1 content: $out"
last=$(echo "$out" | sed -n 's/^LAST //p')
if [ -n "${last:-}" ] && [ "$last" != 0 ]; then
    ex 'cp /tmp/p1.json /tmp/p2.json.first'
    run "$last" /tmp/p2.json && ok "run 2 (cursor $last) exits ok" || bad "run 2 failed"
    r=$(check second /tmp/p2.json "$last") && ok "run 2 has no duplicates" || bad "run 2 content: $r"
else
    bad "run 2 skipped: no last minute"
fi
# archive gone: not an error, a note
ex 'for p in $(pgrep -x pmlogger); do kill $p; done; sleep 2; rm -rf /var/log/pcp/pmlogger/*'
run 0 /tmp/p3.json && ok "run 3 exits ok" || bad "run 3 failed"
r=$(check gone /tmp/p3.json) && ok "no archive: note PCP not on this host" || bad "no archive: $r"
echo
[ "$fails" -eq 0 ] && { echo "PASS - PCP reader against a real archive"; exit 0; }
echo "FAIL - $fails check(s) failed"; exit 1
