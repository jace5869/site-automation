#!/usr/bin/python
import datetime
import json
import re

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils import site_report_db as db


KINDS = ("owner", "container", "image", "volume", "event")


def save(cur, hosts, job, opts, days):
    cur.execute("INSERT INTO podman_run (read_at, job, settings) VALUES (UTC_TIMESTAMP(), %s, %s)", (job, json.dumps(opts)))
    rid = cur.lastrowid
    findings = {}
    for host, owners in hosts.items():
        findings[host] = []
        for owner, snapshot in owners.items():
            for kind in KINDS:
                if kind == "owner":
                    rows = [{k: snapshot.get(k) for k in ("errors", "disk", "memory_bytes", "event_until", "read_at")}]
                else:
                    rows = snapshot.get(kind + "s", [])
                for row in rows:
                    if kind == "event":
                        cid = row.get("ID") if row.get("Type") == "container" else None
                        cid = cid if isinstance(cid, str) and re.fullmatch(r"[a-f0-9]{12,64}", cid) else None
                        cur.execute("INSERT INTO podman_event (run_id, host, owner, container_id, payload) VALUES (%s,%s,%s,%s,%s)",
                                    (rid, host, owner, cid, json.dumps(row)))
                        continue
                    cur.execute("INSERT INTO podman_" + kind + " (run_id, host, owner, payload) VALUES (%s,%s,%s,%s)",
                                (rid, host, owner, json.dumps(row)))
                    if kind == "container":
                        findings[host].append(dict(id="container:%s:%s" % (owner, row["id"]), kind="container",
                                                   host=host, title="%s/%s" % (owner, row["name"]),
                                                   severity="warning" if row["health"] == "unhealthy" else "info",
                                                   data={k: v for k, v in row.items() if k != "log_preview"}))
    cutoff = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(days=max(1, days))
    cur.execute("DELETE FROM podman_run WHERE read_at < %s", (cutoff,))
    return findings


def main():
    m = AnsibleModule(argument_spec=dict(db.ARGS, hosts=dict(type="dict", default={}), job=dict(type="int", default=0),
                                         settings=dict(type="dict", default={}), days=dict(type="int", default=7),
                                         cursors=dict(type="bool", default=False)), supports_check_mode=True)
    conn = None
    try:
        conn, _ = db.connect(m.params)
        cur = conn.cursor()
        if m.params["cursors"]:
            cur.execute("SELECT host,owner,MAX(JSON_UNQUOTE(JSON_EXTRACT(payload,'$.event_until'))) "
                        "FROM podman_owner WHERE JSON_TYPE(JSON_EXTRACT(payload,'$.event_until'))='STRING' GROUP BY host,owner")
            cursors = {}
            for host, owner, ts in cur.fetchall():
                cursors.setdefault(host, {})[owner] = ts
            m.exit_json(changed=False, reads=cursors)
        if m.check_mode:
            m.exit_json(changed=False)
        cur.execute("CREATE TABLE IF NOT EXISTS podman_run (id BIGINT PRIMARY KEY AUTO_INCREMENT, read_at DATETIME NOT NULL, "
                    "job BIGINT, settings LONGTEXT, INDEX(read_at)) " + db.TABLE_OPTS)
        for kind in KINDS:
            event_columns = ("event_id BIGINT AUTO_INCREMENT PRIMARY KEY, container_id VARCHAR(64), "
                             "INDEX(host, owner, container_id, event_id), " if kind == "event" else "")
            cur.execute("CREATE TABLE IF NOT EXISTS podman_" + kind + " (run_id BIGINT NOT NULL, host VARCHAR(255), "
                        "owner VARCHAR(128), payload LONGTEXT NOT NULL, " + event_columns + "FOREIGN KEY(run_id) REFERENCES podman_run(id) "
                        "ON DELETE CASCADE) " + db.TABLE_OPTS)
        findings = save(cur, m.params["hosts"], m.params["job"], m.params["settings"], m.params["days"])
        conn.commit()
        m.exit_json(changed=True, findings=findings)
    except Exception as exc:
        if m.params["cursors"] and exc.args and exc.args[0] == 1146:
            m.exit_json(changed=False, reads={})
        m.fail_json(msg="SA-PODINV-03: check the report database credential and table grants. Cause: " + db.explain(exc, m.params))
    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    main()
