"""Ask ACT audit and conversations. Only accept masked content at this boundary."""
import contextlib
import csv
import datetime
import hashlib
import io
import sqlite3
import threading
import uuid

ADMIN_PAGE_KINDS = ("report", "container", "job", "actions", "approval", "vmware", "formalize", "demand")
ADMIN_STATUSES = ("ok", "errors", "error", "timeout", "stopped", "refused", "missing", "interrupted")
ADMIN_RATINGS = ("helpful", "unhelpful", "unrated")
_FORMULA_CHARS = ("=", "+", "-", "@", "\t", "\r")


def _guard_csv_cell(value):
    text = "" if value is None else str(value)
    if text and (text.startswith(_FORMULA_CHARS) or text.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + text
    return text


class Store:
    def __init__(self, connect):
        self.connect = connect
        self.ready = False
        self.lock = threading.Lock()

    @contextlib.contextmanager
    def session(self):
        with contextlib.closing(self.connect()) as conn, contextlib.closing(conn.cursor()) as cur:
            sqlite = isinstance(conn, sqlite3.Connection)

            def execute(sql, args=()):
                cur.execute(sql.replace("%s", "?") if sqlite else sql, args)
                return cur

            with self.lock:
                if not self.ready:
                    # MySQL's inline index uses the same CREATE grant as the table.
                    index = "" if sqlite else ", INDEX ask_page (page_key, page_kind, at)"
                    execute("""CREATE TABLE IF NOT EXISTS ask_act_log (
                        id CHAR(32) PRIMARY KEY, at VARCHAR(32) NOT NULL, user CHAR(64) NOT NULL,
                        page_kind VARCHAR(12) NOT NULL, page_key CHAR(64) NOT NULL,
                        question_masked TEXT NOT NULL, answer_chars INTEGER NOT NULL,
                        model VARCHAR(255) NOT NULL, status VARCHAR(32) NOT NULL, seconds INTEGER NOT NULL
                    """ + index + ")")
                    if sqlite:
                        execute("CREATE INDEX IF NOT EXISTS ask_page ON ask_act_log(page_key, page_kind, at)")
                    execute("""CREATE TABLE IF NOT EXISTS ask_act_history (
                        id CHAR(32) PRIMARY KEY, answer_masked MEDIUMTEXT NOT NULL,
                        saved INTEGER NOT NULL DEFAULT 0, rating INTEGER NOT NULL DEFAULT 0
                    )""")
                    conn.commit()
                    self.ready = True
            yield execute
            conn.commit()

    @staticmethod
    def scope(user, kind, key):
        # Binary comparison avoids MySQL's case/accent-insensitive identity collisions.
        return (hashlib.sha256(user.encode()).hexdigest(), kind, hashlib.sha256(key.encode()).hexdigest())

    def record(self, scope, question, model, status, seconds, answer=""):
        ident = uuid.uuid4().hex
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with self.session() as execute:
            execute("""INSERT INTO ask_act_log
                (id, at, user, page_kind, page_key, question_masked, answer_chars, model, status, seconds)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (ident, now, *scope, question, len(answer), model[:255], status, int(seconds)))
            if status == "ok":
                execute("INSERT INTO ask_act_history (id, answer_masked) VALUES (%s,%s)", (ident, answer))
        return ident

    def history(self, scope):
        user, kind, key = scope
        with self.session() as execute:
            rows = execute("""SELECT l.id, l.at, l.question_masked, h.answer_masked, h.saved, h.rating, l.user
                FROM ask_act_log l JOIN ask_act_history h ON h.id=l.id
                WHERE l.page_kind=%s AND l.page_key=%s AND (l.user=%s OR h.saved=1)
                ORDER BY l.at DESC LIMIT 50""", (kind, key, user)).fetchall()
        return [dict(id=i, at=at, question=q, answer=a, saved=bool(saved),
                     rating=rating if owner == user else 0, shared=owner != user)
                for i, at, q, a, saved, rating, owner in rows]

    def update(self, scope, ident, save, rating):
        with self.session() as execute:
            if not execute("""SELECT id FROM ask_act_log WHERE id=%s AND user=%s
                            AND page_kind=%s AND page_key=%s AND status='ok'""", (ident, *scope)).fetchone():
                return False
            if save:
                execute("UPDATE ask_act_history SET saved=1 WHERE id=%s", (ident,))
            else:
                execute("UPDATE ask_act_history SET rating=%s WHERE id=%s", (rating, ident))
            return True

    def admin_list(self, rating="", status="", page_kind="", limit=200):
        """Admin-only list of masked questions, page kind, rating, status, seconds. Plain MySQL 8.4 SQL."""
        cap = max(1, min(500, int(limit or 200)))
        clauses = []
        args = []
        r = str(rating or "").strip().lower()
        if r == "helpful":
            clauses.append("COALESCE(h.rating, 0) = 1")
        elif r == "unhelpful":
            clauses.append("COALESCE(h.rating, 0) = -1")
        elif r == "unrated":
            clauses.append("COALESCE(h.rating, 0) = 0")
        st = str(status or "").strip().lower()
        if st == "errors":
            clauses.append("l.status <> 'ok'")
        elif st in ADMIN_STATUSES and st != "errors":
            clauses.append("l.status = %s")
            args.append(st)
        pk = str(page_kind or "").strip().lower()
        if pk in ADMIN_PAGE_KINDS:
            clauses.append("l.page_kind = %s")
            args.append(pk)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            "SELECT l.id, l.at, l.page_kind, l.question_masked, l.answer_chars, "
            "l.model, l.status, l.seconds, COALESCE(h.rating, 0), COALESCE(h.saved, 0) "
            "FROM ask_act_log l LEFT JOIN ask_act_history h ON h.id = l.id "
            + where + " ORDER BY l.at DESC LIMIT %s"
        )
        args.append(cap)
        with self.session() as execute:
            rows = execute(sql, tuple(args)).fetchall()
        return [
            dict(
                id=i, at=at, page_kind=kind, question_masked=q, answer_chars=int(ac or 0),
                model=model, status=st_val, seconds=int(sec or 0),
                rating=int(rt or 0), saved=bool(sv),
            )
            for i, at, kind, q, ac, model, st_val, sec, rt, sv in rows
        ]

    def admin_counts(self):
        """Aggregate counts over Ask ACT log & ratings. Plain MySQL 8.4 SQL."""
        sql = (
            "SELECT COUNT(*), "
            "SUM(CASE WHEN COALESCE(h.rating, 0) = 1 THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN COALESCE(h.rating, 0) = -1 THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN l.status <> 'ok' THEN 1 ELSE 0 END) "
            "FROM ask_act_log l LEFT JOIN ask_act_history h ON h.id = l.id"
        )
        with self.session() as execute:
            row = execute(sql).fetchone() or (0, 0, 0, 0)
        return {
            "total": int(row[0] or 0),
            "helpful": int(row[1] or 0),
            "unhelpful": int(row[2] or 0),
            "errors": int(row[3] or 0),
        }

    @staticmethod
    def admin_csv(rows):
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(["When (UTC)", "Page kind", "Masked question", "Rating", "Status", "Seconds", "Model"])
        rating_label = {1: "Helpful", -1: "Not helpful", 0: ""}
        for r in rows or ():
            writer.writerow([
                _guard_csv_cell(r.get("at", "")),
                _guard_csv_cell(r.get("page_kind", "")),
                _guard_csv_cell(r.get("question_masked", "")),
                _guard_csv_cell(rating_label.get(int(r.get("rating") or 0), "")),
                _guard_csv_cell(r.get("status", "")),
                _guard_csv_cell(r.get("seconds", 0)),
                _guard_csv_cell(r.get("model", "")),
            ])
        return buf.getvalue()
