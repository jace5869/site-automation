#!/usr/bin/env bash
# Keep the sync transaction open while a second Demands connection starts and writes.
set -euo pipefail
cd "$(dirname "$0")/../.."
image=${DEMANDS_MYSQL_IMAGE:-docker.io/library/mysql:8.4}
py=${DEMANDS_MYSQL_PYTHON:-python3}
command -v podman >/dev/null || { echo "skip - no podman"; exit 0; }
podman image exists "$image" || { echo "skip - need local $image"; exit 0; }
"$py" -c 'import pymysql, cryptography' || { echo "skip - install PyMySQL and cryptography"; exit 0; }

rt=(podman --cgroup-manager=cgroupfs)
export MYSQL_PASSWORD="Test-Only-writer-$$"
tmp=$(mktemp -d)
cid=
cleanup() {
    if [[ -n "$cid" ]]; then "${rt[@]}" rm -f "${cid:?}" >/dev/null; fi
    rm -rf "${tmp:?}"
}
trap cleanup EXIT
# Private parent, shared socket directory for the container's mysql user. No TCP port.
mkdir -m 777 "$tmp/socket"
cid=$("${rt[@]}" run -d --pull=never --network=none --name "sa-demand-lock-$$" \
    -v "$tmp/socket:/run/lock-test:Z" \
    -e MYSQL_RANDOM_ROOT_PASSWORD=yes -e MYSQL_DATABASE=site_reports -e MYSQL_USER=report_writer \
    -e MYSQL_PASSWORD "$image" --socket=/run/lock-test/mysql.sock)
"$py" - "$tmp/socket/mysql.sock" <<'PY'
import os
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
import pymysql

sys.path.insert(0, "tests")
from test_demands_store import DB_WAIT_MESSAGE, ds, sp


def connect():
    return pymysql.connect(unix_socket=sys.argv[1], user="report_writer", password=os.environ["MYSQL_PASSWORD"],
                           database="site_reports", charset="utf8mb4", connect_timeout=3,
                           read_timeout=sp.AD_DB_READ_TIMEOUT, write_timeout=30, autocommit=False)


# The image starts a temporary server with --skip-networking during initialization.
for attempt in range(120):
    try:
        with connect() as db, db.cursor() as cur:
            cur.execute("SELECT @@global.skip_networking")
            if not cur.fetchone()[0]:
                break
    except pymysql.MySQLError:
        if attempt == 119:
            raise
    time.sleep(1)
else:
    raise RuntimeError("MySQL did not finish initialization")

case = unittest.TestCase()
store = ds.DemandsStore(connect, lock_wait=sp.DEMANDS_LOCK_WAIT)
case.assertEqual(store.ensure_schema(), (True, ""))
num = "DMNDN0000001"
case.assertEqual(store.create_demand(dict(number=num, title="SITEA"), "Writer")[0], 201)
insert = ("INSERT INTO demand_attachments "
          "(demand_number,file_name,size_bytes,sha256,file_bytes,uploaded_by,uploaded_at,source) "
          "VALUES (%s,%s,1,'x',X'41','servicenow-sync',%s,'servicenow')")


def lock_row(conn, cur, sq):
    return store._lock_demand_row(conn, cur, sq, num)


with connect() as sync, sync.cursor() as cur:
    cur.execute(insert, (num, "first.txt", ds.utc_now()))
    first = cur.lastrowid
    sync.commit()

    cur.execute("SELECT number FROM demands WHERE number=%s FOR UPDATE", (num,))
    case.assertEqual(cur.fetchone(), (num,))
    cur.execute("UPDATE demand_attachments SET sn_note='saving' WHERE id=%s", (first,))
    case.assertEqual(cur.rowcount, 1)
    cur.execute(insert, (num, "second.txt", ds.utc_now()))

    start = time.monotonic()
    case.assertEqual(ds.DemandsStore(connect, lock_wait=sp.DEMANDS_LOCK_WAIT).ensure_schema(), (True, ""))
    case.assertLess(time.monotonic() - start, 5)

    start = time.monotonic()
    with case.assertRaises(pymysql.err.OperationalError) as caught:
        store._run(lock_row)
    elapsed = time.monotonic() - start
    case.assertEqual(caught.exception.args[0], 1205)
    case.assertEqual(ds._explain_db_err(caught.exception), DB_WAIT_MESSAGE)
    case.assertGreaterEqual(elapsed, sp.DEMANDS_LOCK_WAIT - 1)
    case.assertLess(elapsed, sp.AD_DB_READ_TIMEOUT)
    sync.commit()

    # A sync that finishes after the old 10 s limit must still let the page save.
    cur.execute("SELECT number FROM demands WHERE number=%s FOR UPDATE", (num,))
    case.assertEqual(cur.fetchone(), (num,))
    with ThreadPoolExecutor(max_workers=1) as pool:
        edit = pool.submit(store.update_demand, num, {"title": "SITEA edited"}, "Writer")
        time.sleep(12)
        case.assertFalse(edit.done())
        sync.commit()
        status, result = edit.result()
        case.assertEqual(status, 200, result)
    case.assertEqual(store.get_demand(num)["demand"]["title"], "SITEA edited")

case.assertEqual(ds.DemandsStore(connect, lock_wait=sp.DEMANDS_LOCK_WAIT).ensure_schema(), (True, ""))
case.assertEqual(store._run(lock_row), (num,))
case.assertEqual(len(store.get_demand(num)["attachments"]), 2)
print("PASS - Demands schema during sync, 1205 / SA-DEM-03 after %.1fs, edit stored after 12s" % elapsed)
PY
