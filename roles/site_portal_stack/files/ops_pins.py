# -*- coding: utf-8 -*-
"""1.194.0: team-shared pinned aggregates, volumes and datastores on VI & NetApp.

Stored in one JSON file (ops-pins.json) on the portal data volume next to
access.json and portal-grants.json: locking, atomic replace (temp -> fsync ->
rename -> dir fsync), strict validation, and damaged-file fail-closed handling
(never overwrites a damaged file; page still opens and shows SA-OPS-06).
"""
import copy
import datetime
import json
import math
import os
import stat
import tempfile
import threading
import time
import uuid

SCHEMA = 1
MAX_PINS = 40
MAX_BYTES = 128 * 1024
VALID_KINDS = ("aggr", "vol", "ds")
LAST_REFRESH_SECONDS = 15 * 60
UNDO_TTL_SECONDS = 60
UNDO_MAX = 100
DAMAGED_CODE = "SA-OPS-06"
DAMAGED_MSG = (
    "SA-OPS-06: Pinned items file could not be read - fix or restore "
    "ops-pins.json on the portal data volume. See docs/SITE_PORTAL.md#sa-ops-06"
)


class PinStoreDamagedError(OSError):
    """Raised when ops-pins.json is damaged or unreadable; writes are refused."""

    code = DAMAGED_CODE

    def __init__(self, message=None):
        self.code = DAMAGED_CODE
        super().__init__(message or DAMAGED_MSG)


class PinConflictError(ValueError):
    """Raised when a move uses an outdated pin list revision."""

    def __init__(self, message, pins, revision):
        self.pins = copy.deepcopy(pins)
        self.revision = int(revision)
        super().__init__(message)


def _is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _unique(pairs):
    out = {}
    for k, v in pairs:
        if not isinstance(k, str) or k in out:
            raise ValueError("duplicate or invalid JSON key")
        out[k] = v
    return out


def _clean_str(value, limit=256, allow_empty=True):
    if not isinstance(value, str):
        return None
    s = value.strip()
    if len(s) > limit:
        return None
    if not allow_empty and not s:
        return None
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in s):
        return None
    return s


