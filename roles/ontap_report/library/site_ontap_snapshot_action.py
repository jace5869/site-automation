#!/usr/bin/python
"""Estimate or delete the selected ONTAP snapshots on configured clusters."""
import json
import os
import re
from collections import defaultdict
from datetime import timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from urllib.parse import urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_ontap import Client, Failed, Unreachable, ssl_context
from ansible.module_utils.site_ontap_snapshots import (
    VAULT_QUERIES, age_eligible, age_floor, protected_reason, snaplock_field, timestamp, vault_index, vault_reason,
)

DOCUMENTATION = r'''
module: site_ontap_snapshot_action
short_description: Recheck and delete ONTAP snapshots or read their combined reclaimable space
description:
  - Reads snapshots by UUID before deletion and waits for ONTAP jobs. Check mode reads and plans only.
  - Estimate asks ONTAP once per selected volume for the combined reclaimable space.
options:
  action: {type: str, required: true, choices: [delete, estimate], description: Operation.}
  picks: {type: list, elements: raw, required: true, description: Snapshot identity objects or JSON multiselect choices.}
  clusters: {type: list, elements: str, required: true, description: Allowed management addresses.}
  min_age_days: {type: int, default: 30, description: Minimum age in days with a fixed floor of 30.}
  max_picks: {type: int, default: 50, description: Maximum selection size up to 50.}
  validate_certs: {type: bool, default: true, description: Verify the management certificate.}
  ca_path: {type: str, default: '', description: CA bundle.}
  timeout: {type: int, default: 30, description: Timeout per request in seconds.}
  tls_legacy: {type: bool, default: false, description: Allow legacy TLS settings.}
author: site automation
'''

RETURN = r'''
snapshot_result: {type: dict, description: Timestamped results and per-volume byte counts., returned: always}
'''

UUID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
FIELDS = "name,uuid,create_time,owners,snapmirror_label,expiry_time"
READ_ERRORS = (Failed, Unreachable, HTTPException, ValueError, TypeError, KeyError, AttributeError)


def selection(raw, clusters, limit):
    if not 1 <= limit <= 50 or not 1 <= len(raw) <= limit:
        raise ValueError("SA-SNAP-03: select between 1 and %s snapshots (maximum 50)." % limit)
    picks, seen = [], set()
    for entry in raw:
        pick = json.loads(entry) if isinstance(entry, str) else entry
        if not isinstance(pick, dict) or set(pick) != {"cluster", "volume_uuid", "uuid", "name"}:
            raise ValueError("SA-SNAP-03: select snapshots from the refreshed list.")
        if not all(isinstance(s, str) and s for s in pick.values()) or pick["cluster"] not in clusters:
            raise ValueError("SA-SNAP-03: snapshot identity or management address is unknown.")
        address = pick["cluster"]
        url = urlsplit(address if "://" in address else "https://" + address)
        if url.scheme != "https" or not url.hostname or url.username is not None or url.path.strip("/") or url.query or url.fragment:
            raise ValueError("SA-SNAP-03: use an HTTPS cluster management address.")
        if not all(UUID.fullmatch(pick[key]) for key in ("volume_uuid", "uuid")):
            raise ValueError("SA-SNAP-03: invalid ONTAP UUID.")
        identity = (pick["cluster"], pick["volume_uuid"].lower(), pick["uuid"].lower())
        if identity in seen:
            raise ValueError("SA-SNAP-03: duplicate snapshot selection.")
        seen.add(identity)
        picks.append(pick)
    return picks


def available(client, path):
    try:
        space = client.call("GET", path, {"fields": "space.available"}).get("space", {})
        return int(space["available"])
    except READ_ERRORS:
        return None


def live_snapshot(client, path, fields, observations):
    record, date = client.call("GET", path, {"fields": fields}, with_date=True)
    try:
        now = parsedate_to_datetime(date)
        if now.tzinfo is None:
            raise ValueError()
        now = now.astimezone(timezone.utc)
    except (ValueError, TypeError, IndexError, OverflowError):
        raise Failed("ONTAP clock could not be read")
    observations.append(now)
    return record, now


