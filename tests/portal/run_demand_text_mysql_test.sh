#!/usr/bin/env bash
# Run the SQLite attachment text contract against a disposable MySQL 8.4 with strict grouping.
set -euo pipefail
cd "$(dirname "$0")/../.."
image=${DEMANDS_MYSQL_IMAGE:-docker.io/library/mysql:8.4}
py=${DEMANDS_MYSQL_PYTHON:-python3}
command -v podman >/dev/null || { echo "skip - no podman"; exit 0; }
podman image exists "$image" || { echo "skip - pull $image first"; exit 0; }
"$py" -c 'import pymysql, cryptography' || { echo "skip - install PyMySQL and cryptography"; exit 0; }

rt=(podman --cgroup-manager=cgroupfs)
export MYSQL_PASSWORD="Test-Only-writer-$$"
cid=$("${rt[@]}" run -d --name "sa-demand-text-$$" -p 127.0.0.1::3306 \
    -e MYSQL_RANDOM_ROOT_PASSWORD=yes -e MYSQL_DATABASE=site_reports -e MYSQL_USER=report_writer \
    -e MYSQL_PASSWORD "$image")
trap '"${rt[@]}" rm -f "${cid:?}" >/dev/null' EXIT
port=$("${rt[@]}" port "$cid" 3306/tcp)
"$py" - "${port##*:}" <<'PY'
import os
import sys
import time
import pymysql

sys.path.insert(0, "tests")
from test_demands_store import TestDemandsStoreSQLite, ds


def connect():
    return pymysql.connect(host="127.0.0.1", port=int(sys.argv[1]), user="report_writer",
                           password=os.environ["MYSQL_PASSWORD"], database="site_reports",
                           charset="utf8mb4", connect_timeout=3)


for attempt in range(120):
    try:
        db = connect()
        break
    except pymysql.MySQLError:
        if attempt == 119:
            raise
        time.sleep(1)
try:
    with db.cursor() as cur:
        cur.execute("SELECT VERSION(), @@SESSION.sql_mode")
        version, mode = cur.fetchone()
        print(version, mode)
        if "ONLY_FULL_GROUP_BY" not in mode.split(","):
            raise RuntimeError("ONLY_FULL_GROUP_BY is required")
finally:
    db.close()

case = TestDemandsStoreSQLite("test_attachment_text_contract")
case.store = ds.DemandsStore(connect)
case.assertEqual(case.store.ensure_schema(), (True, ""))
case.test_attachment_text_contract()
print("PASS - demand text on MySQL")
PY
