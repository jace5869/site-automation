#!/usr/bin/env bash
# Local cached image only. No published ports or network. Root only provisions the disposable database.
set -euo pipefail
cd "$(dirname "$0")/../.."
image=${VM_METRICS_DB_IMAGE:-docker.io/library/mysql:8.4}      # also run it with mysql:8.0 and mariadb:10.6
rt=(podman --cgroup-manager=cgroupfs)
"${rt[@]}" image exists "$image" || { echo "$image unavailable locally"; exit 1; }
python3 -c 'import pymysql, cryptography'
export MYSQL_ROOT_PASSWORD="Test-Only-root-$$"
export VM_TEST_SOCKET
sockdir=$(mktemp -d)
chmod 755 "$sockdir"
VM_TEST_SOCKET="$sockdir/mysql.sock"
cid=$("${rt[@]}" run --pull=never --network=none -d --name "sa-vm-metrics-$$" \
    -v "$sockdir:/var/run/mysqld:Z" -e MYSQL_ROOT_PASSWORD -e MYSQL_DATABASE=site_reports "$image" \
    --socket=/var/run/mysqld/mysql.sock)
trap '"${rt[@]}" rm -f -v "${cid:?}" >/dev/null; podman unshare rm -rf "${sockdir:?}"' EXIT
# The entrypoint runs a temporary server while it sets up accounts. Wait for the final exec.
for attempt in {1..120}; do
    if "${rt[@]}" exec "$cid" grep -qxE "mysqld|mariadbd" /proc/1/comm; then break; fi
    sleep 1
done
python3 - <<'PY'
import datetime as dt
import os
import sys
import time
import pymysql

sys.path.insert(0, "tests")
from test_vm_metrics import bench, db, exercise_rows, read, center, NOW, DAY

from test_vm_rightsize_db import inventory, samples, PARAMS
import site_vmware_rightsize as rs

def connect(user, password):
    return pymysql.connect(unix_socket=os.environ["VM_TEST_SOCKET"], user=user, password=password,
                           database="site_reports", charset="utf8mb4", connect_timeout=3)

for attempt in range(120):
    try:
        root = connect("root", os.environ["MYSQL_ROOT_PASSWORD"])
        break
    except pymysql.MySQLError:
        if attempt == 119:
            raise
        time.sleep(1)

pw = "Test-Only-writer"
with root.cursor() as cur:
    cur.execute("SELECT VERSION(), @@SESSION.sql_mode")
    version, mode = cur.fetchone()
    print(version, mode)
    assert "STRICT_TRANS_TABLES" in mode
    cur.execute("CREATE USER 'report_writer'@'%%' IDENTIFIED BY %s", (pw,))
    cur.execute("GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES, CREATE VIEW, SHOW VIEW "
                "ON site_reports.* TO 'report_writer'@'%'")
    cur.execute("CREATE USER 'report_reader'@'%%' IDENTIFIED BY %s", (pw,))
    cur.execute("GRANT SELECT ON site_reports.* TO 'report_reader'@'%'")
root.close()

conn = connect("report_writer", pw)
assert db.schema(conn, False) == (False, False)
assert db.schema(conn, True) == (True, True)
assert db.schema(conn, True) == (True, False)
assert db.schema(conn, False) == (True, False)
exercise_rows(conn)
assert db.stats(conn)["days"] == 0
bench(conn)
assert db.stats(conn)["days"] == 1
assert len(db.latest(conn, "vc")) == 3000
result = read(center(1, (300, 1800, 7200)), {}, lambda batch: db.write(conn, batch), NOW)
assert result["written"] == 37, result
assert {k: v["days"] for k, v in db.stats(conn)["intervals"].items()} == {"300": 1, "1800": 7, "7200": 30}
assert db.latest(conn, "vc")["vm-0"][300] == NOW
# The reader takes a VM only with readings for half of its last 3 days: half a day more beside the collector's own day.
db.write(conn, {("vc", "vm-0", DAY - dt.timedelta(days=1), 300):
                (dict(name="app0000", cpus=8, memory_mb=16384), dict(cpu=samples(1000, 144), mem=samples(2500, 144)))})
