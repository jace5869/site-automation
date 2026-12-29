"""Operations Podman snapshot, read through the portal's report database credential."""
from datetime import datetime, timedelta, timezone
import json
import re


def size(value):
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(b|[kmgt]i?b)?\s*", str(value), re.I)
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


RANGES = {"1h": (3600, 60), "24h": (86400, 300), "7d": (604800, 1800)}


def inventory_performance(cur, host, instance, duration, mark):
    end = datetime.now(timezone.utc)
    start = end - timedelta(seconds=duration)
    cur.execute(("SELECT r.read_at, JSON_UNQUOTE(JSON_EXTRACT(c.payload,'$.cpu')), "
                 "JSON_UNQUOTE(JSON_EXTRACT(c.payload,'$.memory')) "
                 "FROM podman_run r JOIN podman_container c ON c.run_id=r.id "
                 "WHERE c.host=%s AND r.read_at>%s AND r.read_at<=%s "
                 "AND JSON_UNQUOTE(JSON_EXTRACT(c.payload,'$.id'))=%s "
                 "ORDER BY r.read_at DESC,r.id DESC LIMIT 2048").replace("%s", mark),
                (host, str(start.replace(tzinfo=None)), str(end.replace(tzinfo=None)), instance))
    series, last_sample = {}, {}
    for read_at, cpu, memory in reversed(cur.fetchall()):
        stamp = int(datetime.fromisoformat(str(read_at)).replace(tzinfo=timezone.utc).timestamp())
        values = {}
        if isinstance(cpu, str) and re.fullmatch(r"\d+(?:\.\d+)?%", cpu.strip()):
            values["cpu"] = float(cpu.strip()[:-1])
        if isinstance(memory, str) and memory.count("/") == 1:
            used, limit = map(size, memory.split("/"))
            if used is not None and limit is not None:
                # The chart API uses MiB for both PCP container memory metrics.
                values.update(mem_usage=used / 2**20, mem_limit=limit / 2**20)
        for metric, value in values.items():
            series.setdefault(metric, []).append([stamp, value])
            last_sample[metric] = stamp
    return dict(series=series, last_sample=last_sample, end=int(end.timestamp()),
                step=300, source="inventory")


