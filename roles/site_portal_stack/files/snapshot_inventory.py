"""Last-read ONTAP snapshots and the selections that this portal can submit to AAP."""
import datetime
import json
from urllib.parse import urlencode

from netapp_live import Database, _iso, missing_table
from site_portal_filters import templating


ACTIONS = {
    "netapp_snapshot_delete": ("NetApp - delete snapshots", "ontap_snapshot_delete.yml"),
    "netapp_snapshot_estimate": ("NetApp - snapshot reclaim estimate", "ontap_snapshot_estimate.yml"),
}
PICK = ("cluster", "volume_uuid", "uuid", "name")
COLUMNS = PICK + ("svm", "volume", "created", "size_bytes", "owners", "label", "protected_reason")


def action_id(action):
    aap = action.get("aap") or {}
    playbook = str(action.get("playbook") or aap.get("playbook") or "").split("/")[-1]
    for key, (title, filename) in ACTIONS.items():
        if key == action.get("name") or title == aap.get("name") or playbook == filename:
            return key
    return ""


def as_utc(value):
    try:
        dt = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.astimezone(datetime.timezone.utc) if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def build(top, part, records, floor=30, limit=50):
    minimum = max(30, floor, int(part.get("min_age_days", 30)))
    cap = min(50, max(1, limit), max(1, int(part.get("max_picks", 50))))
    at = as_utc(part.get("read_at") or top[1]) if top else None
    reference = min(at, datetime.datetime.now(datetime.timezone.utc)) if at else None
    rows = []
    for record in records:
        row = dict(zip(COLUMNS, record))
        created = as_utc(row["created"])
        age = (reference - created).days if reference and created else None
        reason = row["protected_reason"] or ""
        try:
            owners = json.loads(row.pop("owners"))
        except (ValueError, TypeError):
            owners = None
        if not isinstance(owners, list) or owners:
            reason = reason or ("Owner information unavailable" if owners is None else "Snapshot has owners")
        if str(row["name"]).lower().startswith(("snapmirror.", "vserverdr.")):
            reason = reason or "Replication snapshot"
        if any(templating(row[k]) for k in PICK):
            reason = reason or "Snapshot identity contains template delimiters"
        eligible = bool(all(row[k] for k in PICK) and age is not None and age >= minimum and not reason)
        row.update(created=created.isoformat() if created else "", age_days=age, eligible=eligible,
                   protected_reason=reason, deleted_job=None)
        rows.append(row)
    rows.sort(key=lambda r: (r["age_days"] is None, r["created"], r["cluster"], r["volume"], r["name"]))
    return {"run_id": int(top[0]) if top else None, "read_at": _iso(at), "min_age_days": minimum,
            "max_picks": cap, "reads": part.get("reads", []), "rows": rows,
            "message": "" if part else "SA-SNAP-01: Run NetApp - refresh volume list with the report database credential."}


class Inventory(Database):
    def read(self, floor=30, limit=50):
        conn = self.connect()
        try:
            cur = conn.cursor()
            if self.mark == "%s":
                conn.rollback()
                cur.execute("START TRANSACTION READ ONLY")
            top = self._q(cur, "SELECT run_id, read_at FROM ontap_live_run ORDER BY read_at DESC, run_id DESC LIMIT 1")
            if top:
                rid = top[0][0]
                meta = self._q(cur, "SELECT body FROM ontap_live_part WHERE run_id=%s AND part='snapshots'", [rid])
                if meta:
                    records = self._q(cur, "SELECT " + ", ".join(COLUMNS) + " FROM ontap_live_snapshot WHERE run_id=%s", [rid])
                    return build(top[0], json.loads(meta[0][0]), records, floor, limit)
            return build(None, {}, [], floor, limit)
        except Exception as exc:
            if missing_table(exc):
                return build(None, {}, [], floor, limit)
            raise
        finally:
            try:
                conn.rollback()
            finally:
                conn.close()


def validate(doc, sent):
    """Match the entire pick against an eligible row, then encode the canonical AAP survey choice."""
    if not isinstance(sent, dict) or set(sent) != {"netapp_snapshot_picks"}:
        raise ValueError("Select snapshots from the latest inventory.")
    picks = sent["netapp_snapshot_picks"]
    if not isinstance(picks, list) or not 1 <= len(picks) <= min(50, doc["max_picks"]):
        raise ValueError("Select between one and %d snapshots." % doc["max_picks"])
    available = {tuple(r[k] for k in PICK) for r in doc["rows"] if r["eligible"]}
    choices = []
    for pick in picks:
        if isinstance(pick, str):
            pick = json.loads(pick)
        if (not isinstance(pick, dict) or set(pick) != set(PICK)
                or not all(isinstance(v, str) and v for v in pick.values())
                or tuple(pick[k] for k in PICK) not in available):
            raise ValueError("A snapshot is unknown, protected, or below the retention floor.")
        available.remove(tuple(pick[k] for k in PICK))
        choices.append(json.dumps(pick, sort_keys=True, separators=(",", ":")))
    return {"netapp_snapshot_picks": choices}


def mark_deletions(doc, aap, template_id):
    """Overlay only confirmed results after this read. A new refresh supersedes the overlay."""
    path = "jobs/?" + urlencode({"job_template": template_id, "finished__gt": doc["read_at"],
                                 "job_type": "run", "order_by": "id", "page_size": 200})
    jobs, why = aap._paged(path)
    rows = {tuple(row[k] for k in PICK): row for row in doc["rows"]}
    incomplete = bool(why)
    for job in jobs:
        artifact = job.get("artifacts")
        if artifact is None:
            code, detail = aap.call("GET", "jobs/%d/" % job["id"])
            if code != 200:
                incomplete = True
                continue
            artifact = detail.get("artifacts")
        result = (artifact or {}).get("snapshot_result") or {}
        for item in result.get("rows", []) if result.get("action") == "delete" else []:
            row = rows.get(tuple(item.get(k) for k in PICK))
            if row and item.get("status") == "deleted":
                row.update(eligible=False, deleted_job=int(job["id"]))
    if incomplete:
        doc["message"] = "SA-SNAP-05: Recent delete job results could not be fully read."
