"""1.199.0 · Team Hide and Ignore choices for VI & NetApp.

The store publishes immutable snapshots. A Resolution belongs to one collector
view and keeps its full object index private, separate from the page response.
"""
from bisect import bisect_left
import collections
import datetime
import json
import math
import os
import stat
import tempfile
import threading
import time
import uuid
from urllib.parse import unquote
from zoneinfo import ZoneInfo

from ops_pins import _unique

BERLIN = ZoneInfo("Europe/Berlin")
MAX_BYTES = 16 * 1024 * 1024
MAX_ITEMS = 5000
MAX_RULES = 100
MAX_HISTORY = 10000
KINDS = ("aggr", "vol", "lun", "ds", "copy", "snap", "host", "vm")
SCOPES = {"aggr": ("vol",), "svm": ("vol",), "prefix": ("vol", "ds", "vm"),
          "ls": ("copy",), "route": ("copy",), "snapsvm": ("snap",), "hostcl": ("host",)}
POLICY = {
    "host_down": dict(hide="never", why="A host is down."),
    "ds_inaccessible": dict(hide="never", why="Storage cannot be reached."),
    "disk": dict(hide="never", why="Check failed disks and spare capacity."),
    "node_ha": dict(hide="never", why="A node or its takeover is at risk."),
    "cluster_ha": dict(hide="never", why="HA is off or spare capacity is missing."),
    "vc_services": dict(hide="never", why="vCenter services need attention."),
    "not_read": dict(hide="never", why="Not read. Health is unknown."),
    "broken": dict(hide="dated", why="A broken copy needs an end date within 30 days.", max_days=30),
    "unsupported": dict(hide="never", why="No hideable object. Acknowledge this finding."),
    "normal": dict(hide="yes", why=""),
}
LEVELS = ("P3", "P2", "P1")
ACK_OPS = ("ack", "unack", "gone", "worse")
FORM = ("mode", "reason", "note", "until", "crit")
GROUP = ("scope", "what", "value")
REASONS = ("full", "test", "retire", "ticket", "team", "copy", "other")
EXCEPTIONS = ("Exception to rule", "Exception to parent")
ERRORS = {
    1: (403, "Hide access needed — ask the portal admin to add Hide in Admin > Access."),
    2: (400, "Invalid choice — pick a reason, valid end date and object or group."),
    3: (404, "Object or rule no longer found — refresh the list."),
    4: (409, "The list changed — review the latest list and save again."),
    5: (409, "Pinned for the team — unpin first or pick Ignore."),
    6: (400, "List or selection too large — remove old entries or use a rule."),
    7: (503, "Hide list cannot be read — fix or restore ops-hide.json."),
    8: (503, "Changes could not be saved — check the portal data volume."),
    9: (409, "Undo expired or the list changed — open Hidden and ignored."),
    10: (400, "Always shown — acknowledge this finding instead."),
    11: (400, "Broken copy — choose an end date within 30 days."),
    12: (400, "Invalid acknowledgement note — use up to 60 characters on one line."),
    13: (404, "Problem or acknowledgement no longer found — refresh Needs attention."),
}


class HideError(ValueError):
    def __init__(self, number, revision=None):
        self.status, line = ERRORS[number]
        code = "SA-HIDE-%02d" % number
        super().__init__("%s: %s See docs/SITE_PORTAL.md#%s" % (code, line, code.lower()))
        self.answer = dict(code=code, error=str(self))
        if self.status == 409 and revision is not None:
            self.answer["revision"] = revision


def _check(valid):
    if not valid:
        raise HideError(2)


def _text(value, required=True, limit=4096):
    _check(isinstance(value, str) and len(value) <= limit and (not required or value.strip())
           and all(c >= " " and c != "\x7f" for c in value))
    value.encode("utf-8")
    return value


def _date(value):
    if value:
        _check(datetime.date.fromisoformat(value).isoformat() == value)
    return value


def _form(row, today="", exception=False):
    f = {k: row[k] for k in FORM}
    _check(f["crit"] in ("back", "stay"))
    _check(f["mode"] == "show" if exception else f["mode"] in ("hide", "ignore"))
    _check(f["reason"] in (EXCEPTIONS if exception else REASONS))
    note = _text(f["note"], False).strip()
    _check(1 <= len(note) <= 60 if f["reason"] == "other" else not note)
    f["note"] = note
    end = _date(_text(f["until"], False))
    _check(not end or end >= today)
    return f


