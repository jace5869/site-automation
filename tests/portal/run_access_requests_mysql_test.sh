#!/usr/bin/env bash
# Ask for access requests on a disposable MySQL 8.4, with only the grants the CHANGELOG names.
set -euo pipefail
cd "$(dirname "$0")/../.."
image=${DEMANDS_MYSQL_IMAGE:-docker.io/library/mysql:8.4}
py=${DEMANDS_MYSQL_PYTHON:-python3}
command -v podman >/dev/null || { echo "skip - no podman"; exit 0; }
podman image exists "$image" || { echo "skip - pull $image first"; exit 0; }
"$py" -c 'import pymysql, cryptography' || { echo "skip - install PyMySQL and cryptography"; exit 0; }

rt=(podman --cgroup-manager=cgroupfs)
export MYSQL_ROOT_PASSWORD="Test-Only-root-$$"
cid=$("${rt[@]}" run -d --name "sa-access-req-$$" -p 127.0.0.1::3306 \
    -e MYSQL_ROOT_PASSWORD -e MYSQL_DATABASE=site_reports "$image")
trap '"${rt[@]}" rm -f -v "${cid:?}" >/dev/null' EXIT
port=$("${rt[@]}" port "$cid" 3306/tcp)
"$py" - "${port##*:}" <<'PY'
import os
import sys
import time
import pymysql

sys.path.insert(0, "roles/site_portal_stack/files")
import access_requests as ar

pw = os.environ["MYSQL_ROOT_PASSWORD"]


def connect(user="portal_ro"):
    return pymysql.connect(host="127.0.0.1", port=int(sys.argv[1]), user=user, password=pw,
                           database="site_reports", charset="utf8mb4", connect_timeout=3)


for attempt in range(120):
    try:
        db = connect("root")
        break
    except pymysql.MySQLError:
        if attempt == 119:
            raise
        time.sleep(1)
with db.cursor() as cur:
    cur.execute("SELECT VERSION(), @@SESSION.sql_mode")
    version, mode = cur.fetchone()
    print(version, mode)
    assert "ONLY_FULL_GROUP_BY" in mode.split(",") and "STRICT_TRANS_TABLES" in mode.split(",")
    cur.execute("CREATE USER portal_ro@'%%' IDENTIFIED BY %s", (pw,))
    cur.execute("GRANT SELECT, CREATE, INSERT, UPDATE ON site_reports.portal_access_requests TO portal_ro@'%'")
db.close()

now = [1000000.0]
store = ar.Store(connect, clock=lambda: now[0], max_per_window=5)
first = store.submit("ONE.USER.1", "page", "vi", "VI & NetApp", "länger " * 40 + "\U0001f600")
now[0] += 1
second = store.submit("TWO.USER.2", "template", "VM - snapshot report", "VM - snapshot report")
try:
    store.submit("ONE.USER.1", "page", "vi", "VI & NetApp")
    raise SystemExit("a second open request was accepted")
except ar.DuplicateRequestError:
    pass
assert [r["id"] for r in store.list_for_user("ONE.USER.1")] == [first["id"]]
assert store.list_for_user("ONE.USER.1")[0]["reason"] == first["reason"]
done = store.decide(first["id"], "done", "ADMIN.USER.9", "added")
assert (done["status"], done["decided_by"], done["decision_note"]) == ("done", "ADMIN.USER.9", "added")
assert store.decide(first["id"], "declined", "ADMIN.USER.9") is None
assert [r["id"] for r in store.list_all()] == [second["id"], first["id"]]         # open ones first
assert [r["id"] for r in store.list_all("done")] == [first["id"]]
now[0] += 1
assert store.submit("ONE.USER.1", "page", "vi", "VI & NetApp")["id"] != first["id"]    # decided: may ask again
assert len(ar.Store(connect).list_all()) == 3                                      # a restarted portal: the table is there
print("PASS - access requests on MySQL")
PY
