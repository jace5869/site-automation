"""Shape the refresh job's snapshot rows, cluster read status and AAP survey choices."""
import datetime
import json
import os
import sys

try:
    from ansible.module_utils import site_ontap_snapshots as policy
except ImportError:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "module_utils"))
    import site_ontap_snapshots as policy


def ontap_snapshot_inventory(collected, clusters, min_days=30, max_picks=50):
    now = datetime.datetime.now(datetime.timezone.utc)
    read_at = policy.timestamp(collected.get("read_at"))
    if read_at is not None:
        now = min(now, read_at)
    floor = policy.age_floor(min_days)
    rows, choices, reads, errors = [], [], [], []
    answers = {c["address"]: c for c in collected.get("clusters") or []}
    seen = set()
    for cluster in clusters:
        address = cluster["address"]
        c = answers.get(address, {})
        tables = c.get("data") or {}
        data = tables.get("snapshots", {})
        error = c.get("error") or data.get("error") or ""
        if not data and not error:
            error = collected.get("msg") or "inventory not read"
        if data.get("truncated"):
            error = error or "inventory truncated"
        count = 0
        fields = set(data.get("fields") or [])
        clock = policy.timestamp(data.get("clock"))
        volumes, index = {}, None
        try:
            for key in ("snapshot_cluster", "snapshot_volumes", *policy.VAULT_QUERIES):
                table = tables.get(key) or {}
                if table.get("error") or table.get("truncated") or not isinstance(table.get("records"), list):
                    raise ValueError("%s: %s" % (key, table.get("error") or "incomplete read"))
            release = tables["snapshot_cluster"]["records"]
            lock_field = policy.snaplock_field(release[0] if release else {})
            if not {lock_field, "expiry_time", "owners", "snapmirror_label"}.issubset(fields):
                raise ValueError("Protection fields not read")
            if clock is None:
                raise ValueError("ONTAP clock not read")
            volumes = {vol["uuid"]: vol for vol in tables["snapshot_volumes"]["records"]}
            index = policy.vault_index(*(tables[k]["records"] for k in policy.VAULT_QUERIES))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            error = error or str(exc)
        for record in data.get("records") or []:
            if not isinstance(record, dict) or not isinstance(record.get("volume"), dict):
                error = error or "snapshot volume missing from response"
                continue
            volume = record["volume"]
            key = (address, volume.get("uuid"), record.get("uuid"))
            if not all(key) or not record.get("name"):
                error = error or "snapshot identity missing from response"
                continue
            if key in seen:
                continue
            # ONTAP leaves out a field with no value: no "owners" = no owners (the field was asked for: checked above)
            if record.get("errors") or record.get("error") or not isinstance(record.get("owners", []), list):
                error = error or "Incomplete protection details for snapshot " + record["name"]
            seen.add(key)
            try:
                reason = (policy.vault_reason(index, volumes.get(key[1], {}), record)
                          if index is not None else "Protection details not read")
            except (TypeError, ValueError, AttributeError) as exc:
                reason = str(exc)
                error = error or reason
            reason = reason or policy.protected_reason(record, clock)
            created = record.get("create_time")
            created_at = policy.timestamp(created)
            if created_at is None:
                reason = reason or "Creation time not read"
                error = error or "Creation time not read"
            pick = dict(cluster=address, volume_uuid=key[1], uuid=key[2], name=record["name"])
            size = record.get("cli_size")
            source = "cli" if size is not None else "rest"
            if source == "rest":
                size = record.get("size")
                size = int(size) if str(size).isdigit() else None
            rows.append(dict(pick, svm=(record.get("svm") or {}).get("name") or "", volume=volume.get("name") or "",
                             created=created_at.astimezone(datetime.timezone.utc).isoformat() if created_at else None, size_bytes=size,
                             size_source=source,
                             owners=record.get("owners") or [], label=record.get("snapmirror_label") or "",
                             protected_reason=reason or ""))
            count += 1
            if not reason and policy.age_eligible(created, floor, clock):
                choices.append(json.dumps(pick, sort_keys=True, separators=(",", ":")))
        if error:
            error = "SA-SNAP-01: " + error
            errors.append("%s: %s" % (address, error))
        reads.append(dict(cluster=cluster.get("name") or address, address=address, count=count, error=error,
                          clock=clock.isoformat() if clock else None))
    return dict(rows=rows, choices=sorted(choices), part=dict(read_at=now.isoformat(), reads=reads, errors=errors,
                min_age_days=floor, max_picks=max(1, min(50, int(max_picks)))))


class FilterModule(object):
    def filters(self):
        return {"ontap_snapshot_inventory": ontap_snapshot_inventory}