conn.close()
print("PASS - VM performance history as report_writer")
conn = connect("report_reader", pw)
assert db.schema(conn, False, require_version=True) == (True, False)
done = inventory()
got = rs.read_history(conn, done, dict(PARAMS, min_days=1), NOW)
assert got == 1, (got, done[0][1]["vms"][0]["stats"])
st = done[0][1]["vms"][0]["stats"]
assert st["interval"] == 300 and st["samples"] == 432 and st["cpu_p95"] > 0, st
assert st["year_cpu_day"] == 91 and st["mem_p95"] > 0, st
conn.close()
print("PASS - right-sizing read of collector rows as report_reader")

conn = connect("report_writer", pw)
assert db.schema(conn, False, table=db.ARIA_TABLE) == (False, False)
assert db.schema(conn, True, table=db.ARIA_TABLE) == (True, True)
assert db.schema(conn, True, table=db.ARIA_TABLE) == (True, False)
cur = conn.cursor()
cur.execute("SELECT * FROM vm_metric_day WHERE vm_uuid='vm-0' ORDER BY utc_day,step_seconds")
original = cur.fetchall()
# Two collector days (including a half-day) win whole. The older day has only coarse collector rows.
# 1.205.0: Aria rows carry MHz and active KB; percentages count only with the size that day.
aria = {("vc", "vm-0", DAY - dt.timedelta(days=i), 300):
        (dict(name="app0000", cpus=8, memory_mb=16384), dict(cpu=samples(7500), mhz=samples(15000), active=samples(4194304)))
        for i in range(3)}
assert db.write(conn, aria, table=db.ARIA_TABLE, commit=False) == 3
conn.rollback()
assert db.aria_days(conn, DAY - dt.timedelta(days=5), DAY) == set()
assert db.write(conn, aria, table=db.ARIA_TABLE) == 3
assert db.write(conn, aria, table=db.ARIA_TABLE) == 0
assert db.aria_days(conn, DAY - dt.timedelta(days=5), DAY) == {("vc", DAY - dt.timedelta(days=i)) for i in range(3)}
reader = connect("report_reader", pw)
tables = db.history_tables(reader)
assert tables == [db.TABLE, db.ARIA_TABLE]
done = inventory()
assert rs.read_history(reader, done, dict(PARAMS, min_days=1, history_tables=tables), NOW) == 1
st = done[0][1]["vms"][0]["stats"]
assert st["samples"] == 432 + 288 and st["history_sources"] == ["vCenter collector", "Aria Operations"], st
reader.close()
# An Aria table without its version row (an interrupted first Import): left out with one line, collector kept.
cur = conn.cursor()
cur.execute("DELETE FROM schema_version WHERE component='vm_metrics_aria'")
conn.commit()
reader = connect("report_reader", pw)
notes = []
assert db.history_tables(reader, notes) == [db.TABLE] and len(notes) == 1, notes
reader.close()
cur.execute("INSERT INTO schema_version (component,version,applied_at) VALUES ('vm_metrics_aria',1,UTC_TIMESTAMP())")
conn.commit()
assert db.prune(conn, "vc", DAY + dt.timedelta(days=101), 100, 400, table=db.ARIA_TABLE) == [0, 3]
assert db.prune(conn, "vc", DAY + dt.timedelta(days=401), 100, 400, table=db.ARIA_TABLE) == [3, 0]
cur.execute("SELECT * FROM vm_metric_day WHERE vm_uuid='vm-0' ORDER BY utc_day,step_seconds")
assert cur.fetchall() == original
conn.close()
print("PASS - separate Aria schema, repeat import, whole-day selection and independent pruning")

