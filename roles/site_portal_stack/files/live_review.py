"""Portal-owned ACT reviews. Browser connections subscribe to a run independently."""
import copy
import json
import logging
import re
import sqlite3
import threading
import time
import traceback
import uuid

import ask_act as ask
import demands_store as ds
import review_schema as schema

try:
    import pymysql
    DB_ERRORS = (sqlite3.Error, pymysql.Error)
except ImportError:
    DB_ERRORS = (sqlite3.Error,)


EVIDENCE_ERROR = "ACT-R10: could not read the evidence. Check the TAP and attachments and run the review again."
STORE_ERROR = "ACT-R11: could not save or reload the review. Check the report database and reopen the demand."
START_ERROR = "ACT-R12: could not start the review worker. Check portal resources and run the review again."
UNKNOWN_ERROR = "ACT-R03: the review failed unexpectedly. Check the portal log for this demand number."


def _cut_json(exc):
    """Only a failure at the end of the decoded candidate suggests a cut."""
    if not isinstance(exc, json.JSONDecodeError):
        return False
    tail = exc.doc[exc.pos:]
    if exc.msg.startswith("Unterminated string") or not tail.strip():
        return True
    if exc.msg == "Expecting value":
        return tail in ("t", "tr", "tru", "f", "fa", "fal", "fals", "n", "nu", "nul", "-")
    if exc.msg.startswith("Invalid \\u"):
        return bool(re.fullmatch(r"u[0-9a-fA-F]{0,3}", tail))
    # The decoder consumes the valid numeric prefix before reporting the delimiter error.
    return exc.doc[exc.pos - 1].isdigit() and bool(re.fullmatch(r"\.|[eE][+-]?", tail))


def _answer_cut(raw):
    """True when the answer stops inside its JSON. Every object before the end is whole, or broken in its
    middle; the last one is a valid beginning that runs to the end of the text. In doubt: not cut, so the
    model gets its second try instead of a pointer to the output limit."""
    text = raw.replace("\r\n", "\n").rstrip()
    first, closing = text.find("{"), list(re.finditer(r"(?m)^[ \t]*`{3}[ \t]*$", text))
    # An odd count of fences means one of them sits inside the answer: the block is still open.
    fenced = closing and text.count("`" * 3) % 2 == 0 and "`" * 3 in text[:first]
    if fenced and first < closing[-1].start() and "{" not in text[closing[-1].end():]:
        return False  # the JSON sits in a code block that was closed on a line of its own: the model finished
    # Raw line breaks and tabs in a string are read as review_schema reads them; a number of any length
    # stays text.
    whole, pos, decoder = False, first, json.JSONDecoder(parse_int=str, parse_float=str, strict=False)
    for _ in range(50):
        if pos < 0:
            break
        if text[pos - 1:pos] == "`" and text[pos - 2:pos] != "``":
            close = text.find("`", pos)
            if close > 0 and "\n" not in text[pos:close]:
                pos = text.find("{", close)  # an example in inline code is not the answer
                continue
        try:
            obj, end = decoder.raw_decode(text, pos)
            whole = whole or bool(obj)
            pos = text.find("{", end)
        except json.JSONDecodeError as exc:
            if _cut_json(exc):
                if exc.msg.startswith("Unterminated string"):
                    # The text (before a closing fence) or one of the string's lines ends on a brace, or on a
                    # bracket not opened on that line: more likely a lost quote. A "[removed]" mark is no such end.
                    last = (text[:-3] if text.endswith("`" * 3) else text).rstrip()[-1:]
                    return last not in "}]" and not re.search(r"(?m)(?:}|^[^[\n]*\])[ \t]*\n", text[exc.pos:])
                return not (whole and text[pos:] == "{")  # a stray brace after a whole answer
            pos = text.find("{", pos + 1)
        except (RecursionError, ValueError):
            break
    return False


def _format_error(exc, limit, attempt, raw=None):
    cut = _answer_cut(raw) if isinstance(raw, str) else _cut_json(exc)
    if cut:
        return ("ACT-R04: the model cut the answer at its output limit. Raise demands_act_max_tokens "
                "(now %s) and run Site portal - deploy." % (limit or "ACT's own limit"))
    if not attempt:
        return ""  # One more chance to satisfy the review format.
    rule = schema.rule(exc)
    if rule == "No JSON object in answer":
        return "ACT-R06: the model answered in text, not in the review format. Run the review again."
    return "ACT-R05: %s. Run the review again." % rule[:48]


