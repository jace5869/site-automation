#!/usr/bin/env bash
# Ask ACT history on a disposable MySQL 8.4: tables of an older portal, with only the grants the CHANGELOG names.
set -euo pipefail
cd "$(dirname "$0")/../.."
image=${DEMANDS_MYSQL_IMAGE:-docker.io/library/mysql:8.4}
py=${DEMANDS_MYSQL_PYTHON:-python3}
command -v podman >/dev/null || { echo "skip - no podman"; exit 0; }
podman image exists "$image" || { echo "skip - pull $image first"; exit 0; }
"$py" -c 'import pymysql, cryptography' || { echo "skip - install PyMySQL and cryptography"; exit 0; }

rt=(podman --cgroup-manager=cgroupfs)
export MYSQL_ROOT_PASSWORD="Test-Only-root-$$"
cid=$("${rt[@]}" run -d --name "sa-ask-store-$$" -p 127.0.0.1::3306 \
    -e MYSQL_ROOT_PASSWORD -e MYSQL_DATABASE=site_reports "$image")
trap '"${rt[@]}" rm -f -v "${cid:?}" >/dev/null' EXIT
port=$("${rt[@]}" port "$cid" 3306/tcp)
"$py" - "${port##*:}" <<'PY'
import os
import sys
import time
import pymysql

sys.path.insert(0, "roles/site_portal_stack/files")
import ask_store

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
old = "a" * 32
page = ask_store.Store.scope("ONE.USER.1", "report", "patch/report.html")
with db.cursor() as cur:
    cur.execute("SELECT VERSION(), @@SESSION.sql_mode")
    version, mode = cur.fetchone()
    print(version, mode)
    assert "ONLY_FULL_GROUP_BY" in mode.split(",") and "STRICT_TRANS_TABLES" in mode.split(",")
    cur.execute("CREATE USER portal_ro@'%%' IDENTIFIED BY %s", (pw,))
    cur.execute("""CREATE TABLE ask_act_log (
        id CHAR(32) PRIMARY KEY, at VARCHAR(32) NOT NULL, user CHAR(64) NOT NULL,
        page_kind VARCHAR(12) NOT NULL, page_key CHAR(64) NOT NULL,
        question_masked TEXT NOT NULL, answer_chars INTEGER NOT NULL,
        model VARCHAR(255) NOT NULL, status VARCHAR(32) NOT NULL, seconds INTEGER NOT NULL,
        INDEX ask_page (page_key, page_kind, at))""")
    cur.execute("""CREATE TABLE ask_act_history (
        id CHAR(32) PRIMARY KEY, answer_masked MEDIUMTEXT NOT NULL,
        saved INTEGER NOT NULL DEFAULT 0, rating INTEGER NOT NULL DEFAULT 0)""")
    cur.execute("INSERT INTO ask_act_log VALUES (%s,'2026-12-01T08:00:00+00:00',%s,%s,%s,'old question',10,'m','ok',3)",
                (old, *page))
    cur.execute("INSERT INTO ask_act_history VALUES (%s,'old answer',1,1)", (old,))
    cur.execute("GRANT SELECT, CREATE, INSERT ON site_reports.ask_act_log TO portal_ro@'%'")
    cur.execute("GRANT SELECT, CREATE, INSERT, UPDATE ON site_reports.ask_act_history TO portal_ro@'%'")
db.commit()

store = ask_store.Store(connect)
try:
    store.record(page, "q", "m", "ok", 1, "a")
    raise SystemExit("the update passed without the ALTER grant")
except pymysql.MySQLError as exc:
    assert exc.args[0] == 1142, exc                                     # ALTER denied: SA-ASK-06 on the page
with db.cursor() as cur:
    for table in ("ask_act_log", "ask_act_history"):
        cur.execute("GRANT ALTER ON site_reports." + table + " TO portal_ro@'%'")
# The same portal process goes on after the grant.
new = store.record(page, "länger \U0001f600", "m", "ok", 2.7, "new answer", read_at="2026-12-27 20:00",
                   cards_json='[{"kind": "summary"}]')
rows = {r["id"]: r for r in store.history(page)}
assert set(rows) == {old, new} and rows[old]["answer"] == "old answer" and rows[old]["cards_json"] is None
assert rows[new]["cards_json"] and rows[new]["question"].endswith("\U0001f600")
assert store.get_previous(page, new, "2026-12-27 20:00") == "new answer"
assert store.get_previous(page, new, "2026-12-27 21:00") is None and store.get_previous(page, old, "") is None

vm = ask_store.Store.scope("ONE.USER.1", "vmware", "live")
seen = store.record(vm, "copies?", "m", "ok", 1, "table", req_pages=("snapmirror",))
assert [r["id"] for r in store.history(vm, allowed_pages=("ops", "snapmirror"))] == [seen]
assert store.history(vm, allowed_pages=("ops",)) == []
assert store.update(vm, seen, False, 1, allowed_pages=("ops",)) == "forbidden"
assert store.update(page, new, False, -1) is True
store.record(page, "too long", "m", "timeout", 180)
assert store.admin_counts() == {"total": 4, "helpful": 1, "unhelpful": 1, "errors": 1}, store.admin_counts()
assert [r["id"] for r in store.admin_list(rating="unhelpful", status="ok", page_kind="report")] == [new]
assert len(store.admin_list(status="errors")) == 1
assert len(ask_store.Store(connect).history(page)) == 2                  # a restarted portal: nothing left to change
db.close()
print("PASS - Ask ACT history on MySQL")
PY