def delete_one(client, volume_path, pick, floor, check, fields, observations):
    # A previous DELETE may have waited for a job. Refresh protection for this pick.
    protection = vault_index(*(client.records(api, keys) for api, keys in VAULT_QUERIES.values()))
    volume = client.call("GET", volume_path, {"fields": "type,name,svm.name,uuid"})
    if str(volume.get("uuid")).lower() != pick["volume_uuid"].lower():
        raise Failed("ONTAP did not confirm the selected volume")
    path = volume_path + "/snapshots/" + pick["uuid"]
    try:
        rec, now = live_snapshot(client, path, fields, observations)
    except Failed as exc:
        if exc.code == 404:
            return "skipped", "Snapshot not found"
        raise
    if rec.get("name") != pick["name"] or str(rec.get("uuid", "")).lower() != pick["uuid"].lower():
        return "skipped", "Snapshot name or UUID changed"
    reason = vault_reason(protection, volume, rec) or protected_reason(rec, now)
    if reason:
        return "skipped", reason
    if not timestamp(rec.get("create_time")):
        return "skipped", "Creation time unknown"
    if not age_eligible(rec["create_time"], floor, now):
        return "skipped", "Younger than %d days plus one hour" % floor
    if check:
        return "planned", ""
    answer = client.call("DELETE", path)
    if answer.get("error") or ("job" in answer and not (answer["job"] or {}).get("uuid")):
        raise Failed("ONTAP did not confirm the deletion or return a job UUID")
    reason = client.wait(answer, 300)
    return ("failed", reason) if reason else ("deleted", "")


def estimate(client, volume_path, picks, observations):
    names = [pick["name"] for pick in picks]
    for pick in picks:
        record, _ = live_snapshot(client, volume_path + "/snapshots/" + pick["uuid"], "name,uuid", observations)
        if record.get("name") != pick["name"] or str(record.get("uuid", "")).lower() != pick["uuid"].lower():
            raise Failed("Snapshot name or UUID changed; refresh the inventory")
    expression = "|".join(names)
    # ONTAP interprets operators inside its name filter. Check the filter against actual UUIDs
    # before requesting bytes if any of the names could change the set of records it selects.
    if any(not re.fullmatch(r"[a-zA-Z0-9_.:-]+", name) or ".." in name for name in names):
        records = client.records(volume_path + "/snapshots", "uuid,name", name=expression)
        identifiers = {(str(rec.get("uuid", "")).lower(), rec.get("name")) for rec in records}
        if identifiers != {(pick["uuid"].lower(), pick["name"]) for pick in picks}:
            raise Failed("ONTAP's name filter does not identify exactly the selected snapshots")
    try:
        data = client.call("GET", volume_path + "/snapshots", {"name": expression, "fields": "reclaimable_space"})
    except Failed as exc:
        if exc.code == 400 and "reclaimable_space" in str(exc):
            raise Failed("exact total needs ONTAP 9.10.1")
        raise
    if data.get("errors") or data.get("error") or (data.get("_links") or {}).get("next"):
        raise Failed("ONTAP returned an incomplete reclaim estimate")
    value = data.get("reclaimable_space")
    if value is None:
        raise Failed("exact total needs ONTAP 9.10.1")
    if type(value) is not int or value < 0:
        raise Failed("ONTAP returned an invalid reclaim estimate")
    records = data.get("records")
    wanted = {pick["uuid"].lower() for pick in picks}
    if not isinstance(records, list) or len(records) != len(wanted) or {
            str(rec.get("uuid", "")).lower() for rec in records if isinstance(rec, dict)} != wanted:
        raise Failed("ONTAP returned different snapshots for the estimate. Refresh the selection.")
    return value


def oldest_first(clients, picks, rows):
    if len(picks) == 1:
        return picks
    dated = []
    for pick in picks:
        client = clients[pick["cluster"]]
        path = "/api/storage/volumes/" + pick["volume_uuid"].lower()
        try:
            rec = client.call("GET", path + "/snapshots/" + pick["uuid"], {"fields": "create_time"})
            created = timestamp(rec.get("create_time"))
            if not created:
                raise Failed("Creation time unknown")
            dated.append((created, pick))
        except READ_ERRORS as exc:
            rows.append(dict(pick, status="skipped", reason=str(exc)))
    return [pick for _, pick in sorted(dated, key=lambda item: item[0])]


