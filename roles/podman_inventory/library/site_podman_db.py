#!/usr/bin/python
import datetime
import json
import re

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils import site_report_db as db
from ansible.module_utils.site_podman import bounded_summary


KINDS = ("owner", "container", "image", "volume", "event")


def save(cur, hosts, job, opts, days):
    cur.execute("SELECT @@max_allowed_packet")
    packet = int(cur.fetchone()[0])
    cur.execute("INSERT INTO podman_run (read_at, job, settings) VALUES (UTC_TIMESTAMP(), %s, %s)", (job, json.dumps(opts)))
    rid = cur.lastrowid
    findings = {}
    for host, owners in hosts.items():
        findings[host] = []
        for owner, snapshot in owners.items():
            for kind in KINDS:
                if kind == "owner":
                    rows = [{k: snapshot.get(k) for k in ("errors", "notes", "disk", "memory_bytes", "event_until", "read_at", "pcp")}]
                else:
                    rows = snapshot.get(kind + "s", [])
                event = kind == "event"
                columns = "run_id,host,owner," + ("container_id," if event else "") + "payload"
                placeholders = "(%s,%s,%s," + ("%s," if event else "") + "%s)"
                prefix = "INSERT INTO podman_" + kind + " (" + columns + ") VALUES "
                suffix = " ON DUPLICATE KEY UPDATE run_id=run_id" if event else ""
                sql = prefix + placeholders + suffix
                overhead = len(prefix + suffix) + 2
                batch, size = [], overhead
                for row in rows:
                    args = (rid, host, owner)
                    if event:
                        cid = row.get("ID") if row.get("Type") == "container" else None
                        args += (cid if isinstance(cid, str) and re.fullmatch(r"[a-f0-9]{12,64}", cid) else None,)
                    if kind == "container":
                        row = row.copy()
                        row.pop("log_preview", None)
                        row.pop("last_health", None)  # 1.162.0: no health output text is stored
                        # Worst case MySQL string escaping doubles the ASCII JSON size.
                        room = packet - overhead - len(cur.mogrify(placeholders, args + ("",)).encode("utf-8"))
                        row = bounded_summary(row, min(16384, room // 2))
                    args += (json.dumps(row),)
                    length = len(cur.mogrify(placeholders, args).encode("utf-8")) + 1
                    if kind == "container" and overhead + length >= packet:
                        # Keep a browsable row even on a server with a very small packet limit.
                        row = {k: row[k] for k in ("id", "name", "state", "health") if k in row}
                        row["command"] = "... truncated"
                        args = args[:-1] + (json.dumps(row),)
                        length = len(cur.mogrify(placeholders, args).encode("utf-8")) + 1
                    if overhead + length >= packet:
                        raise ValueError("podman_%s row exceeds max_allowed_packet" % kind)
                    if size + length >= packet and batch:
                        cur.executemany(sql, batch)
                        batch, size = [], overhead
                    batch.append(args)
                    size += length
                    if kind == "container":
                        findings[host].append(dict(id="container:%s:%s" % (owner, row["id"]), kind="container",
                                                   host=host, title="%s/%s" % (owner, row["name"]),
                                                   severity="warning" if row.get("health") == "unhealthy" else "info",
                                                   data=row))
                if batch:
                    cur.executemany(sql, batch)
    cutoff = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(days=max(1, days))
    cur.execute("DELETE FROM podman_run WHERE read_at < %s", (cutoff,))
    return findings


def main():
    m = AnsibleModule(argument_spec=dict(db.ARGS, hosts=dict(type="dict", default={}), job=dict(type="int", default=0),
                                         settings=dict(type="dict", default={}), days=dict(type="int", default=7),
                                         performance=dict(type="dict", default={}), cursors=dict(type="bool", default=False)), supports_check_mode=True)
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
            cur.execute("SHOW TABLES LIKE 'podman_perf'")
            perf = {}
            if cur.fetchone():
                cur.execute("SELECT host,MAX(minute) FROM podman_perf GROUP BY host")
                perf = dict(cur.fetchall())
            m.exit_json(changed=False, reads=cursors, perf=perf)
        if m.check_mode:
            m.exit_json(changed=False)
        cur.execute("CREATE TABLE IF NOT EXISTS podman_run (id BIGINT PRIMARY KEY AUTO_INCREMENT, read_at DATETIME NOT NULL, "
                    "job BIGINT, settings LONGTEXT, INDEX(read_at)) " + db.TABLE_OPTS)
        event_hash = "UNHEX(SHA2(CONCAT_WS(CHAR(0),host,owner,payload),256))"
        unique_event = "event_hash BINARY(32) GENERATED ALWAYS AS (" + event_hash + ") STORED, UNIQUE KEY event_identity(event_hash)"
        for kind in KINDS:
            event_columns = ("event_id BIGINT AUTO_INCREMENT PRIMARY KEY, container_id VARCHAR(64), "
                             "INDEX(host, owner, container_id, event_id), " + unique_event + ", " if kind == "event" else "")
            cur.execute("CREATE TABLE IF NOT EXISTS podman_" + kind + " (run_id BIGINT NOT NULL, host VARCHAR(255), "
                        "owner VARCHAR(128), payload LONGTEXT NOT NULL, " + event_columns + "FOREIGN KEY(run_id) REFERENCES podman_run(id) "
                        "ON DELETE CASCADE) " + db.TABLE_OPTS)
        cur.execute("SHOW INDEX FROM podman_event WHERE Key_name='event_identity'")
        if not cur.fetchone():
            # Upgrade an existing snapshot database, keeping the oldest copy of each event.
            cur.execute("DELETE newer FROM podman_event newer JOIN podman_event older ON newer.host=older.host "
                        "AND newer.owner=older.owner AND BINARY newer.payload=BINARY older.payload AND newer.event_id>older.event_id")
            cur.execute("ALTER TABLE podman_event ADD " + unique_event.replace(", UNIQUE", ", ADD UNIQUE"))
        cur.execute("CREATE TABLE IF NOT EXISTS podman_perf (host VARCHAR(255) NOT NULL, minute BIGINT NOT NULL, "
                    "metric VARCHAR(32) NOT NULL, instance VARCHAR(255) NOT NULL, value DOUBLE NOT NULL, "
                    "PRIMARY KEY(host,minute,metric,instance), INDEX(minute)) " + db.TABLE_OPTS)
        cur.execute("CREATE TABLE IF NOT EXISTS podman_perf_status (host VARCHAR(255) PRIMARY KEY, read_at BIGINT NOT NULL, "
                    "mount_at BIGINT NOT NULL, mounts LONGTEXT NOT NULL) " + db.TABLE_OPTS)
        if m.params["performance"]:
            cur.execute("SELECT @@max_allowed_packet")
            cur.max_stmt_length = min(cur.max_stmt_length, int(cur.fetchone()[0]) - 1)
        for host, result in m.params["performance"].items():
            owner = m.params["hosts"].get(host, {}).get("root")
            if owner is not None:
                owner["pcp"] = {"note": result.get("note", "")}
            if not result.get("note"):
                mounts = result.get("mounts") or {}
                cur.execute("INSERT INTO podman_perf_status(host,read_at,mount_at,mounts) VALUES (%s,UNIX_TIMESTAMP(),%s,%s) "
                            "ON DUPLICATE KEY UPDATE read_at=UNIX_TIMESTAMP(), mounts=IF(VALUES(mount_at)>mount_at, "
                            "VALUES(mounts),mounts), mount_at=GREATEST(mount_at,VALUES(mount_at))",
                            (host, mounts.get("time", 0), json.dumps(mounts.get("filesystems", {}))))
            points = [(host, *point) for point in result.get("points", [])]
            if points:
                cur.executemany("INSERT INTO podman_perf (host,minute,metric,instance,value) VALUES (%s,%s,%s,%s,%s) "
                                "ON DUPLICATE KEY UPDATE value=VALUES(value)", points)
        cur.execute("DELETE FROM podman_perf WHERE minute < UNIX_TIMESTAMP() - %s", (86400 * max(1, m.params["days"]),))
        cur.execute("DELETE FROM podman_perf_status WHERE read_at < UNIX_TIMESTAMP() - %s", (86400 * max(1, m.params["days"]),))
        findings = save(cur, m.params["hosts"], m.params["job"], m.params["settings"], m.params["days"])
        conn.commit()
        m.exit_json(changed=True, findings=findings)
    except Exception as exc:
        m.fail_json(msg="SA-PODINV-03: check the report database credential and table grants. Cause: " + db.explain(exc, m.params).splitlines()[0])
    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    main()
