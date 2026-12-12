"""Ask ACT audit and conversations. Only accept masked content at this boundary."""
import contextlib
import datetime
import hashlib
import sqlite3
import threading
import uuid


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