def _group(row):
    g = {k: _text(row[k]) for k in GROUP}
    _check(g["what"] in SCOPES.get(g["scope"], ()))
    return g


def policy(kind, obj, target=True, unread=False):
    if unread or obj.get("stale") or obj.get("sev") == "unknown":
        return POLICY["not_read"]
    if kind in ("snapmirror", "copy") and (
            str(obj.get("state")).lower().replace("_", "-") == "broken-off"
            or str(obj.get("health_label")).lower() == "broken off"):
        return POLICY["broken"]
    return POLICY.get(kind, POLICY["normal" if target else "unsupported"])


def _allowed(rule, until, today):
    if rule["hide"] == "never":
        return False
    if rule["hide"] == "dated":
        return bool(until and 0 <= (datetime.date.fromisoformat(until)
                                     - datetime.date.fromisoformat(today)).days <= rule["max_days"])
    return True


def _note(value):
    try:
        return _text(value, False, 60).strip()
    except ValueError as exc:
        raise HideError(12) from exc


def _baseline(row):
    _check(row["level"] in LEVELS and type(row["members"]) is int and row["members"] >= 1)
    _check(row["pct"] is None or type(row["pct"]) in (int, float) and math.isfinite(row["pct"]))


def _validate(doc):
    _check(isinstance(doc, dict) and set(doc) - {"critical", "acks"} == {"schema", "revision", "entries", "rules", "history"})
    _check(type(doc["schema"]) is int and doc["schema"] == 1 and type(doc["revision"]) is int and doc["revision"] >= 0)
    ids, refs, sources = set(), set(), {}
    doc.setdefault("acks", [])
    for key, limit in (("entries", MAX_ITEMS), ("acks", MAX_ITEMS), ("rules", MAX_RULES), ("history", MAX_HISTORY)):
        _check(isinstance(doc[key], list) and len(doc[key]) <= limit)
        for row in doc[key]:
            _check(isinstance(row, dict))
            for field in ("id", "by", "at"):
                _text(row[field])
            timestamp = datetime.datetime.fromisoformat(row["at"])
            _check(timestamp.tzinfo is not None and timestamp.astimezone(BERLIN).utcoffset() == timestamp.utcoffset())
            if key == "acks":
                _check(set(row) - {"sources"} == {"id", "by", "at", "note", "level", "pct", "members"})
                sources_read = row.get("sources", [])
                _check(isinstance(sources_read, list) and all(_text(s) for s in sources_read))
                _check(row["id"] not in ids and _note(row["note"]) == row["note"])
                ids.add(row["id"])
                _baseline(row)
                continue
            if key == "history":
                fields = {"revision", "op", "id", "name", "mode", "reason", "note", "by", "at"}
                _check(fields <= set(row) <= fields | {"until", "previous", "new", "ref", "kind", "src"})
                _check(type(row["revision"]) is int and 0 <= row["revision"] <= doc["revision"])
                _check(row["op"] in ("set", "add_rule", "except", "edit", "remove", "restore", "expire", "back", "renew", *ACK_OPS))
                for field in set(row) - {"revision", "previous", "new"}:
                    _text(row[field], False)
                for field in ("previous", "new"):
                    if field in row:
                        _check(set(row[field]) == set(FORM))
                        _form(row[field], exception=row[field]["mode"] == "show")
                _check(("previous" in row) == ("new" in row))
                _check(row["name"] and ("kind" not in row or row["kind"] in KINDS))
                if row["mode"] == "ack":
                    _check(row["op"] in (*ACK_OPS, "restore") and _note(row["note"]) == row["note"])
                    continue
                _check(row["op"] not in ACK_OPS)
                form = _form(dict(row, crit="back", until=row.get("until", "")), exception=row["mode"] == "show")
                _check(form["note"] == row["note"])
                continue
            _check(row["id"] not in ids)
            ids.add(row["id"])
            exception = row["mode"] == "show"
            fields = {"id", "by", "at", *FORM}
            _check(_form(row, exception=exception)["note"] == row["note"])
            if key == "rules":
                _check(not exception and set(row) == fields | {"label", *GROUP})
                _text(row["label"])
                _group(row)
            else:
                if "baseline" in row:
                    fields.add("baseline")
                    base = row["baseline"]
                    _check(not exception and set(base) == {"key", "level", "pct", "members"})
                    _text(base["key"])
                    _baseline(base)
                _check(set(row) == fields | {"kind", "name", "site", "where", "ref"} | ({"src"} if exception else set()))
                _text(row["name"])
                _text(row["site"], False)
                _text(row["where"], False)
                ref = (row["kind"], _text(row["ref"]))
                _check(row["kind"] in KINDS and ref not in refs)
                refs.add(ref)
                if exception:
                    _text(row["src"])
                    continue
            sources[row["id"]] = row
    for e in doc["entries"]:
        if e["mode"] == "show":
            _check(e["src"] in sources and e["until"] == sources[e["src"]]["until"])
    _check(isinstance(doc.get("critical", {}), dict))
    for key, src in doc.get("critical", {}).items():
        kind, _, oid = _text(key, limit=4101).partition("|")
        _check(kind in KINDS and oid and src in sources and sources[src]["crit"] == "back")


