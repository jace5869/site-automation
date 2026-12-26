"""Portal access requests inbox (My access + Admin > Access).

Follows ask_store.py: report DB (MySQL 8.4 ONLY_FULL_GROUP_BY compatible) when
configured, else SQLite on the portal data volume. Tables are created on first use.
This module records requests and admin decisions ONLY — it never grants access.
"""
import contextlib
import datetime
import hashlib
import sqlite3
import threading
import time
import uuid

import ask_act

MAX_REASON_LEN = 300
MAX_NOTE_LEN = 300


class DuplicateRequestError(Exception):
    """An open request already exists for this person and item."""


class RateLimitError(Exception):
    def __init__(self, retry_after):
        self.retry_after = max(1, int(retry_after))
        super().__init__("Too many access requests. Try again in %d seconds." % self.retry_after)


class Store:
    def __init__(self, connect, clock=time.time, max_per_window=5, window_seconds=600):
        self.connect = connect
        self.clock = clock
        self.max_per_window = max(1, int(max_per_window))
        self.window_seconds = max(1, int(window_seconds))
        self.ready = False
        self.lock = threading.Lock()
        self.submitting = threading.Lock()          # one portal process: a double click finds its first request stored
        self._hits = {}

    @contextlib.contextmanager
    def session(self):
        with contextlib.closing(self.connect()) as conn, contextlib.closing(conn.cursor()) as cur:
            is_sqlite = isinstance(conn, sqlite3.Connection)

            def execute(sql, args=()):
                cur.execute(sql.replace("%s", "?") if is_sqlite else sql, args)
                return cur

            with self.lock:
                if not self.ready:
                    idx = "" if is_sqlite else ", INDEX req_open (requester_hash, item_kind, item_key, status), INDEX req_status (status, created_at)"
                    execute("""CREATE TABLE IF NOT EXISTS portal_access_requests (
                        id CHAR(32) PRIMARY KEY,
                        requester_cn VARCHAR(255) NOT NULL,
                        requester_hash CHAR(64) NOT NULL,
                        item_kind VARCHAR(16) NOT NULL,
                        item_key VARCHAR(128) NOT NULL,
                        item_label VARCHAR(255) NOT NULL,
                        reason VARCHAR(300) NOT NULL,
                        status VARCHAR(16) NOT NULL,
                        created_at VARCHAR(32) NOT NULL,
                        decided_at VARCHAR(32) NOT NULL DEFAULT '',
                        decided_by VARCHAR(255) NOT NULL DEFAULT '',
                        decision_note VARCHAR(300) NOT NULL DEFAULT ''
                    """ + idx + ")")
                    if is_sqlite:
                        execute("CREATE INDEX IF NOT EXISTS req_open ON portal_access_requests(requester_hash, item_kind, item_key, status)")
                        execute("CREATE INDEX IF NOT EXISTS req_status ON portal_access_requests(status, created_at)")
                    conn.commit()
                    self.ready = True
            yield execute
            conn.commit()

    @staticmethod
    def _hash(cn):
        return hashlib.sha256(str(cn or "").encode("utf-8", "replace")).hexdigest()

    def _check_rate(self, rhash):
        now = float(self.clock())
        cutoff = now - self.window_seconds
        with self.lock:
            kept = [t for t in self._hits.get(rhash, ()) if t > cutoff]
            if len(kept) >= self.max_per_window:
                retry = int(kept[0] + self.window_seconds - now) + 1
                self._hits[rhash] = kept
                raise RateLimitError(retry)
            kept.append(now)
            self._hits[rhash] = kept

    def _row_dict(self, row):
        return {
            "id": row[0],
            "requester_cn": row[1],
            "item_kind": row[2],
            "item_key": row[3],
            "item_label": row[4],
            "reason": row[5],
            "status": row[6],
            "created_at": row[7],
            "decided_at": row[8],
            "decided_by": row[9],
            "decision_note": row[10],
        }

    def submit(self, cn, item_kind, item_key, item_label, reason=""):
        cn = str(cn or "").strip()[:255]
        item_kind = str(item_kind or "").strip().lower()
        item_key = str(item_key or "").strip()[:128]
        item_label = str(item_label or "").strip()[:255]
        raw_reason = str(reason or "").strip()
        if not cn:
            raise ValueError("Requester identity is required.")
        if item_kind not in ("page", "template"):
            raise ValueError("Invalid item type.")
        if not item_key or not item_label:
            raise ValueError("Select a page or template.")
        if len(raw_reason) > MAX_REASON_LEN:
            raise ValueError("Reason must be %d characters or fewer." % MAX_REASON_LEN)

        rhash = self._hash(cn)
        # Check dedupe before consuming a rate-limit slot? Rate-limit first prevents hammering.
        self._check_rate(rhash)
        scrubbed = ask_act.scrub(raw_reason)[:MAX_REASON_LEN] if raw_reason else ""
        ident = uuid.uuid4().hex
        now_iso = datetime.datetime.fromtimestamp(float(self.clock()), tz=datetime.timezone.utc).isoformat()
        with self.submitting, self.session() as execute:
            existing = execute(
                "SELECT id FROM portal_access_requests WHERE requester_hash=%s AND item_kind=%s AND item_key=%s AND status='open'",
                (rhash, item_kind, item_key),
            ).fetchone()
            if existing:
                raise DuplicateRequestError("You already have an open request for %s." % item_label)
            execute(
                """INSERT INTO portal_access_requests
                (id, requester_cn, requester_hash, item_kind, item_key, item_label, reason, status, created_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (ident, cn, rhash, item_kind, item_key, item_label, scrubbed, "open", now_iso),
            )
        return {
            "id": ident,
            "requester_cn": cn,
            "item_kind": item_kind,
            "item_key": item_key,
            "item_label": item_label,
            "reason": scrubbed,
            "status": "open",
            "created_at": now_iso,
            "decided_at": "",
            "decided_by": "",
            "decision_note": "",
        }

    def list_for_user(self, cn, limit=50):
        rhash = self._hash(cn)
        lim = max(1, min(200, int(limit)))
        with self.session() as execute:
            rows = execute(
                """SELECT id, requester_cn, item_kind, item_key, item_label, reason, status,
                          created_at, decided_at, decided_by, decision_note
                   FROM portal_access_requests
                   WHERE requester_hash=%s
                   ORDER BY created_at DESC LIMIT %s""",
                (rhash, lim),
            ).fetchall()
        return [self._row_dict(r) for r in rows]

    def list_all(self, status=None, limit=200):
        lim = max(1, min(500, int(limit)))
        with self.session() as execute:
            if status in ("open", "done", "declined"):
                rows = execute(
                    """SELECT id, requester_cn, item_kind, item_key, item_label, reason, status,
                              created_at, decided_at, decided_by, decision_note
                       FROM portal_access_requests
                       WHERE status=%s
                       ORDER BY created_at DESC LIMIT %s""",
                    (status, lim),
                ).fetchall()
            else:
                rows = execute(
                    """SELECT id, requester_cn, item_kind, item_key, item_label, reason, status,
                              created_at, decided_at, decided_by, decision_note
                       FROM portal_access_requests
                       ORDER BY CASE WHEN status='open' THEN 0 ELSE 1 END, created_at DESC LIMIT %s""",
                    (lim,),
                ).fetchall()
        return [self._row_dict(r) for r in rows]

    def decide(self, req_id, decision, admin_cn, note=""):
        req_id = str(req_id or "").strip()
        decision = str(decision or "").strip().lower()
        if decision not in ("done", "declined"):
            raise ValueError("Decision must be done or declined.")
        raw_note = str(note or "").strip()
        if len(raw_note) > MAX_NOTE_LEN:
            raise ValueError("Note must be %d characters or fewer." % MAX_NOTE_LEN)
        clean_note = ask_act.scrub(raw_note)[:MAX_NOTE_LEN] if raw_note else ""
        now_iso = datetime.datetime.fromtimestamp(float(self.clock()), tz=datetime.timezone.utc).isoformat()
        admin_cn = str(admin_cn or "").strip()[:255]
        with self.session() as execute:
            row = execute(
                "SELECT id FROM portal_access_requests WHERE id=%s AND status='open'",
                (req_id,),
            ).fetchone()
            if not row:
                return None
            execute(
                """UPDATE portal_access_requests
                   SET status=%s, decided_at=%s, decided_by=%s, decision_note=%s
                   WHERE id=%s AND status='open'""",
                (decision, now_iso, admin_cn, clean_note, req_id),
            )
            out = execute(
                """SELECT id, requester_cn, item_kind, item_key, item_label, reason, status,
                          created_at, decided_at, decided_by, decision_note
                   FROM portal_access_requests WHERE id=%s""",
                (req_id,),
            ).fetchone()
        return self._row_dict(out) if out else None