def _failure(error, exc, length=0, limited=False):
    return dict(code=error.partition(":")[0], exception=type(exc).__name__, answer_length=length,
                limit_passed=limited)


def admin_text(exc):
    """The error behind ACT-R11 for a portal admin: its class, the database's number and text, and our line of code."""
    args = getattr(exc, "args", ())
    if len(args) > 1 and isinstance(args[0], int):
        text = "%s %d: %s" % (type(exc).__name__, args[0], args[1])
    else:
        text = "%s: %s" % (type(exc).__name__, exc)
    try:
        text = ask.scrub(" ".join(text.split())[:600])
    except Exception:
        text = type(exc).__name__
    where = next(("%s:%d" % (f.filename.rpartition("/")[2], f.lineno) for f in reversed(traceback.extract_tb(exc.__traceback__))
                  if f.filename.endswith(("/demands_store.py", "/live_review.py"))), "")
    return text[:400] + (" (%s)" % where if where else "")


def evidence(data, cfg, emit, coverage):
    masker = ask.Masker()
    lines = []

    def source(kind, name, raw, detail="", reason="", label=""):
        if not reason:
            text = ask.clean_evidence(cfg, masker, raw, name if kind == "file" else None)
            if raw == ask.WITHHELD or text == ask.WITHHELD:
                reason, detail = "withheld", "Table mentions secret words"
            elif not text.strip():
                reason = "no_text"
            else:
                lines.append(ask.clean_evidence(cfg, masker, label or name) + "\n" + text)
        item = dict(kind=kind, name=name, detail=detail or "", reason=reason,
                    state="not_read" if reason else "read")
        coverage["not_read" if reason else "read"].append(item)
        emit("source", item)

    emit("status", dict(step="tap", text="Reading TAP"))
    tap = data["tap"]
    if tap:
        sections = ds.extract_docx(tap[4], full=True)["sections"]
        source("tap", "TAP v%d" % tap[0], "\n".join(schema.document_lines(sections, "TAP", ask.tap_table)))
    else:
        source("tap", "TAP", "", "No TAP uploaded", "no_text")

    for i, (name, _, _, _, removed, _, raw, status, note) in enumerate(data["files"], 1):
        emit("status", dict(step="files", text="Reading files", i=i, n=len(data["files"]), name=name))
        reason = "" if status == "read" else "no_text" if status else "not_read_yet"
        label = "Attachment %d %s" % (i, name) + (" (removed in ServiceNow)" if removed else "")
        source("file", name, raw or "", note, reason, label)

    emit("status", dict(step="servicenow", text="Reading demand and ServiceNow fields"))
    fields = dict(data["fields"])
    accepted = fields.pop("EA fields")
    lines.append("Demand fields\n" + ask.clean_evidence(cfg, masker, "\n".join(
        ask.sn_field(dict(label=k, value=v)) for k, v in [*fields.items(), *accepted.items()] if v)))
    sn = dict(data["snapshot"], short_description=data["title"], description=data["description"])
    values = [dict(label=k, value=v) for k, v in sn.items() if v] + data["extra"]
    source("servicenow", "ServiceNow fields", "\n".join(
        "ServiceNow %d %s" % (i, ask.sn_field(v)) for i, v in enumerate(values, 1)))
    emit("status", dict(step="discussion", text="Reading Discussion"))
    source("discussion", "Discussion", "\n".join(
        "Discussion %s Author: %s\n%s" % (mid, ds.display_name(author), body)
        for mid, author, body, _, _ in data["messages"]), "%d messages" % len(data["messages"]))
    text = "\n\n".join(lines)
    return (masker.known(text) if cfg.pseudonymize else text), masker


def report(row):
    if not row:
        return None
    src = row["sources"]
    row.update(by=src.get("by", "ACT"), tap_rev=src.get("rev", 0), trigger=src.get("trigger", "manual"),
               duration_s=src.get("duration_s"))
    for item in row["risks"] + row["gaps"]:
        item["cite"] = dict(source=item.get("ref", ""))
        if item.get("ref2"):
            item.update(kind="conflict", cite2=dict(source=item["ref2"]))
    return row