def run(action, picks, clients, floor, check=False):
    rows, volumes, errors, observations = [], [], [], []
    groups = defaultdict(list)
    for pick in picks:
        groups[(pick["cluster"], pick["volume_uuid"].lower())].append(pick)
    snapshot_fields, pending, measurements = {}, [], []
    for (cluster, vol), group in groups.items():
        client = clients[cluster]
        path = "/api/storage/volumes/" + vol
        volume = {"cluster": cluster, "volume_uuid": vol}
        volumes.append(volume)
        if action == "estimate":
            try:
                volume["reclaimable_bytes"] = estimate(client, path, group, observations)
            except READ_ERRORS as exc:
                errors.append("SA-SNAP-04: %s/%s: %s" % (cluster, vol, exc))
            continue
        try:
            if cluster not in snapshot_fields:
                version = client.call("GET", "/api/cluster", {"fields": "version"})
                snapshot_fields[cluster] = FIELDS + "," + snaplock_field(version)
        except READ_ERRORS as exc:
            rows.extend(dict(pick, status="failed", reason=str(exc)) for pick in group)
            continue
        volume["before_bytes"] = None if check else available(client, path)
        measurements.append((volume, client, path))
        pending.extend(group)
    for pick in oldest_first(clients, pending, rows):
        cluster = pick["cluster"]
        path = "/api/storage/volumes/" + pick["volume_uuid"].lower()
        try:
            status, reason = delete_one(clients[cluster], path, pick, age_floor(floor), check, snapshot_fields[cluster], observations)
        except READ_ERRORS as exc:
            status, reason = "failed", "SA-SNAP-03: " + str(exc)
        rows.append(dict(pick, status=status, reason=reason))
    for volume, client, path in measurements:
        before = volume["before_bytes"]
        after = None if check else available(client, path)
        volume.update(after_bytes=after,
                      freed_bytes=max(0, after - before) if after is not None and before is not None else None)
    stats = {"action": action, "time": observations[-1].isoformat() if observations else None, "rows": rows,
             "volumes": volumes, "error": "; ".join(errors), "reclaimable_bytes": None, "freed_bytes": None}
    if action == "delete":
        stats["counts"] = dict.fromkeys(("deleted", "skipped", "failed", "planned"), 0)
        for row in rows:
            stats["counts"][row["status"]] += 1
    key = "reclaimable_bytes" if action == "estimate" else "freed_bytes"
    if all(v.get(key) is not None for v in volumes):
        stats[key] = sum(v[key] for v in volumes)
    return stats


def main():
    m = AnsibleModule(argument_spec=dict(
        action=dict(type="str", required=True, choices=["delete", "estimate"]),
        picks=dict(type="list", elements="raw", required=True), clusters=dict(type="list", elements="str", required=True),
        min_age_days=dict(type="int", default=30), max_picks=dict(type="int", default=50),
        validate_certs=dict(type="bool", default=True), ca_path=dict(type="str", default=""),
        timeout=dict(type="int", default=30), tls_legacy=dict(type="bool", default=False)), supports_check_mode=True)
    p = m.params
    if p["min_age_days"] < 30:
        m.warn("netapp_snapshot_min_age_days below 30 is treated as 30 days")
    try:
        # gate 3: the same trimmed names the refresh offered picks for (" cluster2" in ontap_clusters)
        clusters = [c.strip() for c in p["clusters"] if c and c.strip()]
        picks = selection(p["picks"], clusters, p["max_picks"])
        user, password = os.environ.get("ONTAP_USERNAME"), os.environ.get("ONTAP_PASSWORD")
        if not user or not password:
            raise ValueError("SA-SNAP-03: attach the NetApp ONTAP credential")
        context = ssl_context(p["validate_certs"], p["ca_path"], p["tls_legacy"])
        clients = {c: Client(c, user, password, context, p["timeout"]) for c in {s["cluster"] for s in picks}}
        result = run(p["action"], picks, clients, p["min_age_days"], m.check_mode)
    except (ValueError, OSError) as exc:
        m.fail_json(msg=str(exc))
    m.exit_json(changed=any(r["status"] == "deleted" for r in result["rows"]), snapshot_result=result)


if __name__ == "__main__":
    main()
