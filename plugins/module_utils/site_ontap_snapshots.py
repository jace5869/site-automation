"""ONTAP snapshot retention and dependency checks, shared by inventory and deletion."""
from datetime import datetime, timezone


def age_floor(setting):
    return max(30, int(setting))


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return date if date.tzinfo is not None else None
    except ValueError:
        return None


def age_days(create_time, now=None):
    created = timestamp(create_time)
    return ((now or datetime.now(timezone.utc)) - created).days if created else None


def protected_reason(record, now=None):
    if record.get("errors") or record.get("error"):
        return "ONTAP returned incomplete snapshot details"
    name = str(record.get("name") or "").lower()
    if name.startswith(("snapmirror.", "vserverdr.")):
        return "SnapMirror or SVM disaster recovery snapshot"
    owners = record.get("owners")
    if not isinstance(owners, list):
        return "Snapshot owners not read"
    if owners:
        return "Owned by " + ", ".join(str(owner) for owner in owners)
    lock = record.get("snaplock") or {}
    if not isinstance(lock, dict):
        return "SnapLock retention not read"
    now = now or datetime.now(timezone.utc)
    for expiry in (record.get("expiry_time"), lock.get("expiry_time"), lock.get("snaplock_expiry_time")):
        if expiry:
            until = timestamp(expiry)
            if until is None or until > now:
                return "SnapLock expiry " + str(expiry)
    return ""
