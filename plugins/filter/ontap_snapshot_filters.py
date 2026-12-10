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
        data = (c.get("data") or {}).get("snapshots", {})
        error = c.get("error") or data.get("error") or ""
        if not data and not error:
            error = collected.get("msg") or "inventory not read"
        if data.get("truncated"):
            error = error or "inventory truncated"
        count = 0
        fields = set(data.get("fields") or [])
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
            seen.add(key)
            reason = policy.protected_reason(record, now)
            if not {"snaplock", "expiry_time", "owners"}.issubset(fields):
                reason = reason or "Protection fields not read"
            created = record.get("create_time")
            age = policy.age_days(created, now)
            if age is None:
                reason = reason or "Creation time not read"
            pick = dict(cluster=address, volume_uuid=key[1], uuid=key[2], name=record["name"])
            size = record.get("size")
            size = int(size) if str(size).isdigit() else None
            rows.append(dict(pick, svm=(record.get("svm") or {}).get("name") or "", volume=volume.get("name") or "",
                             created=policy.timestamp(created).astimezone(datetime.timezone.utc).isoformat() if age is not None else None, size_bytes=size,
                             owners=record.get("owners") or [], label=record.get("snapmirror_label") or "",
                             protected_reason=reason or ""))
            count += 1
            if not reason and age is not None and age >= floor:
                choices.append(json.dumps(pick, sort_keys=True, separators=(",", ":")))
        if error:
            error = "SA-SNAP-01: " + error
            errors.append("%s: %s" % (address, error))
        reads.append(dict(cluster=cluster.get("name") or address, address=address, count=count, error=error))
    return dict(rows=rows, choices=sorted(choices), part=dict(read_at=now.isoformat(), reads=reads, errors=errors,
                min_age_days=floor, max_picks=max(1, min(50, int(max_picks)))))


class FilterModule(object):
    def filters(self):
        return {"ontap_snapshot_inventory": ontap_snapshot_inventory}
