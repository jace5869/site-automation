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
LIVE_PAGES = ("ops", "snapmirror", "snapshots")
_FORMULA_CHARS = ("=", "+", "-", "@", "\t", "\r")


def _norm_req_pages(req_pages):
    if not req_pages:
        return ""
    if isinstance(req_pages, str):
        items = req_pages.split(",")
    else:
        items = list(req_pages)
    clean = sorted({str(p).strip().lower() for p in items if str(p).strip().lower() in LIVE_PAGES})
    return ",".join(clean)


def _is_missing_column(exc):
    msg = str(exc).lower()
    return (getattr(exc, "args", ())[:1] == (1054,) or "unknown column" in msg or "no such column" in msg)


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
                        model VARCHAR(255) NOT NULL, status VARCHAR(32) NOT NULL, seconds INTEGER NOT NULL,
                        req_pages VARCHAR(64) NOT NULL DEFAULT '',
                        read_at VARCHAR(255) NOT NULL DEFAULT ''
                    """ + index + ")")
                    if sqlite:
                        execute("CREATE INDEX IF NOT EXISTS ask_page ON ask_act_log(page_key, page_kind, at)")
                    execute("""CREATE TABLE IF NOT EXISTS ask_act_history (
                        id CHAR(32) PRIMARY KEY, answer_masked MEDIUMTEXT NOT NULL,
                        saved INTEGER NOT NULL DEFAULT 0, rating INTEGER NOT NULL DEFAULT 0,
                        cards_json MEDIUMTEXT
                    )""")
                    # Plain MySQL 8.4 + SQLite safe migrations for pre-existing tables.
                    for probe_sql, alter_sql in (
                        ("SELECT req_pages FROM ask_act_log LIMIT 1",
                         "ALTER TABLE ask_act_log ADD COLUMN req_pages VARCHAR(64) NOT NULL DEFAULT ''"),
                        ("SELECT read_at FROM ask_act_log LIMIT 1",
                         "ALTER TABLE ask_act_log ADD COLUMN read_at VARCHAR(255) NOT NULL DEFAULT ''"),
                        ("SELECT cards_json FROM ask_act_history LIMIT 1",
                         "ALTER TABLE ask_act_history ADD COLUMN cards_json MEDIUMTEXT"),
                    ):
                        try:
                            execute(probe_sql).fetchall()
                        except Exception as exc:
                            if not _is_missing_column(exc):
                                raise
                            execute(alter_sql)
                    conn.commit()
                    self.ready = True
            yield execute
            conn.commit()

    @staticmethod
    def scope(user, kind, key):
        # Binary comparison avoids MySQL's case/accent-insensitive identity collisions.
        return (hashlib.sha256(user.encode()).hexdigest(), kind, hashlib.sha256(key.encode()).hexdigest())

    def record(self, scope, question, model, status, seconds, answer="", req_pages=(), read_at="", cards_json=None):
        ident = uuid.uuid4().hex
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        pages_str = _norm_req_pages(req_pages)
        read_str = str(read_at or "")[:255]
        cards_str = cards_json if isinstance(cards_json, str) else None
        with self.session() as execute:
            execute("""INSERT INTO ask_act_log
                (id, at, user, page_kind, page_key, question_masked, answer_chars, model, status, seconds, req_pages, read_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (ident, now, *scope, question, len(answer), model[:255], status, int(seconds), pages_str, read_str))
            if status == "ok":
                execute("INSERT INTO ask_act_history (id, answer_masked, cards_json) VALUES (%s,%s,%s)",
                        (ident, answer, cards_str))
        return ident

    def history(self, scope, allowed_pages=None):
        user, kind, key = scope
        with self.session() as execute:
            rows = execute("""SELECT l.id, l.at, l.question_masked, h.answer_masked, h.saved, h.rating, l.user,
                l.req_pages, h.cards_json
                FROM ask_act_log l JOIN ask_act_history h ON h.id=l.id
                WHERE l.page_kind=%s AND l.page_key=%s AND (l.user=%s OR h.saved=1)
                ORDER BY l.at DESC LIMIT 50""", (kind, key, user)).fetchall()
        check_live = kind == "vmware" or allowed_pages is not None
        allowed_set = set(allowed_pages or ())
        out = []
        for i, at, q, a, saved, rating, owner, req_pages, cards_json in rows:
            if check_live:
                req = [p for p in str(req_pages or "").split(",") if p]
                # Legacy rows without stored scope are never shown.
                if not req or not set(req).issubset(allowed_set):
                    continue
            out.append(dict(
                id=i, at=at, question=q, answer=a, saved=bool(saved),
                rating=rating if owner == user else 0, shared=owner != user,
                cards_json=cards_json,
            ))
        return out

    def update(self, scope, ident, save, rating, allowed_pages=None):
        with self.session() as execute:
            row = execute("""SELECT id, req_pages FROM ask_act_log WHERE id=%s AND user=%s
                            AND page_kind=%s AND page_key=%s AND status='ok'""", (ident, *scope)).fetchone()
            if not row:
                return False
            if allowed_pages is not None or scope[1] == "vmware":
                req = [p for p in str(row[1] or "").split(",") if p]
                if not req or not set(req).issubset(set(allowed_pages or ())):
                    return "forbidden"
            if save:
                execute("UPDATE ask_act_history SET saved=1 WHERE id=%s", (ident,))
            else:
                execute("UPDATE ask_act_history SET rating=%s WHERE id=%s", (rating, ident))
            return True

    def get_previous(self, scope, ident, current_read_at):
        """Load a prior masked answer ONLY when owner, kind, key and read_at all match."""
        import re
        if not isinstance(ident, str) or not re.fullmatch(r"[a-f0-9]{32}", ident):
            return None
        cur_read = str(current_read_at or "")[:255]
        if not cur_read:
            return None
        with self.session() as execute:
            row = execute("""SELECT h.answer_masked, l.read_at
                FROM ask_act_log l JOIN ask_act_history h ON h.id=l.id
                WHERE l.id=%s AND l.user=%s AND l.page_kind=%s AND l.page_key=%s AND l.status='ok'""",
                          (ident, *scope)).fetchone()
        if not row:
            return None
        answer_masked, stored_read_at = row
        if not stored_read_at or str(stored_read_at) != cur_read:
            return None
        text = str(answer_masked or "").strip()
        return text[:4000] if text else None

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