def performance(connect, host, span, instance="", mark="%s"):
    if not host or span not in RANGES:
        return 400, {"error": "Select a host and range (1h, 24h or 7d)."}
    if instance and not re.fullmatch(r"[a-f0-9]{12,64}", instance):
        return 400, {"error": "Select a container ID."}
    duration, step = RANGES[span]
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT MAX(minute) FROM podman_perf WHERE host=" + mark, (host,))
        end = cur.fetchone()[0]
        series, last_sample = {}, {}
        if end is not None:
            bucket = "minute - MOD(minute, %d)" % step
            cur.execute(("SELECT " + bucket + " AS bucket, metric, AVG(value), MAX(minute) FROM podman_perf "
                         "WHERE host=%s AND instance=%s AND minute>%s AND minute<=%s "
                         "GROUP BY bucket,metric ORDER BY bucket").replace("%s", mark),
                        (host, "id:" + str(instance)[:12] if instance else "", end - duration, end))   # short ID, as stored
            for stamp, metric, value, sample in cur.fetchall():
                series.setdefault(metric, []).append([int(stamp), float(value)])
                last_sample[metric] = sample
        if instance and not series:
            return 200, inventory_performance(cur, host, instance, duration, mark)
        return 200, dict(series=series, last_sample=last_sample, end=end, step=step, source="pcp")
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
                if kind == "owner" and "Event limit reached" in (row.get("errors") or []):
                    # Older snapshots stored this collection limit as an error.
                    row["notes"] = (row.get("notes") or []) + ["Event limit reached"]
                    row["errors"] = [e for e in row["errors"] if e != "Event limit reached"]
                if kind == "container":
                    row.pop("log_preview", None)
                    row.pop("last_health", None)
                h[kind + "s"].append(row)
        for h in hosts.values():
            h["pcp"] = next((o.get("pcp") for o in h["owners"] if o["owner"] == "root"), None)
        settings = json.loads(run[3])
        if "disk_mbps" in settings:
            cur.execute("SELECT host,read_at,mount_at,mounts FROM podman_perf_status")
            for host, read_at, mount_at, mounts in cur.fetchall():
                if host in hosts and hosts[host]["pcp"] is not None:
                    hosts[host]["pcp"].update(read_at=read_at, mounts={"time": mount_at, "filesystems": json.loads(mounts)})
            cur.execute("SELECT p.host,p.minute,p.metric,p.value FROM podman_perf p "
                        "JOIN (SELECT host,MAX(minute) AS last_min FROM podman_perf GROUP BY host) latest "
                        "ON p.host=latest.host AND p.minute>latest.last_min-3600 "
                        "WHERE p.instance='' AND p.metric IN ('cpu_total','used','physmem','cores') ORDER BY p.minute")
            for host, minute, metric, value in cur.fetchall():
                if host in hosts:
                    hosts[host].setdefault("sparks", {}).setdefault(metric, []).append([minute, value])
        for h in hosts.values():
            h["containers"].sort(key=lambda c: (c.get("health") != "unhealthy", c.get("state") != "restarting", c["name"]))
            # A notes-only skipped account has no Podman storage to include.
            owners = [o for o in h["owners"] if o.get("disk") is not None or o.get("read_at") or o.get("errors") or not o.get("notes")]
            reasons = [o["owner"] + " · " + e for o in owners for e in o.get("errors") or []]
            # An empty successful container list is a measured zero.
            listed = any(
                o.get("read_at") and not any("SA-PODINV-02 ps (" in e or "could not be inspected" in e
                                             for e in o.get("errors") or [])
                for o in owners
            )
            states = {c.get("state") for c in h["containers"]}
            health = {c.get("health") for c in h["containers"]}
            if "unhealthy" in health:
                h["health"] = "unhealthy"
            elif "restarting" in states:
                h["health"] = "restarting"
            elif not states and not listed:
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
            for field in ("cpu", "memory"):
                values = []
                for c in running:
                    raw = str(c.get(field))
                    if field == "cpu":
                        raw = raw.strip("% ")
                        value = float(raw) if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw) else None
                    else:
                        value = size(raw.split("/")[0])
                    if value is not None:
                        values.append(value)
                if len(values) < len(running):
                    reasons.append(field.upper() + " missing for %d running containers" % (len(running) - len(values)))
                if values or (not running and (listed or states)):
                    total = sum(values)
                    h[field] = "%.1f%%" % total if field == "cpu" else "%.2f GiB" % (total / 1024**3)
            for label, typ in (("image_bytes", "images"), ("volume_bytes", "local volumes")):
                measures = []
                for o in owners:
                    row = next((r for r in o.get("disk") or [] if str(r.get("Type")).lower() == typ), {})
                    value = size(row.get("RawSize") if row.get("RawSize") is not None else row.get("Size"))
                    if value is None:
                        reasons.append(o["owner"] + " · " + typ + " not read")
                    else:
                        measures.append(value)
                h[label] = sum(measures) if measures else None
            h["partial"] = bool(reasons)
            h["partial_reason"] = "\n".join(reasons)
        ordered = sorted(hosts.values(), key=lambda h: (["unhealthy", "restarting", "not read", "stopped or inactive", "healthy", "running", "empty"].index(h["health"]), h["name"]))
        return dict(hosts=ordered, job=run[2], settings=settings,
                    read_at=str(run[1]).replace(" ", "T") + "Z")
    finally:
        conn.close()


def page(base, statics, fb_attrs=""):
    return (('<section id="containers" data-base="%s"%s><header><small>Operations</small><h1>Containers</h1></header>'
             '<p role="status">Reading container stacks…</p></section><script defer src="%sstatic/ops-kit.js?v=%s"></script><script defer src="%sstatic/containers.js?v=%s"></script>')
            % (base, fb_attrs, base, statics.get("ops-kit.js", ""), base, statics.get("containers.js", "")),
            '<link rel="stylesheet" href="%sstatic/containers.css?v=%s">' % (base, statics.get("containers.css", "")))
