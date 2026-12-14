"""Portal-owned ACT reviews. Browser connections subscribe to a run independently."""
import copy
import logging
import threading
import time
import uuid

import ask_act as ask
import demands_store as ds
import review_schema as schema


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
        source("tap", "TAP v%d" % tap[0], "\n".join(schema.document_lines(sections, "TAP")))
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

    def emit(self, event, data):
        with self.condition:
            if self.stopped and event != "error":
                raise ask.AskError("stopped")
            if event in ("error", "result"):
                self.done = True
            if (event, data) != self.events[-1]:
                self.events.append((event, data))
                self.condition.notify_all()

    def stream(self, emit):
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
                emit(event, data)
            if not batch:
                emit("heartbeat", {})


class Reviews:
    def __init__(self, cfg, store):
        self.cfg, self.store = cfg, store
        self.lock = threading.Lock()
        self.runs = {}

    def detail(self, doc):
        num = doc["demand"]["number"]
        reason = ds.review_blocked(doc["demand"]["sn_state"])
        doc.update(act_blocked=dict(reason=reason) if reason else None, act_live=None, act_last_run=None,
                   act_outdated=None)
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
                                            by=src.get("stopped") or src.get("by"), code="ACT-R03",
                                            at=src.get("ended_at", latest["created_at"]), error=latest["error"])
            latest = self.store.ready_review(num)
        doc["act_review"] = report(latest)
        if latest:
            if latest["tap_rev"] != doc["tap"]["rev"]:
                doc["act_outdated"] = dict(tap_rev_now=doc["tap"]["rev"], reviewed_rev=latest["tap_rev"],
                                           changed_at=rev.get("uploaded_at"), by=rev.get("uploaded_by"))
            elif latest["input_hash"] != self.store.act_input(num, live=bool(latest["sources"].get("trigger")))["input_hash"]:
                doc["act_outdated"] = dict(changed=True)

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
            data = self.store.act_input(num, live=True)
            reason = ds.review_blocked(data["snapshot"].get("state"))
            if reason:
                return 409, dict(code="ACT-R09", error=reason)
            if not ask.has_key(self.cfg.ask_act):
                return 503, {"error": str(ask.AskError("missing_key"))}
            src = dict(trigger=trigger, rev=data["tap"][0] if data["tap"] else 0,
                       model_timeout=self.cfg.demands_act_model_timeout,
                       description_hash=ds.act_digest([data["title"] or "", data["description"]]))
            with self.lock:
                if num in self.runs:
                    return 409, {"error": "Review already running."}
                run.rid = self.store.start_review(num, 0, data["input_hash"], src, user)
                self.runs[num] = run
            run.worker = threading.Thread(target=self._work, args=(run, data["input_hash"]), daemon=True)
            try:
                run.worker.start()
                started = True
            except RuntimeError:
                with self.lock:
                    self.runs.pop(num, None)
                self.store.finish_review(num, run.rid, "", {}, "Could not start the review worker.")
                raise
            return 200, run
        except ValueError as exc:
            return (404 if str(exc) == "Unknown demand" else 409), {"error": str(exc)}
        finally:
            if not started:
                ask.release(user, key)

    def _work(self, run, digest):
        started = time.monotonic()
        opts = copy.copy(self.cfg.ask_act)
        opts.timeout = self.cfg.demands_act_model_timeout
        opts.env = dict(opts.env, GENAI_TIMEOUT=str(opts.timeout))
        coverage = dict(read=[], not_read=[])
        answer, error, model = {}, "", opts.model

        def call(text, task, message, structured=False):
            def progress(*args, **kwargs):
                run.emit("status", dict(step="writing", text=message, model=opts.model))
            progress()
            return ask.review_call(opts, run.user, run.info["run_id"], text, task, progress, structured)

        try:
            data = self.store.act_input(run.number, live=True, full=True)
            if digest != data["input_hash"]:
                raise ValueError("Inputs changed")
            text, masker = evidence(data, opts, run.emit, coverage)
            parts = schema.questions(text, self.cfg.demands_act_max_chars)
            if parts:
                coverage["parts"] = len(parts)
                self.store.review_parts(run.number, run.rid, len(parts))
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
                    raise ask.AskError("error")
            fields = schema.field_names(self.cfg.demands_act_fields)
            for attempt in range(2):
                raw, model = call(text, schema.prompt(fields), "Writing the combined review" if parts else "Writing the review", True)
                try:
                    answer = schema.parse(raw, fields)
                    break
                except ValueError:
                    if attempt:
                        raise

            def restore(value):
                return masker.unmask(ask.scrub(value)) if opts.pseudonymize else ask.scrub(value)
            answer["summary"] = restore(answer["summary"])
            for group in schema.SCHEMA:
                for item in answer[group]:
                    for k in item.keys() - {"field", "severity"}:
                        item[k] = restore(item[k])
        except ask.AskError as exc:
            error = str(exc)
        except Exception:
            error = "Could not read the evidence or ACT response. Retry the review."
        finally:
            ask.release(run.user, run.info["run_id"])
            with run.condition:
                coverage.update(ended_at=ds.utc_now(), duration_s=round(time.monotonic() - started, 1))
                if run.stopped:
                    coverage["stopped"] = run.stopped
                    error = "Stopped."
                try:
                    self.store.finish_review(run.number, run.rid, model, {} if error else answer, error, coverage=coverage)
                    if not error:
                        run.emit("result", dict(review=report(self.store.ready_review(run.number))))
                except Exception:
                    error = "Could not save or reload the review."
                if error:
                    run.emit("error", dict(error=error, code="ACT-R03", stopped=bool(run.stopped), by=run.stopped))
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
