#!/usr/bin/env bash
# Run the SQLite search contract against a disposable MySQL 8.4 with strict grouping.
set -euo pipefail
cd "$(dirname "$0")/../.."
image=${DEMANDS_MYSQL_IMAGE:-docker.io/library/mysql:8.4}
py=${DEMANDS_MYSQL_PYTHON:-python3}
command -v podman >/dev/null || { echo "skip - no podman"; exit 0; }
podman image exists "$image" || { echo "skip - pull $image first"; exit 0; }
"$py" -c 'import pymysql, cryptography' || { echo "skip - install PyMySQL and cryptography"; exit 0; }

rt=(podman --cgroup-manager=cgroupfs)
export MYSQL_PASSWORD="Test-Only-writer-$$"
cid=$("${rt[@]}" run -d --name "sa-demand-search-$$" -p 127.0.0.1::3306 \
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

case = TestDemandsStoreSQLite("test_search_contract")
case.store = ds.DemandsStore(connect)
case.assertEqual(case.store.ensure_schema(), (True, ""))
case.test_search_contract()
print("PASS - demands search on MySQL")

# Exercise the review SQL with the same disposable database and strict mode.
store = case.store
num = "DMNDN9999998"
case.assertEqual(store.create_demand(dict(number=num, title="SITEA", ea_lead="Lead"), "Viewer")[0], 201)
store.apply_sn_snapshots([dict(number=num, state="Draft", assignment_group="SITEA")])
store.add_attachment(num, b"Pilot", "pilot.txt", "Uploader")
store.cache_attachment_text(lambda *args: ("read", "Pilot", ""), number=num)
store.signal_reviews(2)
case.assertEqual((store.claim_reviews(), store.claim_reviews()), (2, 0))
case.assertIn(num, store.act_queue(10000, live=True)[0])
data = store.act_input(num, full=True, live=True)
case.assertEqual(data["files"][0][6], "Pilot")
src = dict(trigger="auto", model_timeout=180)
rid = store.start_review(num, 0, data["input_hash"], src)
with case.assertRaisesRegex(ValueError, "already running"):
    store.start_review(num, 0, data["input_hash"], dict(trigger="manual"))
store.review_parts(num, rid, 2)
store.finish_review(num, rid, "fake", dict(summary="Pilot", fields=[dict(field="Scope", suggest="Pilot")]),
                    coverage=dict(read=[], not_read=[]))
case.assertEqual(store.ready_review(num)["sources"]["parts"], 2)
case.assertEqual(set(store.get_demand(num, "Viewer")["mention_users"]), {"Lead", "Uploader"})
case.assertEqual(store.decide_review(num, dict(review_id=rid, fields=["Scope"], decision="accept"), "Viewer")[0], 200)
case.assertFalse(store.act_input(num, live=True)["changed"])
print("PASS - live demand review on MySQL")
PY
