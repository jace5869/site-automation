"""Operations Podman snapshot, read through the portal's report database credential."""
import json
import re


def size(value):
    m = re.fullmatch(r"\s*([\d.]+)\s*([kmgt]?i?b)?\s*", str(value), re.I)
    if not m:
        return None
    unit = (m[2] or "b").lower()
    return float(m[1]) * (1024 if "i" in unit else 1000) ** ("bkmgt".index(unit[0]))


def events(connect, host, owner, cid, mark="%s"):
    """Read recent events for this owner's immutable container ID across retained runs."""
    if not host or not owner or not re.fullmatch(r"[a-f0-9]{12,64}", cid):
        return 400, {"error": "Select a host, owner and container ID."}
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute(("SELECT payload FROM podman_event WHERE host=%s AND owner=%s AND container_id=%s "
                     "ORDER BY event_id DESC LIMIT 501").replace("%s", mark), (host, owner, cid))
        rows = [json.loads(row[0]) for row in cur.fetchall()]
        return 200, {"events": [r for r in rows[:500] if r.get("Type") == "container"], "limited": len(rows) > 500}
    finally:
        conn.close()


def read(connect, mark="%s"):
    conn = connect()
    try:
        cur = conn.cursor()
        if mark == "%s":
            conn.rollback()
            cur.execute("START TRANSACTION READ ONLY")
        cur.execute("SELECT id,read_at,job,settings FROM podman_run ORDER BY read_at DESC,id DESC LIMIT 1")
        run = cur.fetchone()
        if not run:
            return {"hosts": [], "message": "Waiting for the first Podman inventory."}
        hosts = {}
        for kind in ("owner", "container", "image", "volume"):
            cur.execute("SELECT host,owner,payload FROM podman_" + kind + " WHERE run_id=" + mark, (run[0],))
            for host, owner, payload in cur.fetchall():
                h = hosts.setdefault(host, dict(name=host, owners=[], containers=[], images=[], volumes=[]))
                row = dict(json.loads(payload), owner=owner)
                if kind == "container":
                    row.pop("log_preview", None)
                    if "health_exit_code" not in row:
                        row.pop("last_health", None)
                h[kind + "s"].append(row)
        for h in hosts.values():
            h["containers"].sort(key=lambda c: (c.get("health") != "unhealthy", c.get("state") != "restarting", c["name"]))
            errors = [e for row in h["owners"] for e in row.get("errors") or []]
            h["partial"] = any("rootless owners not discovered" in e for e in errors)
            states = {c.get("state") for c in h["containers"]}
            health = {c.get("health") for c in h["containers"]}
            if "unhealthy" in health:
                h["health"] = "unhealthy"
            elif "restarting" in states:
                h["health"] = "restarting"
            elif errors:
                h["health"] = "not read"
            elif states - {"running"}:
                h["health"] = "stopped or inactive"
            elif health == {"healthy"}:
                h["health"] = "healthy"
            else:
                h["health"] = "running" if states else "empty"
            h["read_at"] = max((o["read_at"] for o in h["owners"] if o.get("read_at")), default=None)
            h["memory_bytes"] = next((o["memory_bytes"] for o in h["owners"] if o.get("memory_bytes")), None)
            running = [c for c in h["containers"] if c.get("state") == "running"]
            cpu = [str(c.get("cpu")).strip("% ") for c in running]
            memory = [size(str(c.get("memory")).split("/")[0].strip()) for c in running]
            if not errors and all(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", v) for v in cpu):
                h["cpu"] = "%.1f%%" % sum(map(float, cpu))
            if not errors and None not in memory:
                h["memory"] = "%.2f GiB" % (sum(memory) / 1024**3)
            for label, typ in (("image_bytes", "images"), ("volume_bytes", "local volumes")):
                measures = [size(r.get("RawSize") if r.get("RawSize") is not None else r.get("Size"))
                            for o in h["owners"] for r in o.get("disk") or [] if str(r.get("Type")).lower() == typ]
                h[label] = sum(measures) if len(measures) == len(h["owners"]) and None not in measures else None
        ordered = sorted(hosts.values(), key=lambda h: (["unhealthy", "restarting", "not read", "stopped or inactive", "healthy", "running", "empty"].index(h["health"]), h["name"]))
        return dict(hosts=ordered, job=run[2], settings=json.loads(run[3]),
                    read_at=str(run[1]).replace(" ", "T") + "Z")
    finally:
        conn.close()


def page(base, statics):
    return (('<section id="containers" data-base="%s"><header><small>Operations</small><h1>Containers</h1></header>'
             '<p role="status">Reading fleet inventory…</p></section><script defer src="%sstatic/ops-kit.js?v=%s"></script><script defer src="%sstatic/containers.js?v=%s"></script>')
            % (base, base, statics.get("ops-kit.js", ""), base, statics.get("containers.js", "")),
            '<link rel="stylesheet" href="%sstatic/containers.css?v=%s">' % (base, statics.get("containers.css", "")))