# 1.207.0: verify all daily-only ops_vm_history SQL queries under MySQL 8.4 ONLY_FULL_GROUP_BY as report_reader
import types
sys.path.insert(0, "roles/site_portal_stack/files")
import ops_vm_history as vmh
cfg = types.SimpleNamespace(
    report_db={"host": "sock"},
    tz=dt.timezone.utc,
    tz_name="Europe/Berlin",
    vm_metrics_summary_days=400,
    vm_rightsize_limits={},
    wall_opts={},
)
view = {
    "sources": {
        "vcenter:vc01.sitea.corp.example.mil": {
            "state": "ok",
            "vc_uuid": "vc",
            "snap": {
                "vc_uuid": "vc",
                "hosts": [{"name": "esx01.sitea.corp.example.mil", "cluster": "PROD", "cpu_mhz": 2500}],
                "vms": [
                    {"id": "vm-0", "name": "app0000", "vm_uuid": "vm-0", "host": "esx01.sitea.corp.example.mil",
                     "power": "poweredOn", "vcpu": 8, "mem_mb": 16384},
                ],
            },
        }
    }
}
def r_connect():
    return connect("report_reader", pw)
for days in (7, 30):
    code, doc = vmh.list_history(r_connect, "%s", view, cfg, "USER1", days=days, now=NOW)
    assert code == 200 and doc["ok"] and len(doc["vms"]) >= 1, (days, code, doc)
    assert "p95" not in doc
for rk in ("7d", "30d", "100d"):
    code, doc = vmh.vm_detail(r_connect, "%s", view, cfg, "USER1", "vm-0", range_key=rk, now=NOW)
    assert code == 200 and doc["ok"] and doc["vm"]["name"] == "app0000", (rk, code, doc)
    assert "p95" not in doc
# F3 smoke: 4 CPU-high days + 1 separate memory-high day => Days over (all) == 5 under ONLY_FULL_GROUP_BY
conn_f3 = connect("report_writer", pw)
f3_batch = {}
for i in range(7):
    d = DAY - dt.timedelta(days=i)
    cpu_v = 9200 if i <= 3 else 3000
    mem_v = 9400 if i == 4 else 4000
    f3_batch[("vc", "vm-f3", d, 300)] = (
        dict(name="app-f3", cpus=4, memory_mb=16384, host_mhz=2500),
        dict(cpu=samples(cpu_v, 288), mhz=samples(cpu_v, 288), mem=samples(mem_v, 288)),
    )
db.write(conn_f3, f3_batch)
conn_f3.close()
f3_view = {
    "sources": {
        "vcenter:vc01.sitea.corp.example.mil": {
            "state": "ok", "vc_uuid": "vc",
            "snap": {
                "vc_uuid": "vc",
                "hosts": [{"name": "esx01.sitea.corp.example.mil", "cluster": "PROD", "cpu_mhz": 2500}],
                "vms": [{"id": "vm-f3", "name": "app-f3", "vm_uuid": "vm-f3",
                         "host": "esx01.sitea.corp.example.mil", "power": "poweredOn", "vcpu": 4, "mem_mb": 16384}],
            },
        }
    }
}
code_f3, doc_f3 = vmh.list_history(r_connect, "%s", f3_view, cfg, "USER1", days=7, now=NOW)
f3_vm = next(v for v in doc_f3["vms"] if v["vm_uuid"] == "vm-f3")
assert code_f3 == 200 and f3_vm["over"]["cpu"] == 4 and f3_vm["over"]["mem"] == 1 and f3_vm["over"]["all"] == 5, f3_vm
# Float division parity check (ready_p95=1438559, 4 vCPU, 7200s -> 4.99, not 5.00)
conn_w = connect("report_writer", pw)
cur_w = conn_w.cursor()
cur_w.execute(
    "SELECT ROUND((1438559 * 1e0) / (7200 * 10e0 * 4), 2)"
)
assert float(cur_w.fetchone()[0]) == 4.99
conn_w.close()
print("PASS - ops_vm_history MySQL 8.4 ONLY_FULL_GROUP_BY + F3 distinct days + float division smoke as report_reader")
PY