def _iso_utc(ts):
    return datetime.datetime.fromtimestamp(float(ts), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pin_key(kind, oid):
    return (kind, oid)


def _validate_item_ref(raw, label="item"):
    if not isinstance(raw, dict):
        raise ValueError("Invalid %s." % label)
    kind = str(raw.get("kind") or "").strip()
    oid = raw.get("id")
    if kind not in VALID_KINDS:
        raise ValueError("Invalid %s kind." % label)
    oid_clean = _clean_str(oid, limit=512, allow_empty=False)
    if oid_clean is None:
        raise ValueError("Invalid %s id." % label)
    return (kind, oid_clean)


def _validate_last(last):
    if last is None:
        return None
    if not isinstance(last, dict) or set(last) != {"at", "pct", "free"}:
        raise ValueError("invalid last snapshot")
    at = _clean_str(last.get("at"), limit=64, allow_empty=False)
    pct = last.get("pct")
    free = _clean_str(last.get("free"), limit=64, allow_empty=True)
    if at is None or free is None:
        raise ValueError("invalid last snapshot fields")
    if pct is not None and not _is_num(pct):
        raise ValueError("invalid last snapshot pct")
    return {"at": at, "pct": round(float(pct), 1) if pct is not None else None, "free": free}


def _validate_pin(pin):
    if not isinstance(pin, dict):
        raise ValueError("pin entry is not an object")
    req = {"kind", "id", "name", "site", "cluster", "by", "at"}
    if not req <= set(pin) <= (req | {"last"}):
        raise ValueError("unexpected pin fields")
    kind = pin.get("kind")
    if kind not in VALID_KINDS:
        raise ValueError("invalid pin kind")
    oid = _clean_str(pin.get("id"), limit=512, allow_empty=False)
    name = _clean_str(pin.get("name"), limit=256, allow_empty=False)
    site = _clean_str(pin.get("site"), limit=64, allow_empty=True)
    cluster = _clean_str(pin.get("cluster"), limit=256, allow_empty=True)
    by = _clean_str(pin.get("by"), limit=256, allow_empty=True)
    at = _clean_str(pin.get("at"), limit=64, allow_empty=False)
    if any(v is None for v in (oid, name, site, cluster, by, at)):
        raise ValueError("invalid pin string field")
    out = {
        "kind": kind,
        "id": oid,
        "name": name,
        "site": site,
        "cluster": cluster,
        "by": by,
        "at": at,
    }
    if "last" in pin:
        last = _validate_last(pin.get("last"))
        if last is not None:
            out["last"] = last
    return out


def _validate_doc(doc):
    if not isinstance(doc, dict):
        raise ValueError("ops-pins.json must be a JSON object")
    allowed = {"schema", "revision", "pins", "last_written_at"}
    if not ({"schema", "revision", "pins"} <= set(doc) <= allowed):
        raise ValueError("unexpected top-level keys in ops-pins.json")
    if type(doc.get("schema")) is not int or doc.get("schema") != SCHEMA:
        raise ValueError("unsupported ops-pins.json schema")
    rev = doc.get("revision")
    if type(rev) is not int or rev < 0 or not math.isfinite(rev):
        raise ValueError("invalid revision")
    last_written_at = doc.get("last_written_at")
    if last_written_at is not None and not _is_num(last_written_at):
        raise ValueError("invalid last_written_at")
    pins_raw = doc.get("pins")
    if not isinstance(pins_raw, list) or len(pins_raw) > MAX_PINS:
        raise ValueError("invalid pins list")
    seen = set()
    pins = []
    for raw in pins_raw:
        p = _validate_pin(raw)
        key = _pin_key(p["kind"], p["id"])
        if key in seen:
            raise ValueError("duplicate pin in ops-pins.json")
        seen.add(key)
        pins.append(p)
    out = {"schema": SCHEMA, "revision": rev, "pins": pins}
    if last_written_at is not None:
        out["last_written_at"] = float(last_written_at)
    return out


def inventory_from_ops_doc(doc):
    """Map (kind, id) -> authoritative object metadata from a finished ops model."""
    out = {}
    if not isinstance(doc, dict):
        return out
    na = doc.get("netapp") if isinstance(doc.get("netapp"), dict) else {}
    sources = (
        ("aggr", na.get("aggregates") or ()),
        ("vol", na.get("volumes") or ()),
        ("ds", doc.get("datastores") or ()),
    )
    for kind, rows in sources:
        for obj in rows:
            if not isinstance(obj, dict):
                continue
            oid = _clean_str(obj.get("id"), limit=512, allow_empty=False)
            name = _clean_str(obj.get("name"), limit=256, allow_empty=False)
            if oid is None or name is None:
                continue
            cluster = str(obj.get("cluster") or str(obj.get("vc") or "").split(".")[0] or "").strip()[:256]
            site = str(obj.get("site") or "").strip()[:64]
            pct_raw = obj.get("used_pct") if kind == "ds" else obj.get("pct")
            good = bool(not obj.get("stale") and _is_num(pct_raw) and obj.get("sev") != "unknown")
            pct = round(float(pct_raw), 1) if _is_num(pct_raw) else None
            free_raw = str(obj.get("free_text") or "").strip()[:64]
            free = "" if (not good and free_raw in ("Unknown", "\u2014", "-")) else ("" if free_raw == "Unknown" else free_raw)
            out[_pin_key(kind, oid)] = {
                "kind": kind,
                "id": oid,
                "name": name,
                "site": site,
                "cluster": cluster,
                "good": good,
                "pct": pct,
                "free": free,
            }
    return out


class PinStore(object):
    """ops-pins.json on the portal data volume: team-shared VI & NetApp pins."""

    def __init__(self, folder, log=None, now_fn=None, refresh_interval=LAST_REFRESH_SECONDS):
        self.folder = folder
        self.path = os.path.join(folder, "ops-pins.json")
        self.log = log
        self.now_fn = now_fn or time.time
        self.refresh_interval = max(0, int(refresh_interval))
        self.lock = threading.RLock()
        self.stamp = object()
        self.doc = self._empty()
        self.error = ""
        self._last_refresh_at = None
        self._undos = {}

    @staticmethod
    def _empty():
        return {"schema": SCHEMA, "revision": 0, "pins": []}

    def _audit(self, actor, detail, op, count=0):
        if self.log is None:
            return
        try:
            self.log.add({
                "event": "ops_pins_changed",
                "actor": str(actor or "")[:256],
                "user": str(actor or "")[:256],
                "op": str(op or "")[:32],
                "count": int(count),
                "detail": str(detail or "")[:400],
            })
        except Exception:  # noqa: BLE001
            pass

    def _reload_locked(self):
        try:
            st = os.lstat(self.path)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("ops-pins.json is not a regular file")
            stamp = (st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size)
            if stamp == self.stamp:
                return
            if st.st_size > MAX_BYTES:
                raise ValueError("ops-pins.json exceeds %d bytes" % MAX_BYTES)
            with open(self.path, "rb") as fh:
                raw = fh.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("ops-pins.json exceeds %d bytes" % MAX_BYTES)
            doc = _validate_doc(json.loads(raw.decode("utf-8"), object_pairs_hook=_unique))
            self.doc = doc
            self.stamp = stamp
            self.error = ""
            if self._last_refresh_at is None and "last_written_at" in doc:
                self._last_refresh_at = float(doc["last_written_at"])
        except FileNotFoundError:
            self.doc = self._empty()
            self.stamp = None
            self.error = ""
        except (OSError, ValueError, OverflowError, UnicodeDecodeError, RecursionError):
            self.doc = self._empty()
            self.stamp = object()
            self.error = DAMAGED_MSG

    def read(self):
        with self.lock:
            self._reload_locked()
            return {
                "pins": copy.deepcopy(self.doc["pins"]),
                "revision": int(self.doc["revision"]),
                "error": self.error,
            }

    def _write_locked(self, doc):
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > MAX_BYTES:
            raise ValueError("Pinned items file would exceed %d bytes." % MAX_BYTES)
        os.makedirs(self.folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=".ops-pins-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
            dfd = os.open(self.folder, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
            st = os.lstat(self.path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        self.stamp = (st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size)
        self.doc = doc
        self.error = ""

    def refresh_last(self, inventory, now=None):
        """Update last{} from authoritative good reads, at most once per refresh_interval.
        Does NOT bump revision. Leaves unread/missing pins untouched. Swallows OSError."""
        if not inventory:
            return False
        cur = float(self.now_fn() if now is None else now)
        with self.lock:
            self._reload_locked()
            if self.error or not self.doc["pins"]:
                return False
            if self._last_refresh_at is not None and (cur - self._last_refresh_at) < self.refresh_interval:
                return False
            at_iso = _iso_utc(cur)
            doc = copy.deepcopy(self.doc)
            changed = False
            for pin in doc["pins"]:
                item = inventory.get(_pin_key(pin["kind"], pin["id"]))
                if not item or not item.get("good"):
                    continue
                new_last = {"at": at_iso, "pct": item["pct"], "free": item["free"]}
                old_last = pin.get("last")
                if old_last != new_last:
                    pin["last"] = new_last
                    changed = True
                if pin.get("name") != item["name"] or pin.get("site") != item["site"] or pin.get("cluster") != item["cluster"]:
                    pin["name"] = item["name"]
                    pin["site"] = item["site"]
                    pin["cluster"] = item["cluster"]
                    changed = True
            self._last_refresh_at = cur
            if not changed:
                return False
            doc["last_written_at"] = cur
            try:
                _validate_doc(doc)
                self._write_locked(doc)
            except (OSError, ValueError):
                return False
            return True

    def _prune_undos_locked(self, cur):
        expired = [uid for uid, rec in self._undos.items() if (cur - rec["at"]) > UNDO_TTL_SECONDS]
        for uid in expired:
            del self._undos[uid]
        while len(self._undos) >= UNDO_MAX:
            oldest = min(self._undos.items(), key=lambda kv: kv[1]["at"])[0]
            del self._undos[oldest]

    def _store_undo_locked(self, actor_cn, cur, payload):
        self._prune_undos_locked(cur)
        uid = uuid.uuid4().hex
        rec = dict(payload, actor=str(actor_cn or ""), at=cur)
        self._undos[uid] = rec
        return uid

    def _pin_from_inventory(self, item, actor_cn, at_iso):
        pin = {
            "kind": item["kind"],
            "id": item["id"],
            "name": item["name"],
            "site": item["site"],
            "cluster": item["cluster"],
            "by": str(actor_cn or "")[:256],
            "at": at_iso,
        }
        if item.get("good"):
            pin["last"] = {"at": at_iso, "pct": item["pct"], "free": item["free"]}
        return pin

    def _names_summary(self, names):
        shown = ", ".join(names[:5])
        extra = len(names) - 5
        return shown + (" +%d more" % extra if extra > 0 else "")

    def change(self, actor_cn, body, inventory, now=None):
        """Apply one pin change: op add | remove | move | restore."""
        if not isinstance(body, dict):
            raise ValueError("Not a JSON object.")
        op = str(body.get("op") or "").strip()
        cur = float(self.now_fn() if now is None else now)
        at_iso = _iso_utc(cur)
        inv = inventory if isinstance(inventory, dict) else {}

        with self.lock:
            self._reload_locked()
            if self.error:
                raise PinStoreDamagedError(self.error)
            doc = copy.deepcopy(self.doc)
            pins = doc["pins"]
            by_key = {_pin_key(p["kind"], p["id"]): p for p in pins}

            if op == "add":
                raw_items = body.get("items")
                if not isinstance(raw_items, list) or not raw_items or len(raw_items) > MAX_PINS:
                    raise ValueError("Pick between 1 and %d items to pin." % MAX_PINS)
                refs = []
                seen = set()
                for raw in raw_items:
                    key = _validate_item_ref(raw, "item")
                    if key not in inv:
                        raise ValueError("Unknown item: %s." % key[1])
                    if key not in seen:
                        seen.add(key)
                        refs.append(key)
                to_add = [k for k in refs if k not in by_key]
                room = max(0, MAX_PINS - len(pins))
                if len(to_add) > room:
                    raise ValueError("The overview holds %d pins. Unpin some first (%d free)." % (MAX_PINS, room))
                if not to_add:
                    return {"pins": copy.deepcopy(pins), "revision": int(doc["revision"]), "added": 0, "undo_id": ""}
                added_pins = [self._pin_from_inventory(inv[k], actor_cn, at_iso) for k in to_add]
                pins.extend(added_pins)
                doc["revision"] = int(doc["revision"]) + 1
                _validate_doc(doc)
                self._write_locked(doc)
                undo_id = self._store_undo_locked(actor_cn, cur, {"action": "add", "keys": list(to_add)})
                self._audit(actor_cn, "Pinned %s" % self._names_summary([p["name"] for p in added_pins]), "add", len(added_pins))
                return {
                    "pins": copy.deepcopy(doc["pins"]),
                    "revision": int(doc["revision"]),
                    "added": len(added_pins),
                    "undo_id": undo_id,
                }

            if op == "remove":
                raw_items = body.get("items")
                if not isinstance(raw_items, list) or not raw_items or len(raw_items) > MAX_PINS:
                    raise ValueError("Pick between 1 and %d items to unpin." % MAX_PINS)
                seen = set()
                for raw in raw_items:
                    seen.add(_validate_item_ref(raw, "item"))
                removed_meta = []
                removed_names = []
                kept = []
                for idx, p in enumerate(pins):
                    k = _pin_key(p["kind"], p["id"])
                    if k in seen:
                        prev_k = _pin_key(pins[idx - 1]["kind"], pins[idx - 1]["id"]) if idx > 0 else None
                        next_k = _pin_key(pins[idx + 1]["kind"], pins[idx + 1]["id"]) if idx + 1 < len(pins) else None
                        removed_meta.append((idx, copy.deepcopy(p), prev_k, next_k))
                        removed_names.append(p["name"])
                    else:
                        kept.append(p)
                if not removed_meta:
                    return {"pins": copy.deepcopy(pins), "revision": int(doc["revision"]), "removed": 0, "undo_id": ""}
                doc["pins"] = kept
                doc["revision"] = int(doc["revision"]) + 1
                _validate_doc(doc)
                self._write_locked(doc)
                undo_id = self._store_undo_locked(actor_cn, cur, {"action": "remove", "entries": removed_meta})
                self._audit(actor_cn, "Unpinned %s" % self._names_summary(removed_names), "remove", len(removed_meta))
                return {
                    "pins": copy.deepcopy(doc["pins"]),
                    "revision": int(doc["revision"]),
                    "removed": len(removed_meta),
                    "undo_id": undo_id,
                }

            if op == "move":
                rev = body.get("revision")
                if type(rev) is not int or rev != int(doc["revision"]):
                    raise PinConflictError(
                        "Pins changed since this page loaded - showing the current list.",
                        doc["pins"], doc["revision"],
                    )
                item_key = _validate_item_ref(body.get("item"), "item")
                target_key = _validate_item_ref(body.get("target"), "target")
                after = body.get("after")
                if type(after) is not bool:
                    raise ValueError("Invalid move direction.")
                if item_key not in by_key or target_key not in by_key:
                    raise ValueError("That pin is no longer in the list - reload and try again.")
                if item_key == target_key:
                    return {"pins": copy.deepcopy(pins), "revision": int(doc["revision"])}
                moved = by_key[item_key]
                others = [p for p in pins if _pin_key(p["kind"], p["id"]) != item_key]
                at_idx = next(i for i, p in enumerate(others) if _pin_key(p["kind"], p["id"]) == target_key)
                others.insert(at_idx + (1 if after else 0), moved)
                if [_pin_key(p["kind"], p["id"]) for p in others] == [_pin_key(p["kind"], p["id"]) for p in pins]:
                    return {"pins": copy.deepcopy(pins), "revision": int(doc["revision"])}
                doc["pins"] = others
                doc["revision"] = int(doc["revision"]) + 1
                _validate_doc(doc)
                self._write_locked(doc)
                self._audit(
                    actor_cn,
                    "Moved %s %s %s" % (moved["name"], "after" if after else "before", by_key[target_key]["name"]),
                    "move", 1,
                )
                return {"pins": copy.deepcopy(doc["pins"]), "revision": int(doc["revision"])}

            if op == "restore":
                self._prune_undos_locked(cur)
                undo_id = str(body.get("undo_id") or "").strip()
                rec = self._undos.get(undo_id)
                if not rec or rec.get("actor") != str(actor_cn or ""):
                    raise ValueError("Undo has expired or is no longer available.")
                self._undos.pop(undo_id, None)
                if rec["action"] == "add":
                    added_at = _iso_utc(rec["at"])
                    drop_keys = {k for k in rec["keys"] if k in by_key
                                 and by_key[k]["by"] == rec["actor"] and by_key[k]["at"] == added_at}
                    kept = [p for p in pins if _pin_key(p["kind"], p["id"]) not in drop_keys]
                    dropped = [p["name"] for p in pins if _pin_key(p["kind"], p["id"]) in drop_keys]
                    if not dropped:
                        return {"pins": copy.deepcopy(pins), "revision": int(doc["revision"])}
                    doc["pins"] = kept
                    doc["revision"] = int(doc["revision"]) + 1
                    _validate_doc(doc)
                    self._write_locked(doc)
                    self._audit(actor_cn, "Undid pin of %s" % self._names_summary(dropped), "restore", len(dropped))
                    return {"pins": copy.deepcopy(doc["pins"]), "revision": int(doc["revision"])}
                if rec["action"] == "remove":
                    entries = sorted(rec["entries"], key=lambda e: e[0])
                    to_restore = [e for e in entries if _pin_key(e[1]["kind"], e[1]["id"]) not in by_key]
                    room = max(0, MAX_PINS - len(pins))
                    if len(to_restore) > room:
                        raise ValueError("The overview holds %d pins. Unpin some first (%d free)." % (MAX_PINS, room))
                    if not to_restore:
                        return {"pins": copy.deepcopy(pins), "revision": int(doc["revision"])}
                    restored_names = []
                    for idx, stored_pin, prev_k, next_k in to_restore:
                        key = _pin_key(stored_pin["kind"], stored_pin["id"])
                        pin = copy.deepcopy(stored_pin)
                        item = inv.get(key)
                        if item:
                            pin["name"] = item["name"]
                            pin["site"] = item["site"]
                            pin["cluster"] = item["cluster"]
                            if item.get("good"):
                                pin["last"] = {"at": at_iso, "pct": item["pct"], "free": item["free"]}
                        # Anchor to original neighbours when they still exist; otherwise original index.
                        cur_keys = [_pin_key(p["kind"], p["id"]) for p in pins]
                        if next_k in cur_keys:
                            pos = cur_keys.index(next_k)
                        elif prev_k in cur_keys:
                            pos = cur_keys.index(prev_k) + 1
                        else:
                            pos = min(idx, len(pins))
                        pins.insert(pos, pin)
                        restored_names.append(pin["name"])
                    doc["revision"] = int(doc["revision"]) + 1
                    _validate_doc(doc)
                    self._write_locked(doc)
                    self._audit(actor_cn, "Undid unpin of %s" % self._names_summary(restored_names), "restore", len(restored_names))
                    return {"pins": copy.deepcopy(doc["pins"]), "revision": int(doc["revision"])}
                raise ValueError("Unknown undo action.")

            raise ValueError("Unknown pin operation.")
