"""ONTAP snapshot retention and dependency checks, shared by inventory and deletion."""
from datetime import datetime, timedelta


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


def age_eligible(create_time, floor, now):
    created = timestamp(create_time)
    return bool(now and created and (now - created - timedelta(hours=1)).days >= age_floor(floor))


def snaplock_field(cluster):
    if not isinstance(cluster, dict):
        raise ValueError("ONTAP version not read")
    version = cluster.get("version") or {}
    if cluster.get("error") or cluster.get("errors"):
        raise ValueError("ONTAP version not read")
    try:
        release = (int(version["generation"]), int(version["major"]))
    except (KeyError, TypeError, ValueError):
        raise ValueError("ONTAP version not read")
    return "snaplock" if release >= (9, 15) else "snaplock_expiry_time"


VAULT_QUERIES = {
    "snapshot_relationships": ("/api/snapmirror/relationships", "destination.path"),
    "snapshot_policies": ("/api/snapmirror/policies", "type,retention"),
}


def vault_index(relationships, policies):
    destinations, labels = set(), set()
    for rec in relationships:
        if rec.get("errors") or rec.get("error"):
            raise ValueError("SnapMirror destination not read")
        path = (rec.get("destination") or {}).get("path")
        if not isinstance(path, str) or not path:
            raise ValueError("SnapMirror destination not read")
        # Destination-local relationships may use cluster://svm/volume or cluster:svm:volume.
        if "://" in path:
            path = path.split("://", 1)[1].replace("/", ":", 1)
        if ":" not in path:
            raise ValueError("SnapMirror destination path not read")
        svm, name = path.rsplit(":", 2)[-2:]
        if not svm:
            raise ValueError("SnapMirror destination SVM not read")
        # A CG path identifies a group instead of an individual volume. Until its members
        # can be distinguished, keep snapshots on that destination SVM.
        if name.startswith(("/cg/", "cg/")):
            name = ""
        destinations.add((svm.casefold(), name.casefold()))
    for rec in policies:
        if rec.get("errors") or rec.get("error"):
            raise ValueError("SnapMirror policy not read")
        # a policy without "type" (ONTAP leaves out empty fields): its retention labels still protect - fail safe
        for rule in rec.get("retention") or []:
            # field 1.164.0: one odd rule must not stop the whole read. Fail safe per rule: a label whose count is not
            # a clear 0 is kept (its snapshots are protected); a rule without a label cannot match a labelled snapshot.
            label = rule.get("label") if isinstance(rule, dict) else None
            if not isinstance(label, str) or not label.strip():
                continue
            count = rule.get("count")
            try:
                kept = int(count) > 0 if not isinstance(count, bool) else True
            except (TypeError, ValueError):
                kept = True
            if kept:
                labels.add(label)
    return destinations, labels


def vault_reason(index, volume, record):
    destinations, labels = index
    if volume.get("errors") or volume.get("error"):
        raise ValueError("Volume protection details not read")
    if volume.get("type") in ("dp", "ls"):
        return "vault/mirror destination"
    svm = (volume.get("svm") or {}).get("name")
    name = volume.get("name")
    if volume.get("type") != "rw" or not svm or not name:
        raise ValueError("Volume protection details not read")
    if ((svm.casefold(), name.casefold()) in destinations or (svm.casefold(), "") in destinations
            or record.get("snapmirror_label") in labels):
        return "vault/mirror destination"
    return ""


def protected_reason(record, now):
    if now is None:
        return "ONTAP clock not read"
    if record.get("errors") or record.get("error"):
        return "ONTAP returned incomplete snapshot details"
    name = str(record.get("name") or "").lower()
    if name.startswith(("snapmirror.", "vserverdr.")):
        return "SnapMirror or SVM disaster recovery snapshot"
    # ONTAP leaves out a field with no value: no "owners" in an answer that asked for it = no owners (field 1.164.0).
    # Every caller asks for owners (the refresh checks ONTAP accepted the field; the delete's GET names it).
    owners = record.get("owners", [])
    if not isinstance(owners, list):
        return "Snapshot owners not read"
    if owners:
        return "Owned by " + ", ".join(str(owner) for owner in owners)
    lock = record.get("snaplock", {})
    if not isinstance(lock, dict):
        return "SnapLock retention not read"
    if "expired" in lock and lock["expired"] is not True:
        return "SnapLock retention active"
    expiries = [record.get("expiry_time")]
    if lock.get("expired") is not True:
        expiries.extend([record.get("snaplock_expiry_time"), lock.get("expiry_time"), lock.get("snaplock_expiry_time")])
    for expiry in expiries:
        if expiry:
            until = timestamp(expiry)
            if until is None or until > now:
                return "SnapLock expiry " + str(expiry)
    return ""