class Run:
    def __init__(self, number, user, trigger):
        self.number, self.user = number, user
        self.info = dict(run_id=uuid.uuid4().hex, started_at=ds.utc_now(), by=ds.display_name(user), trigger=trigger)
        self.condition = threading.Condition()
        self.events = [("started", self.info)]
        self.done = self.stopped = False
        self.cause = None        # the error behind this run's ACT-R11: never in events, only for a portal admin's stream

    def emit(self, event, data):
        with self.condition:
            if self.stopped and event != "error":
                raise ask.AskError("stopped")
            if event in ("error", "result"):
                self.done = True
            if (event, data) != self.events[-1]:
                self.events.append((event, data))
                self.condition.notify_all()

    def stream(self, emit, admin=False):
        """admin: this connection is a portal admin's - it also gets the error behind ACT-R11."""
        index = 0
        while True:
            with self.condition:
                if index == len(self.events):
                    if self.done:
                        return
                    self.condition.wait(10)
                batch = self.events[index:]
                index += len(batch)
            for event, data in batch:
                if event == "error" and admin and data.get("code") == "ACT-R11":
                    data = dict(data, admin_error=self.cause)
                emit(event, data)
            if not batch:
                emit("heartbeat", {})


class Reviews:
    def __init__(self, cfg, store, log=None):
        self.cfg, self.store = cfg, store
        self.log = log
        self.lock = threading.Lock()
        self.runs = {}
        self.db_errors = {}      # number -> the error behind its last ACT-R11; in memory, handed to portal admins only

    def _keep_error(self, num, step, exc, run=None):
        cause = dict(at=ds.utc_now(), step=step, text=admin_text(exc))
        if run:
            run.cause = cause
        with self.lock:
            self.db_errors.pop(num, None)
            self.db_errors[num] = cause
            while len(self.db_errors) > 200:
                del self.db_errors[next(iter(self.db_errors))]

    def admin_error(self, num):
        """For a portal admin only (the caller checks): {at, step, text}, or None."""
        with self.lock:
            return self.db_errors.get(num)

    def detail(self, doc):
        if not isinstance(doc.get("demand"), dict):      # no demand row (a page-access probe, a stub): nothing to add
            return
        num = doc["demand"]["number"]
        reason = ds.review_blocked(doc["demand"]["sn_state"])
        doc.update(act_blocked=dict(reason=reason) if reason else None, act_live=None, act_last_run=None)
        with self.lock:
            run = self.runs.get(num)
            if run:
                doc["act_live"] = run.info
        latest = doc["act_review"]
        rev = (doc["revisions"] or [{}])[0]
        doc["tap"]["rev"] = rev.get("rev", 0)
        if latest and latest["status"] != "ready":
            if latest["status"] == "failed":
                src = latest["sources"]
                doc["act_last_run"] = dict(status="stopped" if src.get("stopped") else "failed",
                                            by=src.get("stopped") or src.get("by"), code=src.get("code", "ACT-R03"),
                                            at=src.get("ended_at", latest["created_at"]), error=latest["error"])
            latest = self.store.ready_review(num)
            if latest:
                doc["act_outdated"] = self.store.review_outdated(num, latest["input_hash"], latest["sources"])
        doc["act_review"] = report(latest)

    def attach(self, num):
        with self.lock:
            return self.runs.get(num)

    def stop(self, num, rid, user):
        run = self.attach(num)
        if run and run.info["run_id"] == rid:
            with run.condition:
                if not run.done:
                    run.stopped = user
                    ask.stop(run.user, rid)
                    return True
        return False

    def start(self, num, user, trigger="manual"):
        if not self.cfg.act_enabled:
            return 403, {"error": "ACT is off."}
        if self.attach(num):
            return 409, {"error": "Review already running."}
        run = Run(num, user, trigger)
        key = run.info["run_id"]
        if not ask.reserve(self.cfg.ask_act, user, key):
            return 429, {"error": "ACT is busy. Retry shortly."}
        started = False
        try:
            try:
                data = self.store.act_input(num, live=True)
            except DB_ERRORS as exc:
                self._keep_error(num, "reading the demand", exc)
                return self._start_error(num, STORE_ERROR, exc)
            except Exception as exc:
                if isinstance(exc, ValueError) and str(exc) == "Unknown demand":
                    raise
                return self._start_error(num, EVIDENCE_ERROR, exc)
            reason = ds.review_blocked(data["snapshot"].get("state"))
            if reason:
                return 409, dict(code="ACT-R09", error=reason)
            if not ask.has_key(self.cfg.ask_act):
                exc = ask.AskError("missing_key")
                return self._start_error(num, str(exc), exc)
            src = dict(trigger=trigger, rev=data["tap"][0] if data["tap"] else 0,
                       model_timeout=self.cfg.demands_act_model_timeout, max_tokens=self.cfg.demands_act_max_tokens,
                       description_hash=ds.act_digest([data["title"] or "", data["description"]]))
            with self.lock:
                if num in self.runs:
                    return 409, {"error": "Review already running."}
                run.rid = self.store.start_review(num, 0, data["input_hash"], src, user)
                self.runs[num] = run
                self.db_errors.pop(num, None)
            try:
                run.worker = threading.Thread(target=self._work, args=(run, data["input_hash"]), daemon=True)
                run.worker.start()
                started = True
            except RuntimeError as exc:
                run.emit("error", dict(error=START_ERROR, code="ACT-R12", stopped=False, by=False))
                with self.lock:
                    self.runs.pop(num, None)
                self.store.finish_review(num, run.rid, "", {}, START_ERROR, coverage=_failure(START_ERROR, exc))
                return 503, {"error": START_ERROR}
            return 200, run
        except ValueError as exc:
            if str(exc).startswith("Review disabled because this demand is "):
                return 409, dict(code="ACT-R09", error=str(exc))
            return (404 if str(exc) == "Unknown demand" else 409), {"error": str(exc)}
        except Exception as exc:
            self._keep_error(num, "starting the review", exc)
            return self._start_error(num, STORE_ERROR, exc)
        finally:
            if not started:
                ask.release(user, key)

    def _start_error(self, num, error, exc):
        self._log_failure(num, _failure(error, exc))
        return 503, {"error": error}

    def _log_failure(self, num, facts):
        # Saved failures go through review_events and follow_demand_reviews exactly once.
        # Only failures without a saved activity need a direct journal entry.
        if self.log:
            self.log(dict(event="act_review_failed", number=num, **facts))

    def _work(self, run, digest):
        started = time.monotonic()
        opts = copy.copy(self.cfg.ask_act)
        opts.timeout = self.cfg.demands_act_model_timeout
        opts.env = dict(opts.env, GENAI_TIMEOUT=str(opts.timeout))
        if self.cfg.demands_act_max_tokens:
            opts.env["ACT_MAX_TOKENS"] = str(self.cfg.demands_act_max_tokens)
        coverage = dict(read=[], not_read=[])
        answer, error, model = {}, "", opts.model
        calls = length = 0

        def call(text, task, message, structured=False):
            nonlocal calls, length, error

            def progress(*args, **kwargs):
                run.emit("status", dict(step="writing", text=message, model=opts.model))
            progress()
            length = 0
            while True:
                calls += 1
                try:
                    raw, used_model = ask.review_call(opts, run.user, run.info["run_id"], text, task, progress, structured)
                    break
                except ask.AskError as exc:
                    if calls != 1 or exc.status != "error" or "ACT_MAX_TOKENS" not in opts.env:
                        raise
                    # Some endpoints reject a requested limit above their own maximum.
                    del opts.env["ACT_MAX_TOKENS"]
                except (OSError, ValueError, RecursionError):
                    error = "ACT-R07: could not read the ACT result file. Check portal temporary storage and run the review again."
                    raise
            length = len(raw) if isinstance(raw, str) else len(json.dumps(raw, ensure_ascii=False))
            return raw, used_model

        try:
            try:
                data = self.store.act_input(run.number, live=True, full=True)
                if digest != data["input_hash"]:
                    error = "ACT-R08: the inputs changed during the review. Reload the demand and run the review again."
                    raise ValueError("Inputs changed")
                text, masker = evidence(data, opts, run.emit, coverage)
            except Exception:
                error = error or EVIDENCE_ERROR
                raise
            parts = schema.questions(text, self.cfg.demands_act_max_chars)
            if parts:
                coverage["parts"] = len(parts)
                try:
                    self.store.review_parts(run.number, run.rid, len(parts))
                except Exception as exc:
                    error = STORE_ERROR
                    self._keep_error(run.number, "saving the number of parts", exc, run)
                    raise
                answers = {}
                for part in parts:
                    key = part["key"]
                    try:
                        facts, _ = call(part["evidence"], part["task"], "Reading part %s of %d" % (key, len(parts)))
                        answers[key] = dict(ran=True, raw=facts)
                    except ask.AskError as exc:
                        if exc.status == "stopped":
                            raise
                        answers[key] = dict(ran=False, reason=exc.status)
                        coverage["not_read"].append(dict(name="Part " + key, reason="no_text", detail=str(exc)))
                text, coverage["unread"] = schema.combine(answers)
                if not text:
                    timed_out = all(a.get("reason") == "timeout" for a in answers.values())
                    raise ask.AskError("timeout" if timed_out else "error")
            fields = schema.field_names(self.cfg.demands_act_fields)
            task = schema.prompt(fields)
            for attempt in range(2):
                raw, model = call(text, task, "Writing the combined review" if parts else "Writing the review", True)
                try:
                    omitted = {}
                    answer = schema.parse(raw, fields, omitted=omitted)
                    coverage.update(schema.coverage(omitted))
                    break
                except (ValueError, TypeError, OverflowError, RecursionError) as exc:
                    error = _format_error(exc, opts.env.get("ACT_MAX_TOKENS"), attempt, raw)
                    if error:
                        raise
                    task = schema.prompt(fields, exc)

            def restore(value):
                return masker.unmask(ask.scrub(value)) if opts.pseudonymize else ask.scrub(value)
            answer["summary"] = restore(answer["summary"])
            for group in schema.SCHEMA:
                for item in answer[group]:
                    for k in item.keys() - {"field", "severity"}:
                        item[k] = restore(item[k])
        except Exception as exc:
            if isinstance(exc, ask.AskError):
                error = str(exc).partition(" See docs/")[0]
                if exc.status == "timeout":
                    error = ("SA-ASK-03: ACT took too long. Check demands_act_model_timeout "
                             "and run Site portal - deploy.")
            error = error or UNKNOWN_ERROR
            coverage.update(_failure(error, exc, length, "ACT_MAX_TOKENS" in opts.env and calls > 0))
        finally:
            ask.release(run.user, run.info["run_id"])
            with run.condition:
                coverage.update(ended_at=ds.utc_now(), duration_s=round(time.monotonic() - started, 1))
                if run.stopped:
                    coverage["stopped"] = run.stopped
                    error = "Stopped."
                    coverage.pop("code", None)
                try:
                    self.store.finish_review(run.number, run.rid, model, {} if error else answer, error, coverage=coverage)
                    if not error:
                        review = report(self.store.ready_review(run.number))
                        outdated = self.store.review_outdated(run.number, review["input_hash"], review["sources"])
                        run.emit("result", dict(review=review, act_outdated=outdated))
                except Exception as exc:
                    error = STORE_ERROR
                    self._keep_error(run.number, "saving the review", exc, run)
                    facts = _failure(error, exc, length, "ACT_MAX_TOKENS" in opts.env and calls > 0)
                    self._log_failure(run.number, facts)
                    coverage.update(facts)
                if error:
                    run.emit("error", dict(error=error, code=coverage.get("code"), stopped=bool(run.stopped), by=run.stopped))
            with self.lock:
                self.runs.pop(run.number, None)

    def automatic(self):
        if not self.cfg.act_enabled or not ask.has_key(self.cfg.ask_act):
            return
        limit = self.store.claim_reviews()
        if limit:
            for num in self.store.act_queue(limit, live=True)[0]:
                code, run = self.start(num, "ACT", "auto")
                if code == 200:
                    run.worker.join()

    def follow(self):
        while True:
            try:
                self.automatic()
            except Exception:
                logging.getLogger(__name__).warning("Could not process automatic ACT reviews")
            time.sleep(15)