def _empty():
    return dict(schema=1, revision=0, entries=[], rules=[], history=[], acks=[])


def _event(row, op, actor, at, **extra):
    return dict(id=row["id"], name=row.get("name") or row.get("label"), mode=row["mode"],
                reason=row["reason"], note=row["note"], op=op, at=at, by=actor,
                **{k: row[k] for k in ("kind", "ref", "until", "src") if k in row}, **extra)


def _remove(doc, ids, op, actor, at):
    events = []
    for field in ("entries", "rules"):
        kept = []
        for e in doc[field]:
            if e["id"] in ids or e.get("src") in ids:
                events.append(_event(e, op, actor, at))
            else:
                kept.append(e)
        doc[field] = kept
    doc["critical"] = {k: v for k, v in doc.get("critical", {}).items() if v not in ids}
    return events


class HideStore:
    def __init__(self, folder, log=None, now_fn=None):
        self.folder = folder
        self.path = os.path.join(folder, "ops-hide.json")
        self.log = log
        self.now_fn = now_fn or time.time
        self.lock = threading.RLock()
        self.stamp = None
        self.doc = _empty()
        self.undos = {}

    def _now(self):
        return datetime.datetime.fromtimestamp(self.now_fn(), BERLIN)

    @staticmethod
    def _stamp(st):
        return st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size

    def _reload(self):
        try:
            st = os.lstat(self.path)
        except FileNotFoundError:
            if self.stamp is not None:
                self.stamp, self.doc = None, _empty()
                self.undos.clear()
            return
        _check(stat.S_ISREG(st.st_mode) and st.st_size <= MAX_BYTES)
        if self._stamp(st) == self.stamp:
            return
        with open(self.path, "rb", opener=lambda path, flags: os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
            _check(stat.S_ISREG(os.fstat(f.fileno()).st_mode))
            raw = f.read(MAX_BYTES + 1)
        _check(len(raw) <= MAX_BYTES)
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        _validate(doc)
        self.stamp, self.doc = self._stamp(st), doc
        self.undos.clear()

    def _write(self, doc):
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > MAX_BYTES:
            raise HideError(6)
        os.makedirs(self.folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=".ops-hide-")
        try:
            with os.fdopen(fd, "wb") as f:
                os.fchmod(fd, 0o600)
                f.write(raw)
                f.flush()
                os.fsync(fd)
            os.replace(tmp, self.path)
            dfd = os.open(self.folder, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
            self.stamp, self.doc = self._stamp(os.lstat(self.path)), doc
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def _save(self, doc, events, now):
        if len(doc["entries"]) > MAX_ITEMS or len(doc["acks"]) > MAX_ITEMS or len(doc["rules"]) > MAX_RULES:
            raise HideError(6)
        if not doc.get("critical"):
            doc.pop("critical", None)
        doc["revision"] += 1
        cutoff = now - datetime.timedelta(days=90)
        history = [dict(e, revision=doc["revision"]) for e in events] + doc["history"]
        doc["history"] = [h for h in history[:MAX_HISTORY] if datetime.datetime.fromisoformat(h["at"]) >= cutoff]
        _validate(doc)
        try:
            self._write(doc)
        except OSError as exc:
            raise HideError(8) from exc
        if events and self.log is not None:
            first = events[0]
            try:
                self.log.add(dict(event="ops_hide_changed", actor=first["by"], user=first["by"],
                                  op=first["op"], count=len(events),
                                  detail=("%s · %s · %s (%d)" % (first["op"], first["name"], first["reason"], len(events)))[:400]))
            except Exception:
                pass  # The file and its history have already been committed.

    def _current(self, now):
        try:
            self._reload()
        except (ValueError, KeyError, TypeError, OSError, RecursionError, OverflowError) as exc:
            raise HideError(7) from exc
        doc = self.doc.copy()
        today = now.date().isoformat()
        expired = {r["id"] for r in doc["entries"] + doc["rules"] if r["until"] and r["until"] < today}
        old = doc["history"] and datetime.datetime.fromisoformat(doc["history"][-1]["at"]) < now - datetime.timedelta(days=90)
        if expired or old:
            events = _remove(doc, expired, "expire", "automatic", now.isoformat(timespec="seconds"))
            self._save(doc, events, now)
        return doc

    def empty_choices(self):
        return dict(_empty(), today=self._now().date().isoformat(), error="")

    def read(self):
        with self.lock:
            now = self._now()
            try:
                doc, error = self._current(now), ""
            except HideError as exc:
                doc, error = _empty(), str(exc)
            return dict(doc, today=now.date().isoformat(), error=error)

    def observe(self, resolved):
        """Record transitions once, only against the snapshot that produced them."""
        if not (resolved.transitions or resolved.ended) or resolved.doc["error"]:
            return
        with self.lock:
            now = self._now()
            try:
                doc = self._current(now)
                if doc["revision"] != resolved.doc["revision"]:
                    return
                doc["critical"] = resolved.critical
                doc["acks"] = [a for a in doc["acks"] if a["id"] not in resolved.ended]
                self._save(doc, resolved.events(now), now)
                resolved.doc.update(doc)
            except HideError as exc:
                resolved.doc["error"] = str(exc)

    def change(self, actor, body, inventory, pins=(), problems=(), causes=None):
        with self.lock:
            now = self._now()
            doc = self._current(now)
            try:
                _check(isinstance(body, dict) and type(body["revision"]) is int and body["revision"] >= 0)
                op = _text(body["op"])
                rev = doc["revision"]
                if body["revision"] != rev:
                    raise HideError(9 if op == "restore" else 4, rev)
                actor = _text(actor)
                at, today = now.isoformat(timespec="seconds"), now.date().isoformat()
                before = {k: doc.get(k, {}) for k in ("entries", "rules", "critical", "acks")}
                result = Resolution(dict(doc, today=today, error=""), pins)
                result.resolve(inventory)
                baselines = {}
                reply = {}
                if op in ("ack", "unack") or (op in ("set", "edit") and "keys" in body):
                    keys = body["keys"]
                    _check(isinstance(keys, list) and keys and all(_text(k) for k in keys) and len(set(keys)) == len(keys))
                    if len(keys) > 100:
                        raise HideError(6)
                    if op in ("ack", "unack"):
                        acks = {a["id"]: a for a in doc["acks"]}
                    if op == "ack":
                        # A retry can carry the original selection across a revision conflict.
                        skipped = [acks[k]["by"] for k in keys if k in acks]
                        reply.update(skipped=len(skipped), skipped_by=sorted(set(skipped)))
                        keys = [k for k in keys if k not in acks]
                    if not set(keys) <= (causes or {}).keys():
                        raise HideError(13)
                    if op in ("set", "edit"):
                        items = []
                        for key in keys:
                            cause = causes[key]
                            if cause["policy"]["hide"] == "never":
                                raise HideError(10)
                            target = cause["target"]
                            if target not in items:
                                items.append(target)
                            if body["crit"] == "back" and cause["baseline"]["level"] == "P1":
                                baselines[_key(target)] = dict(cause["baseline"], key=key)
                        body = dict(body, items=items)
                if op == "preview":
                    _check(body["mode"] in ("hide", "ignore") and body["crit"] in ("back", "stay"))
                    return result.preview(_group(body))
                if op in ("ack", "unack"):
                    events = []
                    note = _note(body.get("note", ""))
                    if not keys:
                        # No write, history entry or invalidation of the last real undo.
                        result.problems = problems
                        return dict(revision=rev, changed=0, undo_id="", n=result.counts(), **reply)
                    for key in keys:
                        if op == "ack":
                            ack = dict(id=key, by=actor, at=at, note=note, sources=causes[key]["sources"],
                                       **causes[key]["baseline"])
                            acks[key] = ack
                        else:
                            ack = acks.pop(key, None)
                            if not ack:
                                raise HideError(13)
                        events.append(_ack_event(ack, op, actor, at, causes[key]["title"]))
                    doc["acks"] = list(acks.values())
                elif op == "restore":
                    token = _text(body["undo_id"])
                    rec = self.undos.get(token)
                    if not rec or rec[:2] != (actor, rev) or now.timestamp() >= rec[2]:
                        raise HideError(9, rev)
                    if any(row["until"] and row["until"] < today for row in rec[3]["entries"] + rec[3]["rules"]):
                        raise HideError(9, rev)
                    doc.update(rec[3])
                    events = []
                    for original in rec[4]:
                        event = dict(original, op="restore", by=actor, at=at)
                        if "previous" in original:
                            event.update(previous=original["new"], new=original["previous"])
                            event.update({k: original["previous"][k] for k in ("mode", "reason", "note", "until")})
                        events.append(event)
                else:
                    events = result.apply(doc, body, actor, at, baselines)
                updated = Resolution(dict(doc, today=today, error=""), pins)
                updated.resolve(inventory)
                updated.problems = problems
                doc["critical"] = updated.critical
                self._save(doc, events + updated.events(now), now)
            except HideError:
                raise
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise HideError(2) from exc
            # Every previous token is now stale, even one issued to the same person.
            self.undos.clear()
            uid = ""
            if op != "restore":
                uid = uuid.uuid4().hex
                self.undos[uid] = (actor, doc["revision"], now.timestamp() + 60, before, events)
            return dict(revision=doc["revision"], changed=len(events), undo_id=uid, n=updated.counts(), **reply)


def _ack_event(ack, op, actor, at, title):
    return dict(id=ack["id"], name=title, mode="ack", reason=op, note=ack["note"], op=op, at=at, by=actor)


def _worse(old, new):
    if LEVELS.index(new["level"]) > LEVELS.index(old["level"]):
        return "higher level (%s -> %s)" % (old["level"], new["level"])
    if old["pct"] is not None and new["pct"] is not None and new["pct"] >= old["pct"] + 2:
        return "it got fuller (%g%% -> %g%%)" % (old["pct"], new["pct"])
    if new["members"] > old["members"]:
        return "more members (%d -> %d)" % (old["members"], new["members"])
    return ""


def copy_scope(sm):
    if sm.get("kind") == "Load-sharing":
        source = sm.get("src") or ""
        owner = sm.get("src_cluster") or sm.get("cluster")
        return "ls", (owner + ":" + source if owner and source else source)
    if sm.get("src_site") and sm.get("dst_site"):
        return "route", sm["src_site"] + ">" + sm["dst_site"]
    return "route", ""


def _matches(group, kind, obj):
    value = group["value"]
    if group["scope"] == "aggr":
        return ((kind == "aggr" and obj["id"] == value) or
                (kind == "vol" and value in (obj.get("aggr_ids") or [obj.get("aggr_id")])))
    if group["scope"] == "svm":
        return kind == "vol" and obj.get("svm") == value
    if kind != group["what"]:
        return False
    if kind == "copy":
        return copy_scope(obj) == (group["scope"], value)
    if kind == "host":
        return obj["cluster_id"] == value
    if kind == "snap":
        return obj["svm"] == value
    return obj["name"].startswith(value)


def _where(kind, obj):
    if kind == "copy":
        return " · ".join(filter(None, (obj.get("src_cluster"), obj.get("dst_cluster"))))
    if kind in ("host", "vm"):
        return " · ".join(filter(None, (obj.get("vc"), obj.get("cluster"))))
    return " · ".join(filter(None, (obj.get("vc") or obj.get("cluster"), obj.get("datacenter") or obj.get("svm"),
                                    obj.get("volume") if kind == "lun" else "")))


def _key(item):
    _check(isinstance(item, dict) and set(item) == {"kind", "id"} and item["kind"] in KINDS)
    return item["kind"], _text(item["id"])


class Resolution:
    def __init__(self, doc, pins=()):
        self.doc = doc
        self.pins = {(p["kind"], p["id"]) for p in pins}
        self.direct = {(e["kind"], e["ref"]): e for e in doc["entries"]}
        self.sources = {e["id"]: e for e in doc["entries"] + doc["rules"]}
        self.inventory = {}
        self.full = {}
        self.objects = {}
        self.states = {}
        self.quiet = set()
        self.transitions = []
        self.causes = {}
        self.ended = {}
        self.original = {}
        self.alert_targets = {}
        self.protected = set()
        self.critical = {k: v for k, v in doc.get("critical", {}).items()
                         if v in self.sources and self.sources[v]["crit"] == "back" and self.sources[v]["mode"] != "show"}
        self.problems = []
        self.for_write = False
        self.inventory_only = False
        self.read_sources = set()
        self.complete = set()
        self.alert_sources = {}

    def _choice(self, key, obj):
        kind, oid = key
        if key in self.direct:
            return self.direct[key], "item"
        if kind == "lun":
            parent = self.states.get(("vol", obj["volume_id"]))
            if parent and not parent["exception"] and not parent["pinKept"]:
                return self.sources[parent["src"]], "vol"
            return None, ""
        if kind == "vol":
            for aid in obj.get("aggr_ids") or [obj.get("aggr_id")]:
                parent = self.direct.get(("aggr", aid))
                if parent and parent["mode"] == "hide" and ("aggr", aid) not in self.pins:
                    return parent, "aggr"
        return next((r for r in self.doc["rules"] if _matches(r, kind, obj)), None), "rule"

    def resolve(self, inventory):
        """Parents precede children. Never infer recovery from absent or stale rows."""
        self.inventory = inventory
        for key, obj in inventory.items():
            src, via = self._choice(key, obj)
            marker = "|".join(key)
            prev = self.critical.pop(marker, None)
            if not src:
                continue
            mode = src["mode"]
            critical = obj["sev"] == "crit"
            unknown = obj.get("stale") or obj.get("incomplete") or obj["sev"] == "unknown"
            if mode != "show" and src["crit"] == "back":
                # A row hidden while already critical comes back on worsening.
                # A different critical on the same object must still break through.
                base = src.get("baseline") if via == "item" else None
                findings = obj.get("findings", {})
                worse = not base or set(findings) != {base["key"]} or _worse(base, findings[base["key"]])
                if (critical and worse) or (unknown and prev == src["id"]):
                    self.critical[marker] = src["id"]
                    if prev != src["id"]:
                        self.transitions.append(("back", key, src))
                elif prev == src["id"]:
                    self.transitions.append(("renew", key, src))
            back = marker in self.critical
            kept = key in self.pins and mode != "show" and (mode == "hide" or via != "item")
            quiet = (mode != "show" and not kept and not back
                     and _allowed(policy(key[0], obj), src["until"], self.doc["today"]))
            self.states[key] = dict(mode=mode, via=via, src=src["id"], quiet=quiet, hidden=quiet and mode == "hide",
                                    back=back, pinKept=kept, critKept=quiet and critical, exception=mode == "show")
            if quiet:
                self.quiet.add(key)

    def acknowledge(self, rows):
        by_key = {c["key"]: c for c in rows}
        for ack in self.doc.get("acks", ()):
            key = ack["id"]
            row = by_key.get(key)
            current = self.causes[key]["baseline"] if row else self.original.get(key)
            if not current:
                # Absence only proves recovery after every contributing read succeeded.
                if ack.get("sources") and set(ack["sources"]) <= self.complete:
                    self.ended[key] = (ack, "gone", key)
                continue
            why = _worse(ack, current)
            if why:
                line = "Acknowledgement by %s ended: %s" % (ack["by"], why)
                if row:
                    row["ack_ended"] = line
                self.ended[key] = (ack, "worse", line)
            elif row:
                row["ack"] = dict(who=ack["by"], when=ack["at"], note=ack["note"])

    def events(self, now):
        events = [_ack_event(ack, op, "automatic", now.isoformat(timespec="seconds"), title)
                  for ack, op, title in self.ended.values()]
        for op, key, src in self.transitions:
            row = dict(src, kind=key[0], ref=key[1], name=self.inventory[key]["name"])
            events.append(_event(row, op, "automatic", now.isoformat(timespec="seconds")))
        return events

    def counts(self):
        def quiet(key):
            return key in self.quiet or (key[0] == "snap" and ("vol", key[1]) in self.quiet)

        dropped = sum(all(quiet(k) for key, owners in group for k in (owners or (key,))) for group in self.problems)
        return dict(hidden=sum(s["hidden"] for s in self.states.values()),
                    ignored=sum(s["quiet"] and not s["hidden"] for s in self.states.values()),
                    back=sum(s["back"] for s in self.states.values()), pinKept=sum(s["pinKept"] for s in self.states.values()),
                    critKept=sum(s["critKept"] for s in self.states.values()), notCounted=dropped,
                    items=len(self.direct), rules=len(self.doc["rules"]))

    def header(self):
        return dict(revision=self.doc["revision"], today=self.doc["today"], n=self.counts(), error=self.doc["error"])

    def choices(self):
        groups = {}
        names = {"ds": [], "vol": [], "vm": []}
        labels = {"ds": "Datastores", "vol": "Volumes", "vm": "VMs"}

        def add(scope, what, value, label, where):
            if value:
                rec = groups.setdefault((scope, what, value), dict(scope=scope, what=what, value=value,
                                                                  label=label, where=set(), n=0))
                rec["where"].add(where)
                rec["n"] += 1

        for (kind, oid), obj in self.inventory.items():
            if kind == "vol":
                add("svm", "vol", obj.get("svm"), obj.get("svm"), obj["cluster"])
                for aid in set(obj.get("aggr_ids") or [obj.get("aggr_id")]):
                    parent = self.inventory.get(("aggr", aid))
                    if parent:
                        add("aggr", "vol", aid, parent["name"], parent["cluster"])
            if kind == "aggr":
                add("aggr", "vol", oid, obj["name"], obj["cluster"])
            if kind == "copy":
                scope, value = copy_scope(obj)
                add(scope, kind, value, value.replace(">", " to "), _where(kind, obj))
            if kind == "snap":
                add("snapsvm", kind, obj.get("svm"), obj.get("svm"), obj["cluster"])
            if kind == "host":
                add("hostcl", kind, obj["cluster_id"], obj["cluster"], obj["vc"])
            if kind in names:
                names[kind].append(obj["name"])
                for i, c in enumerate(obj["name"][:-1]):
                    if i and c in "_-.":
                        prefix = obj["name"][:i + 1]
                        add("prefix", kind, prefix, prefix, labels[kind])
        # Adjacent names also expose shared starts without a separator.
        for kind, values in names.items():
            values.sort()
            for left, right in zip(values, values[1:]):
                prefix = os.path.commonprefix((left, right))
                if not prefix or ("prefix", kind, prefix) in groups:
                    continue
                add("prefix", kind, prefix, prefix, labels[kind])
                groups["prefix", kind, prefix]["n"] = (bisect_left(values, prefix + chr(0x10ffff))
                                                       - bisect_left(values, prefix))
        return sorted((dict(r, where=", ".join(sorted(r["where"]))) for r in groups.values()
                       if r["scope"] != "prefix" or r["n"] > 1), key=lambda r: (-r["n"], r["label"]))

    def sheet(self):
        rows = []
        for (kind, oid), state in self.states.items():
            obj = self.inventory[kind, oid]
            rows.append(dict(kind=kind, id=oid, name=obj["name"], site=obj["site"], where=_where(kind, obj),
                             sev=obj["sev"], availability="Not read" if obj.get("stale") else "", state=state))
        for (kind, oid), e in self.direct.items():
            if (kind, oid) in self.inventory:
                continue
            source = oid.removeprefix("sm:") if kind == "copy" else oid
            found = (kind, unquote(source.partition(":")[0])) in self.read_sources
            state = dict(mode=e["mode"], via="item", src=e["id"], quiet=False, hidden=False,
                         back=False, pinKept=False, critKept=False, exception=e["mode"] == "show")
            rows.append(dict(kind=kind, id=oid, name=e["name"], site=e["site"], where=e["where"],
                             sev="unknown", availability="Not found" if found else "Not read", state=state))
        return dict(self.header(), rows=rows, choices=self.choices(), entries=self.doc["entries"],
                    rules=self.doc["rules"], history=self.doc["history"])

    def preview(self, group):
        out = dict(revision=self.doc["revision"], n=0, critical=0, warning=0, notread=0, ok=0,
                   pinned=0, exceptions=0, overlaps=0, sample=[], luns=0, luns_critical=0)
        volumes = set()
        for key, obj in self.inventory.items():
            if not _matches(group, key[0], obj):
                if key[0] == "lun" and obj["volume_id"] in volumes and key not in self.direct:
                    out["luns"] += 1
                    out["luns_critical"] += obj["sev"] == "crit" and not obj.get("stale")
                continue
            if key[0] == "vol" and key not in self.pins and not self.states.get(key, {}).get("exception"):
                volumes.add(key[1])
            out["n"] += 1
            sev = "unknown" if obj.get("stale") else obj["sev"]
            out[{"crit": "critical", "warn": "warning", "ok": "ok"}.get(sev, "notread")] += 1
            out["pinned"] += key in self.pins
            out["exceptions"] += bool(self.states.get(key, {}).get("exception"))
            out["overlaps"] += any(_matches(r, key[0], obj) for r in self.doc["rules"])
            if len(out["sample"]) < 6:
                out["sample"].append((obj["name"], obj.get("vc") or obj.get("cluster") or ""))
        # two clusters (or vCenters) can share a name: say where, only then
        names = collections.Counter(name for name, where in out["sample"])
        out["sample"] = ["%s (%s)" % (name, where) if names[name] > 1 and where else name for name, where in out["sample"]]
        if not out["n"] or (group["scope"] == "aggr" and ("aggr", group["value"]) not in self.inventory):
            raise HideError(3)
        return out

    def apply(self, doc, body, actor, at, baselines):
        op = body["op"]
        if op == "remove":
            ids = body["ids"]
            _check(isinstance(ids, list) and ids and all(_text(i) for i in ids) and len(set(ids)) == len(ids))
            if len(ids) > 100:
                raise HideError(6)
            if not set(ids) <= self.sources.keys():
                raise HideError(3)
            return _remove(doc, set(ids), op, actor, at)
        _check(op in ("set", "add_rule", "except", "edit"))
        common = dict(by=actor, at=at)
        if op != "except":
            common.update(_form(body, self.doc["today"]))
        changes, events = {}, []

        def save(row, old=None):
            if row["mode"] == "hide" and (row.get("kind"), row.get("ref")) in self.pins:
                raise HideError(5, doc["revision"])
            if row["mode"] != "show":
                if row.get("what") == "copy":
                    matches = (obj for (kind, _), obj in self.inventory.items() if _matches(row, kind, obj))
                elif row.get("kind") == "copy":
                    matches = [self.inventory.get(("copy", row["ref"]))]
                else:
                    matches = ()
                for obj in matches:
                    if obj:
                        rule = policy("copy", obj)
                        if not _allowed(rule, row["until"], self.doc["today"]):
                            raise HideError(11 if rule["hide"] == "dated" else 10)
            changes[row["id"]] = row
            diff = {}
            if old:
                diff = dict(previous={k: old[k] for k in FORM}, new={k: row[k] for k in FORM})
            events.append(_event(row, op, actor, at, **diff))

        if op == "add_rule":
            group = _group(body)
            self.preview(group)
            label = group["value"]
            if group["scope"] == "aggr":
                label = self.inventory["aggr", label]["name"]
            elif group["scope"] == "hostcl":
                label = next(obj["cluster"] for (kind, _), obj in self.inventory.items() if _matches(group, kind, obj))
            save(dict(common, **group, id=uuid.uuid4().hex, label=label))
        elif op == "edit":
            old = self.sources.get(_text(body["id"]))
            if not old:
                raise HideError(3)
            _check(old["mode"] != "show")
            row = dict(old, **common)
            if "keys" in body:
                key = (old.get("kind"), old.get("ref"))
                _check([_key(item) for item in body["items"]] == [key])
                if key in baselines:
                    row["baseline"] = baselines[key]
            save(row, old)
        else:
            items = [body["item"]] if op == "except" else body["items"]
            _check(isinstance(items, list) and items)
            if len(items) > 100:
                raise HideError(6)
            for item in items:
                key = _key(item)
                obj = self.inventory.get(key)
                if not obj:
                    raise HideError(3)
                old = self.direct.get(key)
                if op == "except":
                    state = self.states.get(key)
                    _check(not old and state and state["src"] == body["src"])
                    src = self.sources[state["src"]]
                    common.update(mode="show", src=src["id"], reason=EXCEPTIONS[0 if "scope" in src else 1],
                                  note="", until=src["until"], crit="back")
                row = dict(common, kind=key[0], ref=key[1], name=obj["name"], site=obj["site"],
                           where=_where(key[0], obj), id=old["id"] if old else uuid.uuid4().hex)
                if key in baselines:
                    row["baseline"] = baselines[key]
                elif (op == "set" and "keys" not in body and row["crit"] == "back"
                      and self.states.get(key, {}).get("back") and len(obj.get("findings", {})) == 1):
                    finding, current = next(iter(obj["findings"].items()))
                    row["baseline"] = dict(current, key=finding)
                save(row, old)
            _check(len({_key(i) for i in items}) == len(items))

        # Keep rule order on edit. An exception cannot outlive its parent.
        for field in ("entries", "rules"):
            rows = []
            for old in doc[field]:
                row = changes.get(old["id"], old)
                parent = changes.get(row.get("src"))
                if parent:
                    if parent.get("kind") == "aggr" and parent["mode"] != "hide":
                        events.append(_event(row, "remove", actor, at))
                        continue
                    row = dict(row, until=parent["until"])
                rows.append(row)
            rows.extend(r for k, r in changes.items() if k not in self.sources and ("scope" in r) == (field == "rules"))
            doc[field] = rows
        return events
