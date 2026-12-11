#!/usr/bin/env bash
# Podman - container inventory's report-DB writer against a real MySQL 8.4 (1.162.1; PODMAN_DB_TEST_IMAGE=...mariadb:10.6 for
# MariaDB): the writer module site_podman_db with report_writer and the grants of docs/REPORT_DATABASE.md. Run 1 has the
# same event twice in one batch (MySQL 8 refused "ON DUPLICATE KEY UPDATE event_id=event_id" there with error 1869), run 2
# repeats run 1's events plus a new one. Checks: both runs written, each event stored once, run 2's new event added.
# The container's name and port come from variables; only the container this run started is removed, by its ID. Skipped (exit 0) when
# there is no podman or docker, no image or no PyMySQL.
#   bash tests/podman/run_podman_db_test.sh   (ANSIBLE_PLAYBOOK=..., PODMAN_DB_TEST_NAME=..., PODMAN_DB_TEST_PORT=18690)
set -u
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
ap="${ANSIBLE_PLAYBOOK:-ansible-playbook}"
py="${PODMAN_DB_TEST_PYTHON:-$(command -v python3)}"
image="${PODMAN_DB_TEST_IMAGE:-docker.io/library/mysql:8.4}"
case "$image" in *mariadb*) srv_opts=() ;; *) srv_opts=(--tls-version=) ;; esac
dbport="${PODMAN_DB_TEST_PORT:-18690}"
name="${PODMAN_DB_TEST_NAME:-sa-podman-db-test}"
rt=${PODMAN_DB_TEST_RUNTIME:-$(command -v podman || command -v docker || true)}
[ -n "$rt" ] || { echo "skip - no podman or docker"; exit 0; }
"$py" -c "import pymysql, cryptography" 2>/dev/null || { echo "skip - PyMySQL and cryptography are not installed for $py"; exit 0; }
"$rt" image exists "$image" 2>/dev/null || "$rt" image inspect "$image" >/dev/null 2>&1 || { echo "skip - no image $image ($rt pull it)"; exit 0; }
case "$rt" in *podman) rtc=("$rt" --cgroup-manager=cgroupfs) ;; *) rtc=("$rt") ;; esac
work="$(mktemp -d)"
root="Test-Only-root-$$"
wpw="Test-Only-writer-$$"
cid=""
cleanup() { [ -n "$cid" ] && "${rtc[@]}" rm -f -v "$cid" >/dev/null 2>&1; rm -rf "${work:?}"; }
trap cleanup EXIT
fails=0
ok() { echo "ok   - $1"; }
bad() { echo "FAIL - $1"; fails=$((fails + 1)); }

cid=$("${rtc[@]}" run -d --name "$name" -e "MYSQL_ROOT_PASSWORD=$root" -e "MARIADB_ROOT_PASSWORD=$root" -e MYSQL_DATABASE=site_reports \
    -e MARIADB_DATABASE=site_reports -p "127.0.0.1:$dbport:3306" "$image" "${srv_opts[@]}") \
    || { echo "ABORT - the database did not start (a container named $name already there? PODMAN_DB_TEST_NAME=...)"; exit 1; }
# the writer's grant is read from docs/REPORT_DATABASE.md, so the doc and this test cannot drift apart
grant=$(command grep -m1 -o 'GRANT SELECT, INSERT, UPDATE, DELETE, CREATE[A-Z ,]*' "$repo/docs/REPORT_DATABASE.md")
"$py" - "$dbport" "$root" "$wpw" "$grant" <<'EOPY' || { echo "ABORT - database not ready"; "${rtc[@]}" logs "$name" 2>&1 | tail -5; exit 1; }
import sys, time, pymysql
for _ in range(150):
    try:
        c = pymysql.connect(host="127.0.0.1", port=int(sys.argv[1]), user="root", password=sys.argv[2], ssl_disabled=True, autocommit=True)
        break
    except Exception:
        time.sleep(1)
else:
    sys.exit(1)
cur = c.cursor()
cur.execute("CREATE USER 'report_writer'@'%%' IDENTIFIED BY '%s'" % sys.argv[3])
cur.execute(sys.argv[4].strip().rstrip(",") + " ON site_reports.* TO 'report_writer'@'%'")
EOPY

printf 'all:\n  hosts:\n    localhost: {ansible_connection: local, ansible_python_interpreter: %s}\n' "$py" > "$work/inv.yml"
# one event, the same event again (same host, owner and text: one identity), and in run 2 a new one
cat > "$work/play.yml" <<'EOYML'
- hosts: localhost
  gather_facts: false
  vars:
    ev_a: {Type: container, ID: "aaaaaaaaaaaa", Status: start, time: 1767225600}
    ev_b: {Type: container, ID: "aaaaaaaaaaaa", Status: died, time: 1767225660}
    ev_c: {Type: container, ID: "aaaaaaaaaaaa", Status: start, time: 1767225720}
    owner: {containers: [{name: web, id: "aaaaaaaaaaaa", state: running}], images: [], volumes: [], errors: [],
            event_until: "2026-01-01T00:02:00Z", read_at: "2026-01-01T00:02:00Z"}
  tasks:
    - name: write run {{ run }}
      site_podman_db:
        host: 127.0.0.1
        port: "{{ dbport }}"
        database: site_reports
        user: report_writer
        password: "{{ wpw }}"
        tls: false
        hosts:
          app01:
            root: "{{ owner | combine({'events': ([ev_a, ev_b, ev_a] if run | int == 1 else [ev_a, ev_b, ev_c])}) }}"
        job: "{{ run }}"
        performance:
          app01:
            points:
              - ["{{ minute | int }}", cpu_total, "", 25.0]
              - ["{{ minute | int }}", cpu_total, "", 26.0]
        settings: {interval: 5}
        days: 7
EOYML
minute=$(( $(date +%s) / 60 * 60 ))
for run in 1 2; do
    out=$(cd "$work" && ANSIBLE_LIBRARY="$repo/roles/podman_inventory/library" ANSIBLE_MODULE_UTILS="$repo/plugins/module_utils" \
          ANSIBLE_STDOUT_CALLBACK=default "$ap" -i inv.yml play.yml -e "minute=$minute run=$run dbport=$dbport wpw=$wpw" 2>&1)
    if echo "$out" | command grep -q 'failed=0'; then ok "run $run written"
    else bad "run $run: $(echo "$out" | command grep -o 'SA-PODINV-[^"]*' | head -1)"; fi
done
counts=$("$py" - "$dbport" "$root" <<'EOPY'
import sys, pymysql
c = pymysql.connect(host="127.0.0.1", port=int(sys.argv[1]), user="root", password=sys.argv[2], database="site_reports", ssl_disabled=True)
cur = c.cursor()
out = []
for sql in ("SELECT COUNT(*) FROM podman_run", "SELECT COUNT(*) FROM podman_event", "SELECT COUNT(*) FROM podman_container",
            "SELECT COUNT(*) FROM podman_perf WHERE value=26"):
    cur.execute(sql)
    out.append(str(cur.fetchone()[0]))
print(" ".join(out))
EOPY
)
[ "$counts" = "2 3 2 1" ] && ok "2 runs, 3 events stored once each, a container row per run, one repeated PCP minute" || bad "runs/events/containers: $counts (want 2 3 2 1)"
[ "$fails" -eq 0 ] && echo "PASS: podman inventory writer on $image" || { echo "FAILED: $fails"; exit 1; }
